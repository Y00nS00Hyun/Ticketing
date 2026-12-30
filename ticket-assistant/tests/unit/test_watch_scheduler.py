"""취소표를 언제 무엇부터 묻는지. 기다릴 시간은 건너뛴다."""

import asyncio
import contextlib
import datetime as dt
import itertools
import math

import pytest

from tests.support import NOON
from tests.watching import LoopClock, virtual
from ticket_assistant.models import SlotQuery
from ticket_assistant.repositories import QueryRecord, SiteHold
from ticket_assistant.services.watch_scheduler import Agenda, Lookup, WatchScheduler

SITE, OTHER = "http://127.0.0.1:1", "http://127.0.0.1:2"
MINUTE = dt.timedelta(minutes=1)


def ask_for(product: str, site: str = SITE) -> SlotQuery:
    return SlotQuery(site, product, dt.date(2027, 1, 27))


class Desk:
    """조회할 것을 손으로 정하고, 물은 시각을 적어 둔다."""

    def __init__(self, *products: str, interval: float = 60, gap: float = 0, **lookups) -> None:
        self.lookups = {
            ask_for(name): Lookup(interval, rank, gap) for rank, name in enumerate(products)
        }
        self.changes_in = math.inf
        self.clock = LoopClock()
        self.asked: list[tuple[float, str]] = []
        self.failing: dict[str, float] = {}
        """상품 -> 앞으로 실패할 횟수"""
        self.takes = 0.0
        self.busy: list[str] = []
        self.gaps: list[tuple[dt.datetime, dt.datetime]] = []
        self.errors: list[Exception] = []
        self.scheduler = WatchScheduler(
            self.clock,
            lambda: Agenda(dict(self.lookups), self.changes_in),
            self._ask,
            on_gap=lambda *gap: self.gaps.append(gap),
            on_error=self.errors.append,
        )
        self.began = asyncio.get_running_loop().time()

    @property
    def now(self) -> float:
        return round(asyncio.get_running_loop().time() - self.began, 3)

    async def _ask(self, query: SlotQuery) -> None:
        assert query.site_url not in self.busy, "같은 예약처에 한꺼번에 묻는다"
        self.busy.append(query.site_url)
        self.scheduler.begin(query)
        self.asked.append((self.now, query.product))
        await asyncio.sleep(self.takes)
        failed = self.failing.get(query.product, 0) > 0
        if failed:
            self.failing[query.product] -= 1
        self.scheduler.finish(query, "연결하지 못했습니다." if failed else None)
        self.busy.remove(query.site_url)

    @contextlib.asynccontextmanager
    async def running(self):
        runner = asyncio.create_task(self.scheduler.run())
        yield
        runner.cancel()
        await self.scheduler.shutdown()

    def times(self, product: str) -> list[float]:
        return [at for at, name in self.asked if name == product]


@virtual
async def test_higher_ranks_go_first_when_all_are_due():
    desk = Desk("a", "b", "c", gap=2)
    async with desk.running():
        await asyncio.sleep(70)
    assert desk.asked == [(0, "a"), (2, "b"), (4, "c"), (60, "a"), (62, "b"), (64, "c")]


@virtual
async def test_every_lookup_gets_its_turn_even_when_there_are_too_many():
    """순위만 보고 고르면 뒤의 조회는 차례가 영영 오지 않는다."""
    names = [f"p{n:02}" for n in range(40)]
    desk = Desk(*names, gap=2)
    desk.takes = 1
    async with desk.running():
        await asyncio.sleep(600)
        real = desk.scheduler.real_interval(ask_for("p00"), desk.scheduler._agenda())
    assert {len(desk.times(name)) for name in names} == {5}
    assert desk.times("p39")[1] - desk.times("p39")[0] == 120
    assert real == pytest.approx(120)


@virtual
async def test_interval_doubles_while_a_lookup_keeps_failing():
    desk = Desk("a", "b")
    desk.failing["a"] = 7
    async with desk.running():
        await asyncio.sleep(9000)
    asked = desk.times("a")
    waits = [later - earlier for earlier, later in itertools.pairwise(asked)]
    assert waits[:9] == [120, 240, 480, 960, 1800, 1800, 1800, 60, 60]
    assert desk.times("b")[:4] == [0, 60, 120, 180], "다른 조회는 그대로다"


@virtual
async def test_long_intervals_and_endless_failures():
    desk = Desk("a", interval=1800)
    query = ask_for("a")
    desk.scheduler.load({query: QueryRecord(desk.clock.now(), 5000)}, {})
    lookup = desk.lookups[query]
    assert desk.scheduler.next_at(query, lookup) == desk.clock.now() + 30 * MINUTE
    short = Lookup(1, 0, 0)
    assert desk.scheduler.next_at(query, short) == desk.clock.now() + 30 * MINUTE


@virtual
async def test_sites_do_not_wait_for_each_other():
    desk = Desk("a", "b")
    desk.lookups[ask_for("c", OTHER)] = Lookup(60, 0, 0)
    desk.takes = 10
    async with desk.running():
        await asyncio.sleep(30)
    assert desk.asked == [(0, "a"), (0, "c"), (10, "b")]


@virtual
async def test_waiting_continues_after_a_restart():
    desk = Desk("late", "fresh", "future", "new")
    now = desk.clock.now()
    records = {
        ask_for("late"): QueryRecord(now - 10 * MINUTE),
        ask_for("fresh"): QueryRecord(now - dt.timedelta(seconds=20)),
        ask_for("future"): QueryRecord(now + 60 * MINUTE),  # 그사이 PC의 시각을 되돌렸다
    }
    desk.scheduler.load(records, {})
    async with desk.running():
        await asyncio.sleep(61)
    assert desk.asked[:3] == [(0, "new"), (0, "late"), (40, "fresh")]
    assert desk.times("future") == [60]


@virtual
async def test_whole_site_waits_as_long_as_it_was_told_to():
    desk = Desk("a", "b")
    desk.lookups[ask_for("c", OTHER)] = Lookup(60, 0, 0)
    now = desk.clock.now()
    desk.scheduler.load({}, {SITE: SiteHold(now + 5 * MINUTE, "HTTP 429")})
    async with desk.running():
        await asyncio.sleep(290)
        assert desk.scheduler.held(SITE) == SiteHold(now + 5 * MINUTE, "HTTP 429")
        assert desk.scheduler.held(OTHER) is None
        shorter = desk.scheduler.hold(SITE, 1, "HTTP 503")
        assert shorter.retry_at == now + 5 * MINUTE, "더 짧은 말로 앞당기지 않는다"
        await asyncio.sleep(20)
        assert desk.scheduler.held(SITE) is None
    assert desk.times("a") == [300]
    assert len(desk.times("c")) == 6


@virtual
async def test_absurd_waiting_times_are_cut():
    """저장한 뒤에 PC의 시각을 몇 해 뒤로 돌렸을 수 있다."""
    desk = Desk("a")
    desk.scheduler.load({}, {SITE: SiteHold(NOON + dt.timedelta(days=9999))})
    assert desk.scheduler.held(SITE).retry_at == desk.clock.now() + dt.timedelta(days=30)


@virtual
async def test_changing_the_pc_clock_does_not_disturb_the_interval():
    desk = Desk("a")
    async with desk.running():
        await asyncio.sleep(30)
        desk.clock.start += dt.timedelta(days=2)
        await asyncio.sleep(60)
        desk.clock.start -= dt.timedelta(days=9)
        await asyncio.sleep(60)
    assert desk.times("a") == [0, 60, 120]
    assert desk.gaps == []


@virtual
async def test_waking_from_sleep_asks_once_and_reports_the_gap():
    desk = Desk("a", "b")
    loop = asyncio.get_running_loop()
    async with desk.running():
        await asyncio.sleep(70)
        slept_from = desk.clock.now()
        loop.skipping.now += 3600
        await asyncio.sleep(50)
    assert [at for at in desk.times("a") if at > 70] == [3670.0]
    assert [at for at in desk.times("b") if at > 70] == [3670.0]
    [(since, until)] = desk.gaps
    assert until - since > 58 * MINUTE
    assert abs(since - slept_from) < MINUTE


@virtual
async def test_starts_as_soon_as_the_agenda_changes():
    desk = Desk()
    async with desk.running():
        await asyncio.sleep(5)
        desk.lookups[ask_for("a")] = Lookup(60, 0, 0)
        desk.scheduler.poke()
        await asyncio.sleep(1)
    assert desk.asked == [(5, "a")]


@virtual
async def test_wakes_up_when_a_task_is_about_to_start():
    desk = Desk()
    desk.changes_in = 7.5

    def begin():
        desk.changes_in = math.inf
        desk.lookups[ask_for("a")] = Lookup(60, 0, 0)

    asyncio.get_running_loop().call_later(7.5, begin)
    async with desk.running():
        await asyncio.sleep(8)
    assert desk.asked == [(7.5, "a")]


@virtual
async def test_an_error_does_not_end_the_watch():
    desk = Desk("a")
    broken = desk.scheduler._agenda
    desk.scheduler._agenda = lambda: 1 / 0
    async with desk.running():
        await asyncio.sleep(10)
        assert [type(error) for error in desk.errors] == [ZeroDivisionError]
        desk.scheduler._agenda = broken
        await asyncio.sleep(30)
    assert desk.times("a") == [30]


@virtual
async def test_forgotten_site_starts_over():
    desk = Desk("a")
    desk.scheduler.load(
        {ask_for("a"): QueryRecord(desk.clock.now(), 3)},
        {SITE: SiteHold(desk.clock.now() + 5 * MINUTE)},
    )
    desk.scheduler.forget(SITE)
    assert desk.scheduler.failures(ask_for("a")) == 0
    assert desk.scheduler.held(SITE) is None
    async with desk.running():
        await asyncio.sleep(1)
    assert desk.asked == [(0, "a")]


@virtual
async def test_other_requests_take_turns_with_lookups():
    """지점과 테마를 읽는 것도 같은 예약처에 묻는 일이다."""
    desk = Desk("a", "b", gap=2)
    desk.takes = 5
    turns = []

    async def read_products():
        async with desk.scheduler.turn(SITE, 2):
            turns.append(desk.now)
            await asyncio.sleep(3)

    async with desk.running():
        await asyncio.sleep(1)
        await read_products()
        await asyncio.sleep(10)
    assert (desk.asked, turns) == ([(0, "a"), (12, "b")], [7])
