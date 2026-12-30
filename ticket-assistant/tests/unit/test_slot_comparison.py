import datetime as dt

from tests.support import make_plan
from ticket_assistant.models import AvailabilityStatus, SlotAvailability
from ticket_assistant.services.slot_comparison import compare_slots

AVAILABLE, SOLD_OUT = AvailabilityStatus.AVAILABLE, AvailabilityStatus.SOLD_OUT


def slot(hour, status=AVAILABLE, remaining=1, price=20_000):
    return SlotAvailability(time=dt.time(hour), status=status, remaining=remaining, price=price)


def test_recommends_the_first_wish_that_is_still_open():
    plan = make_plan(
        preferred_time_slots=[dt.time(14), dt.time(16)], alternative_time_slots=[dt.time(19)]
    )
    rows = compare_slots(
        plan, [slot(10), slot(19), slot(14, SOLD_OUT), slot(16)], uses_capacity=False
    )
    assert [(r.slot.time.hour, r.wish) for r in rows] == [
        (14, "희망 1"),
        (16, "희망 2"),
        (19, "대체 1"),
        (10, ""),
    ]
    assert [r.slot.time.hour for r in rows if r.recommended] == [16]
    assert rows[0].note == "매진"


def test_falls_back_to_alternatives():
    plan = make_plan(preferred_time_slots=[dt.time(14)], alternative_time_slots=[dt.time(19)])
    rows = compare_slots(plan, [slot(14, SOLD_OUT), slot(19)], uses_capacity=False)
    assert [r.slot.time.hour for r in rows if r.recommended] == [19]


def test_capacity_must_fit_the_party():
    plan = make_plan(party_size=4, preferred_time_slots=[dt.time(18), dt.time(19)])
    slots = [slot(18, remaining=3), slot(19, remaining=4)]
    rows = compare_slots(plan, slots, uses_capacity=True)
    assert [r.fits for r in rows] == [False, True]
    assert "4명 예약 불가" in rows[0].note
    # 회차 전체를 쓰는 방탈출에서는 남은 수를 인원과 비교하지 않는다.
    assert all(r.fits for r in compare_slots(plan, slots, uses_capacity=False))


def test_price_limit_and_unknown_status_are_explained():
    plan = make_plan(price_limit=15_000, preferred_time_slots=[dt.time(14), dt.time(15)])
    rows = compare_slots(
        plan, [slot(14), slot(15, AvailabilityStatus.UNKNOWN)], uses_capacity=False
    )
    assert "한도 15,000원 초과" in rows[0].note
    assert "확인하지 못했습니다" in rows[1].note
    assert not any(r.recommended for r in rows)


def test_slots_outside_the_wish_list_are_never_recommended():
    assert not any(
        r.recommended for r in compare_slots(make_plan(), [slot(9)], uses_capacity=False)
    )
