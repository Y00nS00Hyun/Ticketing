"""취소표 감시. 조회 결과를 지난 상태와 견주어 저장하고, 알릴 회차를 골라 보내게 한다."""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import math
import sqlite3
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from typing import Any
from uuid import uuid4

from ticket_assistant.adapters.registry import ProviderRegistry
from ticket_assistant.config.settings import AppSettings
from ticket_assistant.core.errors import (
    AccessRestrictedError,
    AvailabilityReadError,
    PolicyViolationError,
    WatchError,
)
from ticket_assistant.core.events import EventBus, WatchChanged
from ticket_assistant.core.policy import Capability
from ticket_assistant.core.redaction import redact
from ticket_assistant.core.wording import clock_text, moment_text, short_day
from ticket_assistant.models import (
    CLOSED_STATUSES,
    AlertContent,
    AvailabilityEvent,
    AvailabilityStatus,
    ChannelId,
    SlotKey,
    SlotQuery,
    SlotReading,
    SlotState,
    WatchEventKind,
    WatchProduct,
    WatchStatus,
    WatchTask,
)
from ticket_assistant.repositories.event_repository import AlertRow, EventRepository
from ticket_assistant.repositories.watch_repository import SiteHold, WatchRepository
from ticket_assistant.services.clock import Clock
from ticket_assistant.services.notification_dispatcher import (
    LocalChannel,
    NotificationChannel,
    NotificationDispatcher,
)
from ticket_assistant.services.priority_matcher import choose
from ticket_assistant.services.repository import BACKUP_KEPT, Repository
from ticket_assistant.services.watch_report import WatchReport, WatchSlot
from ticket_assistant.services.watch_scheduler import Agenda, Lookup, WatchScheduler

logger = logging.getLogger(__name__)

ABSENCES_TO_CLOSE = 2
"""있던 회차가 이만큼 잇따라 목록에 없으면 매진으로 본다. 한 번은 응답이 덜 온 것일 수 있다."""

HOLD = 1800.0
"""예약처가 접근을 막으면 적어도 이만큼(초) 묻지 않는다."""
FAILURES_TO_WARN = 3
"""같은 조회가 이만큼 잇따라 실패하면 알린다."""
WORKERS = 4

_OPENINGS = {
    AvailabilityStatus.SOLD_OUT: WatchEventKind.CANCELLATION,
    AvailabilityStatus.NOT_OPEN: WatchEventKind.OPENED,
}
_EVENTS = {
    WatchStatus.ACTIVE: WatchEventKind.STARTED,
    WatchStatus.PAUSED: WatchEventKind.PAUSED,
    WatchStatus.BLOCKED: WatchEventKind.BLOCKED,
    WatchStatus.FINISHED: WatchEventKind.FINISHED,
}


@dataclass(frozen=True, slots=True)
class Change:
    """열림과 닫힘 사이에서 바뀐 회차."""

    slot: SlotKey
    kind: WatchEventKind
    before: AvailabilityStatus | None
    after: AvailabilityStatus


def _is_certain(status: AvailabilityStatus) -> bool:
    """열렸는지 닫혔는지 알 수 있는 상태인지."""
    return status.bookable or status in CLOSED_STATUSES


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
    if _is_certain(seen):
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


def refusal(registry: ProviderRegistry, settings: AppSettings, provider: str, site_url: str) -> str:
    """감시하면 안 되는 까닭. 해도 되면 빈 글."""
    if provider not in registry:
        return "이 앱이 지원하지 않는 예약처입니다."
    adapter, capability = registry.get(provider), Capability.WATCH_AVAILABILITY
    if not adapter.policy.can_toggle(capability):
        return (
            f"{adapter.display_name}은(는) 프로그램으로 되풀이해 조회해도 된다는 근거가 없어 "
            "감시할 수 없습니다."
        )
    chosen = settings.provider(provider)
    if not chosen.enabled:
        return f"{adapter.display_name}은(는) 설정에서 꺼져 있습니다."
    if not adapter.policy.is_enabled(capability, chosen.capabilities):
        return f"{adapter.display_name}의 '{capability.label}' 기능이 꺼져 있습니다."
    if adapter.availability_source(site_url) is None:
        return f"{adapter.display_name}의 회차를 조회할 수 없습니다."
    return ""


class AvailabilityWatcher:
    """감시 작업을 맡아 돌린다. 모든 메서드는 엔진 스레드의 asyncio 루프에서 불러야 한다."""

    def __init__(
        self,
        registry: ProviderRegistry,
        database: Repository,
        clock: Clock,
        bus: EventBus,
        settings: AppSettings,
        open_external: Callable[[str], bool],
        *,
        channels: Iterable[NotificationChannel] | None = None,
        execute: Callable[..., Awaitable[Any]] | None = None,
    ) -> None:
        """execute는 응답을 기다리는 함수를 작업 스레드에서 부르는 방법이다."""
        self._registry = registry
        self._database = database
        self._clock = clock
        self._bus = bus
        self._settings = settings
        self._open_external = open_external
        self._watches = WatchRepository(database)
        self._events = EventRepository(database)
        self._local = {channel: LocalChannel(channel, bus) for channel in ChannelId}
        self._dispatcher = NotificationDispatcher(
            database,
            self._events,
            clock,
            self._local.values() if channels is None else channels,
            is_running=self._is_running,
            on_error=self._on_send_error,
        )
        self._scheduler = WatchScheduler(
            clock, self._plan, self._ask, on_gap=self._on_gap, on_error=self._on_error
        )
        # 이벤트 루프의 기본 풀은 루프가 끝날 때 응답을 기다리므로 따로 둔다.
        self._pool = ThreadPoolExecutor(WORKERS, thread_name_prefix="lookup")
        self._execute = execute or self._in_pool
        self._runner: asyncio.Task[None] | None = None
        self._tasks: dict[str, WatchTask] = {}
        self._failing: set[SlotQuery] = set()
        """거듭 실패해서 알렸거나, 그 알림에 함께 든 것으로 본 조회"""
        self._down: set[str] = set()
        """거듭 실패한다고 알린 뒤로 아직 한 번도 답하지 않은 예약처"""

    # 켜고 끄기 ---------------------------------------------------------------

    def launch(self) -> None:
        self._runner = asyncio.create_task(self._scheduler.run(), name="watcher")

    async def shutdown(self) -> None:
        if self._runner is not None:
            self._runner.cancel()
            await asyncio.gather(self._runner, return_exceptions=True)
        await self._scheduler.shutdown()
        await self._dispatcher.shutdown()
        self._pool.shutdown(wait=False, cancel_futures=True)

    def resume(self, keep: bool) -> tuple[WatchTask, ...]:
        """저장된 작업을 읽고, 이어서 감시하는 것을 돌려준다. 창이 뜬 뒤에 한 번 부른다.

        keep이 거짓이면 모두 멈춰 둔다.
        """
        now = self._clock.now()
        tasks, unreadable = self._watches.tasks()
        kept: dict[str, WatchTask] = {}
        with self._database.connect() as db:
            self._watches.tidy(db, now)
            self._events.tidy(db, now)
            for error in unreadable.values():
                logger.error("저장된 감시 작업을 읽지 못했습니다: %s", error)
                detail = "저장된 감시 작업 하나를 읽지 못했습니다."
                self._record(db, WatchEventKind.ERROR, "취소표 감시", detail)
            for task in tasks:
                if self._is_local(task):
                    self._erase(db, task, ())  # 연습 사이트는 앱과 함께 닫혔다.
                elif task.status is WatchStatus.ACTIVE and not keep:
                    reason = "앱을 다시 열어도 이어 가지 않게 설정했습니다."
                    kept[task.id] = self._change(db, task, WatchStatus.PAUSED, reason)
                else:
                    kept[task.id] = task
            stopped = self._unsaid(db, kept.values(), now)
        self._database.delete_backups(older_than=now - BACKUP_KEPT)
        self._scheduler.load(self._watches.queries(), self._watches.holds())
        self._tasks = kept | self._tasks
        self._keep(self._tasks.values())
        self._dispatcher.send(stopped)
        return tuple(self._active())

    def update_settings(self, settings: AppSettings) -> None:
        self._settings = settings
        self._scheduler.poke()

    # 사용자의 부탁 -------------------------------------------------------------

    @property
    def active_count(self) -> int:
        return len(self._active())

    def save(self, task: WatchTask) -> None:
        """새 작업을 더하거나 고친다. 상태와 run은 화면이 보낸 값을 쓰지 않는다."""
        old = self._tasks.get(task.id)
        kept = old or WatchTask(preference=task.preference)
        task = task.model_copy(
            update={"status": kept.status, "reason": kept.reason, "run": kept.run}
        )
        changed = (task.preference, task.channels) != (kept.preference, kept.channels)
        with self._database.connect() as db:
            if changed:
                self._events.forget_pending(db, task.id, self._clock.now())
            self._watches.save_task(db, task)
        if changed:
            self._dispatcher.hold_back(task.id)
        self._keep([task])

    def start(self, task_id: str) -> None:
        task = self._get(task_id)
        if task.status is WatchStatus.ACTIVE:
            return
        if reason := task.over_reason(self._clock.now()):
            raise WatchError(f"{reason} 조건을 고친 뒤 시작해 주세요.")
        if reason := self._refusal(task.preference.provider, task.preference.site_url):
            raise PolicyViolationError(reason)
        if task.status is WatchStatus.FINISHED:
            task = task.model_copy(update={"run": task.run + 1})
        self._switch([task], WatchStatus.ACTIVE)

    def pause(self, task_id: str) -> None:
        task = self._get(task_id)
        if task.status is WatchStatus.ACTIVE:
            self._switch([task], WatchStatus.PAUSED, "사용자가 멈췄습니다.")

    def pause_all(self, reason: str) -> int:
        """감시 중인 작업을 모두 멈추고, 멈춘 수를 돌려준다."""
        active = self._active()
        self._switch(active, WatchStatus.PAUSED, reason)
        return len(active)

    def finish(self, task_id: str, reason: str = "사용자가 끝냈습니다.") -> None:
        task = self._get(task_id)
        if task.status is not WatchStatus.FINISHED:
            self._switch([task], WatchStatus.FINISHED, reason)

    def delete(self, task_id: str) -> None:
        task = self._get(task_id)
        left = [other for other in self._tasks.values() if other.id != task_id]
        with self._database.connect() as db:
            self._erase(db, task, left)
        del self._tasks[task_id]
        self._dispatcher.hold_back(task_id)
        site_url = task.preference.site_url
        if self._is_local(task) and not self._on(site_url):
            self._scheduler.forget(site_url)
        self._scheduler.poke()
        self._announce([task])

    def leave(self, site_url: str) -> None:
        """그 주소의 작업을 모두 지운다. 연습 사이트를 닫기 전에 부른다."""
        for task in self._on(site_url):
            self.delete(task.id)

    def clear_history(self) -> int:
        """이력을 지운다. 다시 알리지 않으려고 남긴 알림 기록의 수를 돌려준다."""
        unfinished = [t for t in self._tasks.values() if t.status is not WatchStatus.FINISHED]
        kept = self._events.clear(unfinished, self._clock.now())
        self._database.delete_backups()
        return kept

    async def products(self, provider: str, site_url: str) -> tuple[WatchProduct, ...]:
        """고를 수 있는 지점과 테마. 이것도 예약처에 묻는 일이라 회차를 물을 때의 규칙을 따른다."""
        if reason := self._refusal(provider, site_url):
            raise PolicyViolationError(reason)
        source = self._registry.get(provider).availability_source(site_url)
        async with self._scheduler.turn(site_url, source.request_gap.total_seconds()):
            if hold := self._scheduler.held(site_url):
                raise WatchError(f"{_until(hold)}까지 이 예약처에 묻지 않습니다. {hold.reason}")
            try:
                return await self._execute(source.products)
            except AccessRestrictedError as error:
                with self._database.connect() as db:
                    blocked = self._block(db, site_url, error)
                self._after_block(blocked)
                raise

    async def open_booking(self, provider: str, url: str) -> None:
        """예약 페이지를 사용자가 평소 쓰는 브라우저로 연다."""
        adapter = self._registry.get(provider)
        if not self._enabled(provider, Capability.OPEN_PAGE):
            raise PolicyViolationError(
                f"{adapter.display_name}의 '{Capability.OPEN_PAGE.label}' 기능이 꺼져 있습니다."
            )
        if not adapter.accepts_url(url):
            raise PolicyViolationError(f"{adapter.display_name}의 주소가 아니어서 열지 않았습니다.")
        if not await asyncio.to_thread(self._open_external, url):
            raise WatchError("기본 브라우저를 열지 못했습니다.")

    def alert_done(self, channel: ChannelId, alert_id: str, problem: str) -> None:
        """화면이 알림을 보여 준 결과. problem이 비어 있으면 잘 알린 것이다."""
        self._local[channel].answer(alert_id, problem)

    # 조회 ------------------------------------------------------------------

    def _plan(self) -> Agenda:
        """감시 중인 작업들이 원하는 조회. 볼 것이 없어졌거나 허용되지 않는 작업은 여기서 멈춘다."""
        now = self._clock.now()
        lookups: dict[SlotQuery, Lookup] = {}
        moments: list[dt.datetime] = []
        for task in self._active():
            wants = task.preference
            if reason := task.over_reason(now):
                self._switch([task], WatchStatus.FINISHED, reason)
                continue
            if reason := self._refusal(wants.provider, wants.site_url):
                self._switch([task], WatchStatus.PAUSED, reason)
                continue
            moments += [at for at in (task.starts_at, task.ends_at) if at and at > now]
            if task.starts_at in moments:
                continue
            source = self._registry.get(wants.provider).availability_source(wants.site_url)
            interval = max(task.interval_seconds, source.min_interval.total_seconds())
            gap = source.request_gap.total_seconds()
            for query, rank in wants.queries(now).items():
                other = lookups.get(query, Lookup(interval, rank, gap))
                lookups[query] = Lookup(min(interval, other.interval), min(rank, other.rank), gap)
        self._failing &= lookups.keys()
        self._down &= {query.site_url for query in self._failing}
        waits = [(moment - now).total_seconds() for moment in moments]
        return Agenda(lookups, min(waits, default=math.inf))

    async def _ask(self, query: SlotQuery) -> None:
        """조회 하나를 하고 결과를 처리한다."""
        try:
            if query not in self._plan().lookups:
                return  # 차례를 기다리는 사이 필요 없어졌다.
            adapter = self._registry.get(self._on(query.site_url)[0].preference.provider)
            source = adapter.availability_source(query.site_url)
            with self._database.connect() as db:
                self._watches.save_query(db, query, self._scheduler.begin(query))
            logger.debug("회차를 조회합니다: %s", query)
            try:
                reading = await self._execute(source.read, query)
                if reading.slots and not any(_is_certain(slot.status) for slot in reading.slots):
                    # 예약처의 표현이 바뀐 것이다. 성공으로 치면 사용자는 취소표가 없다고 여긴다.
                    raise AvailabilityReadError("회차의 상태를 하나도 알아보지 못했습니다.")
            except (AccessRestrictedError, AvailabilityReadError) as error:
                if self._on(query.site_url) or not adapter.is_local:
                    self._on_failed(query, error)
            else:
                self._on_answered(query, reading)
        except Exception as error:
            now = self._clock.now()
            self._on_trouble(
                error, [t for t in self._active() if query in t.preference.queries(now)]
            )

    async def _in_pool(self, function: Callable[..., Any], *args: Any) -> Any:
        return await asyncio.get_running_loop().run_in_executor(self._pool, function, *args)

    def _on_answered(self, query: SlotQuery, reading: SlotReading) -> None:
        tasks = self._on(query.site_url)
        if not tasks:
            return  # 묻는 사이 작업이 모두 지워졌다.
        now = self._clock.now()
        self._failing.discard(query)
        self._down.discard(query.site_url)
        with self._database.connect() as db:
            self._watches.save_query(db, query, self._scheduler.finish(query))
            states = self._update_states(db, query, reading, now)
            rows = self._leftovers(db, query, states, now)
            for task in tasks:
                if task.is_running(now) and query in task.preference.queries(now):
                    rows += self._match(db, task, query, now)
        self._dispatcher.send(rows)
        self._announce(tasks)

    def _on_failed(
        self, query: SlotQuery, error: AccessRestrictedError | AvailabilityReadError
    ) -> None:
        site_url = query.site_url
        restricted = isinstance(error, AccessRestrictedError)
        tasks = self._on(site_url)
        logger.info("회차를 확인하지 못했습니다(%s): %s", query, error)
        blocked: list[WatchTask] = []
        with self._database.connect() as db:
            if tasks:
                record = self._scheduler.finish(query, str(error))
                self._watches.save_query(db, query, record)
                self._update_states(db, query, None, self._clock.now())
                if record.failures == 1 and not restricted:
                    detail = f"{short_day(query.date)} · {error}"
                    self._record(db, WatchEventKind.ERROR, self._title(query), detail)
            # 작업이 모두 지워졌어도, 새로 만들면 기다리라는 시간은 지켜야 한다.
            if restricted:
                blocked = self._block(db, site_url, error)
            elif error.retry_after:
                hold = self._scheduler.hold(site_url, error.retry_after, str(error))
                self._watches.save_hold(db, site_url, hold)
        if restricted:
            self._after_block(blocked)
        elif (error.retry_after or 0) >= HOLD:
            self._warn_of_failure(site_url, f"{error} {_until(hold)}까지 기다립니다.")
        else:
            self._warn_if_failing(query)
        self._announce(tasks)

    # 응답 하나를 저장하는 일 ------------------------------------------------------

    def _update_states(
        self,
        db: sqlite3.Connection,
        query: SlotQuery,
        reading: SlotReading | None,
        now: dt.datetime,
    ) -> dict[SlotKey, SlotState]:
        states, changes = compare(self._events.states(db, [query]), query, reading, now)
        self._events.save_states(db, states)
        for change in changes:
            if not any(
                t.preference.rank_of(change.slot) is not None for t in self._on(query.site_url)
            ):
                continue  # 사용자가 바라지 않은 회차까지 남기면 이력을 읽기 어렵다.
            before = f"{change.before.label} → " if change.before else ""
            when = f"{short_day(query.date)} {clock_text(change.slot.time)}"
            detail = f"{when} · {before}{change.after.label}"
            title = self._title(query)
            self._record(db, change.kind, title, detail, slot=str(change.slot))
            logger.info("%s: %s %s", change.kind.label, title, detail)
        return states

    def _leftovers(
        self,
        db: sqlite3.Connection,
        query: SlotQuery,
        states: Mapping[SlotKey, SlotState],
        now: dt.datetime,
    ) -> list[AlertRow]:
        """전에 보내지 못한 알림 가운데 이번 응답으로 확인된 것. 이미 닫힌 회차의 것은 버린다."""
        ready, gone = [], []
        for row in self._events.unsent(db):
            state = states.get(row.slot)
            if row.slot.starts_at <= now:
                gone.append(row.id)
            elif row.slot.query != query:
                continue
            elif state is None or not state.is_open or state.opening != row.opening:
                gone.append(row.id)
            elif not state.misses and self._is_running(row.task_id):
                ready.append(row)
        self._events.skip(db, gone, now)
        return ready

    def _match(
        self, db: sqlite3.Connection, task: WatchTask, query: SlotQuery, now: dt.datetime
    ) -> list[AlertRow]:
        """이 작업이 새로 알릴 회차를 골라 저장한다. 보내기 전에 저장해야 꺼져도 잃지 않는다."""
        wants = task.preference
        states = self._events.states(db, wants.queries(now))
        rows = [*self._events.alert_rows(db, task), *self._dispatcher.carrying(task)]
        told = {r.slot for r in rows if r.slot in states and r.opening == states[r.slot].opening}
        source = self._registry.get(wants.provider).availability_source(wants.site_url)
        alert_id = uuid4().hex
        fresh = []
        for match in choose(wants, states, told, query, now):
            state = states[match.slot]
            content = AlertContent(
                provider=wants.provider,
                provider_name=self._registry.name_of(wants.provider),
                product=wants.priorities[match.rank].product.title,
                rank=match.rank,
                from_sold_out=state.opened_from is AvailabilityStatus.SOLD_OUT,
                url=source.booking_url(query),
            )
            fresh += [
                AlertRow(
                    alert_id, channel, content, now, task.id, task.run, match.slot, state.opening
                )
                for channel in self._channels_of([task])
            ]
        self._events.add_rows(db, fresh)
        return fresh

    def _block(
        self, db: sqlite3.Connection, site_url: str, error: AccessRestrictedError
    ) -> list[WatchTask]:
        """예약처가 막았으므로 그곳의 감시를 모두 멈춘다."""
        seconds = max(error.retry_after or 0, HOLD)
        hold = self._scheduler.hold(site_url, seconds, str(error))
        self._watches.save_hold(db, site_url, hold)
        reason = f"예약처가 접근을 막았습니다. {error} {_until(hold)}부터 다시 물을 수 있습니다."
        hit = [task for task in self._active() if task.preference.site_url == site_url]
        return [self._change(db, task, WatchStatus.BLOCKED, reason) for task in hit]

    # 문제 -------------------------------------------------------------------

    def _after_block(self, blocked: Sequence[WatchTask]) -> None:
        self._keep(blocked)
        if blocked:
            self._warn(blocked, "취소표 감시를 멈췄습니다", blocked[0].reason)

    def _warn_if_failing(self, query: SlotQuery) -> None:
        """조회가 거듭 실패하면 알린다. 예약처가 통째로 답하지 않는 동안에는 한 번만 알린다.

        없어진 날짜처럼 영영 실패하는 조회가 하나 있어도, 그 뒤에 생긴 문제는 알려야 한다.
        """
        failures, site_url = self._scheduler.failures(query), query.site_url
        if failures < FAILURES_TO_WARN or query not in self._plan().lookups:
            return
        if query in self._failing:
            return
        self._failing.add(query)
        if site_url in self._down:
            return
        self._down.add(site_url)
        self._warn_of_failure(
            site_url,
            f"{self._product(query)} {short_day(query.date)} 조회가 {failures}번 잇따라 "
            f"실패했습니다. {self._scheduler.problem(query)} 간격을 늘려 계속 확인합니다.",
        )

    def _warn_of_failure(self, site_url: str, text: str) -> None:
        """감시는 이어지지만 취소표를 놓칠 수 있다. 그 예약처를 감시하는 작업에 모두 알린다."""
        now = self._clock.now()
        tasks = [task for task in self._on(site_url) if task.is_running(now)]
        self._warn(tasks, "취소표를 확인하지 못하고 있습니다", text)

    def _unsaid(
        self, db: sqlite3.Connection, tasks: Iterable[WatchTask], now: dt.datetime
    ) -> list[AlertRow]:
        """꺼지기 전에 알리지 못한 문제 가운데 아직 그대로인 것. 나머지는 버린다.

        멈춘 감시는 앱을 다시 켜도 멈춰 있다. 거듭 실패하던 조회는 또 실패할 때 새로 알린다.
        """
        reasons = [task.reason for task in tasks if task.reason]
        rows = self._events.unsent_problems(db)
        still = [row for row in rows if any(row.content.text.endswith(r) for r in reasons)]
        self._events.skip(db, [row.id for row in rows if row not in still], now)
        return still

    def _on_error(self, error: Exception) -> None:
        self._on_trouble(error, self._active())

    def _on_send_error(self, error: Exception, task_id: str) -> None:
        self._on_trouble(error, [task for task in self._active() if task.id == task_id])

    def _on_trouble(self, error: Exception, tasks: Sequence[WatchTask]) -> None:
        """예상하지 못한 오류. 감시가 멈춘 것을 모르면 사용자는 취소표가 없다고 여긴다."""
        logger.error("감시하다가 예상하지 못한 오류가 났습니다.", exc_info=error)
        reason = "감시하다가 오류가 나서 멈췄습니다. 실행 로그를 확인해 주세요."
        try:
            self._switch(tasks, WatchStatus.PAUSED, reason, WatchEventKind.ERROR)
        except sqlite3.Error:
            logger.exception("멈춘 상태를 저장하지 못했습니다.")
            update = {"status": WatchStatus.PAUSED, "reason": reason}
            self._keep([task.model_copy(update=update) for task in tasks])
        if tasks:
            self._warn(tasks, "취소표 감시를 멈췄습니다", reason)

    def _on_gap(self, since: dt.datetime, until: dt.datetime) -> None:
        """PC가 절전에 들어갔던 동안에는 취소표가 나왔어도 알 수 없다."""
        detail = f"{moment_text(since)}부터 {moment_text(until)}까지 확인하지 못했습니다."
        logger.warning("감시가 비었습니다: %s", detail)
        with self._database.connect() as db:
            for task in self._active():
                if task.is_running(since):
                    self._record(db, WatchEventKind.GAP, self._name(task), detail, task_id=task.id)

    def _warn(self, tasks: Sequence[WatchTask], title: str, text: str) -> None:
        """관련된 작업이 고른 모든 채널로 한 통씩 알린다."""
        for provider in dict.fromkeys(task.preference.provider for task in tasks):
            related = [task for task in tasks if task.preference.provider == provider]
            name = self._registry.name_of(provider)
            self._dispatcher.report(
                provider, name, title, f"{name}: {text}", self._channels_of(related)
            )

    # 저장과 반영 --------------------------------------------------------------

    def _switch(
        self,
        tasks: Sequence[WatchTask],
        status: WatchStatus,
        reason: str = "",
        kind: WatchEventKind | None = None,
    ) -> None:
        if not tasks:
            return
        with self._database.connect() as db:
            tasks = [self._change(db, task, status, reason, kind) for task in tasks]
        self._keep(tasks)

    def _change(
        self,
        db: sqlite3.Connection,
        task: WatchTask,
        status: WatchStatus,
        reason: str = "",
        kind: WatchEventKind | None = None,
    ) -> WatchTask:
        """바뀐 상태를 저장하고 이력에 남긴다. 저장이 끝난 뒤에 _keep()으로 반영한다."""
        task = task.model_copy(update={"status": status, "reason": reason})
        self._watches.save_task(db, task)
        if status is WatchStatus.FINISHED:
            self._events.skip_task(db, task.id, self._clock.now())
        self._record(db, kind or _EVENTS[status], self._name(task), reason, task_id=task.id)
        return task

    def _keep(self, tasks: Iterable[WatchTask]) -> None:
        for task in tuple(tasks):
            self._tasks[task.id] = task
            if task.status is not WatchStatus.ACTIVE:
                self._dispatcher.hold_back(task.id)
            self._bus.publish(WatchChanged(task.id))
        self._scheduler.poke()

    def _erase(self, db: sqlite3.Connection, task: WatchTask, others: Iterable[WatchTask]) -> None:
        """작업을 지운다. 연습 사이트의 마지막 작업이면 그 주소의 기록도 지운다."""
        self._events.skip_task(db, task.id, self._clock.now())
        self._watches.delete_task(db, task.id)
        site_url = task.preference.site_url
        if self._is_local(task) and all(o.preference.site_url != site_url for o in others):
            self._events.delete_site(db, site_url)
            self._watches.delete_site(db, site_url)

    def _record(
        self,
        db: sqlite3.Connection,
        kind: WatchEventKind,
        title: str,
        detail: str,
        **about: str,
    ) -> None:
        event = AvailabilityEvent(
            at=self._clock.now(), kind=kind, title=title, detail=redact(detail), **about
        )
        self._events.add_events(db, [event])

    def _announce(self, tasks: Iterable[WatchTask]) -> None:
        for task in tasks:
            self._bus.publish(WatchChanged(task.id))

    # 찾기 -------------------------------------------------------------------

    def _get(self, task_id: str) -> WatchTask:
        if task_id not in self._tasks:
            raise WatchError("이미 지운 감시 작업입니다.")
        return self._tasks[task_id]

    def _active(self) -> list[WatchTask]:
        return [task for task in self._tasks.values() if task.status is WatchStatus.ACTIVE]

    def _on(self, site_url: str) -> list[WatchTask]:
        return [task for task in self._tasks.values() if task.preference.site_url == site_url]

    def _is_running(self, task_id: str) -> bool:
        task = self._tasks.get(task_id)
        return task is not None and task.is_running(self._clock.now())

    def _is_local(self, task: WatchTask) -> bool:
        provider = task.preference.provider
        return provider in self._registry and self._registry.get(provider).is_local

    def _enabled(self, provider: str, capability: Capability) -> bool:
        chosen = self._settings.provider(provider).capabilities
        return self._registry.get(provider).policy.is_enabled(capability, chosen)

    def _refusal(self, provider: str, site_url: str) -> str:
        return refusal(self._registry, self._settings, provider, site_url)

    def _channels_of(self, tasks: Iterable[WatchTask]) -> list[ChannelId]:
        """알릴 채널. 예약처의 '일정 알림'을 껐으면 앱 화면에만 알린다."""
        chosen = {
            channel
            for task in tasks
            for channel in task.channels
            if channel is ChannelId.APP or self._enabled(task.preference.provider, Capability.ALERT)
        }
        return [channel for channel in ChannelId if channel in chosen]

    def _name(self, task: WatchTask) -> str:
        return f"{self._registry.name_of(task.preference.provider)} · {task.title}"

    def _product(self, query: SlotQuery) -> str:
        """지점과 테마."""
        items = (item for task in self._on(query.site_url) for item in task.preference.priorities)
        titles = (item.product.title for item in items if item.product.id == query.product)
        return next(titles, query.product)

    def _title(self, query: SlotQuery) -> str:
        provider = self._on(query.site_url)[0].preference.provider
        return f"{self._registry.name_of(provider)} · {self._product(query)}"

    # 화면에 보여 줄 것 -----------------------------------------------------------

    def reports(self) -> tuple[WatchReport, ...]:
        agenda = self._plan()
        with self._database.connect() as db:
            return tuple(self._report(db, task, agenda) for task in self._tasks.values())

    def _report(self, db: sqlite3.Connection, task: WatchTask, agenda: Agenda) -> WatchReport:
        wants, now, timing = task.preference, self._clock.now(), self._scheduler
        days = {
            SlotQuery(wants.site_url, p.product.id, d) for p in wants.priorities for d in p.dates
        }
        states = self._events.states(db, sorted(days))
        source = None
        if wants.provider in self._registry:
            source = self._registry.get(wants.provider).availability_source(wants.site_url)
        slots = [
            WatchSlot(
                slot,
                wants.priorities[rank].product.title,
                rank,
                state,
                source.booking_url(slot.query) if source else "",
            )
            for slot, state in states.items()
            # '1순위만'이면 나머지는 조회하지 않아, 전에 읽은 상태가 지금 것처럼 보인다.
            if (rank := wants.rank_of(slot)) is not None and rank < len(wants.used)
        ]
        wanted = (
            [q for q in wants.queries(now) if q in agenda.lookups] if task.is_running(now) else []
        )
        answered = {q: timing.answered_at(q) for q in days}
        intervals = {q: timing.real_interval(q, agenda) for q in wanted}
        return WatchReport(
            task,
            self._registry.name_of(wants.provider),
            tuple(sorted(slots, key=lambda item: (item.rank, item.key))),
            last_checked=max(filter(None, answered.values()), default=None),
            next_check=min((timing.next_at(q, agenda.lookups[q]) for q in wanted), default=None),
            interval=max(intervals.values(), default=0.0),
            note=self._note(task, wanted, now),
            late=any(
                (now - answered[q]).total_seconds() > 2 * intervals[q]
                for q in wanted
                if answered[q]
            ),
            unmatched=tuple(
                rank
                for rank, item in enumerate(wants.used)
                if (left := item.dates_left(now))
                and all(answered[SlotQuery(wants.site_url, item.product.id, d)] for d in left)
                and not any(item.covers(slot) for slot in states)
            ),
        )

    def _note(self, task: WatchTask, wanted: Iterable[SlotQuery], now: dt.datetime) -> str:
        if task.status is not WatchStatus.ACTIVE:
            return task.reason
        if task.starts_at and task.starts_at > now:
            return f"{moment_text(task.starts_at)}에 감시를 시작합니다."
        if hold := self._scheduler.held(task.preference.site_url):
            return f"{_until(hold)}까지 기다립니다. {hold.reason}"
        worst = max(wanted, key=self._scheduler.failures, default=None)
        if worst is None or not self._scheduler.failures(worst):
            return ""
        count, problem = self._scheduler.failures(worst), self._scheduler.problem(worst)
        return f"{count}번 잇따라 확인하지 못했습니다. {problem}".strip()


def _until(hold: SiteHold) -> str:
    """기다리는 시각. 그 전에 다시 물을 수 있다고 읽히지 않게 분 단위로 올린다."""
    return moment_text(hold.retry_at.replace(second=0, microsecond=0) + dt.timedelta(minutes=1))
