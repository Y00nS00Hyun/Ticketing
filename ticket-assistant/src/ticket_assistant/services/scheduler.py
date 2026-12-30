"""오픈 시각까지 기다리며 카운트다운과 알림을 낸다."""

from __future__ import annotations

import asyncio
import datetime as dt
import math
from collections.abc import Callable, Iterable

from ticket_assistant.services.clock import Clock

MAX_NAP_SECONDS = 1.0


def format_remaining(seconds: float) -> str:
    total = max(0, math.ceil(seconds))
    days, rest = divmod(total, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, secs = divmod(rest, 60)
    if days:
        return f"{days}일 {hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def format_lead(seconds: int) -> str:
    if seconds % 3600 == 0:
        return f"{seconds // 3600}시간"
    if seconds % 60 == 0:
        return f"{seconds // 60}분"
    return f"{seconds}초"


class OpeningTimer:
    """오픈 시각 하나를 기다린다.

    PC가 절전에서 깨어나거나 시계가 바뀌어도 매번 현재 시각을 다시 읽으므로 어긋나지 않는다.
    """

    def __init__(
        self,
        opening: dt.datetime,
        lead_seconds: Iterable[int],
        clock: Clock,
        on_tick: Callable[[float], None],
        on_alert: Callable[[int], None],
    ) -> None:
        self._opening = opening
        self._clock = clock
        self._on_tick = on_tick
        self._on_alert = on_alert
        remaining = self.remaining()
        # 시작했을 때 이미 지나간 알림은 내지 않는다.
        self._pending = sorted((s for s in set(lead_seconds) if s < remaining), reverse=True)

    def remaining(self) -> float:
        return (self._opening - self._clock.now()).total_seconds()

    async def wait(self, until: dt.datetime, interrupt: asyncio.Event | None = None) -> bool:
        """until까지 기다린다. interrupt가 먼저 켜지면 False."""
        while True:
            remaining = self.remaining()
            self._on_tick(remaining)
            self._fire_due_alerts(remaining)
            if interrupt is not None and interrupt.is_set():
                return False
            left = (until - self._clock.now()).total_seconds()
            if left <= 0:
                return True
            # 다음 초가 바뀌는 순간에 맞춰 깨어나 화면의 숫자가 고르게 줄게 한다.
            to_next_second = remaining - math.floor(remaining) or MAX_NAP_SECONDS
            nap = min(left, to_next_second, MAX_NAP_SECONDS)
            if interrupt is None:
                await self._clock.sleep(nap)
            else:
                await self._nap(nap, interrupt)

    async def _nap(self, seconds: float, interrupt: asyncio.Event) -> None:
        sleeper = asyncio.ensure_future(self._clock.sleep(seconds))
        waiter = asyncio.ensure_future(interrupt.wait())
        try:
            await asyncio.wait({sleeper, waiter}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            sleeper.cancel()
            waiter.cancel()

    def _fire_due_alerts(self, remaining: float) -> None:
        due = [lead for lead in self._pending if remaining <= lead]
        if not due:
            return
        self._pending = [lead for lead in self._pending if lead not in due]
        # 절전 뒤처럼 여러 알림이 한꺼번에 밀렸으면 가장 최근 것만 낸다.
        if remaining > 0:
            self._on_alert(min(due))
