"""취소표 감시. 조회 결과를 지난 상태와 견주어 저장하고, 알릴 회차를 골라 보내게 한다."""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from dataclasses import dataclass, replace

from ticket_assistant.models import (
    CLOSED_STATUSES,
    AvailabilityStatus,
    SlotKey,
    SlotQuery,
    SlotReading,
    SlotState,
    WatchEventKind,
)

ABSENCES_TO_CLOSE = 2
"""있던 회차가 이만큼 잇따라 목록에 없으면 매진으로 본다. 한 번은 응답이 덜 온 것일 수 있다."""

_OPENINGS = {
    AvailabilityStatus.SOLD_OUT: WatchEventKind.CANCELLATION,
    AvailabilityStatus.NOT_OPEN: WatchEventKind.OPENED,
}


@dataclass(frozen=True, slots=True)
class Change:
    """열림과 닫힘 사이에서 바뀐 회차."""

    slot: SlotKey
    kind: WatchEventKind
    before: AvailabilityStatus | None
    after: AvailabilityStatus


def _confirm(old: SlotState, status: AvailabilityStatus, now: dt.datetime) -> SlotState:
    opens = status.bookable and not old.is_open
    return SlotState(
        status=status,
        confirmed_at=now,
        opening=old.opening + opens,
        opened_from=old.status if opens else old.opened_from,
        seen=status,
    )


def _next_state(
    old: SlotState, seen: AvailabilityStatus | None, *, failed: bool, now: dt.datetime
) -> SlotState:
    if failed:
        return replace(old, seen=AvailabilityStatus.ERROR, misses=old.misses + 1)
    if seen is None:
        absences = old.absences + 1
        if absences >= ABSENCES_TO_CLOSE:
            return replace(_confirm(old, AvailabilityStatus.SOLD_OUT, now), absences=absences)
        return replace(
            old, seen=AvailabilityStatus.UNKNOWN, misses=old.misses + 1, absences=absences
        )
    if seen.bookable or seen in CLOSED_STATUSES:
        return _confirm(old, seen, now)
    return replace(old, seen=AvailabilityStatus.UNKNOWN, misses=old.misses + 1, absences=0)


def compare(
    known: Mapping[SlotKey, SlotState],
    query: SlotQuery,
    reading: SlotReading | None,
    now: dt.datetime,
) -> tuple[dict[SlotKey, SlotState], tuple[Change, ...]]:
    """조회 하나의 결과를 지난 상태와 견준다. (새 상태, 열리거나 닫힌 회차)

    known은 그 조회에서 본 적이 있는 회차, reading은 응답이다. 조회에 실패했으면 None이다.
    """
    seen = {SlotKey(query, slot.time): slot.status for slot in reading.slots} if reading else {}
    states: dict[SlotKey, SlotState] = {}
    changes: list[Change] = []
    for slot in sorted({*known, *seen}):
        old = known.get(slot, SlotState())
        new = _next_state(old, seen.get(slot), failed=reading is None, now=now)
        states[slot] = new
        if new.is_open == old.is_open or new.status is None:
            continue
        kind = WatchEventKind.CLOSED
        if new.is_open:
            kind = _OPENINGS.get(old.status, WatchEventKind.AVAILABLE)
        changes.append(Change(slot, kind, old.status, new.status))
    return states, tuple(changes)
