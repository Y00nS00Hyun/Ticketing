"""지난 상태와 이번 응답을 견주는 규칙."""

import datetime as dt

import pytest

from tests.support import NOON
from ticket_assistant.models import (
    AvailabilityStatus,
    SlotAvailability,
    SlotKey,
    SlotQuery,
    SlotReading,
    SlotState,
    WatchEventKind,
)
from ticket_assistant.services.availability_watcher import compare

QUERY = SlotQuery("http://127.0.0.1:9", "lab", dt.date(2027, 1, 28))
SEVEN, EIGHT = dt.time(19), dt.time(20)
SLOT = SlotKey(QUERY, SEVEN)
S = AvailabilityStatus
GONE = "목록에 없음"
MINUTE = dt.timedelta(minutes=1)


def reading(value) -> SlotReading | None:
    """회차 하나를 읽은 응답. ERROR는 조회에 실패한 것으로 친다."""
    if value is S.ERROR:
        return None
    other = SlotAvailability(time=EIGHT, status=S.SOLD_OUT)
    mine = () if value is GONE else (SlotAvailability(time=SEVEN, status=value),)
    return SlotReading((other, *mine))


def follow(*values) -> tuple[SlotState, list[tuple[int, WatchEventKind]]]:
    """차례로 읽었을 때의 (마지막 상태, [몇 번째에 무엇이 바뀌었는지])"""
    states, happened = {}, []
    for number, value in enumerate(values, 1):
        states, changes = compare(states, QUERY, reading(value), NOON + number * MINUTE)
        happened += [(number, change.kind) for change in changes if change.slot == SLOT]
    return states.get(SLOT, SlotState()), happened


@pytest.mark.parametrize(
    ("values", "openings"),
    [
        ((S.SOLD_OUT, S.AVAILABLE), [2]),
        ((S.AVAILABLE, S.AVAILABLE), [1]),
        ((S.AVAILABLE, S.SOLD_OUT, S.AVAILABLE), [1, 3]),
        ((S.ERROR, S.AVAILABLE), [2]),
        ((S.SOLD_OUT, S.ERROR, S.AVAILABLE), [3]),
        ((S.AVAILABLE, S.ERROR, S.AVAILABLE), [1]),
        ((S.AVAILABLE, S.UNKNOWN, S.AVAILABLE), [1]),
        ((S.AVAILABLE, GONE, S.AVAILABLE), [1]),
        ((S.AVAILABLE, GONE, GONE, S.AVAILABLE), [1, 4]),
        ((S.AVAILABLE, GONE, S.ERROR, GONE, S.AVAILABLE), [1, 5]),
        ((S.AVAILABLE, GONE, S.UNKNOWN, GONE, S.AVAILABLE), [1]),
        ((S.AVAILABLE, S.LIMITED, S.AVAILABLE), [1]),
        ((S.NOT_OPEN, S.LIMITED), [2]),
        ((S.CLOSED, S.AVAILABLE), [2]),
        ((S.UNKNOWN, S.UNKNOWN), []),
        ((S.SOLD_OUT, S.CLOSED, S.NOT_OPEN), []),
    ],
)
def test_every_real_opening_is_counted_once(values, openings):
    state, happened = follow(*values)
    assert [number for number, kind in happened if kind is not WatchEventKind.CLOSED] == openings
    assert state.opening == len(openings)


@pytest.mark.parametrize(
    ("before", "kind"),
    [
        (S.SOLD_OUT, WatchEventKind.CANCELLATION),
        (S.NOT_OPEN, WatchEventKind.OPENED),
        (S.CLOSED, WatchEventKind.AVAILABLE),
        (S.UNKNOWN, WatchEventKind.AVAILABLE),
    ],
)
def test_opening_is_named_after_what_came_before(before, kind):
    _, happened = follow(before, S.AVAILABLE)
    assert happened == [(2, kind)]


def test_unknown_in_between_does_not_hide_a_cancellation():
    state, happened = follow(S.SOLD_OUT, S.ERROR, S.UNKNOWN, S.AVAILABLE)
    assert happened == [(4, WatchEventKind.CANCELLATION)]
    assert state.opened_from is S.SOLD_OUT


@pytest.mark.parametrize("after", [S.SOLD_OUT, S.CLOSED, S.NOT_OPEN])
def test_closing_is_recorded(after):
    state, happened = follow(S.AVAILABLE, after)
    assert happened == [(1, WatchEventKind.AVAILABLE), (2, WatchEventKind.CLOSED)]
    assert not state.is_open


def test_unknown_keeps_what_was_last_certain():
    state, _ = follow(S.AVAILABLE, S.ERROR, S.UNKNOWN, GONE)
    assert (state.status, state.confirmed_at) == (S.AVAILABLE, NOON + MINUTE)
    assert (state.misses, state.seen) == (3, S.UNKNOWN)
    assert follow(S.AVAILABLE, S.ERROR)[0].seen is S.ERROR
    assert follow(S.AVAILABLE, S.ERROR, S.AVAILABLE)[0].misses == 0


def test_slot_that_vanished_twice_counts_as_sold_out():
    state, happened = follow(S.AVAILABLE, GONE, GONE)
    assert (state.status, state.misses) == (S.SOLD_OUT, 0)
    assert happened[-1] == (3, WatchEventKind.CLOSED)


def test_failed_lookup_says_nothing_about_slots_never_seen():
    assert compare({}, QUERY, None, NOON) == ({}, ())
