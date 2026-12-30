"""방탈출 회차 예약과 식당 인원 예약."""

import datetime as dt

from mock_server.slots import BASE_DATE, SlotApp
from tests.support import until
from ticket_assistant.core.events import AlertKind, SlotsUpdated
from ticket_assistant.core.state_machine import State
from ticket_assistant.services.slot_comparison import compare_slots


def times(*values):
    return [dt.time.fromisoformat(v) for v in values]


def key(product, time):
    return SlotApp.key(product, BASE_DATE, time)


async def best_slot(stage, plan, *, uses_capacity):
    """사용자가 비교표에서 보게 될 추천 시간."""
    await until(lambda: bool(stage.seen.of(SlotsUpdated)))
    rows = compare_slots(plan, stage.seen.of(SlotsUpdated)[-1].slots, uses_capacity=uses_capacity)
    return next(row for row in rows if row.recommended)


async def test_escape_room_with_preferred_session(stage):
    server = stage.serve("escape", opens_in=1.0)
    plan = stage.start(
        server, party_size=3, preferred_time_slots=times("19:00"), price_limit=30_000
    )
    pilot = await stage.pilot(plan)
    await stage.reach(plan, State.LOGIN_REQUIRED)
    await pilot.login()
    await stage.reach(plan, State.USER_SELECTION)
    choice = await best_slot(stage, plan, uses_capacity=False)
    assert (choice.wish, choice.slot.time) == ("희망 1", dt.time(19))
    await pilot.pick_slot(f"{choice.slot.time:%H:%M}")
    await stage.reach(plan, State.USER_CONFIRMATION)
    order_id = await pilot.pay()
    assert (await stage.finish(plan)).final_state == State.COMPLETED
    assert server.app.ledger.orders[order_id].items == {key("lab", "19:00"): 1}
    # 좌석 예약이 아니므로 좌석 배치도 단계는 지나지 않는다.
    assert State.SEAT_MAP_READY not in stage.path(plan)


async def test_alternative_session_is_suggested_when_the_first_is_gone(stage):
    server = stage.serve("escape", require_login=False)
    server.app.ledger.hold("rival", {key("lab", "19:00"): 1})
    plan = stage.start(
        server,
        preferred_time_slots=times("19:00"),
        alternative_time_slots=times("17:30", "16:00"),
    )
    pilot = await stage.pilot(plan)
    choice = await best_slot(stage, plan, uses_capacity=False)
    assert (choice.wish, choice.slot.time) == ("대체 1", dt.time(17, 30))
    await pilot.pick_slot("17:30")
    await pilot.pay()
    assert (await stage.finish(plan)).final_state == State.COMPLETED


async def test_slot_lost_to_a_rival_then_moved_by_the_operator(stage):
    server = stage.serve("escape", require_login=False)
    plan = stage.start(server, preferred_time_slots=times("13:00"))
    pilot = await stage.pilot(plan)
    await stage.reach(plan, State.USER_SELECTION)
    # 화면에는 남아 있지만 그 사이 다른 팀이 잡았다.
    server.app.ledger.hold("rival", {key("lab", "13:00"): 1})
    await pilot.pick_slot("13:00")
    await pilot.find("error").wait_for()
    assert await pilot.find("error").get_attribute("data-code") == "TAKEN"
    # 이번에는 결제 직전에 운영자가 회차 시각을 바꾼다.
    await pilot.pick_slot("14:30")
    await stage.reach(plan, State.USER_CONFIRMATION)
    server.app.reschedule(key("lab", "14:30"), "14:40")
    await pilot.click("pay-button")
    await pilot.find("error").wait_for()
    assert await pilot.find("error").get_attribute("data-code") == "SLOT_CHANGED"
    await stage.reach(plan, State.USER_SELECTION)
    await pilot.pick_slot("14:40")
    order_id = await pilot.pay()
    assert (await stage.finish(plan)).final_state == State.COMPLETED
    assert server.app.ledger.orders[order_id].items == {key("lab", "14:40"): 1}


async def test_restaurant_needs_room_for_the_whole_party(stage):
    server = stage.serve("booking", require_login=False)
    server.app.ledger.hold("rival", {key("dinner", "18:00"): 13})
    plan = stage.start(
        server,
        party_size=4,
        preferred_time_slots=times("18:00"),
        alternative_time_slots=times("18:30"),
        reservation_url=server.base_url + "/?product=dinner&party=4",
    )
    pilot = await stage.pilot(plan)
    choice = await best_slot(stage, plan, uses_capacity=True)
    assert (choice.wish, choice.slot.time) == ("대체 1", dt.time(18, 30))
    await pilot.pick_slot("18:30")
    order_id = await pilot.pay()
    await stage.finish(plan)
    assert server.app.ledger.orders[order_id].items == {key("dinner", "18:30"): 4}


async def test_changing_and_cancelling_a_booking(stage):
    server = stage.serve("escape", require_login=False)
    plan = stage.start(server)
    pilot = await stage.pilot(plan)
    await pilot.pick_slot("10:00")
    order_id = await pilot.pay()
    await stage.finish(plan)
    order = server.app.ledger.orders[order_id]

    await pilot.page.goto(server.base_url + "/my")
    await pilot.find("change-time").select_option("11:30")
    await pilot.click("change-button")
    await until(lambda: key("lab", "11:30") in order.items)
    assert server.app.ledger.resources[key("lab", "10:00")].remaining == 1

    await pilot.click("cancel-button")
    await until(lambda: order.cancelled)
    assert server.app.ledger.resources[key("lab", "11:30")].remaining == 1


async def test_three_reservations_run_side_by_side(stage):
    """서로 다른 서버의 예약 세 건이 한 브라우저에서 섞이지 않는다."""
    servers = [stage.serve(name) for name in ("concert", "escape", "booking")]
    plans = [stage.start(server) for server in servers]
    concert, escape, booking = [await stage.pilot(plan) for plan in plans]

    window = await concert.start_booking()
    await window.login("concert-user")
    await escape.login("escape-user")
    await booking.login("booking-user")
    await escape.pick_slot("16:00")
    await booking.pick_slot("19:00")
    await window.pick_seats(["B-7-7"])
    await window.submit_selection()
    numbers = [await window.pay(), await escape.pay(), await booking.pay()]

    for server, plan, number in zip(servers, plans, numbers, strict=True):
        assert (await stage.finish(plan)).final_state == State.COMPLETED
        owner = server.app.ledger.orders[number].user
        assert owner == f"{plan.provider.removeprefix('mock_').replace('ticket', 'concert')}-user"
    assert len(stage.repository.history()) == 3


async def test_everything_sold_out(stage):
    server = stage.serve("escape", require_login=False)
    for name in list(server.app.ledger.resources):
        server.app.ledger.hold(f"rival-{name}", {name: 1})
    plan = stage.start(server, preferred_time_slots=times("19:00"))
    await stage.page(plan)
    await until(lambda: bool(stage.seen.of(SlotsUpdated)))
    rows = compare_slots(plan, stage.seen.of(SlotsUpdated)[-1].slots, uses_capacity=False)
    assert rows
    assert not any(row.fits for row in rows)
    assert stage.alerts(plan, AlertKind.PROBLEM) == ["매진됐습니다"]
