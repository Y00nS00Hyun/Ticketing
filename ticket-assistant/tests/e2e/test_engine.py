"""엔진 스레드의 시작과 종료. 실제 Playwright 드라이버와 Chromium을 쓴다."""

import asyncio
import contextlib
import datetime as dt
import socket
import time

import pytest

from tests.processes import SLOW_EXIT, is_running, kill_browser
from tests.support import Recorder, make_plan, until
from ticket_assistant.config.paths import AppPaths
from ticket_assistant.config.settings import AppSettings
from ticket_assistant.core.errors import BrowserUnavailableError
from ticket_assistant.core.events import FileDownloaded
from ticket_assistant.engine import Engine
from ticket_assistant.services.clock import SyncLevel, TimeSyncStatus
from ticket_assistant.services.repository import Repository


class LateClock:
    """PC 시계가 표준 시각보다 3초 늦다고 답한다."""

    reachable = True

    async def measure(self):
        if self.reachable:
            return TimeSyncStatus(SyncLevel.WARNING, 3.0)
        return TimeSyncStatus(SyncLevel.UNKNOWN)


@pytest.fixture
def engine(tmp_path):
    paths = AppPaths(tmp_path).ensure()
    result = Engine(
        paths, Repository(paths.database), AppSettings(), headless=True, time_sync=LateClock()
    )
    result.start()
    yield result
    result.stop()


@pytest.mark.parametrize("delay", [0, 0.05, 0.5])
def test_stops_promptly_even_while_the_driver_is_starting(engine, delay):
    for _ in range(3):
        engine.submit(engine.browser.is_installed())
    time.sleep(delay)
    started = time.perf_counter()
    assert engine.stop(timeout=10)
    assert time.perf_counter() - started < 5


@pytest.mark.parametrize("stuck", [False, True])
def test_stops_while_the_browser_is_opening(engine, monkeypatch, stuck):
    """브라우저가 켜지는 도중이거나 영영 켜지지 않아도 드라이버를 남기지 않는다."""
    if stuck:
        monkeypatch.setattr("ticket_assistant.browser.manager.CLOSE_TIMEOUT", 0.1)
        monkeypatch.setattr("ticket_assistant.browser.manager.FORCE_TIMEOUT", 0.1)

        async def launch():
            await engine.browser._ensure_driver()
            await asyncio.Event().wait()

        monkeypatch.setattr(engine.browser, "_launch", launch)
    engine.submit(engine.browser.prepare("a"))
    engine.submit(until(lambda: engine.browser._driver is not None, 20)).result()
    driver = engine.browser._driver.pid
    assert engine.stop(timeout=10)
    deadline = time.monotonic() + SLOW_EXIT
    while is_running(driver):
        assert time.monotonic() < deadline, "앱이 끝났는데 드라이버가 남아 있다"
        time.sleep(0.05)


@pytest.fixture
def download_host(tmp_path, monkeypatch):
    """브라우저를 내려받을 곳. 연결은 받지만 답하지 않는다."""
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "browsers"))
    for name in ("TEMP", "TMP"):
        monkeypatch.setenv(name, str(tmp_path))
    with socket.create_server(("127.0.0.1", 0)) as server:
        server.settimeout(20)
        port = server.getsockname()[1]
        monkeypatch.setenv("PLAYWRIGHT_DOWNLOAD_HOST", f"http://127.0.0.1:{port}")
        yield server


def test_failed_installation_tells_the_reason(engine, download_host):
    download_host.close()
    with pytest.raises(BrowserUnavailableError, match=r"설치하지 못했습니다.*ECONNREFUSED"):
        engine.submit(engine.install_browser()).result(30)


def test_quitting_stops_the_download(engine, download_host, tmp_path):
    """앱을 껐는데 내려받는 프로세스가 남거나, 받다 만 수백 MB가 남으면 안 된다."""
    before = set(tmp_path.iterdir())
    engine.submit(engine.install_browser())
    connection, _ = download_host.accept()
    with connection:
        connection.settimeout(10)
        assert connection.recv(65536).startswith(b"GET ")
        assert set(tmp_path.iterdir()) - before
        started = time.perf_counter()
        assert engine.stop(timeout=10)
        assert time.perf_counter() - started < 5
        with contextlib.suppress(ConnectionResetError):
            assert connection.recv(1) == b"", "내려받던 프로세스가 남아 있다"
    assert not {path.name for path in set(tmp_path.iterdir()) - before} - {"browsers"}


def test_browser_can_be_restarted_but_not_during_a_plan(engine):
    engine.submit(engine.restart_browser()).result(20)
    assert engine.browser.running
    plan = make_plan(provider="generic", reservation_url="https://example.com/")
    engine.call(engine.orchestrator.start, plan).result(5)
    with pytest.raises(BrowserUnavailableError, match="진행 중인 예약"):
        engine.submit(engine.close_browser()).result(5)
    engine.call(engine.orchestrator.emergency_stop).result(5)


def test_downloaded_files_outlive_the_browser(engine, tmp_path):
    """Playwright는 받은 파일을 브라우저와 함께 지운다. 예매 확인서가 사라지면 안 된다."""
    seen = Recorder(engine.bus)
    page = "data:text/html;charset=utf-8,<a download='예매 확인.txt' href='data:text/plain,{0}'>받기</a>"

    async def download(plan_id: str) -> None:
        await engine.browser.open(plan_id, page.format(plan_id))
        await engine.browser.tabs(plan_id).main.click("a")
        await until(lambda: len(seen.of(FileDownloaded)) == ord(plan_id) - ord("a") + 1)

    for plan_id in "ab":
        engine.submit(download(plan_id)).result(60)
    engine.submit(engine.close_browser()).result(60)
    saved = [event.path for event in seen.of(FileDownloaded)]
    folder = tmp_path / "downloads"
    assert saved == [folder / "예매 확인.txt", folder / "예매 확인 (1).txt"]
    assert [path.read_text(encoding="utf-8") for path in saved] == ["a", "b"]


@pytest.fixture
def cookies(tmp_path):
    """전에 '로그인 상태 남기기'를 켜고 썼던 흔적."""
    file = AppPaths(tmp_path).browser_profile / "Default" / "Network" / "Cookies"
    file.parent.mkdir(parents=True)
    file.write_bytes(b"cookie")
    return file


@pytest.mark.parametrize("keep", [True, False])
def test_kept_login_is_erased_when_it_is_not_wanted(tmp_path, cookies, keep):
    paths = AppPaths(tmp_path)
    settings = AppSettings(keep_login=keep)
    engine = Engine(paths, Repository(paths.database), settings, time_sync=LateClock())
    engine.start()
    assert engine.stop()
    assert cookies.exists() is keep


@pytest.mark.parametrize("by", ["app", "user"])
def test_login_in_use_is_erased_after_the_browser_closes(tmp_path, cookies, by):
    paths = AppPaths(tmp_path)
    settings = AppSettings(keep_login=True)
    engine = Engine(
        paths, Repository(paths.database), settings, headless=True, time_sync=LateClock()
    )
    engine.start()
    try:
        engine.submit(engine.browser.ensure_started()).result(60)
        engine.apply_settings(AppSettings(keep_login=False))
        engine.submit(asyncio.sleep(0.3)).result(5)
        assert cookies.exists(), "브라우저가 떠 있는 동안에는 지우지 않는다"
        if by == "app":
            engine.submit(engine.close_browser()).result(60)
        else:
            engine.submit(kill_browser(engine.browser)).result(60)
            engine.submit(until(lambda: not paths.browser_profile.exists(), SLOW_EXIT)).result()
        assert not paths.browser_profile.exists()
    finally:
        engine.stop()


@pytest.mark.parametrize(("hours", "wanted"), [(1, True), (30, False)])
def test_pc_stays_awake_only_near_an_opening(tmp_path, monkeypatch, hours, wanted):
    """쓰지 않는 PC는 저절로 절전에 들어간다. 기다리던 예약을 놓치면 안 되지만, 며칠씩 켜 두지도 않는다."""
    asked = []
    monkeypatch.setattr("ticket_assistant.engine.keep_awake", asked.append)
    monkeypatch.setattr("ticket_assistant.engine.AWAKE_CHECK_SECONDS", 0.02)
    paths = AppPaths(tmp_path).ensure()
    engine = Engine(paths, Repository(paths.database), AppSettings(), headless=True)
    engine.start()
    try:
        opening = engine.clock.now() + dt.timedelta(hours=hours)
        engine.call(engine.orchestrator.start, make_plan(opening_datetime=opening)).result(5)
        seen = len(asked)
        engine.submit(until(lambda: len(asked) > seen + 2)).result(20)
        assert asked[-1] is wanted
        engine.call(engine.orchestrator.emergency_stop).result(5)
        engine.submit(until(lambda: not asked[-1])).result(20)
    finally:
        engine.stop()


def test_failed_check_keeps_the_last_measurement(engine):
    """30분마다 하는 확인이 오픈 직전에 한 번 실패했다고, PC 시계가 틀린 만큼 일찍 열면 안 된다."""
    said = []
    for reachable in (False, True, False):
        engine._time_sync.reachable = reachable
        said.append(engine.submit(engine.check_time()).result(5).message)
    assert "PC 시계를 그대로" in said[0]
    assert "전에 잰 오차" in said[2]
    assert engine.clock.offset_seconds == 3.0


def test_time_is_measured_again_when_the_pc_clock_moves_meanwhile(engine, monkeypatch):
    real, answers = time.time, [3.0, 1.0]

    class Moving:
        async def measure(self):
            if len(answers) == 2:
                monkeypatch.setattr(time, "time", lambda: real() + 2)
            return TimeSyncStatus(SyncLevel.WARNING, answers.pop(0))

    engine._time_sync = Moving()
    engine.submit(engine.check_time()).result(5)
    assert engine.clock.offset_seconds == 1.0


def test_time_correction_follows_the_setting(engine):
    engine.submit(engine.check_time()).result(5)
    assert engine.clock.offset_seconds == 3.0
    engine.apply_settings(AppSettings(use_time_correction=False))
    engine.call(lambda: None).result(5)
    assert engine.clock.offset_seconds == 0.0
    engine.submit(engine.check_time()).result(5)
    assert engine.clock.offset_seconds == 0.0
