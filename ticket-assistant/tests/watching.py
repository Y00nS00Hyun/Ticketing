"""취소표 감시를 시험하는 도구. 기다릴 시간은 기다리지 않고 건너뛴다."""

from __future__ import annotations

import asyncio
import datetime as dt
import functools
import selectors
from collections.abc import Callable
from pathlib import Path

from mock_server.web import MockServer
from tests.support import NOON
from ticket_assistant.adapters.base import AvailabilitySource
from ticket_assistant.adapters.mock_ticket import MockEscapeAdapter, MockEscapeSource
from ticket_assistant.adapters.registry import ProviderRegistry
from ticket_assistant.config.settings import AppSettings
from ticket_assistant.core.errors import DeliveryError
from ticket_assistant.core.events import EventBus, LocalAlert
from ticket_assistant.core.policy import (
    Capability,
    CapabilityDeclaration,
    PolicyStatus,
    ProviderPolicy,
)
from ticket_assistant.models import (
    AlertMessage,
    ChannelId,
    MatchMode,
    ReservationPreference,
    SlotPriority,
    WatchProduct,
    WatchTask,
)
from ticket_assistant.repositories import EventRepository, HistoryLine
from ticket_assistant.services.availability_watcher import AvailabilityWatcher
from ticket_assistant.services.notification_dispatcher import NotificationChannel
from ticket_assistant.services.repository import Repository


class _Skipping(selectors.SelectSelector):
    now = 1000.0

    def select(self, timeout=None):
        ready = super().select(0)
        if not ready:
            assert timeout is not None, "기다리는 일이 하나도 없어 영영 멈춘다"
            self.now += max(timeout, 0)
        return ready


class VirtualLoop(asyncio.SelectorEventLoop):
    """할 일이 없으면 다음 일이 있을 때로 시계를 돌리는 이벤트 루프. 다른 스레드를 기다리면 안 된다."""

    def __init__(self) -> None:
        self.skipping = _Skipping()
        super().__init__(self.skipping)
        # 원래 값(Windows에서 0.016초)이면 그만큼 이른 때에 깨워 시각이 어긋난다.
        self._clock_resolution = 1e-6

    def time(self) -> float:
        return self.skipping.now


def virtual(test: Callable) -> Callable:
    """async 시험을 VirtualLoop에서 돌린다."""

    @functools.wraps(test)
    def run(*args, **kwargs):
        with asyncio.Runner(loop_factory=VirtualLoop) as runner:
            runner.run(test(*args, **kwargs))

    return run


class LoopClock:
    """이벤트 루프와 함께 흐르는 시계."""

    def __init__(self, start: dt.datetime = NOON) -> None:
        self.start = start - dt.timedelta(seconds=asyncio.get_running_loop().time())

    def now(self) -> dt.datetime:
        return self.start + dt.timedelta(seconds=asyncio.get_running_loop().time())

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(max(seconds, 0.0))


async def directly(function: Callable, *args):
    """작업 스레드를 쓰지 않고 부른다. 그동안 시간이 흐르지 않는다."""
    return function(*args)


class Phone(NotificationChannel):
    """바깥으로 보내는 채널을 흉내 낸다."""

    id = ChannelId.SOUND

    def __init__(self) -> None:
        self.received: list[AlertMessage] = []
        self.problems: list[DeliveryError] = []
        """차례로 낼 오류. 다 쓰면 잘 보낸다."""
        self.tried: list[float] = []
        self.takes = 0.0

    async def deliver(self, message: AlertMessage) -> None:
        self.tried.append(asyncio.get_running_loop().time())
        await asyncio.sleep(self.takes)
        if self.problems:
            raise self.problems.pop(0)
        self.received.append(message)


class PermittedEscapeAdapter(MockEscapeAdapter):
    """조회를 허락한 실제 예약처를 흉내 낸다. 연습 사이트와 달리 앱을 다시 켜도 작업이 남는다."""

    id = "permitted"
    display_name = "허락한 방탈출"
    is_local = False
    policy = ProviderPolicy.of(
        CapabilityDeclaration(
            capability, PolicyStatus.ALLOWED, "시험", "https://example.com", dt.date(2026, 12, 30)
        )
        for capability in (Capability.OPEN_PAGE, Capability.ALERT, Capability.WATCH_AVAILABILITY)
    )

    def accepts_url(self, url: str) -> bool:
        return url.startswith("http://127.0.0.1:")

    def availability_source(self, site_url: str) -> AvailabilitySource:
        return MockEscapeSource(site_url)


LAB = WatchProduct(id="lab", branch="연습 1호점", name="사라진 연구원")
TRAIN = WatchProduct(id="train", branch="연습 2호점", name="자정의 열차")


def hope(
    *times: str,
    site: str,
    day: dt.date,
    mode: MatchMode = MatchMode.BEST_AVAILABLE,
    product: WatchProduct = LAB,
) -> ReservationPreference:
    """times는 1순위부터. '17:00-19:00'처럼 적으면 범위다."""
    items = []
    for text in times:
        start, _, end = text.partition("-")
        items.append(
            SlotPriority(
                product=product,
                dates=(day,),
                start=dt.time.fromisoformat(start),
                end=dt.time.fromisoformat(end) if end else None,
            )
        )
    return ReservationPreference(
        provider=PermittedEscapeAdapter.id, site_url=site, mode=mode, priorities=tuple(items)
    )


class Lookout:
    """모의 방탈출 사이트를 감시하는 앱. 껐다 켜도 자료는 그대로다."""

    def __init__(self, path: Path, server: MockServer) -> None:
        self.database = Repository(path)
        self.server = server
        self.clock = LoopClock()
        self.settings = AppSettings()
        self.shown: list[tuple[ChannelId, AlertMessage]] = []
        """화면이 받은 알림"""
        self.problem = ""
        """화면이 돌려줄 답. 비어 있으면 잘 알린 것이다."""
        self.open()

    def open(self, keep: bool = True, **changes) -> None:
        self.bus = EventBus()
        self.watcher = AvailabilityWatcher(
            ProviderRegistry([PermittedEscapeAdapter(), MockEscapeAdapter()]),
            self.database,
            self.clock,
            self.bus,
            self.settings,
            lambda url: True,
            **{"execute": directly} | changes,
        )
        self.bus.subscribe(LocalAlert, self._show)
        self.watcher.launch()
        self.watcher.resume(keep)

    def _show(self, event: LocalAlert) -> None:
        self.shown.append((event.channel, event.message))
        self.watcher.alert_done(event.channel, event.message.alert_id, self.problem)

    async def restart(self, keep: bool = True, *, off: float = 0.0, **changes) -> None:
        await self.watcher.shutdown()
        await asyncio.sleep(off)
        self.open(keep, **changes)

    def add(self, preference: ReservationPreference, *, start: bool = True, **changes) -> str:
        task = WatchTask(preference=preference, **changes)
        self.watcher.save(task)
        if start:
            self.watcher.start(task.id)
        return task.id

    def history(self) -> list[HistoryLine]:
        return EventRepository(self.database).history()

    def messages(self, task_id: str | None = None) -> list[AlertMessage]:
        """앱 화면에 나온 알림. 문제 알림은 task_id가 비어 있다."""
        return [
            message
            for channel, message in self.shown
            if channel is ChannelId.APP and task_id in (None, message.task_id)
        ]
