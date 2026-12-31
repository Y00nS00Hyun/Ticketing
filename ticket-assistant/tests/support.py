"""여러 시험이 함께 쓰는 도구."""

from __future__ import annotations

import asyncio
import datetime as dt

from ticket_assistant.browser.manager import NavigationResult, SessionTabs
from ticket_assistant.core.errors import NavigationFailedError
from ticket_assistant.core.events import Event, EventBus
from ticket_assistant.models import KST, NotificationPreferences, ReservationPlan, ReservationType

NOON = dt.datetime(2027, 1, 20, 12, 0, tzinfo=KST)


def make_plan(**changes) -> ReservationPlan:
    values = {
        "provider": "mock_ticket",
        "reservation_type": ReservationType.SEAT_BASED,
        "product_name": "시험 공연",
        "opening_datetime": NOON,
        "reservation_url": "http://127.0.0.1:9/",
        "notification_preferences": NotificationPreferences(lead_seconds=(60, 10)),
    }
    return ReservationPlan(**(values | changes))


class FakeClock:
    """잠들면 그만큼 시간이 즉시 흐르는 시계."""

    def __init__(self, now: dt.datetime = NOON) -> None:
        self.current = now
        self.slept = 0.0

    def now(self) -> dt.datetime:
        return self.current

    async def sleep(self, seconds: float) -> None:
        self.slept += max(0.0, seconds)
        self.current += dt.timedelta(seconds=max(0.0, seconds))
        await asyncio.sleep(0)


class Recorder:
    """발행된 사건을 모아 둔다."""

    def __init__(self, bus: EventBus) -> None:
        self.events: list[Event] = []
        bus.subscribe(Event, self.events.append)

    def of[E: Event](self, event_type: type[E]) -> list[E]:
        return [event for event in self.events if isinstance(event, event_type)]


class FakeBrowser:
    """브라우저 없이 세션의 흐름만 시험할 때 쓴다."""

    def __init__(self, *outcomes) -> None:
        self.outcomes = list(outcomes)
        """open()이 차례로 돌려줄 HTTP 상태나 던질 예외. 다 쓰면 200."""
        self.opened: list[str] = []
        self.prepared: list[str] = []
        self.launch_error: Exception | None = None
        self.installed = True
        self.closed = False
        self.lost_callbacks: list = []
        self.answer_times: dict[str, float] = {}
        """주소별로 사이트가 답하는 데 걸리는 시간(초)"""
        self.tab_taken = asyncio.Event()
        """켜면 사용자가 예약 탭을 직접 쓰기 시작한 것으로 본다."""

    async def is_installed(self) -> bool:
        return self.installed

    async def prepare(self, plan_id: str) -> None:
        if self.launch_error is not None:
            raise self.launch_error
        self.prepared.append(plan_id)

    async def open(self, plan_id: str, url: str, timeout_ms: float = 30_000) -> NavigationResult:
        self.opened.append(url)
        if self.answer_times.get(url, 0) * 1000 > timeout_ms:
            raise NavigationFailedError("응답이 늦어 페이지를 열지 못했습니다.")
        outcome = self.outcomes.pop(0) if self.outcomes else 200
        if isinstance(outcome, Exception):
            raise outcome
        if isinstance(outcome, NavigationResult):
            return outcome
        return NavigationResult(outcome)

    async def taken(self, plan_id: str) -> None:
        await self.tab_taken.wait()

    async def close(self) -> None:
        self.closed = True

    def tabs(self, plan_id: str) -> SessionTabs:
        return SessionTabs(plan_id)

    def on_lost(self, callback):
        self.lost_callbacks.append(callback)
        return lambda: self.lost_callbacks.remove(callback)

    def lose(self) -> None:
        for callback in tuple(self.lost_callbacks):
            callback()


async def until(condition, timeout: float = 15.0, interval: float = 0.01) -> None:
    """조건이 참이 될 때까지 기다린다."""
    async with asyncio.timeout(timeout):
        while not condition():  # noqa: ASYNC110 - 여러 곳의 상태를 함께 확인한다
            await asyncio.sleep(interval)
