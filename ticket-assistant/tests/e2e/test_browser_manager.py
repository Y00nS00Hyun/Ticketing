"""브라우저 실행, 탭과 팝업 추적, 비정상 종료 복구."""

import asyncio
import contextlib
import time
from pathlib import Path

import pytest
from playwright.async_api import Error as PlaywrightError

from tests.processes import SLOW_EXIT, browser_pids, frozen, is_running, kill, kill_browser
from tests.support import Recorder, until
from ticket_assistant.browser.manager import BrowserManager, BrowserOptions
from ticket_assistant.core.errors import (
    BrowserUnavailableError,
    NavigationFailedError,
    NavigationInterruptedError,
)
from ticket_assistant.core.events import BrowserStatusChanged, EventBus, FileDownloaded

PAGE = "data:text/html,<title>{0}</title><h1>{0}</h1>"
HALF_A_FILE = (
    b"HTTP/1.1 200 OK\r\nContent-Type: application/pdf\r\nContent-Length: 1000\r\n"
    b"Content-Disposition: attachment; filename=ticket.pdf\r\n\r\n%PDF"
)


async def title_of(page) -> str:
    """앱은 답이 온 것까지만 기다린다. 제목은 화면을 다 읽은 뒤에 본다."""
    await page.wait_for_load_state("domcontentloaded")
    return await page.title()


@contextlib.asynccontextmanager
async def silent_server(answer: bytes = b""):
    """연결을 받아 answer까지만 보내고, 끝날 때까지 더 말하지 않는 서버."""
    writers: list[asyncio.StreamWriter] = []

    def connected(_, writer: asyncio.StreamWriter) -> None:
        writers.append(writer)
        writer.write(answer)

    server = await asyncio.start_server(connected, "127.0.0.1", 0)
    try:
        yield f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/"
    finally:
        server.close()
        for writer in writers:
            writer.close()


async def test_start_open_and_stop(browser):
    seen = Recorder(browser._bus)
    result = await browser.open("a", PAGE.format("one"))
    assert result.status in (None, 200)
    assert browser.running
    await until(lambda: any(t.title == "one" for t in seen.of(BrowserStatusChanged)[-1].tabs))
    tab = seen.of(BrowserStatusChanged)[-1].tabs[0]
    assert (tab.plan_id, tab.popup, tab.active) == ("a", False, True)
    await browser.stop()
    assert not browser.running
    assert seen.of(BrowserStatusChanged)[-1].running is False


async def test_change_during_a_status_update_is_not_lost(browser, monkeypatch):
    """탭 제목을 모으는 사이에 페이지가 바뀌어도 마지막 제목이 보인다."""
    seen = Recorder(browser._bus)
    await browser.open("a", PAGE.format("one"))
    page = browser.tabs("a").main
    read_title = page.title

    async def moving_title():
        title = await read_title()
        if title == "one":
            await page.goto(PAGE.format("two"))
        return title

    monkeypatch.setattr(page, "title", moving_title)
    browser._refresh_status()
    await until(lambda: any(t.title == "two" for t in seen.of(BrowserStatusChanged)[-1].tabs))


async def test_each_plan_keeps_its_own_tab(browser):
    await browser.open("a", PAGE.format("one"))
    await browser.open("b", PAGE.format("two"))
    first, second = browser.tabs("a").main, browser.tabs("b").main
    assert first is not second
    await browser.open("a", PAGE.format("three"))
    assert browser.tabs("a").main is first
    assert await title_of(first) == "three"
    assert await title_of(second) == "two"


async def test_popup_becomes_the_active_page_until_it_closes(browser):
    await browser.open("a", PAGE.format("main"))
    tabs = browser.tabs("a")
    async with tabs.main.expect_popup() as opened:
        await tabs.main.evaluate("() => { window.open('about:blank') }")
    popup = await opened.value
    await until(lambda: tabs.active is popup)
    assert tabs.main is not popup
    await popup.close()
    await until(lambda: tabs.active is tabs.main)


async def test_tabs_opened_by_the_user_are_not_taken_over(browser):
    await browser.open("a", PAGE.format("main"))
    seen = Recorder(browser._bus)
    own = await browser.context.new_page()
    await own.goto(PAGE.format("mine"))
    await until(lambda: any(len(e.tabs) == 2 for e in seen.of(BrowserStatusChanged)))
    infos = {t.title: t for t in seen.of(BrowserStatusChanged)[-1].tabs}
    assert infos["mine"].plan_id == ""
    assert not infos["mine"].active
    assert own not in browser.tabs("a").pages


async def test_dialogs_wait_for_the_person(browser):
    await browser.open("a", PAGE.format("main"))
    page = browser.tabs("a").main
    shown = asyncio.get_running_loop().create_future()
    page.on("dialog", shown.set_result)
    answer = asyncio.create_task(page.evaluate("() => confirm('계속할까요?')"))
    dialog = await asyncio.wait_for(shown, 5)
    await asyncio.sleep(0.4)
    assert not answer.done(), "앱이 확인창을 대신 처리했다"
    await dialog.accept()
    assert await answer is True


async def start_download(browser, folder, url):
    browser.configure(BrowserOptions(headless=True, downloads_dir=folder))
    context = await browser.ensure_started()
    page = await context.new_page()
    async with context.expect_event("download") as started:
        with pytest.raises(PlaywrightError, match="Download is starting"):
            await page.goto(url)
    return await started.value


async def test_download_cut_off_by_the_network_leaves_nothing(browser, tmp_path):
    """받다가 끊긴 것은 브라우저가 보여 준다. 앱은 반쪽짜리 파일을 남기지 않는다."""
    seen = Recorder(browser._bus)
    async with silent_server(HALF_A_FILE) as url:
        download = await start_download(browser, tmp_path / "downloads", url)
    assert await download.failure() == "canceled"
    await asyncio.sleep(0.3)
    assert not (tmp_path / "downloads").exists()
    assert seen.of(FileDownloaded) == []


async def test_download_lost_by_closing_the_browser_is_told(browser, tmp_path):
    seen = Recorder(browser._bus)
    async with silent_server(HALF_A_FILE) as url:
        await start_download(browser, tmp_path, url)
        await browser.stop()
        await until(lambda: bool(seen.of(FileDownloaded)))
    assert seen.of(FileDownloaded) == [FileDownloaded("ticket.pdf", None)]
    assert not list(tmp_path.glob("ticket*"))


async def test_download_that_cannot_be_written_is_told(browser, tmp_path):
    folder = tmp_path / "downloads"
    folder.write_text("폴더가 아니라 파일이다", encoding="utf-8")
    seen = Recorder(browser._bus)
    whole = HALF_A_FILE.replace(b"1000", b"4")
    async with silent_server(whole) as url:
        await start_download(browser, folder, url)
        await until(lambda: bool(seen.of(FileDownloaded)))
    assert seen.of(FileDownloaded) == [FileDownloaded("ticket.pdf", None)]


async def test_killed_browser_is_noticed_and_can_be_reopened(browser):
    lost = []
    browser.on_lost(lambda: lost.append(True))
    seen = Recorder(browser._bus)
    await browser.open("a", PAGE.format("before"))
    await kill_browser(browser)
    await until(lambda: bool(lost), SLOW_EXIT)
    assert not browser.running
    assert browser.tabs("a").main is None
    assert seen.of(BrowserStatusChanged)[-1].message == "브라우저가 닫혔습니다."
    await browser.open("a", PAGE.format("after"))
    assert await title_of(browser.tabs("a").main) == "after"


async def test_dead_driver_is_noticed_and_replaced(browser):
    """브라우저를 다루는 드라이버가 죽어도 앱을 다시 켜지 않고 이어 갈 수 있다."""
    lost = []
    browser.on_lost(lambda: lost.append(True))
    await browser.open("a", PAGE.format("before"))
    old = await browser_pids(browser)
    browser._driver.kill()
    await until(lambda: bool(lost), SLOW_EXIT)
    assert not browser.running
    await browser.open("a", PAGE.format("after"))
    assert await title_of(browser.tabs("a").main) == "after"
    # 드라이버를 잃은 브라우저는 스스로 닫히지만, PC가 바쁘면 1분 넘게 걸려 기다리지 않는다.
    for pid in old:
        kill(pid)


@pytest.mark.parametrize("name", ["browser", "driver"])
async def test_frozen_program_does_not_hold_up_the_app(browser, monkeypatch, name):
    """멈춘 브라우저를 드라이버는 30초 기다린다. 앱은 그만큼 기다리지 않고 다시 켤 수 있다."""
    monkeypatch.setattr("ticket_assistant.browser.manager.CLOSE_TIMEOUT", 1.0)
    monkeypatch.setattr("ticket_assistant.browser.manager.FORCE_TIMEOUT", 1.0)
    await browser.open("a", PAGE.format("one"))
    pids = {"browser": (await browser_pids(browser))[0], "driver": browser._driver.pid}
    with frozen(pids[name]):
        started = time.perf_counter()
        await browser.stop()
        assert time.perf_counter() - started < 5
        assert not browser.running
        await browser.open("a", PAGE.format("two"))
        assert await title_of(browser.tabs("a").main) == "two"
    # 먼저 있던 브라우저는 드라이버가 끝내고, 드라이버도 스스로 끝난다.
    await until(lambda: not any(map(is_running, pids.values())), SLOW_EXIT)


async def test_closing_the_app_does_not_wait_forever(monkeypatch):
    monkeypatch.setattr("ticket_assistant.browser.manager.CLOSE_TIMEOUT", 0.1)
    monkeypatch.setattr("ticket_assistant.browser.manager.FORCE_TIMEOUT", 0.1)
    manager = BrowserManager(BrowserOptions(headless=True), EventBus())
    monkeypatch.setattr(manager, "_shut", asyncio.Event().wait)
    await asyncio.wait_for(manager.close(), 5)


async def test_browser_killed_during_navigation_is_reported(browser):
    """응답이 없는 서버를 기다리는 동안 브라우저가 꺼지는 경우."""
    async with silent_server() as url:
        opening = asyncio.create_task(browser.open("a", url))
        await until(lambda: browser.tabs("a").main is not None)
        await asyncio.sleep(0.3)
        await kill_browser(browser)
        with pytest.raises(BrowserUnavailableError):
            await asyncio.wait_for(opening, SLOW_EXIT)


async def test_crashed_tab_is_replaced_when_reopened(browser):
    await browser.open("a", PAGE.format("before"))
    page = browser.tabs("a").main
    with pytest.raises(PlaywrightError):
        await page.goto("chrome://crash")
    await until(lambda: browser.tabs("a").active is None, SLOW_EXIT)
    assert browser.running
    await browser.open("a", PAGE.format("after"))
    assert browser.tabs("a").main is not page
    assert await title_of(browser.tabs("a").main) == "after"


async def test_unreachable_server_and_timeout_are_navigation_failures(browser, unused_tcp_port):
    with pytest.raises(NavigationFailedError, match="네트워크"):
        await browser.open("a", f"http://127.0.0.1:{unused_tcp_port}/")
    async with silent_server() as url:
        with pytest.raises(NavigationFailedError, match="늦어"):
            await browser.open("a", url, timeout_ms=300)


class Site:
    """'/busy'에는 503으로, '/slow'에는 gate가 열린 뒤에, 나머지에는 바로 답하는 서버.

    '/queue'는 바로 답하지만, 딸린 스크립트가 늦어 화면을 다 읽지 못한다.
    '/keep'은 받은 화면을 한 시간 동안 다시 써도 된다고 하고, '/ask'는 바뀌었는지 물어보라고 한다.
    """

    def __init__(self) -> None:
        self.gate = asyncio.Event()
        self.asked: list[str] = []

    async def __aenter__(self) -> "Site":
        self._server = await asyncio.start_server(self._answer, "127.0.0.1", 0)
        self.url = f"http://127.0.0.1:{self._server.sockets[0].getsockname()[1]}"
        return self

    async def __aexit__(self, *_) -> None:
        self.gate.set()
        self._server.close()

    async def _answer(self, reader, writer) -> None:
        path = (await reader.readline()).split()[1].decode()
        headers = (await reader.readuntil(b"\r\n\r\n")).decode().lower()
        self.asked.append(path)
        if path == "/slow":
            await self.gate.wait()
        if "if-none-match" in headers:
            writer.write(b"HTTP/1.1 304 Not Modified\r\nConnection: close\r\n\r\n")
            writer.close()
            return
        status = "503 Busy" if path == "/busy" else "200 OK"
        status += {
            "/keep": "\r\nCache-Control: max-age=3600",
            "/ask": '\r\nCache-Control: no-cache\r\nETag: "1"',
        }.get(path, "")
        body = '<p>120</p><script src="/slow"></script>' if path == "/queue" else "ok"
        writer.write(
            f"HTTP/1.1 {status}\r\nContent-Type: text/html\r\nContent-Length: {len(body)}\r\n"
            f"Connection: close\r\n\r\n{body}".encode()
        )
        writer.close()


async def by_hand(page, action: str, **options) -> None:
    """사용자가 F5나 주소창을 쓸 때와 같은 길로 탭을 움직인다."""
    session = await page.context.new_cdp_session(page)
    await session.send(action, options)


async def taken(browser) -> bool:
    try:
        await asyncio.wait_for(browser.taken("a"), 1)
    except TimeoutError:
        return False
    return True


@pytest.mark.parametrize(
    ("before", "action", "moved"),
    [
        ("/login", "Page.reload", False),
        ("/login", "Page.stopLoading", False),
        ("/login", "Page.navigate", True),
        ("/slow", "Page.reload", True),
    ],
    ids=["reload", "stop", "another address", "reload of the reservation page"],
)
async def test_reload_is_told_apart_from_going_elsewhere(browser, before, action, moved):
    """여는 사이의 새로고침은 그전 화면을 다시 부른다. 그때는 예약 페이지를 다시 열어 줘야 한다."""
    async with Site() as site:
        site.gate.set()
        await browser.open("a", site.url + before)
        page = browser.tabs("a").main
        site.gate.clear()
        site.asked.clear()
        opening = asyncio.create_task(browser.open("a", site.url + "/slow"))
        await until(lambda: "/slow" in site.asked)
        address = {"url": site.url + "/other"} if action == "Page.navigate" else {}
        await by_hand(page, action, **address)
        with pytest.raises(NavigationInterruptedError):
            await opening
        assert await taken(browser) is moved


async def test_reloading_a_failed_page_takes_the_tab_over(browser):
    async with Site() as site:
        assert (await browser.open("a", site.url + "/busy")).status == 503
        assert not await taken(browser)
        await by_hand(browser.tabs("a").main, "Page.reload")
        assert await taken(browser)


@pytest.mark.parametrize("path", ["/keep", "/ask", "/plain"])
@pytest.mark.parametrize("between", ["", "/login"], ids=["stayed", "went to log in"])
async def test_the_site_is_asked_once_each_time(browser, path, between):
    """오픈 때 로그인하며 받아 둔 옛 화면을 보여 주면 안 되고, 같은 것을 두 번 물어도 안 된다."""
    async with Site() as site:
        for _ in range(2):
            assert (await browser.open("a", site.url + path)).status == 200
            if between:
                await browser.tabs("a").main.goto(site.url + between)
        assert site.asked.count(path) == 2


async def test_page_on_screen_counts_even_while_the_rest_is_loading(browser):
    """대기 번호가 떴는데 딸린 파일이 늦다고 다시 열면, 줄을 처음부터 다시 서게 된다."""
    async with Site() as site:
        result = await browser.open("a", site.url + "/queue", timeout_ms=3000)
        assert result.status == 200
        assert await browser.tabs("a").main.inner_text("p") == "120"


async def test_page_that_arrives_after_the_time_limit_is_kept(browser):
    async with Site() as site:
        await browser.open("a", site.url + "/login")
        with pytest.raises(NavigationFailedError, match="늦어"):
            await browser.open("a", site.url + "/slow", timeout_ms=500)
        assert not await taken(browser)
        site.gate.set()
        assert await taken(browser)


async def test_missing_browser_is_explained(tmp_path, monkeypatch):
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path))
    manager = BrowserManager(BrowserOptions(headless=True), EventBus())
    try:
        assert not await manager.is_installed()
        with pytest.raises(BrowserUnavailableError, match="설치돼 있지 않습니다"):
            await manager.ensure_started()
    finally:
        await manager.stop()


def leave_file(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()


async def test_half_installed_browser_counts_as_missing(tmp_path, monkeypatch):
    """압축을 풀다 멈춘 폴더에도 실행 파일은 있다. 설치된 것으로 보면 다시 설치할 길이 없다."""
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path))
    manager = BrowserManager(BrowserOptions(headless=True), EventBus())
    try:
        program = Path((await manager._ensure_driver()).chromium.executable_path)
        leave_file(program)
        assert not await manager.is_installed()
        leave_file(program.parents[1] / "INSTALLATION_COMPLETE")
        assert await manager.is_installed()
    finally:
        await manager.stop()


async def test_only_an_open_tab_can_be_shown(browser):
    await browser.open("a", PAGE.format("one"))
    await browser.open("b", PAGE.format("two"))
    await browser.tabs("a").main.close()
    assert browser.tabs("a").main is None
    assert not await browser.show("a")
    assert await browser.show("b")


async def test_concurrent_starts_launch_one_browser(browser):
    contexts = await asyncio.gather(*(browser.ensure_started() for _ in range(5)))
    assert len({id(c) for c in contexts}) == 1


async def test_giving_up_during_the_start_leaves_no_stray_browser(browser, monkeypatch):
    """켜는 중에 예약을 중단해도 켜던 브라우저를 다음 예약이 이어 쓴다."""
    launch, launches = browser._launch, []

    async def counted():
        launches.append(True)
        return await launch()

    monkeypatch.setattr(browser, "_launch", counted)
    first = asyncio.create_task(browser.ensure_started())
    await until(lambda: bool(launches))
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    await browser.ensure_started()
    assert len(launches) == 1


async def test_closed_manager_never_starts_again(browser):
    await browser.ensure_started()
    await browser.close()
    assert not browser.running
    with pytest.raises(BrowserUnavailableError, match="종료"):
        await browser.is_installed()
