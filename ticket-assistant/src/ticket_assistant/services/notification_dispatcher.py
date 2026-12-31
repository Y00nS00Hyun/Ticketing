"""취소표 알림을 채널마다 보내고, 결과를 저장하고, 보내지 못하면 다시 보낸다."""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import sqlite3
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from uuid import uuid4

from ticket_assistant.core.errors import DeliveryError
from ticket_assistant.core.events import EventBus, LocalAlert
from ticket_assistant.core.redaction import redact
from ticket_assistant.core.wording import clock_text, short_day
from ticket_assistant.models import (
    KST,
    AlertContent,
    AlertMessage,
    AlertSlot,
    AlertStatus,
    ChannelId,
    WatchTask,
)
from ticket_assistant.repositories.event_repository import AlertRow, EventRepository
from ticket_assistant.services.clock import Clock
from ticket_assistant.services.repository import Repository

logger = logging.getLogger(__name__)

RETRY_DELAYS = (5.0, 30.0)
"""보내지 못했을 때 다시 보내기까지 기다리는 시간(초). 그래도 안 되면 그만둔다."""
LOCAL_LIMIT = 10.0
"""화면이 알림을 보여 주었다고 답하기를 기다리는 시간(초)."""
CONFIRMED_FOR = 60.0
"""회차를 확인한 지 이만큼(초) 지났으면 보내지 않고 다음 응답을 기다린다. 다시 보내려고 기다리는
사이에 PC가 절전에 들어갔거나, 채널이 오래 기다리라고 한 때에 묵은 소식을 보내지 않는다."""
BRIEF_SLOTS = 3
"""짧은 알림에 적는 회차의 수."""


class NotificationChannel(ABC):
    """알림을 내보내는 길 하나."""

    id: ChannelId
    retries: bool = True
    """보내지 못했을 때 다시 보낼지."""
    brief: bool = False
    """회차를 몇 개만 적고 주소는 뺄지."""

    @abstractmethod
    async def deliver(self, message: AlertMessage) -> None:
        """보내지 못하면 DeliveryError를 던진다."""


class LocalChannel(NotificationChannel):
    """GUI 스레드에서 해야 하는 알림. 사건으로 부탁하고 답을 기다린다."""

    retries = False

    def __init__(self, channel: ChannelId, bus: EventBus) -> None:
        self.id = channel
        self.brief = channel is ChannelId.DESKTOP
        self._bus = bus
        self._answers: dict[str, asyncio.Future[str]] = {}

    async def deliver(self, message: AlertMessage) -> None:
        answer = self._answers[message.alert_id] = asyncio.get_running_loop().create_future()
        self._bus.publish(LocalAlert(self.id, message))
        try:
            async with asyncio.timeout(LOCAL_LIMIT):
                problem = await answer
        except TimeoutError:
            raise DeliveryError("화면이 제때 답하지 않았습니다.") from None
        finally:
            del self._answers[message.alert_id]
        if problem:
            raise DeliveryError(problem)

    def answer(self, alert_id: str, problem: str) -> None:
        """화면이 돌려준 결과. problem이 비어 있으면 잘 알린 것이다."""
        waiting = self._answers.get(alert_id)
        if waiting is not None and not waiting.done():
            waiting.set_result(problem)


def compose(
    rows: Sequence[AlertRow], confirmed_at: dt.datetime | None = None, *, brief: bool = False
) -> AlertMessage:
    """한 통에 담을 글. rows는 응답 하나에서 나왔으므로 지점·테마와 날짜가 모두 같다."""
    content = rows[0].content
    if confirmed_at is None:
        return AlertMessage(rows[0].alert_id, content.title, content.text, content.provider)
    rows = sorted(rows, key=lambda row: (row.content.rank, row.slot))
    slots = tuple(AlertSlot(time=row.slot.time, rank=row.content.rank) for row in rows)
    names = [f"{clock_text(slot.time)} ({slot.rank + 1}순위)" for slot in slots]
    if all(row.content.from_sold_out for row in rows):
        title = f"취소표가 나왔습니다: {names[0]}"
    else:
        title = f"예약할 수 있습니다: {names[0]}"
    if len(names) > 1:
        title += f" 외 {len(names) - 1}개"
    lines = [
        f"{content.provider_name} · {content.product}",
        short_day(rows[0].slot.query.date),
        *(f"- {name}" for name in names[: BRIEF_SLOTS if brief else None]),
    ]
    if brief and len(names) > BRIEF_SLOTS:
        lines.append(f"- 그 밖에 {len(names) - BRIEF_SLOTS}개")
    if not brief:
        lines.append(content.url)
    lines.append(
        f"{confirmed_at.astimezone(KST):%H:%M:%S}에 확인했습니다. 그사이 매진됐을 수 있습니다."
    )
    return AlertMessage(
        rows[0].alert_id,
        title,
        "\n".join(lines),
        content.provider,
        rows[0].task_id or "",
        content.url,
        slots,
    )


@dataclass(slots=True)
class _Job:
    """알림 한 통을 채널 하나로 보내는 일."""

    task_id: str | None
    worker: asyncio.Task[None] | None = None
    rows: tuple[AlertRow, ...] = ()
    """지금 보내고 있는 회차"""
    resting: bool = False
    """다시 보내려고 기다리는 중인지."""


class NotificationDispatcher:
    def __init__(
        self,
        database: Repository,
        events: EventRepository,
        clock: Clock,
        channels: Iterable[NotificationChannel],
        *,
        is_running: Callable[[str], bool],
        on_error: Callable[[Exception, str], None],
    ) -> None:
        """is_running은 그 작업이 지금 감시 중인지, on_error는 (예상하지 못한 오류, 작업의 id)."""
        self._database = database
        self._events = events
        self._clock = clock
        self._channels = {channel.id: channel for channel in channels}
        self._is_running = is_running
        self._on_error = on_error
        self._jobs: dict[tuple[str, ChannelId], _Job] = {}

    # 보내기 시작 -------------------------------------------------------------

    def send(self, rows: Iterable[AlertRow]) -> None:
        """저장해 둔 알림을 보낸다. 새 알림도, 남아 있던 알림도 응답에서 확인된 뒤에 부른다."""
        for row in rows:
            key = row.alert_id, row.channel
            if key not in self._jobs:
                job = self._jobs[key] = _Job(row.task_id)
                job.worker = asyncio.create_task(self._work(key, job))

    def report(
        self, provider: str, name: str, title: str, text: str, channels: Iterable[ChannelId]
    ) -> None:
        """감시가 멈추거나 막힌 것을 알린다. 회차와 관계없으므로 바로 보낸다."""
        content = AlertContent(provider=provider, provider_name=name, title=title, text=text)
        now, alert_id = self._clock.now(), uuid4().hex
        rows = [AlertRow(alert_id, channel, content, now) for channel in channels]
        try:
            with self._database.connect() as db:
                self._events.add_rows(db, rows)
        except sqlite3.Error:
            # 저장하지 못했다는 것도 알려야 하므로, 기록 없이 한 번만 보낸다.
            logger.exception("문제 알림을 저장하지 못했습니다.")
            for row in rows:
                key = alert_id, row.channel
                job = self._jobs[key] = _Job(None)
                job.worker = asyncio.create_task(self._send_unsaved(key, row))
        else:
            self.send(rows)

    # 멈추기 -----------------------------------------------------------------

    def carrying(self, task: WatchTask) -> list[AlertRow]:
        """지금 보내고 있는 회차. 사용자가 고쳐서 기록이 지워졌어도 알린 것으로 보아야 한다."""
        return [
            row
            for job in self._jobs.values()
            for row in job.rows
            if (row.task_id, row.run) == (task.id, task.run)
        ]

    def hold_back(self, task_id: str) -> None:
        """다시 보내려고 기다리던 것을 멈춘다. 이미 보내고 있는 것은 끝까지 둔다."""
        for key, job in tuple(self._jobs.items()):
            if job.task_id == task_id and job.resting:
                del self._jobs[key]
                job.worker.cancel()

    async def shutdown(self) -> None:
        workers = [job.worker for job in self._jobs.values()]
        for worker in workers:
            worker.cancel()
        await asyncio.gather(*workers, return_exceptions=True)

    # 한 통 보내기 -------------------------------------------------------------

    async def _work(self, key: tuple[str, ChannelId], job: _Job) -> None:
        try:
            channel = self._channels[key[1]]
            while True:
                rows, confirmed_at = self._ready(*key)
                if not rows:
                    return
                job.rows = tuple(rows)
                error = await self._deliver(
                    channel, compose(rows, confirmed_at, brief=channel.brief)
                )
                job.rows = ()
                if rest := self._record(rows, channel, error):
                    job.resting = True
                    await asyncio.sleep(rest)
                    job.resting = False
        except Exception as error:
            self._on_error(error, job.task_id or "")
        finally:
            job.rows = ()
            if self._jobs.get(key) is job:
                del self._jobs[key]

    async def _send_unsaved(self, key: tuple[str, ChannelId], row: AlertRow) -> None:
        try:
            await self._deliver(self._channels[row.channel], compose([row]))
        finally:
            del self._jobs[key]

    def _ready(
        self, alert_id: str, channel: ChannelId
    ) -> tuple[list[AlertRow], dt.datetime | None]:
        """(지금 보낼 회차, 그 회차를 확인한 시각). 고른 뒤에 달라졌을 수 있어 다시 본다."""
        now = self._clock.now()
        with self._database.connect() as db:
            rows = self._events.pending(db, alert_id, channel)
            queries = {row.slot.query for row in rows if row.slot}
            states = self._events.states(db, queries)
        if not queries:
            return rows, None
        ready, confirmed_at = [], None
        for row in rows:
            state = states.get(row.slot)
            if (
                state is not None
                and state.is_open
                and not state.misses
                and state.opening == row.opening
                and (now - state.confirmed_at).total_seconds() <= CONFIRMED_FOR
                and row.slot.starts_at > now
                and self._is_running(row.task_id)
            ):
                ready.append(row)
                confirmed_at = state.confirmed_at
        return ready, confirmed_at

    async def _deliver(
        self, channel: NotificationChannel, message: AlertMessage
    ) -> DeliveryError | None:
        try:
            await channel.deliver(message)
        except DeliveryError as error:
            logger.warning("알림을 보내지 못했습니다(%s): %s", channel.id.label, error)
            return error
        except Exception as error:
            logger.exception("알림을 보내다가 오류가 났습니다(%s).", channel.id.label)
            return DeliveryError(f"알 수 없는 오류({type(error).__name__})")
        return None

    def _record(
        self, rows: Sequence[AlertRow], channel: NotificationChannel, error: DeliveryError | None
    ) -> float:
        """보낸 결과를 저장한다. 다시 보내야 하면 그때까지 기다릴 시간(초)을, 아니면 0을 돌려준다."""
        now, reason = self._clock.now(), redact(str(error)) if error else ""

        def after(row: AlertRow) -> AlertRow:
            attempts = row.attempts + 1
            if error is None:
                status = AlertStatus.SENT
            elif channel.retries and attempts <= len(RETRY_DELAYS):
                status = AlertStatus.PENDING
            else:
                status = AlertStatus.FAILED
            content = row.content.model_copy(update={"error": reason})
            return replace(row, status=status, attempts=attempts, updated_at=now, content=content)

        done = [after(row) for row in rows]
        with self._database.connect() as db:
            lost = [row for row in done if not self._events.update_row(db, row)]
            if error is None:
                # 보내는 사이에 고치거나 끝내서 기록이 바뀌었어도, 보낸 것은 보낸 것으로 남긴다.
                self._events.add_rows(db, lost)
        left = [row for row in done if row not in lost]
        if channel.retries and any(row.status is AlertStatus.FAILED for row in left):
            content = rows[0].content
            self.report(
                content.provider,
                content.provider_name,
                "알림을 보내지 못했습니다",
                f"{channel.id.label}: {len(RETRY_DELAYS) + 1}번 보냈지만 실패했습니다. {reason}",
                (ChannelId.APP, ChannelId.DESKTOP),
            )
        tries = [row.attempts for row in left if row.status is AlertStatus.PENDING]
        if not tries:
            return 0
        return max(RETRY_DELAYS[max(tries) - 1], error.retry_after or 0)
