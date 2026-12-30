"""공연 예매: 오픈 대기부터 모의 결제 완료까지."""

import asyncio
import datetime as dt

import pytest

from mock_server.autopilot import Autopilot
from tests.e2e.stage import Stage
from tests.support import until
from ticket_assistant.core.events import AlertKind, QueueProgress
from ticket_assistant.core.session import UserCommand
from ticket_assistant.core.state_machine import State
from ticket_assistant.models import SeatPreferences


@pytest.mark.parametrize("kind", ["dom", "svg", "canvas"])
async def test_whole_booking_for_every_seat_map_kind(stage, kind):
    server = stage.serve(
        "concert", opens_in=1.0, queue_ahead=40, queue_rate=60, captcha=True, seat_map=kind
    )
    plan = stage.start(server, party_size=2)
    pilot = await stage.pilot(plan)
    window = await pilot.start_booking(popup=True)

    await stage.reach(plan, State.LOGIN_REQUIRED)
    await window.login()
    await stage.reach(plan, State.QUEUE_WAITING)
    await stage.reach(plan, State.AUTH_REQUIRED)
    await window.answer_challenge(stage.answer(server))
    await stage.reach(plan, State.SEAT_MAP_READY)

    if kind == "canvas":
        # 캔버스에는 좌석 요소가 없으므로 그림을 분석해 고른다.
        choice = await window.pick_seats_by_image(2, SeatPreferences())
        assert len(choice.seats) == 2
    else:
        await window.pick_seats(["B-3-6", "B-3-7"])
    await stage.reach(plan, State.USER_SELECTION)
    await window.submit_selection()
    await stage.reach(plan, State.USER_CONFIRMATION)
    order_id = await window.pay()

    entry = await stage.finish(plan)
    assert entry.final_state == State.COMPLETED
    assert stage.path(plan) == [
        State.INITIALIZING,
        State.WAITING_FOR_OPEN,
        State.LOGIN_REQUIRED,
        State.QUEUE_WAITING,
        State.AUTH_REQUIRED,
        State.SEAT_MAP_READY,
        State.USER_SELECTION,
        State.USER_CONFIRMATION,
        State.COMPLETED,
    ]
    order = server.app.ledger.orders[order_id]
    assert len(order.items) == 2
    if kind != "canvas":
        assert set(order.items) == {"B-3-6", "B-3-7"}


async def test_seats_chosen_by_image_match_the_recommendation(stage):
    """그림으로 찾은 추천 좌석이 실제로 예매된 좌석과 같은 자리다."""
    server = stage.serve("concert", require_login=False, popup=False, seat_map="canvas")
    for row in (1, 2):
        for column in range(1, 13):
            server.app.ledger.hold(f"rival-{row}-{column}", {f"B-{row}-{column}": 1})
    plan = stage.start(server, party_size=3)
    pilot = await (await stage.pilot(plan)).start_booking(popup=False)
    await stage.reach(plan, State.SEAT_MAP_READY)
    await pilot.pick_seats_by_image(
        3, SeatPreferences(weight_stage=70, weight_center=30, require_adjacent=True)
    )
    await pilot.submit_selection()
    order_id = await pilot.pay()
    await stage.finish(plan)
    # 가운데 구역 1·2열이 팔렸으므로 3열 가운데가 가장 좋은 자리다.
    assert set(server.app.ledger.orders[order_id].items) <= {f"B-3-{n}" for n in range(4, 10)}


async def test_page_is_opened_at_the_opening_time(stage):
    server = stage.serve("concert", opens_in=50)
    asked_at = []
    handle = server.app.handle
    server.app.handle = lambda request: (asked_at.append(stage.clock.now()), handle(request))[1]
    plan = stage.start(server)
    await until(lambda: stage.browser.tabs(plan.id).main is not None)
    assert stage.state(plan) is State.WAITING_FOR_OPEN
    assert stage.clock.now() < plan.opening_datetime
    assert not asked_at
    stage.skip_to_opening(plan, server, left=1.5)
    await stage.page(plan)
    late = (asked_at[0] - plan.opening_datetime).total_seconds()
    # 브라우저를 미리 켜 두었으므로 오픈 시각에 곧바로 요청이 나간다.
    assert 0 <= late < 0.5
    assert server.hits("/") == 1
    assert stage.alerts(plan, AlertKind.OPENED) == ["예약이 시작됐습니다"]


async def test_queue_progress_is_reported(stage):
    server = stage.serve("concert", queue_ahead=300, queue_rate=150, require_login=False)
    plan = stage.start(server)
    await (await stage.pilot(plan)).start_booking()
    await stage.reach(plan, State.QUEUE_WAITING)
    await stage.reach(plan, State.SEAT_MAP_READY)
    progress = stage.seen.of(QueueProgress)
    positions = [p.position for p in progress]
    assert positions == sorted(positions, reverse=True)
    assert len(set(positions)) >= 3
    assert all(p.total == 300 for p in progress)
    # 대기열 화면을 새로고침하지 않는다.
    assert server.hits("/queue") == 1


async def test_login_is_prepared_before_opening(tmp_path):
    stage = Stage(tmp_path, login_lead=dt.timedelta(minutes=10))
    try:
        server = stage.serve("concert", opens_in=300, popup=False)
        plan = stage.start(server)
        await stage.reach(plan, State.LOGIN_REQUIRED)
        tabs = stage.browser.tabs(plan.id)
        await until(lambda: tabs.active is not None and "/login" in tabs.active.url)
        await Autopilot(tabs.active).login()
        stage.send(plan, UserCommand.CONFIRM_LOGIN)
        await stage.reach(plan, State.WAITING_FOR_OPEN)
        stage.skip_to_opening(plan, server, left=1)
        pilot = await stage.pilot(plan)
        await pilot.start_booking(popup=False)
        # 미리 로그인했으므로 바로 좌석 화면으로 간다.
        await stage.reach(plan, State.SEAT_MAP_READY)
        assert server.hits("/login") == 2  # 화면 열기와 제출
    finally:
        await stage.close()


async def test_confirm_dialog_is_left_to_the_person(stage):
    """사이트가 띄운 확인창을 앱이 대신 누르거나 취소하지 않는다."""
    server = stage.serve("concert", require_login=False, popup=False, confirm_dialog=True)
    plan = stage.start(server)
    pilot = await (await stage.pilot(plan)).start_booking(popup=False)
    await stage.reach(plan, State.SEAT_MAP_READY)
    await pilot.pick_seats(["B-5-5"])
    await stage.reach(plan, State.USER_SELECTION)
    shown = asyncio.get_running_loop().create_future()
    pilot.page.on("dialog", shown.set_result)
    submit = asyncio.create_task(pilot.submit_selection())
    dialog = await asyncio.wait_for(shown, 5)
    await asyncio.sleep(0.5)
    assert not server.app.ledger.holds, "사용자가 누르기 전에 확인창이 처리됐다"
    assert stage.state(plan) is State.USER_SELECTION
    await dialog.accept()
    await submit
    await stage.reach(plan, State.USER_CONFIRMATION)


async def test_seat_taken_by_someone_else_can_be_chosen_again(stage):
    server = stage.serve("concert", require_login=False, popup=False)
    plan = stage.start(server)
    pilot = await (await stage.pilot(plan)).start_booking(popup=False)
    await pilot.pick_seats(["A-1-1"])
    server.app.ledger.hold("rival", {"A-1-1": 1})
    # 화면이 판매 상태를 새로 읽기 전에 제출한 상황을 만든다.
    await pilot.page.evaluate("document.getElementById('picked-form').requestSubmit()")
    await pilot.find("error").wait_for()
    assert stage.state(plan) in (State.USER_SELECTION, State.SEAT_MAP_READY)
    await pilot.pick_seats(["A-1-2"])
    await pilot.submit_selection()
    await pilot.pay()
    assert (await stage.finish(plan)).final_state == State.COMPLETED


async def test_expired_hold_returns_to_selection(stage):
    server = stage.serve("concert", require_login=False, popup=False, hold_ttl=1.0)
    plan = stage.start(server)
    pilot = await (await stage.pilot(plan)).start_booking(popup=False)
    await pilot.pick_seats(["C-4-2"])
    await pilot.submit_selection()
    await stage.reach(plan, State.USER_CONFIRMATION)
    await stage.reach(plan, State.USER_SELECTION)
    assert "선점 시간이 지났습니다" in stage.alerts(plan, AlertKind.PROBLEM)
    server.app.scenario.hold_ttl = 60
    server.app.ledger.hold_ttl = 60
    await pilot.click("retry-button")
    await pilot.pick_seats(["C-4-2"])
    await pilot.submit_selection()
    await pilot.pay()
    assert (await stage.finish(plan)).final_state == State.COMPLETED


async def test_login_expiring_midway_asks_to_log_in_again(stage):
    server = stage.serve("concert", popup=False)
    plan = stage.start(server)
    pilot = await (await stage.pilot(plan)).start_booking(popup=False)
    await pilot.login()
    await stage.reach(plan, State.SEAT_MAP_READY)
    server.app.expire_logins()
    await pilot.pick_seats(["B-6-6"])
    await pilot.submit_selection()
    await stage.reach(plan, State.LOGIN_REQUIRED)
    assert stage.alerts(plan, AlertKind.ACTION).count("로그인해 주세요") == 2
    await pilot.login()
    await pilot.pick_seats(["B-6-6"])
    await pilot.submit_selection()
    await pilot.pay()
    assert (await stage.finish(plan)).final_state == State.COMPLETED


async def test_sold_out_is_reported(stage):
    server = stage.serve("concert", require_login=False, popup=False)
    plan = stage.start(server)
    await (await stage.pilot(plan)).start_booking(popup=False)
    await stage.reach(plan, State.SEAT_MAP_READY)
    for key in list(server.app.ledger.resources):
        server.app.ledger.hold(f"rival-{key}", {key: 1})
    await until(lambda: "매진됐습니다" in stage.alerts(plan, AlertKind.PROBLEM))
    assert not stage.state(plan).terminal


async def test_changed_layout_is_read_through_the_fallback(stage):
    server = stage.serve("concert", layout="v2", require_login=False)
    plan = stage.start(server)
    window = await (await stage.pilot(plan)).start_booking()
    await window.pick_seats(["B-2-2"])
    await window.submit_selection()
    await window.pay()
    assert (await stage.finish(plan)).final_state == State.COMPLETED


async def test_slow_server_still_completes(stage):
    server = stage.serve("concert", latency=0.4, require_login=False, popup=False)
    plan = stage.start(server)
    pilot = await (await stage.pilot(plan)).start_booking(popup=False)
    await pilot.pick_seats(["B-8-3"])
    await pilot.submit_selection()
    await pilot.pay()
    assert (await stage.finish(plan)).final_state == State.COMPLETED
