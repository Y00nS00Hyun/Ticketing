import datetime as dt

import pytest
from pydantic import ValidationError

from tests.support import make_plan
from ticket_assistant.models import (
    KST,
    NotificationPreferences,
    OpeningRule,
    ReservationPlan,
    ReservationPreset,
    SeatPreferences,
)


def test_plan_survives_json_round_trip():
    plan = make_plan(
        branch="연습 1호점",
        reservation_date=dt.date(2027, 1, 27),
        alternative_dates=[dt.date(2027, 1, 28)],
        preferred_time_slots=[dt.time(14), dt.time(16)],
        alternative_time_slots=[dt.time(19)],
        price_limit=30_000,
        seat_preferences=SeatPreferences(weight_aisle=20),
    )
    assert ReservationPlan.model_validate_json(plan.model_dump_json()) == plan


def test_opening_time_must_have_a_time_zone():
    with pytest.raises(ValidationError):
        make_plan(opening_datetime=dt.datetime(2027, 1, 20, 12, 0))


@pytest.mark.parametrize(
    "url",
    [
        "ticket.melon.com",
        "javascript:alert(1)",
        "file:///c:/secret.txt",
        "https://user:pw@ticket.melon.com/",
        "https://",
    ],
)
def test_unsafe_reservation_urls_are_rejected(url):
    with pytest.raises(ValidationError):
        make_plan(reservation_url=url)


def test_memo_rejects_card_numbers_but_keeps_other_digits():
    with pytest.raises(ValidationError, match="카드 번호"):
        make_plan(memo="카드 4111 1111 1111 1111")
    assert make_plan(memo="예약 번호 1234-5678-9012-3456").memo


def test_time_slots_keep_priority_and_drop_repeats():
    plan = make_plan(
        preferred_time_slots=[dt.time(16), dt.time(14), dt.time(16)],
        alternative_time_slots=[dt.time(19)],
    )
    assert plan.ranked_time_slots == [dt.time(16), dt.time(14), dt.time(19)]


def test_same_slot_cannot_be_both_preferred_and_alternative():
    with pytest.raises(ValidationError, match="14:00"):
        make_plan(preferred_time_slots=[dt.time(14)], alternative_time_slots=[dt.time(14)])


def test_party_size_and_price_have_limits():
    with pytest.raises(ValidationError):
        make_plan(party_size=0)
    with pytest.raises(ValidationError):
        make_plan(price_limit=-1)


def test_lead_times_are_sorted_and_checked():
    assert NotificationPreferences(lead_seconds=(10, 600, 10)).lead_seconds == (600, 10)
    with pytest.raises(ValidationError):
        NotificationPreferences(lead_seconds=(0,))


def test_preset_copies_conditions_but_not_the_schedule():
    plan = make_plan(party_size=4, preferred_time_slots=[dt.time(14)])
    preset = ReservationPreset.from_plan("주말 4인", plan)
    assert (preset.party_size, preset.preferred_time_slots) == (4, [dt.time(14)])
    assert not hasattr(preset, "opening_datetime")


def test_opening_rule_computes_the_opening_moment():
    rule = OpeningRule(provider="keyescape", branch="홍대점", days_before=7, open_time=dt.time(20))
    assert rule.opening_for(dt.date(2027, 1, 3)) == dt.datetime(2026, 12, 27, 20, tzinfo=KST)


def test_opening_rule_without_days_does_not_guess():
    rule = OpeningRule(provider="keyescape", branch="홍대점", open_time=dt.time(20))
    assert rule.opening_for(dt.date(2027, 1, 3)) is None
