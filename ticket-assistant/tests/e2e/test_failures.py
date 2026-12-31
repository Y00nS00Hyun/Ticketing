"""장애, 접근 제한, 긴급 중단에서 안전하게 멈추거나 회복하는지 확인한다."""

import asyncio
import time

import pytest

from mock_server.autopilot import Autopilot
from mock_server.scenario import Fault
from tests.e2e.stage import Stage
from tests.processes import SLOW_EXIT, kill_browser
from tests.support import until
from ticket_assistant.core.events import AlertKind, GuidanceChanged, SessionFinished
from ticket_assistant.core.session import UserCommand
from ticket_assistant.core.state_machine import State


@pytest.mark.parametrize("kind", ["error500", "error503", "reset"])
async def test_temporary_failure_is_retried(stage, kind):
    server = stage.serve("concert", require_login=False, popup=False)
    server.app.faults.add(Fault(kind, "/", times=2))
    plan = stage.start(server)
    await stage.page(plan)
    assert server.hits("/") == 3
    await (await stage.pilot(plan)).start_booking(popup=False)
    await stage.reach(plan, State.SEAT_MAP_READY)


async def test_page_the_user_reloaded_into_is_left_alone(tmp_path):
    stage = Stage(tmp_path, retry_delay=2.0)
    try:
        server = stage.serve("concert", require_login=False, popup=False)
        server.app.faults.add(Fault("error503", "/", times=1))
        plan = stage.start(server)
        await until(lambda: server.hits("/") == 1)
        page = stage.browser.tabs(plan.id).main
        await until(lambda: any("다시 엽니다" in e.message for e in stage.seen.of(GuidanceChanged)))
        await page.reload()
        await until(lambda: "예약 버튼이 열렸습니다" in stage.alerts(plan))
        await asyncio.sleep(2.5)
        assert server.hits("/") == 2, "사용자가 들어간 화면을 앱이 다시 열었다"
    finally:
        await stage.close()


async def test_reload_at_the_opening_does_not_lose_the_reservation_page(stage):
    """로그인 화면에서 F5를 누르면 여는 일이 끊기고 로그인 화면으로 돌아간다. 앱이 다시 열어 준다."""
    server = stage.serve("escape", opens_in=600, require_login=False)
    plan = stage.start(server)
    await until(lambda: stage.state(plan) is State.WAITING_FOR_OPEN)
    page = await stage.browser.prepare(plan.id)
    await page.goto(server.base_url + "/login")
    session = await page.context.new_cdp_session(page)
    opened = []
    page.on("request", lambda r: opened.append(r.url) if r.is_navigation_request() else None)
    server.app.faults.add(Fault("delay", "/", times=1, seconds=20.0))
    async with page.expect_request(server.base_url + "/"):
        stage.skip_to_opening(plan, server, 0.2)
    await session.send("Page.reload")
    await stage.reach(plan, State.USER_SELECTION)
    assert opened == [server.base_url + path for path in ("/", "/login", "/")]


async def test_guidance_follows_the_reopened_page(stage):
    """다시 연 화면이 전과 같아도 '몇 초 뒤 다시 엽니다'에 머물지 않는다."""
    server = stage.serve("concert", require_login=False)
    plan = stage.start(server)
    await until(lambda: "예약 버튼이 열렸습니다" in stage.alerts(plan))
    before = stage.seen.of(GuidanceChanged)[-1]
    server.app.faults.add(Fault("error503", "/", times=1))
    stage.send(plan, UserCommand.REOPEN_PAGE)
    await until(lambda: server.hits("/") == 3)
    await until(lambda: stage.seen.of(GuidanceChanged)[-1] == before)


async def test_user_who_gets_in_after_the_app_gave_up_is_followed(stage):
    """오픈 직후의 서버 오류가 길어져도, 사용자가 새로고침해 들어가면 이어서 따라간다."""
    server = stage.serve("concert", require_login=False, popup=False)
    server.app.faults.add(Fault("error503", "/", times=3))
    plan = stage.start(server)
    await until(lambda: "예약 페이지를 아직 열지 못했습니다" in stage.alerts(plan))
    await asyncio.sleep(0.5)
    assert server.hits("/") == 3, "스스로는 세 번까지만 연다"
    pilot = await stage.pilot(plan)
    await stage.browser.tabs(plan.id).main.reload()
    await pilot.start_booking(popup=False)
    await stage.reach(plan, State.SEAT_MAP_READY)


@pytest.mark.parametrize("kind", ["blocked403", "limited429"])
async def test_access_restriction_stops_every_request(stage, kind):
    server = stage.serve("concert")
    server.app.faults.add(Fault(kind, "/", times=99))
    plan = stage.start(server)
    entry = await stage.finish(plan)
    assert entry.final_state == State.FAILED
    assert "접근을 제한" in entry.reason
    await asyncio.sleep(0.7)
    assert len(server.access_log) == 1


async def test_access_restriction_in_the_middle_of_booking(stage):
    """팝업의 첫 응답이 403이어도 접근 제한으로 알아본다."""
    server = stage.serve("concert", require_login=False)
    plan = stage.start(server)
    pilot = await stage.pilot(plan)
    server.app.faults.add(Fault("blocked403", "/booking", times=99))
    await pilot.start_booking()
    entry = await stage.finish(plan)
    assert entry.final_state == State.FAILED
    assert "HTTP 403" in entry.reason
    assert server.hits("/booking") == 1


async def test_unknown_layout_stops_safely(stage):
    server = stage.serve("concert", layout="broken")
    plan = stage.start(server)
    entry = await stage.finish(plan)
    assert entry.final_state == State.FAILED
    assert "화면 구조가 바뀌어" in entry.reason
    # 앱은 페이지를 연 것 말고는 아무것도 하지 않았고, 사용자가 이어서 쓸 수 있게 창을 남긴다.
    assert {r.path for r in server.access_log} <= {"/", "/api/open"}
    assert stage.browser.tabs(plan.id).active is not None


async def test_server_error_midway_waits_for_the_user(stage):
    server = stage.serve("concert", require_login=False, popup=False)
    plan = stage.start(server)
    pilot = await stage.pilot(plan)
    server.app.faults.add(Fault("error500", "/booking"))
    await pilot.start_booking(popup=False)
    await until(lambda: "사이트 오류 화면입니다" in stage.alerts(plan, AlertKind.PROBLEM))
    hits = server.hits("/booking")
    await asyncio.sleep(0.5)
    assert server.hits("/booking") == hits, "앱이 스스로 새로고침했다"
    await pilot.page.reload()
    await stage.reach(plan, State.SEAT_MAP_READY)


async def test_killed_browser_can_be_reopened_and_finished(stage):
    server = stage.serve("concert", require_login=False)
    plan = stage.start(server)
    window = await (await stage.pilot(plan)).start_booking()
    await stage.reach(plan, State.SEAT_MAP_READY)
    await window.pick_seats(["B-4-4"])

    await kill_browser(stage.browser)
    await until(lambda: "브라우저가 닫혔습니다" in stage.alerts(plan, AlertKind.PROBLEM), SLOW_EXIT)
    assert not stage.state(plan).terminal

    stage.send(plan, UserCommand.REOPEN_PAGE)
    tabs = stage.browser.tabs(plan.id)
    await until(lambda: tabs.active is not None and tabs.active.url.startswith(server.base_url))
    window = await Autopilot(tabs.active).start_booking()
    await window.pick_seats(["B-4-4"])
    await window.submit_selection()
    await window.pay()
    assert (await stage.finish(plan)).final_state == State.COMPLETED


async def test_closed_tab_is_reported_and_reopened(stage):
    server = stage.serve("escape", require_login=False)
    plan = stage.start(server)
    page = await stage.page(plan)
    await stage.reach(plan, State.USER_SELECTION)
    await page.close()
    await until(lambda: "예약 탭이 닫혔습니다" in stage.alerts(plan, AlertKind.PROBLEM))
    stage.send(plan, UserCommand.REOPEN_PAGE)
    tabs = stage.browser.tabs(plan.id)
    await until(lambda: tabs.active is not None)
    assert not stage.state(plan).terminal


async def test_emergency_stop_is_immediate_for_every_reservation(stage):
    """기다리는 중, 느린 응답을 기다리는 중, 화면을 읽는 중인 예약을 한 번에 멈춘다."""
    waiting = stage.start(stage.serve("concert", opens_in=600))
    slow_server = stage.serve("escape", latency=30)
    slow = stage.start(slow_server)
    reading_server = stage.serve("booking", require_login=False)
    reading = stage.start(reading_server)
    await stage.reach(reading, State.USER_SELECTION)
    await until(lambda: stage.state(slow) is State.WAITING_FOR_OPEN)
    page = stage.browser.tabs(reading.id).active

    started = time.perf_counter()
    assert stage.orchestrator.emergency_stop() == 3
    assert time.perf_counter() - started < 0.1
    states = {stage.state(plan) for plan in (waiting, slow, reading)}
    assert states == {State.STOPPED}, "부른 즉시 중단 상태여야 한다"
    # 느린 응답을 기다리던 예약도 응답(30초)을 기다리지 않고 기록까지 남긴다.
    await until(lambda: len(stage.seen.of(SessionFinished)) == 3, 5)

    # 사용자가 쓰던 창은 닫지 않고, 그 뒤로 앱이 페이지를 건드리지 않는다.
    assert not page.is_closed()
    before = len(reading_server.access_log)
    await asyncio.sleep(0.5)
    assert len(reading_server.access_log) == before
    slow_server.app.scenario.latency = 0


async def test_manual_control_stops_reading_until_resumed(stage):
    server = stage.serve("concert", require_login=False, popup=False)
    plan = stage.start(server)
    pilot = await stage.pilot(plan)
    await until(lambda: "예약 버튼이 열렸습니다" in stage.alerts(plan))
    stage.send(plan, UserCommand.TAKE_CONTROL)
    await pilot.start_booking(popup=False)
    await pilot.find("page-seats").wait_for()
    await asyncio.sleep(0.4)
    assert stage.state(plan) is State.WAITING_FOR_OPEN, "직접 제어 중에는 화면을 읽지 않는다"
    stage.send(plan, UserCommand.RESUME_OBSERVING)
    await stage.reach(plan, State.SEAT_MAP_READY)
