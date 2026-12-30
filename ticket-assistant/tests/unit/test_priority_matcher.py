"""알릴 회차를 고르는 규칙."""

import datetime as dt

import pytest

from tests.support import NOON
from tests.unit.test_watch_models import SATURDAY, SUNDAY, TRAIN, at, item, slot, wish
from ticket_assistant.models import AvailabilityStatus, MatchMode, SlotState
from ticket_assistant.services.priority_matcher import choose

TIMES = ("19:00", "20:30", "17:30", "16:00")
"""1순위부터 4순위까지"""
STRICT, BEST, FIRST, ALL = MatchMode
OPEN = SlotState(AvailabilityStatus.AVAILABLE, NOON, opening=1)
SHUT = SlotState(AvailabilityStatus.SOLD_OUT, NOON)


def states(*times, unseen=(), misses=1) -> dict:
    """times는 열려 있고, unseen은 열려 있었지만 이번에 확인하지 못했다."""
    found = {slot(time): SHUT for time in TIMES}
    found |= {slot(time): OPEN for time in times}
    blind = SlotState(AvailabilityStatus.AVAILABLE, NOON, opening=1, misses=misses)
    return found | {slot(time): blind for time in unseen}


def pick(mode, found, told=(), *, items=None, now=NOON, query=None) -> list[str]:
    wishes = wish(*(items or map(item, TIMES)), mode=mode)
    told_slots = {slot(time) for time in told}
    matches = choose(wishes, found, told_slots, query or slot("19:00").query, now)
    return [f"{match.slot.time:%H:%M}" for match in matches]


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        (STRICT, [[], [], ["19:00"], [], []]),
        (BEST, [["17:30"], ["20:30"], ["19:00"], [], ["16:00"]]),
        (FIRST, [["17:30"], [], [], [], ["16:00"]]),
        (ALL, [["17:30"], ["20:30"], ["19:00"], ["16:00"], []]),
    ],
)
def test_five_lookups_in_a_row(mode, expected):
    """설계 문서 6장의 표."""
    lookups = (
        ("17:30",),
        ("17:30", "20:30"),
        ("17:30", "20:30", "19:00"),
        ("17:30", "20:30", "16:00"),
        ("16:00",),
    )
    told: set[str] = set()
    result = []
    for times in lookups:
        told &= set(times)  # 닫혔다가 다시 열리면 새로운 열림이다
        chosen = pick(mode, states(*times), told)
        told |= set(chosen)
        result.append(chosen)
    assert result == expected


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        (STRICT, ["19:00"]),
        (BEST, ["19:00"]),
        (FIRST, ["19:00", "20:30", "16:00"]),
        (ALL, ["19:00", "20:30", "16:00"]),
    ],
)
def test_several_slots_open_together(mode, expected):
    assert pick(mode, states("16:00", "20:30", "19:00")) == expected


def test_slots_in_one_range_share_a_rank():
    evening = [item("19:00", "20:30"), item("16:00")]
    assert pick(BEST, states("16:00", "20:30", "19:00"), items=evening) == ["19:00", "20:30"]
    assert pick(BEST, states("20:30", "19:00"), ["20:30"], items=evening) == []
    assert pick(STRICT, states("20:30", "19:00"), ["20:30"], items=evening) == ["19:00"]


def test_only_slots_confirmed_just_now_are_new():
    assert pick(ALL, states("16:00", unseen=("19:00",))) == ["16:00"]
    monday = slot("19:00", day=SUNDAY).query
    assert pick(ALL, states("19:00"), query=monday) == []


@pytest.mark.parametrize(("misses", "quiet"), [(1, True), (2, True), (3, False)])
def test_told_slot_counts_until_it_has_been_missed_three_times(misses, quiet):
    found = states("16:00", unseen=("19:00",), misses=misses)
    for mode in (BEST, FIRST):
        assert pick(mode, found, ["19:00"]) == ([] if quiet else ["16:00"])


def test_told_slot_of_another_lookup_counts_too():
    """다른 테마에서 이미 더 높은 순위를 알렸으면 낮은 순위를 알리지 않는다."""
    items = [item("18:00", product=TRAIN, dates=(SUNDAY,)), item("19:00")]
    other = slot("18:00", product="train", day=SUNDAY)
    found = states("19:00") | {other: OPEN}
    wishes = wish(*items, mode=BEST)
    assert choose(wishes, found, {other}, slot("19:00").query, NOON) == ()
    assert len(choose(wishes, found, (), slot("19:00").query, NOON)) == 1


def test_slot_that_has_started_is_ignored():
    found = states("19:00", "20:30")
    late = at(SATURDAY, "19:00")
    assert pick(ALL, found, now=late) == ["20:30"]
    assert pick(FIRST, found, ["19:00"], now=late) == ["20:30"]
    assert pick(FIRST, found, ["19:00"], now=late - dt.timedelta(seconds=1)) == []


def test_slot_removed_from_the_list_does_not_count():
    remaining = [item("16:00")]
    assert pick(FIRST, states("19:00", "16:00"), ["19:00"], items=remaining) == ["16:00"]
