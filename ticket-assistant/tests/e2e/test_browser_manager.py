"""브라우저 실행, 탭과 팝업 추적, 비정상 종료 복구."""

import asyncio
import contextlib
import ctypes
import os
import signal
from pathlib import Path

import pytest
from playwright.async_api import Error as PlaywrightError

from tests.support import Recorder, until
from ticket_assistant.browser.manager import BrowserManager, BrowserOptions
from ticket_assistant.core.errors import BrowserUnavailableError, NavigationFailedError
from ticket_assistant.core.events import BrowserStatusChanged, EventBus

PAGE = "data:text/html,<title>{0}</title><h1>{0}</h1>"


@contextlib.asynccontextmanager
async def silent_server():
    """연결은 받지만 아무 응답도 하지 않는 서버."""
    writers: list[asyncio.StreamWriter] = []
    server = await asyncio.start_server(lambda _, w: writers.append(w), "127.0.0.1", 0)
    try:
        yield f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/"
    finally:
        server.close()
        for writer in writers:
            writer.close()


def program_of(pid: int) -> Path:
    """프로세스가 실행 중인 파일의 경로(Windows)."""
    kernel = ctypes.windll.kernel32
    kernel.OpenProcess.restype = ctypes.c_void_p
    handle = ctypes.c_void_p(kernel.OpenProcess(0x1000, False, pid))
    buffer, size = ctypes.create_unicode_buffer(1024), ctypes.c_ulong(1024)
    try:
        assert kernel.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size))
    finally:
        kernel.CloseHandle(handle)
    return Path(buffer.value)


async def kill_browser_process(manager: BrowserManager) -> None:
    """작업 관리자에서 강제로 끝낸 것과 같은 상황을 만든다."""
    session = await manager.context.browser.new_browser_cdp_session()
    info = await session.send("SystemInfo.getProcessInfo")
    pid = next(p["id"] for p in info["processInfo"] if p["type"] == "browser")
    # 사용자가 쓰는 브라우저를 끄는 일이 없도록 시험용 브라우저인지 확인한다.
    assert "ms-playwright" in program_of(pid).parts
    os.kill(pid, signal.SIGTERM)


async def test_start_open_and_stop(browser):
    seen = Recorder(browser._bus)
    result = await browser.open("a", PAGE.format("one"))
    assert result.status in (None, 200)
    assert browser.running
    await until(lambda: any(e.tabs for e in seen.of(BrowserStatusChanged)))
    tab = seen.of(BrowserStatusChanged)[-1].tabs[0]
    assert (tab.plan_id, tab.title, tab.popup, tab.active) == ("a", "one", False, True)
    await browser.stop()
    assert not browser.running
    assert seen.of(BrowserStatusChanged)[-1].running is False


async def test_each_plan_keeps_its_own_tab(browser):
    await browser.open("a", PAGE.format("one"))
    await browser.open("b", PAGE.format("two"))
    first, second = browser.tabs("a").main, browser.tabs("b").main
    assert first is not second
    await browser.open("a", PAGE.format("three"))
    assert browser.tabs("a").main is first
    assert await first.title() == "three"
    assert await second.title() == "two"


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


async def test_killed_browser_is_noticed_and_can_be_reopened(browser):
    lost = []
    browser.on_lost(lambda: lost.append(True))
    seen = Recorder(browser._bus)
    await browser.open("a", PAGE.format("before"))
    await kill_browser_process(browser)
    await until(lambda: bool(lost))
    assert not browser.running
    assert browser.tabs("a").main is None
    assert seen.of(BrowserStatusChanged)[-1].message == "브라우저가 닫혔습니다."
    await browser.open("a", PAGE.format("after"))
    assert await browser.tabs("a").main.title() == "after"


async def test_browser_killed_during_navigation_is_reported(browser):
    """응답이 없는 서버를 기다리는 동안 브라우저가 꺼지는 경우."""
    async with silent_server() as url:
        opening = asyncio.create_task(browser.open("a", url))
        await until(lambda: browser.tabs("a").main is not None)
        await asyncio.sleep(0.3)
        await kill_browser_process(browser)
        with pytest.raises(BrowserUnavailableError):
            await asyncio.wait_for(opening, 5)


async def test_crashed_tab_is_replaced_when_reopened(browser):
    await browser.open("a", PAGE.format("before"))
    page = browser.tabs("a").main
    with pytest.raises(PlaywrightError):
        await page.goto("chrome://crash")
    await until(lambda: browser.tabs("a").active is None)
    assert browser.running
    await browser.open("a", PAGE.format("after"))
    assert browser.tabs("a").main is not page
    assert await browser.tabs("a").main.title() == "after"


async def test_unreachable_server_and_timeout_are_navigation_failures(browser, unused_tcp_port):
    with pytest.raises(NavigationFailedError, match="네트워크"):
        await browser.open("a", f"http://127.0.0.1:{unused_tcp_port}/")
    async with silent_server() as url:
        with pytest.raises(NavigationFailedError, match="늦어"):
            await browser.open("a", url, timeout_ms=300)


async def test_missing_browser_is_explained(tmp_path, monkeypatch):
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path))
    manager = BrowserManager(BrowserOptions(headless=True), EventBus())
    try:
        assert not await manager.is_installed()
        with pytest.raises(BrowserUnavailableError, match="설치돼 있지 않습니다"):
            await manager.ensure_started()
    finally:
        await manager.stop()


async def test_closing_a_session_closes_only_its_tabs(browser):
    await browser.open("a", PAGE.format("one"))
    await browser.open("b", PAGE.format("two"))
    await browser.close_session("a")
    assert browser.tabs("a").main is None
    assert browser.tabs("b").main is not None
    assert await browser.show("b")
    assert not await browser.show("a")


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
