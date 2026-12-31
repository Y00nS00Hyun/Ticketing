"""취소표 감시의 규칙을 무작위로 확인하는 도구.

World는 회차의 매진과 취소, 조회와 전송의 실패, 사용자의 조작, 앱의 종료를 아무 때나 일으킨다.
Judge는 앱의 규칙을 보지 않고, 예약처가 돌려준 값과 사용자가 받은 알림만으로 옳은지 판단한다.
"""

from __future__ import annotations

import asyncio
import collections
import datetime as dt
import random
import sqlite3
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field

from tests.watching import LoopClock, VirtualLoop
from ticket_assistant.adapters.base import AvailabilitySource
from ticket_assistant.adapters.generic import GenericAdapter
from ticket_assistant.adapters.registry import ProviderRegistry
from ticket_assistant.config.settings import AppSettings
from ticket_assistant.core.errors import (
    AccessRestrictedError,
    AvailabilityReadError,
    DeliveryError,
    WatchError,
)
from ticket_assistant.core.events import EventBus
from ticket_assistant.core.policy import (
    Capability,
    CapabilityDeclaration,
    PolicyStatus,
    ProviderPolicy,
)
from ticket_assistant.models import (
    KST,
    AlertMessage,
    AlertStatus,
    AvailabilityStatus,
    ChannelId,
    MatchMode,
    ReservationPreference,
    SlotAvailability,
    SlotKey,
    SlotPriority,
    SlotQuery,
    SlotReading,
    WatchProduct,
    WatchStatus,
    WatchTask,
)
from ticket_assistant.repositories import AlertRow, EventRepository
from ticket_assistant.services.availability_watcher import AvailabilityWatcher
from ticket_assistant.services.notification_dispatcher import NotificationChannel
from ticket_assistant.services.repository import SCHEMA_VERSION, Repository

OPEN, SHUT = AvailabilityStatus.AVAILABLE, AvailabilityStatus.SOLD_OUT
ODD = AvailabilityStatus.UNKNOWN
"""목록에는 있지만 앱이 알아보지 못하는 상태"""
STRICT, BEST, FIRST, ALL = MatchMode
ACTIVE, PAUSED = WatchStatus.ACTIVE, WatchStatus.PAUSED
BLOCKED, FINISHED = WatchStatus.BLOCKED, WatchStatus.FINISHED
MIDNIGHT = dt.datetime(2027, 1, 20, tzinfo=KST)
GAP, HOLD, LONGEST = 2.0, 1800.0, 1800.0
TRIES = 3
"""바깥 채널로 보내 보는 횟수"""
PATIENCE = 10.0
"""HTTP 요청이 응답을 기다리는 시간. 절전에 들어가면 깨어난 뒤에 실패한다."""
SLACK = 1e-3


def seconds(moment: dt.datetime) -> float:
    return (moment - MIDNIGHT).total_seconds()


class MemoryDatabase(Repository):
    """파일 대신 메모리에 두는 저장소. 앱을 껐다 켜도 같은 것을 다시 쓴다."""

    def __init__(self) -> None:
        self._db = sqlite3.connect(":memory:")
        self._using = False
        self._migrate()
        assert self._db.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        assert not self._using, "저장하는 중에 연결을 하나 더 열면 실제로는 서로를 기다린다"
        self._using = True
        try:
            with self._db:
                yield self._db
        finally:
            self._using = False

    def delete_backups(self, older_than: dt.datetime | None = None) -> None:
        pass


class Judge:
    def __init__(self) -> None:
        self.bad: list[tuple] = []
        self.seen: dict[SlotKey, list] = {}
        """회차 -> [열림 수, 마지막으로 확실한 상태, 그 시각, 뒤따르는 모름, 잇따라 사라진 수]"""
        self.chosen: dict[tuple, set] = collections.defaultdict(set)
        """(작업, run) -> {(회차, 몇 번째 열림)}"""
        self.alerts: dict[str, tuple] = {}
        """알림 -> (작업, run)"""
        self.got: collections.Counter = collections.Counter()
        """(작업, run, 회차, 열림, 채널) -> 받은 횟수"""
        self.unrecorded: collections.Counter = collections.Counter()
        """받았지만 앱이 적기 전에 꺼진 횟수"""
        self.cancelled: set[tuple] = set()
        """사용자가 고쳐서 없던 일이 된 (작업, run, 회차, 열림)"""
        self.promised: dict[tuple, tuple] = {}
        """(작업, run, 회차, 열림) -> 고를 때의 채널"""
        self.tried: collections.Counter = collections.Counter()
        self.asks: dict[SlotQuery, float] = {}
        self.ask_count: collections.Counter = collections.Counter()
        self.failures: collections.Counter = collections.Counter()
        self.held: dict[str, float] = {}
        """예약처 -> 이 시각까지 묻지 말 것"""
        self.banned: dict[str, bool] = {}
        """막힌 뒤로 사용자가 다시 시작하지 않은 예약처"""
        self.answered: dict[str, float] = {}
        """예약처가 마지막으로 제대로 답한 시각"""
        self.warned_at = -1.0
        """마지막으로 문제 알림을 받은 시각"""

    def fail(self, what: str, *detail) -> None:
        self.bad.append((what, *map(str, detail)))

    # 읽은 값 -----------------------------------------------------------------

    def read(self, query: SlotQuery, reading: dict[SlotKey, AvailabilityStatus] | None, at: float):
        """reading이 None이면 조회에 실패했다."""
        if reading is None:
            self.failures[query] += 1
        else:
            self.failures[query] = 0
            self.answered[query.site_url] = at
        for slot in {s for s in self.seen if s.query == query} | set(reading or ()):
            log = self.seen.setdefault(slot, [0, None, None, 0, 0])
            status = None if reading is None else reading.get(slot)
            if reading is not None:
                log[4] = log[4] + 1 if status is None else 0
            if status is None and log[4] >= 2 and reading is not None:
                status = SHUT
            if status not in (OPEN, SHUT):
                log[3] += 1
                continue
            log[0] += status == OPEN and log[1] != OPEN
            log[1:4] = status, at, 0

    def opening(self, slot: SlotKey) -> list:
        """[몇 번째 열림, 마지막으로 확실한 상태, 그 시각, 뒤따르는 모름의 수]"""
        return self.seen.get(slot, [0, None, None, 0, 0])[:4]

    # 바라는 것 ----------------------------------------------------------------

    @staticmethod
    def rank(task: WatchTask, slot: SlotKey) -> int | None:
        if slot.query.site_url != task.preference.site_url:
            return None
        for rank, item in enumerate(task.preference.priorities):
            same = item.product.id == slot.query.product and slot.query.date in item.dates
            if same and item.start <= slot.time <= (item.end or item.start):
                return rank
        return None

    @staticmethod
    def wants(task: WatchTask, query: SlotQuery, at: float) -> bool:
        items = task.preference.priorities
        if task.preference.mode is STRICT:
            items = items[:1]
        return task.preference.site_url == query.site_url and any(
            item.product.id == query.product
            and query.date in item.dates
            and seconds(dt.datetime.combine(query.date, item.end or item.start, KST)) > at
            for item in items
        )

    @staticmethod
    def running(task: WatchTask, at: float) -> bool:
        started = task.starts_at is None or seconds(task.starts_at) <= at + SLACK
        ended = task.ends_at is not None and seconds(task.ends_at) <= at - SLACK
        return task.status is ACTIVE and started and not ended

    # 앱이 한 일 ----------------------------------------------------------------

    def asked(self, query: SlotQuery, tasks: Iterable[WatchTask], at: float) -> None:
        users = [t for t in tasks if self.running(t, at) and self.wants(t, query, at)]
        if not users:
            self.fail("아무도 바라지 않는 조회를 함", query)
            return
        site = query.site_url
        if self.held.get(site, -1) > at + SLACK:
            self.fail("기다리라는 시간 안에 물음", query)
        if self.banned.get(site):
            self.fail("막힌 뒤 사용자가 시작하지 않았는데 물음", query)
        if query in self.asks:
            least = min(task.interval_seconds for task in users)
            need = max(least, min(least * 2 ** self.failures[query], LONGEST))
            if at - self.asks[query] < need - SLACK:
                self.fail("정한 간격보다 자주 물음", query, at - self.asks[query], need)
        self.asks[query] = at
        self.ask_count[query] += 1

    def chose(self, task: WatchTask, alert_id: str, slots: set[SlotKey], channels, at: float):
        run = task.id, task.run
        if not self.running(task, at):
            self.fail("감시 중이 아닌 작업에서 고름", task.id)
        held = []
        for slot in self.seen:
            rank = self.rank(task, slot)
            count, last, _, blind = self.opening(slot)
            if slot in slots or rank is None or seconds(slot.starts_at) <= at or last != OPEN:
                continue
            if blind < 3 and self.told(run, slot, count):
                held.append(rank)
        ranks = [self.rank(task, slot) for slot in slots]
        if None in ranks:
            self.fail("목록에 없는 회차를 고름", task.id)
            return
        mode = task.preference.mode
        if mode is FIRST and held:
            self.fail("FIRST가 필요 없는 알림을 냄", task.id)
        if mode is BEST and (len(set(ranks)) > 1 or (held and min(held) <= min(ranks))):
            self.fail("BEST가 필요 없는 알림을 냄", task.id)
        if mode is STRICT and any(ranks):
            self.fail("STRICT가 1순위가 아닌 회차를 고름", task.id)
        self.alerts[alert_id] = run
        for slot in slots:
            count, last, _, blind = self.opening(slot)
            if last != OPEN or blind or seconds(slot.starts_at) <= at:
                self.fail("열려 있다고 확인하지 않은 회차를 고름", slot)
            if (slot, count) in self.chosen[run] and (*run, slot, count) not in self.cancelled:
                self.fail("같은 열림을 두 번 고름", slot)
            self.chosen[run].add((slot, count))
            self.cancelled.discard((*run, slot, count))
            self.promised[(*run, slot, count)] = tuple(channels)

    def delivered(self, message: AlertMessage, channel: ChannelId, task: WatchTask, at: float):
        """바깥 채널은 보내기 시작한 때, 앱 화면은 보인 때에 부른다."""
        run = self.alerts.get(message.alert_id)
        if run is None:
            self.fail("고른 적이 없는 알림을 보냄", message.title)
            return
        shown = channel is ChannelId.APP
        for slot in self.slots(message):
            count, last, when, blind = self.opening(slot)
            key = (*run, slot, count, channel)
            if self.got[key] > self.unrecorded[key]:
                self.fail("같은 열림을 두 번 보냄", key)
            self.got[key] += 1
            if shown:
                continue  # 이미 보여 주기 시작한 것이라, 그사이 달라진 것은 따지지 않는다.
            if run != (task.id, task.run):
                self.fail("지난 감시의 알림을 보냄", slot)
            if blind:
                self.fail("마지막 조회에서 확인하지 못한 회차를 보냄", slot)
            if not self.running(task, at):
                self.fail("감시 중이 아닌데 보냄", slot)
            rank = self.rank(task, slot)
            if rank is None or (task.preference.mode is STRICT and rank):
                self.fail("지금 조건에 맞지 않는 회차를 보냄", slot)
            if seconds(slot.starts_at) <= at:
                self.fail("이미 시작한 회차를 보냄", slot)
            if last != OPEN:
                self.fail("닫힌 회차를 보냄", slot)
            elif at - when > 60:
                self.fail("오래전에 확인한 회차를 보냄", slot, at - when)

    def cut_off(self, message: AlertMessage, channel: ChannelId) -> None:
        """받았지만 앱이 적기 전에 꺼졌다. 한 번 더 받을 수 있다."""
        for slot in self.slots(message):
            count = self.opening(slot)[0]
            self.unrecorded[(*self.alerts[message.alert_id], slot, count, channel)] += 1

    def missed(self, message: AlertMessage, channel: ChannelId) -> None:
        for slot in self.slots(message):
            count = self.opening(slot)[0]
            self.tried[(*self.alerts[message.alert_id], slot, count, channel)] += 1

    @staticmethod
    def slots(message: AlertMessage) -> list[SlotKey]:
        return [SlotKey(SlotQuery.parse(message.url), slot.time) for slot in message.slots]

    # 사용자의 조작 --------------------------------------------------------------

    def forget(self, task: WatchTask) -> None:
        """고치거나 끝낸 뒤에는 아직 보내지 않은 채널로 꼭 가지 않아도 된다."""
        run = task.id, task.run
        self.promised = {k: v for k, v in self.promised.items() if k[0] != task.id}
        self.cancelled |= {(*run, slot, count) for slot, count in self.chosen[run]}

    def told(self, run: tuple, slot: SlotKey, count: int) -> bool:
        """앱이 알린 열림. 고쳐서 없던 일이 됐으면 받은 기록이 있어야 한다."""
        if (slot, count) not in self.chosen[run]:
            return False
        if (*run, slot, count) not in self.cancelled:
            return True
        keys = [(*run, slot, count, channel) for channel in ChannelId]
        return any(self.got[key] > self.unrecorded[key] for key in keys)

    # 마지막 확인 ---------------------------------------------------------------

    def settled(self, tasks, truth, rows: Callable[[WatchTask], list[AlertRow]], at: float) -> None:
        """한동안 아무 일도 없었으므로, 알려야 할 것은 모두 알렸어야 한다."""
        for task in tasks:
            if not self.running(task, at):
                continue
            run, mode = (task.id, task.run), task.preference.mode
            ranks = {
                slot: rank
                for slot, status in truth.items()
                if status == OPEN
                and seconds(slot.starts_at) > at
                and (rank := self.rank(task, slot)) is not None
            }
            told = {slot for slot in ranks if self.told(run, slot, self.opening(slot)[0])}
            best = min(ranks.values(), default=None)
            kept = {
                ALL: told == set(ranks),
                STRICT: all(slot in told for slot, rank in ranks.items() if rank == 0),
                FIRST: not ranks or bool(told),
                BEST: not ranks or best in {ranks[slot] for slot in told},
            }[mode]
            if not kept:
                self.fail(f"{mode}의 약속을 지키지 않음", task.id)
            for (*owner, slot, count), channels in self.promised.items():
                if tuple(owner) != run or slot not in ranks or self.opening(slot)[0] != count:
                    continue
                for channel in channels:
                    key = (*run, slot, count, channel)
                    if not self.got[key] and self.tried[key] < TRIES:
                        self.fail("고른 채널로 끝내 보내지 않음", key)
            saved = collections.defaultdict(list)
            for row in rows(task):
                saved[row.slot, row.opening].append(row.status)
            for slot in told:
                count = self.opening(slot)[0]
                statuses = saved[slot, count]
                if AlertStatus.PENDING in statuses:
                    self.fail("끝내 보내지 않은 알림이 남음", slot)
                got = any(self.got[(*run, slot, count, channel)] for channel in ChannelId)
                if not got and AlertStatus.FAILED not in statuses:
                    self.fail("고르고도 사용자가 받지 못함", slot)

    def came_around(self, tasks, at: float) -> None:
        """바라는 조회는 모두 차례가 돌아와야 한다."""
        intervals: dict[SlotQuery, float] = {}
        for task in tasks:
            site, items = task.preference.site_url, task.preference.priorities
            queries = {
                SlotQuery(site, item.product.id, day) for item in items for day in item.dates
            }
            for query in queries:
                if self.running(task, at) and self.wants(task, query, at):
                    known = intervals.get(query, LONGEST)
                    intervals[query] = min(known, task.interval_seconds)
        for query, interval in intervals.items():
            count = sum(other.site_url == query.site_url for other in intervals)
            longest = max(interval, count * (GAP + 1)) * 2 + 30
            if at - self.asks.get(query, -LONGEST) > longest:
                self.fail("차례가 돌아오지 않는 조회가 있음", query, self.ask_count[query])


class _Source(AvailabilitySource):
    min_interval = dt.timedelta(seconds=1)
    request_gap = dt.timedelta(seconds=GAP)

    def products(self):
        return ()

    def read(self, query: SlotQuery) -> SlotReading:
        raise NotImplementedError("World.lookup()이 대신한다")

    def booking_url(self, query: SlotQuery) -> str:
        return str(query)


class _Adapter(GenericAdapter):
    id = "world"
    display_name = "무작위 예약처"
    policy = ProviderPolicy.of(
        CapabilityDeclaration(
            capability, PolicyStatus.ALLOWED, "시험", "https://example.com", dt.date(2026, 12, 30)
        )
        for capability in (Capability.OPEN_PAGE, Capability.ALERT, Capability.WATCH_AVAILABILITY)
    )

    def availability_source(self, site_url: str) -> AvailabilitySource:
        return _Source()


class _Channel(NotificationChannel):
    def __init__(self, channel: ChannelId, world: World) -> None:
        self.id = channel
        self.retries = channel is not ChannelId.APP
        self._world = world

    async def deliver(self, message: AlertMessage) -> None:
        await self._world.deliver(self, message)


@dataclass
class World:
    """한 번의 무작위 흐름. seed가 같으면 언제나 똑같이 흘러간다."""

    seed: int
    judge: Judge = field(default_factory=Judge)
    counts: collections.Counter = field(default_factory=collections.Counter)

    def __post_init__(self) -> None:
        self.rng = random.Random(self.seed)
        self.database = MemoryDatabase()
        self.tasks: dict[str, WatchTask] = {}
        """사용자가 아는 작업. 상태는 앱과 따로 적어 두고 서로 맞는지 본다."""
        self.app: AvailabilityWatcher | None = None
        self.calm = False
        self.crowded = self.seed % 25 == 7
        rng = self.rng
        self.trouble = rng.choice((0, 0.05, 0.3))
        self.blocks = rng.choice((0, 0, 0, 0.02))
        self.murky = rng.choice((0.06, 0.06, 0.2, 0.5))
        self.asks_wait = rng.choice((0, 0.3, 1))
        self.waits = rng.choice(((1.0, 45.0, 400.0), (1.0, 45.0, 400.0, 5000.0)))
        """예약처가 기다리라고 하는 시간"""
        self.sends_take = rng.choice((4, 4, 4, 90))
        self.rests = rng.choice(((None,), (None,), (None, 45.0, 400.0)))
        """보내지 못했을 때 채널이 기다리라고 하는 시간"""
        self.failing = {c: rng.choice((0, 0.3, 0.6, 0.9)) for c in ChannelId}
        self.failing[ChannelId.APP] = 0
        self._build()

    # 처음 모습 ----------------------------------------------------------------

    def _build(self) -> None:
        rng = self.rng
        self.sites = ["http://a", "http://b"][: 1 if self.crowded or rng.random() < 0.7 else 2]
        base = rng.choice((0, 1500))
        slots: list[SlotKey] = []
        for site in self.sites:
            products = "tuv" if self.crowded else "tu"[: rng.randint(1, 2)]
            for product in products:
                for day in range(rng.randint(8, 14) if self.crowded else rng.randint(1, 3)):
                    first = 1 if self.crowded else 0
                    query = SlotQuery(site, product, MIDNIGHT.date() + dt.timedelta(first + day))
                    for step in rng.sample(range(24), 2 if self.crowded else rng.randint(1, 4)):
                        at = MIDNIGHT + dt.timedelta(seconds=base + step * 400)
                        slots.append(SlotKey(query, at.time()))
        self.truth = {slot: rng.choice((OPEN, SHUT)) for slot in slots}
        self.by_query = collections.defaultdict(list)
        for slot in slots:
            self.by_query[slot.query].append(slot)
        self.end = 600.0 if self.crowded else rng.uniform(1200, 7200)
        self.first_tasks = []
        for number in range(1 if self.crowded else rng.randint(1, 3)):
            starts = rng.choice((0, 0, rng.uniform(100, 900)))
            ends = rng.uniform(1000, self.end) if rng.random() < 0.1 else 0
            task = WatchTask(
                id=f"k{number}",
                preference=self._wish(rng.choice(self.sites)),
                interval_seconds=60 if self.crowded else rng.choice((60, 60, 90, 300)),
                starts_at=MIDNIGHT + dt.timedelta(seconds=starts) if starts else None,
                ends_at=MIDNIGHT + dt.timedelta(seconds=ends) if ends else None,
                channels=self._some_channels(),
            )
            self.first_tasks.append(task)

    def _wish(self, site: str) -> ReservationPreference:
        rng = self.rng
        mine = [slot for slot in self.truth if slot.query.site_url == site]
        items = []
        for _ in range(6 if self.crowded else rng.randint(1, 4)):
            slot = rng.choice(mine)
            days = sorted({s.query.date for s in mine if s.query.product == slot.query.product})
            start, end = slot.time, None
            if rng.random() < 0.4:
                start, end = sorted((slot.time, rng.choice(mine).time))
            items.append(
                SlotPriority(
                    product=WatchProduct(id=slot.query.product, name=slot.query.product),
                    dates=(slot.query.date, *rng.sample(days, rng.randint(0, len(days)))),
                    start=start,
                    end=end,
                )
            )
        modes = (BEST, FIRST, ALL) if self.crowded else tuple(MatchMode)
        return ReservationPreference(
            provider=_Adapter.id, site_url=site, mode=rng.choice(modes), priorities=tuple(items)
        )

    def _some_channels(self) -> tuple[ChannelId, ...]:
        others = [channel for channel in ChannelId if channel is not ChannelId.APP]
        return tuple(self.rng.sample(others, self.rng.randint(0, len(others))))

    # 흘러가기 -----------------------------------------------------------------

    @property
    def now(self) -> float:
        return seconds(self.clock.now())

    async def play(self) -> Judge:
        self.clock = LoopClock(MIDNIGHT)
        self._open()
        for task in self.first_tasks:
            self.app.save(task)
            self.tasks[task.id] = task
        for task_id in self.tasks:
            self._user("start", task_id)
        self._plan_events()
        await asyncio.sleep(self.end - self.now)
        if self.app is None:
            await self._restarting
        await self._calm_down()
        self._compare_status()
        tasks = self.tasks.values()
        self.judge.settled(tasks, self.truth, self._rows, self.now)
        self.judge.came_around(tasks, self.now)
        await self.app.shutdown()
        return self.judge

    def _plan_events(self) -> None:
        rng = self.rng
        for _ in range(int(self.end / rng.choice((40, 90, 200)))):
            self._at(rng.uniform(0, self.end), self._flip, rng.choice(list(self.truth)))
        if self.crowded:
            return
        for _ in range(rng.randint(0, 10)):
            at, task_id = rng.uniform(0, self.end), rng.choice(list(self.tasks))
            kind = rng.choice((*["edit", "pause"] * 2, *["start"] * 3, "finish"))
            self._at(at, self._user, kind, task_id)
            if kind in ("pause", "finish") and rng.random() < 0.7:
                self._at(at + rng.choice((3, 40, 2000)), self._user, "start", task_id)
        for _ in range(rng.choice((0, 0, 1, 2))):
            self._at(rng.uniform(0, self.end), self._crash, rng.choice((5, 100, 4000)))
        for _ in range(rng.choice((0, 0, 1, 2))):
            self._at(rng.uniform(0, self.end), self._doze, rng.choice((30, 300, 3000)))

    def _at(self, at: float, function: Callable, *args) -> None:
        loop = asyncio.get_running_loop()
        loop.call_later(max(at - self.now, 0), function, *args)

    async def _calm_down(self) -> None:
        """매진과 오류를 멈추고 모든 작업을 켠 채 충분히 돌린다. 앱을 다시 켜며 기다리던 것을 지운다."""
        self.calm = True
        self.trouble = self.blocks = self.murky = 0
        self.sends_take = 4
        self.failing = dict.fromkeys(ChannelId, 0)
        await self.app.shutdown()
        with self.database.connect() as db:
            db.execute("DELETE FROM watch_sites")
            db.execute("UPDATE watch_queries SET failures = 0")
        self.judge.held.clear()
        self.judge.failures.clear()
        self._open()
        for task_id in self.tasks:
            self._user("start", task_id, calm=True)
        longest = max(task.interval_seconds for task in self.tasks.values())
        until = self.now + 6 * longest + 700
        # 회차가 시작하면 알릴 것이 달라지므로, 마지막 확인은 그 뒤로 두 바퀴가 지난 때에 한다.
        for start in sorted(seconds(slot.starts_at) for slot in self.truth):
            if until - 2 * longest - 100 < start <= until:
                until = start + 2 * longest + 100
        await asyncio.sleep(until - self.now)

    # 바깥세상 -----------------------------------------------------------------

    def _flip(self, slot: SlotKey) -> None:
        if not self.calm:
            self.truth[slot] = OPEN if self.truth[slot] == SHUT else SHUT

    def _doze(self, length: float) -> None:
        """PC가 절전에 들어갔다 깨어난다. 시계만 가고 앱은 멈춰 있다."""
        if not self.calm:
            self.counts["절전"] += 1
            asyncio.get_running_loop().skipping.now += length

    async def lookup(self, _: Callable, query: SlotQuery) -> SlotReading:
        """예약처가 답하기까지. 물은 때와 답이 온 때 사이에도 다른 일이 일어난다."""
        self._compare_status()
        self.judge.asked(query, self.tasks.values(), self.now)
        self.counts["조회"] += 1
        began, answer = self.now, self._answer(query)
        slow = isinstance(answer, AvailabilityReadError) and self.rng.random() < 0.5
        await asyncio.sleep(5.0 if slow else self.rng.uniform(0.05, 1))
        if self.now - began > PATIENCE:
            answer = AvailabilityReadError("응답이 제때 오지 않았습니다.")
        if isinstance(answer, Exception):
            self._refused(query, answer)
            raise answer
        unclear = answer and all(status is ODD for status in answer.values())
        if unclear:
            self._refused(query, AvailabilityReadError("하나도 알아보지 못함"))
        else:
            self.judge.read(query, answer, self.now)
        slots = (SlotAvailability(time=slot.time, status=answer[slot]) for slot in answer)
        return SlotReading(tuple(slots))

    def _answer(self, query: SlotQuery) -> dict[SlotKey, AvailabilityStatus] | Exception:
        rng, chance = self.rng, self.rng.random()
        if chance < self.blocks:
            return AccessRestrictedError("막음", rng.choice((None, 600.0, 7200.0)))
        if chance < self.blocks + self.trouble:
            wait = rng.choice(self.waits) if rng.random() < self.asks_wait else None
            return AvailabilityReadError("실패", wait)
        reading = {}
        for slot in self.by_query[query]:
            luck = rng.random()
            if luck >= self.murky:
                reading[slot] = self.truth[slot]
            elif luck >= self.murky / 2:
                reading[slot] = ODD
        return reading

    def _refused(
        self, query: SlotQuery, error: AccessRestrictedError | AvailabilityReadError
    ) -> None:
        """조회에 실패했다. 감시가 제대로 되지 않는 것을 사용자가 알아야 할 때인지도 본다."""
        site, judge, wait = query.site_url, self.judge, error.retry_after or 0
        watching = [t for t in self._on(site) if t.status is ACTIVE and not self._over(t)]
        judge.read(query, None, self.now)
        if isinstance(error, AccessRestrictedError):
            self.counts["접근 제한"] += 1
            wait = max(wait, HOLD)
            judge.banned[site] = True
            for task in watching:
                self._set(task, status=BLOCKED)
            if watching:
                self._expect_warning(self.now)
        else:
            watching = [task for task in watching if judge.running(task, self.now)]
            if watching and wait >= HOLD:
                self._expect_warning(self.now)
            elif judge.failures[query] == 3 and any(
                judge.wants(task, query, self.now) for task in watching
            ):
                self._expect_warning(judge.answered.get(site, 0.0))
        if wait:
            judge.held[site] = max(judge.held.get(site, 0), self.now + wait)

    def _expect_warning(self, since: float) -> None:
        """곧 문제 알림이 와야 한다. since 뒤로 이미 왔으면 다시 알리지 않아도 된다."""
        app = self.app

        def look() -> None:
            if self.app is app and self.judge.warned_at < since:
                self.judge.fail("감시가 제대로 되지 않는 것을 알리지 않음", self.now)

        self._at(self.now + 1, look)

    async def deliver(self, channel: _Channel, message: AlertMessage) -> None:
        rng, judge = self.rng, self.judge
        if message.is_problem:
            if channel.id is ChannelId.APP:
                self.counts["문제 알림"] += 1
                judge.warned_at = self.now
            await asyncio.sleep(0.1)
            return
        self.counts["전송"] += 1
        task = self.tasks[message.task_id]
        if channel.id is ChannelId.APP:
            await asyncio.sleep(rng.uniform(0.01, 0.5))
            judge.delivered(message, channel.id, self.tasks[message.task_id], self.now)
            return
        fine = rng.random() >= self.failing[channel.id]
        if fine:
            judge.delivered(message, channel.id, task, self.now)
        else:
            judge.missed(message, channel.id)
        try:
            await asyncio.sleep(rng.uniform(0.1, self.sends_take))
        except asyncio.CancelledError:
            if fine:
                judge.cut_off(message, channel.id)
            raise
        if not fine:
            raise DeliveryError("실패", rng.choice(self.rests))

    # 앱과 사용자 ----------------------------------------------------------------

    def _open(self) -> None:
        self.app = AvailabilityWatcher(
            ProviderRegistry([_Adapter()]),
            self.database,
            self.clock,
            EventBus(),
            AppSettings(),
            lambda url: True,
            channels=[_Channel(channel, self) for channel in ChannelId],
            execute=self.lookup,
        )
        save = self.app._events.add_rows

        def add_rows(db: sqlite3.Connection, rows: Iterable[AlertRow]) -> None:
            rows = list(rows)
            save(db, rows)
            self._on_rows([r for r in rows if r.slot and r.status is AlertStatus.PENDING])

        self.app._events.add_rows = add_rows
        self.app.launch()
        self.app.resume(True)

    def _on_rows(self, rows: list[AlertRow]) -> None:
        """앱이 알릴 회차를 골랐다."""
        if not rows:
            return
        self.counts["알림"] += 1
        task = self.tasks[rows[0].task_id]
        channels = {row.channel for row in rows}
        self.judge.chose(task, rows[0].alert_id, {row.slot for row in rows}, channels, self.now)
        if not self.calm and not self.crowded and self.rng.random() < 0.25:
            self._surprise(task.id)

    def _surprise(self, task_id: str) -> None:
        """알림을 보내는 동안이나 다시 보내려고 기다리는 동안 무슨 일이 일어난다."""
        rng = self.rng
        at = self.now + rng.uniform(0, rng.choice((0.5, 36)))
        later = at + rng.choice((1, 20, 400, 4000))
        match rng.choice(("crash", "crash-edit", "pause", "pause-edit", "finish", "edit")):
            case "crash":
                self._at(at, self._crash, rng.choice((1, 50, 5000)))
            case "crash-edit":
                self._at(at, self._crash, 5)
                self._at(at + 5.01, self._user, "edit", task_id)
            case "pause":
                self._at(at, self._user, "pause", task_id)
                self._at(later, self._user, "start", task_id)
            case "pause-edit":
                self._at(at, self._user, "pause", task_id)
                self._at(at + 0.5, self._user, "edit", task_id)
                self._at(later, self._user, "start", task_id)
            case "finish":
                self._at(at, self._user, "finish", task_id)
                self._at(later, self._user, "start", task_id)
            case "edit":
                self._at(at, self._user, "edit", task_id)

    def _crash(self, off: float) -> None:
        if self.calm or self.app is None:
            return
        app, self.app = self.app, None
        self.counts["꺼짐"] += 1

        async def restart() -> None:
            await app.shutdown()
            await asyncio.sleep(off)
            self._open()

        self._restarting = asyncio.create_task(restart())

    def _user(self, kind: str, task_id: str, *, calm: bool = False) -> None:
        if self.app is None or self.calm != calm:
            return
        self._compare_status()
        rng, task = self.rng, self.tasks[task_id]
        self.counts["조작"] += 1
        if kind == "edit":
            self.judge.forget(task)
            wants = task.preference
            changes = rng.choice(
                (
                    {"preference": self._wish(wants.site_url)},
                    {"preference": wants.model_copy(update={"mode": rng.choice(list(MatchMode))})},
                    {
                        "channels": WatchTask(
                            preference=wants, channels=self._some_channels()
                        ).channels
                    },
                )
            )
            task = self._set(task, **changes)
            # 화면은 오래된 상태를 들고 있을 수 있다. 앱은 자기 값을 써야 한다.
            stale = {"status": rng.choice(list(WatchStatus)), "run": 99, "reason": "?"}
            self.app.save(task.model_copy(update=stale))
        elif kind == "pause" and task.status is ACTIVE:
            self.app.pause(task_id)
            self._set(task, status=PAUSED)
        elif kind == "finish" and task.status is not FINISHED:
            self.judge.forget(task)
            self.app.finish(task_id)
            self._set(task, status=FINISHED)
        elif kind == "start" and task.status is not ACTIVE:
            if self._over(task):
                try:
                    self.app.start(task_id)
                except WatchError:
                    return
                self.judge.fail("더 볼 것이 없는 작업을 시작함", task_id)
            self.app.start(task_id)
            self.judge.banned[task.preference.site_url] = False
            self._set(task, status=ACTIVE, run=task.run + (task.status is FINISHED))

    # 견주기 ------------------------------------------------------------------

    def _on(self, site: str) -> list[WatchTask]:
        return [task for task in self.tasks.values() if task.preference.site_url == site]

    def _set(self, task: WatchTask, **changes) -> WatchTask:
        self.tasks[task.id] = task.model_copy(update=changes)
        return self.tasks[task.id]

    def _over(self, task: WatchTask) -> bool:
        """종료 시각이 됐거나, 앱이 볼 희망 시각이 모두 지났다."""
        wants, now = task.preference, self.now
        items = wants.priorities[:1] if wants.mode is STRICT else wants.priorities
        left = any(
            seconds(dt.datetime.combine(day, item.end or item.start, KST)) > now
            for item in items
            for day in item.dates
        )
        ended = task.ends_at is not None and seconds(task.ends_at) <= now
        return ended or not left

    def _compare_status(self) -> None:
        if self.app is None:
            return  # 막 꺼지고 있다.
        for task_id, task in self.tasks.items():
            real = self.app._tasks[task_id]
            if task.status is ACTIVE and real.status is FINISHED and self._over(task):
                task = self._set(task, status=FINISHED)
                self.judge.forget(task)
            if (real.status, real.run) != (task.status, task.run):
                self.judge.fail("작업의 상태가 어긋남", task_id, real.status, task.status)
            if (real.preference, real.channels) != (task.preference, task.channels):
                self.judge.fail("작업의 조건이 어긋남", task_id)

    def _rows(self, task: WatchTask) -> list[AlertRow]:
        with self.database.connect() as db:
            return EventRepository(self.database).alert_rows(db, task)


def play(seed: int) -> World:
    world = World(seed)
    with asyncio.Runner(loop_factory=VirtualLoop) as runner:
        runner.run(world.play())
    return world
