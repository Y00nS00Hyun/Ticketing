"""감시 작업 하나가 지금 어떤지. 화면은 이것을 그대로 보여 준다."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from ticket_assistant.models import SlotKey, SlotState, WatchTask


@dataclass(frozen=True, slots=True)
class WatchSlot:
    """목록에 든 회차 하나."""

    key: SlotKey
    product: str
    """지점과 테마"""
    rank: int
    """0이 1순위다."""
    state: SlotState
    url: str
    """사용자가 열 예약 페이지"""

    def is_open(self, now: dt.datetime) -> bool:
        """지금 예약할 수 있다고 확인된 회차인지."""
        return self.state.is_open and not self.state.misses and self.key.starts_at > now


@dataclass(frozen=True, slots=True)
class WatchReport:
    task: WatchTask
    provider_name: str
    slots: tuple[WatchSlot, ...] = ()
    """순위가 높은 것부터."""
    last_checked: dt.datetime | None = None
    """마지막으로 답을 받은 시각"""
    next_check: dt.datetime | None = None
    interval: float = 0.0
    """실제로 걸리는 조회 간격(초). 감시 중이 아니면 0"""
    note: str = ""
    """멈춘 까닭이나 지금 기다리는 까닭"""
    late: bool = False
    """확인이 밀리고 있는지."""
    unmatched: tuple[int, ...] = ()
    """맞는 회차가 하나도 없는 항목의 순위"""
