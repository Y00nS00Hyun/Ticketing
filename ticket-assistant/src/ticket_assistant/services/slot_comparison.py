"""예약 가능 시간대를 사용자의 희망 순서와 비교한다."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable
from dataclasses import dataclass

from ticket_assistant.models import AvailabilityStatus, ReservationPlan, SlotAvailability


@dataclass(frozen=True, slots=True)
class SlotComparison:
    slot: SlotAvailability
    wish: str
    """'희망 1', '대체 2'처럼 우선순위를 나타낸다. 목록에 없으면 빈 문자열."""
    fits: bool
    note: str
    recommended: bool = False


def _wishes(plan: ReservationPlan) -> dict[dt.time, tuple[int, str]]:
    ranked: dict[dt.time, tuple[int, str]] = {}
    for index, time in enumerate(plan.preferred_time_slots, 1):
        ranked[time] = (len(ranked), f"희망 {index}")
    for index, time in enumerate(plan.alternative_time_slots, 1):
        ranked[time] = (len(ranked), f"대체 {index}")
    return ranked


def _problem(plan: ReservationPlan, slot: SlotAvailability, uses_capacity: bool) -> str:
    if slot.status is AvailabilityStatus.UNKNOWN:
        return "상태를 확인하지 못했습니다"
    if not slot.status.bookable:
        return slot.status.label
    if uses_capacity and slot.remaining is not None and slot.remaining < plan.party_size:
        return f"남은 자리 {slot.remaining}명, {plan.party_size}명 예약 불가"
    if plan.price_limit is not None and slot.price is not None and slot.price > plan.price_limit:
        return f"{slot.price:,}원으로 한도 {plan.price_limit:,}원 초과"
    return ""


def compare_slots(
    plan: ReservationPlan, slots: Iterable[SlotAvailability], *, uses_capacity: bool
) -> list[SlotComparison]:
    """희망 순위, 시각 순으로 정렬한다. 조건에 맞는 가장 앞선 희망·대체 회차에 추천을 단다."""
    wishes = _wishes(plan)
    last = len(wishes)
    rows = []
    for slot in slots:
        rank, wish = wishes.get(slot.time, (last, ""))
        problem = _problem(plan, slot, uses_capacity)
        rows.append((rank, slot.time, wish, slot, problem))
    rows.sort(key=lambda row: (row[0], row[1]))

    result: list[SlotComparison] = []
    recommended = False
    for _, _, wish, slot, problem in rows:
        pick = bool(wish) and not problem and not recommended
        recommended = recommended or pick
        result.append(SlotComparison(slot, wish, not problem, problem or "조건에 맞음", pick))
    return result
