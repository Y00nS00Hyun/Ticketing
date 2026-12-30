"""열린 회차 가운데 감시 작업이 알릴 것을 고른다."""

from __future__ import annotations

import datetime as dt
from collections.abc import Collection, Mapping
from dataclasses import dataclass

from ticket_assistant.models import (
    MatchMode,
    ReservationPreference,
    SlotKey,
    SlotQuery,
    SlotState,
)

STALE_MISSES = 3
"""이만큼 잇따라 확인하지 못한 회차는 아직 열려 있다고 믿지 않는다."""


@dataclass(frozen=True, slots=True)
class Match:
    slot: SlotKey
    rank: int
    """0이 1순위다."""


def choose(
    preference: ReservationPreference,
    states: Mapping[SlotKey, SlotState],
    told: Collection[SlotKey],
    query: SlotQuery,
    now: dt.datetime,
) -> tuple[Match, ...]:
    """조회 하나에 답이 온 직후에 부른다. 순위가 높은 것부터 돌려준다.

    states는 이 응답까지 반영한 상태, told는 지금의 열림을 이 작업이 이미 알린 회차다.
    새로 알릴 회차는 이번 응답에서 열려 있다고 확인한 것에서만 고른다.
    """
    held: list[int] = []
    fresh: list[Match] = []
    for slot, state in states.items():
        if not state.is_open or slot.starts_at <= now:
            continue
        rank = preference.rank_of(slot)
        if rank is None:
            continue
        if slot in told:
            if state.misses < STALE_MISSES:
                held.append(rank)
        elif slot.query == query and not state.misses:
            fresh.append(Match(slot, rank))
    fresh.sort(key=lambda match: (match.rank, match.slot))
    if not fresh:
        return ()
    match preference.mode:
        case MatchMode.ALL_AVAILABLE:
            return tuple(fresh)
        case MatchMode.FIRST_AVAILABLE:
            return () if held else tuple(fresh)
        case MatchMode.STRICT_PRIORITY:
            best = 0
        case MatchMode.BEST_AVAILABLE:
            best = fresh[0].rank
            if held and min(held) <= best:
                return ()
    return tuple(match for match in fresh if match.rank == best)
