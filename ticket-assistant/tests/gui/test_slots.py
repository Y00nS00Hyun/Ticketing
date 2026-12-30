"""회차 비교: 화면에서 읽은 회차와 직접 넣은 회차."""

import datetime as dt

import pytest

from tests.gui.desk import OPENED, READING, buttons, click, rows
from ticket_assistant.core.events import SlotsUpdated
from ticket_assistant.core.state_machine import State
from ticket_assistant.gui.text import to_qtime
from ticket_assistant.models import AvailabilityStatus, ReservationType, SlotAvailability

FREE, FEW, SOLD = (
    AvailabilityStatus.AVAILABLE,
    AvailabilityStatus.LIMITED,
    AvailabilityStatus.SOLD_OUT,
)


@pytest.fixture
def page(desk):
    desk.window.go_to("slots")
    return desk.window.slots


def slot(hour: int, status=FREE, remaining=None, price=None) -> SlotAvailability:
    return SlotAvailability(time=dt.time(hour), status=status, remaining=remaining, price=price)


def dinner(desk, **changes):
    return desk.plan(
        **{
            "reservation_type": ReservationType.CAPACITY_BASED,
            "preferred_time_slots": [dt.time(19), dt.time(18)],
            "alternative_time_slots": [dt.time(20)],
            "party_size": 4,
            "price_limit": 50_000,
        }
        | changes
    )


def test_seat_reservations_have_nothing_to_compare(desk, page):
    desk.plan(reservation_type=ReservationType.SEAT_BASED, product_name="공연")
    assert page.plan_box.count() == 0
    assert "비교할 예약이 없습니다" in page._summary.text()
    assert not buttons(page)["회차 추가"].isEnabled()
    desk.plan(product_name="방탈출")
    assert page.plan_box.currentText() == "방탈출"
    assert buttons(page)["회차 추가"].isEnabled()


def test_sessions_read_from_the_page_are_ranked(desk, page):
    plan = dinner(desk)
    desk.move(plan, State.INITIALIZING)
    desk.move(plan, State.USER_SELECTION, READING)
    found = (
        slot(17, FREE, 10, 45_000),
        slot(18, FREE, 6, 45_000),
        slot(19, FEW, 2, 45_000),
        slot(20, SOLD, 0),
        slot(21, FREE, 8, 60_000),
    )
    desk.tell(SlotsUpdated(plan.id, found), READING)
    assert page._summary.text() == "추천: 18:00 (희망 2)"
    assert [(r[0], r[1], r[5]) for r in rows(page.table)] == [
        ("희망 1", "19:00", "남은 자리 2명, 4명 예약 불가"),
        ("희망 2", "18:00", "추천 · 조건에 맞음"),
        ("대체 1", "20:00", "매진"),
        ("-", "17:00", "조건에 맞음"),
        ("-", "21:00", "60,000원으로 한도 50,000원 초과"),
    ]
    assert "예약 화면에서 읽은" in page._source.text()
    # 화면이 바뀌면 추천도 바로 바뀐다.
    desk.tell(SlotsUpdated(plan.id, (slot(18, SOLD), slot(20, FREE, 9))), READING)
    assert page._summary.text() == "추천: 20:00 (대체 1)"


def test_sessions_typed_by_the_user(desk, page):
    """화면을 읽을 수 없는 사이트에서는 눈으로 본 회차를 넣어 비교한다."""
    plan = dinner(desk)
    desk.move(plan, State.INITIALIZING)
    desk.move(plan, State.USER_SELECTION, OPENED)
    assert "화면을 읽지 않습니다" in page._source.text()

    def type_in(hour, status, remaining=None):
        page.time.setTime(to_qtime(dt.time(hour)))
        page.status.setCurrentIndex(page.status.findData(status))
        page.remaining.setValue(-1 if remaining is None else remaining)
        click(page, "회차 추가")

    type_in(19, SOLD)
    type_in(20, FEW, 4)
    assert page._summary.text() == "추천: 20:00 (대체 1)"
    # 같은 시간을 다시 넣으면 새 값으로 바뀐다.
    type_in(19, FREE)
    assert page._summary.text() == "추천: 19:00 (희망 1)"
    assert len(rows(page.table)) == 2
    click(page, "입력 지우기")
    assert rows(page.table) == []


@pytest.mark.parametrize(
    ("found", "summary"),
    [
        ((), "아직 비교할 회차가 없습니다"),
        ((slot(19, SOLD),), "조건에 맞는 회차가 없습니다"),
        ((slot(19, SOLD), slot(12)), "희망·대체 시간은 모두 어렵습니다. 다른 시간: 12:00"),
    ],
)
def test_summary_when_no_wish_can_be_met(desk, page, found, summary):
    plan = dinner(desk)
    desk.move(plan, State.INITIALIZING)
    desk.tell(SlotsUpdated(plan.id, found), READING)
    assert page._summary.text() == summary


def test_summary_without_any_wish_lists_open_times(desk, page):
    plan = dinner(desk, preferred_time_slots=[], alternative_time_slots=[])
    desk.move(plan, State.INITIALIZING)
    desk.tell(SlotsUpdated(plan.id, (slot(12), slot(13, SOLD), slot(14))), READING)
    assert page._summary.text() == "예약할 수 있는 시간: 12:00, 14:00"


def test_each_reservation_keeps_its_own_sessions(desk, page):
    first = dinner(desk, product_name="첫째")
    second = dinner(desk, product_name="둘째")
    for plan, hour in ((first, 19), (second, 18)):
        desk.move(plan, State.INITIALIZING)
        desk.tell(SlotsUpdated(plan.id, (slot(hour),)), READING)
    page.choose(second.id)
    assert page._summary.text() == "추천: 18:00 (희망 2)"
    page.choose(first.id)
    assert page._summary.text() == "추천: 19:00 (희망 1)"
