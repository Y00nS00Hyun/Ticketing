"""엔진 스레드의 시작과 종료. 실제 Playwright 드라이버와 Chromium을 쓴다."""

import time

import pytest

from tests.support import make_plan
from ticket_assistant.config.paths import AppPaths
from ticket_assistant.config.settings import AppSettings
from ticket_assistant.core.errors import BrowserUnavailableError
from ticket_assistant.engine import Engine
from ticket_assistant.services.clock import SyncLevel, TimeSyncStatus
from ticket_assistant.services.repository import Repository


class LateClock:
    """PC 시계가 표준 시각보다 3초 늦다고 답한다."""

    async def measure(self):
        return TimeSyncStatus(SyncLevel.WARNING, 3.0, 0.01, "시험 서버")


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


def test_stops_while_the_browser_is_opening(engine):
    engine.submit(engine.browser.prepare("a"))
    time.sleep(0.3)
    assert engine.stop(timeout=10)
    assert not engine.browser.running


def test_browser_can_be_restarted_but_not_during_a_plan(engine):
    engine.submit(engine.restart_browser()).result(20)
    assert engine.browser.running
    plan = make_plan(provider="generic", reservation_url="https://example.com/")
    engine.call(engine.orchestrator.start, plan).result(5)
    with pytest.raises(BrowserUnavailableError, match="진행 중인 예약"):
        engine.submit(engine.close_browser()).result(5)
    engine.call(engine.orchestrator.emergency_stop).result(5)


def test_time_correction_follows_the_setting(engine):
    engine.submit(engine.check_time()).result(5)
    assert engine.clock.offset_seconds == 3.0
    engine.apply_settings(AppSettings(use_time_correction=False))
    engine.call(lambda: None).result(5)
    assert engine.clock.offset_seconds == 0.0
    engine.submit(engine.check_time()).result(5)
    assert engine.clock.offset_seconds == 0.0
