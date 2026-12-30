"""취소표를 언제 무엇부터 물을지 정한다.

간격은 PC의 시각이 바뀌어도 흔들리지 않게 이벤트 루프의 시계(time.monotonic)로 잰다. 저장할 때만
날짜와 시각으로 바꾸고, 앱을 다시 켰을 때 거기서 남은 시간을 되살린다.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import math
from collections import defaultdict
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from dataclasses import dataclass, field

from ticket_assistant.core.http_client import LONGEST_RETRY_AFTER
from ticket_assistant.models import LONGEST_INTERVAL, SlotQuery
from ticket_assistant.repositories.watch_repository import QueryRecord, SiteHold
from ticket_assistant.services.clock import Clock

LONGEST_NAP = 30.0
"""이보다 오래 쉬지 않는다. PC의 시각이 바뀌어도 감시의 시작과 끝을 크게 놓치지 않는다."""
SLEPT = 120.0
"""깨어나기로 한 때보다 이만큼 늦었으면 PC가 절전에 들어갔던 것으로 본다."""
_DOUBLINGS = LONGEST_INTERVAL.bit_length()
"""가장 짧은 간격(1초)도 이만큼 두 배로 늘리면 한계를 넘는다. 실패가 끝없이 쌓여도 셈이 넘치지 않는다."""


@dataclass(frozen=True, slots=True)
class Lookup:
    """지금 되풀이해야 하는 조회 하나."""

    interval: float
    """정한 간격(초). 여러 작업이 원하면 가장 짧은 것을 따른다."""
    rank: int
    """이 조회가 걸린 가장 높은 순위. 0이 1순위다."""
    gap: float
    """같은 예약처에 보내는 요청 사이(초)"""


@dataclass(frozen=True, slots=True)
class Agenda:
    lookups: Mapping[SlotQuery, Lookup] = field(default_factory=dict)
    changes_in: float = math.inf
    """작업이 시작하거나 끝나서 조회할 것이 달라지기까지 남은 시간(초)"""

    def at(self, site_url: str) -> dict[SlotQuery, Lookup]:
        return {query: item for query, item in self.lookups.items() if query.site_url == site_url}


class WatchScheduler:
    """모든 메서드는 엔진 스레드의 asyncio 루프에서 불러야 한다."""

    def __init__(
        self,
        clock: Clock,
        agenda: Callable[[], Agenda],
        ask: Callable[[SlotQuery], Awaitable[None]],
        *,
        on_gap: Callable[[dt.datetime, dt.datetime], None],
        on_error: Callable[[Exception], None],
    ) -> None:
        self._clock = clock
        self._agenda = agenda
        self._ask = ask
        self._on_gap = on_gap
        self._on_error = on_error
        self._records: dict[SlotQuery, QueryRecord] = {}
        self._asked: dict[SlotQuery, float] = {}
        self._answered: dict[SlotQuery, dt.datetime] = {}
        self._problems: dict[SlotQuery, str] = {}
        self._holds: dict[str, tuple[float, str]] = {}
        """예약처 -> (이 시각까지 묻지 않는다, 까닭)"""
        self._free: dict[str, float] = {}
        """예약처 -> 앞의 요청과 사이를 두고 다시 물을 수 있는 시각"""
        self._pace: dict[str, float] = {}
        """예약처 -> 요청 하나에 걸리는 시간의 평균(초)"""
        self._turns: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._visits: dict[str, asyncio.Task[None]] = {}
        self._wake = asyncio.Event()

    # 저장한 시각 되살리기 --------------------------------------------------------

    def load(self, records: Mapping[SlotQuery, QueryRecord], holds: Mapping[str, SiteHold]) -> None:
        """저장한 시각이 지금보다 뒤면 그사이 PC의 시각이 바뀐 것이므로 방금 물은 것으로 본다."""
        now, wall = self._time(), self._clock.now()
        for query, record in records.items():
            self._records[query] = record
            self._asked[query] = now - max((wall - record.asked_at).total_seconds(), 0.0)
            if not record.failures:
                self._answered[query] = record.asked_at
        for site, hold in holds.items():
            left = min((hold.retry_at - wall).total_seconds(), LONGEST_RETRY_AFTER)
            self._holds[site] = now + left, hold.reason

    def forget(self, site_url: str) -> None:
        """없어진 예약처의 기록을 버린다."""
        for query in [query for query in self._records if query.site_url == site_url]:
            for kept in (self._records, self._asked, self._answered, self._problems):
                kept.pop(query, None)
        for known in (self._holds, self._free, self._pace):
            known.pop(site_url, None)

    # 돌리기 -----------------------------------------------------------------

    def poke(self) -> None:
        """조회할 것이 달라졌으니 다시 보게 한다."""
        self._wake.set()

    async def run(self) -> None:
        while True:
            try:
                await self._round()
            except Exception as error:
                self._on_error(error)
                await asyncio.sleep(LONGEST_NAP)

    async def _round(self) -> None:
        self._wake.clear()
        wait = min(self.step(), LONGEST_NAP)
        until = self._time() + wait
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(wait):
                await self._wake.wait()
        late = self._time() - until
        if late > SLEPT:
            now = self._clock.now()
            self._on_gap(now - dt.timedelta(seconds=late), now)

    def step(self) -> float:
        """때가 된 조회를 시작하고, 다음에 다시 볼 때까지 남은 시간(초)을 돌려준다."""
        agenda, now = self._agenda(), self._time()
        nearest = agenda.changes_in
        for site in sorted({query.site_url for query in agenda.lookups} - self._visits.keys()):
            lookups = agenda.at(site)
            query = min(lookups, key=lambda q: (self._due(q, lookups[q]), lookups[q].rank, q))
            at = max(self._due(query, lookups[query]), self._open_at(site))
            if at <= now:
                visit = self._visit(query, lookups[query].gap)
                self._visits[site] = asyncio.create_task(visit)
            else:
                nearest = min(nearest, at - now)
        return nearest

    async def shutdown(self) -> None:
        visits = tuple(self._visits.values())
        for visit in visits:
            visit.cancel()
        await asyncio.gather(*visits, return_exceptions=True)

    async def _visit(self, query: SlotQuery, gap: float) -> None:
        try:
            async with self.turn(query.site_url, gap):
                await self._ask(query)
        finally:
            del self._visits[query.site_url]
            self.poke()

    @contextlib.asynccontextmanager
    async def turn(self, site_url: str, gap: float) -> AsyncGenerator[None]:
        """같은 예약처에는 한 번에 하나씩, 사이를 두고 묻는다."""
        async with self._turns[site_url]:
            await asyncio.sleep(max(self._free.get(site_url, 0.0) - self._time(), 0.0))
            started = self._time()
            try:
                yield
            finally:
                ended = self._time()
                self._free[site_url] = ended + gap
                took = ended - started
                self._pace[site_url] = 0.8 * self._pace.get(site_url, took) + 0.2 * took

    # 조회의 결과 --------------------------------------------------------------

    def begin(self, query: SlotQuery) -> QueryRecord:
        """이제 묻는다. 묻고 나서 앱이 꺼져도 간격을 지키도록 돌려준 기록을 먼저 저장한다."""
        self._asked[query] = self._time()
        return self._note(query, QueryRecord(self._clock.now(), self.failures(query)))

    def finish(self, query: SlotQuery, problem: str | None = None) -> QueryRecord:
        """조회가 끝났다. 실패했으면 problem에 까닭을 준다."""
        failures = 0
        if problem is None:
            self._problems.pop(query, None)
            self._answered[query] = self._clock.now()
        else:
            self._problems[query] = problem
            failures = self.failures(query) + 1
        return self._note(query, QueryRecord(self._records[query].asked_at, failures))

    def hold(self, site_url: str, seconds: float, reason: str) -> SiteHold:
        """예약처 전체가 기다린다. 이미 더 오래 기다리고 있으면 그대로 둔다."""
        until = max(self._time() + seconds, self._open_at(site_url))
        self._holds[site_url] = until, reason
        return SiteHold(self._wall(until), reason)

    def _note(self, query: SlotQuery, record: QueryRecord) -> QueryRecord:
        self._records[query] = record
        return record

    # 지금 어떤지 --------------------------------------------------------------

    def failures(self, query: SlotQuery) -> int:
        """잇따라 실패한 횟수."""
        record = self._records.get(query)
        return record.failures if record else 0

    def problem(self, query: SlotQuery) -> str:
        """마지막으로 실패한 까닭. 앱을 다시 켠 뒤로 아직 묻지 않았으면 비어 있다."""
        return self._problems.get(query, "")

    def answered_at(self, query: SlotQuery) -> dt.datetime | None:
        """마지막으로 답을 받은 시각."""
        return self._answered.get(query)

    def held(self, site_url: str) -> SiteHold | None:
        """예약처가 기다리라고 해서 아직 묻지 않고 있으면 그 내용."""
        until, reason = self._holds.get(site_url, (-math.inf, ""))
        return SiteHold(self._wall(until), reason) if until > self._time() else None

    def next_at(self, query: SlotQuery, lookup: Lookup) -> dt.datetime:
        """다음에 물을 시각. 앞에 밀린 조회가 있으면 더 늦어질 수 있다."""
        at = max(self._due(query, lookup), self._open_at(query.site_url), self._time())
        return self._wall(at)

    def real_interval(self, query: SlotQuery, agenda: Agenda) -> float:
        """실제로 걸리는 간격(초). 예약처에 물을 것이 많으면 정한 간격보다 길다."""
        lookups = agenda.at(query.site_url)
        pace = self._pace.get(query.site_url, 0.0)
        crowd = sum((item.gap + pace) / self._wait(q, item) for q, item in lookups.items())
        return self._wait(query, lookups[query]) * max(crowd, 1.0)

    # 셈 --------------------------------------------------------------------

    def _wait(self, query: SlotQuery, lookup: Lookup) -> float:
        """실패가 이어지면 간격을 두 배씩 늘린다."""
        longer = lookup.interval * 2 ** min(self.failures(query), _DOUBLINGS)
        return max(lookup.interval, min(longer, LONGEST_INTERVAL))

    def _due(self, query: SlotQuery, lookup: Lookup) -> float:
        asked = self._asked.get(query)
        return -math.inf if asked is None else asked + self._wait(query, lookup)

    def _open_at(self, site_url: str) -> float:
        """예약처에 다시 물을 수 있는 시각."""
        until, _ = self._holds.get(site_url, (-math.inf, ""))
        return max(until, self._free.get(site_url, -math.inf))

    def _time(self) -> float:
        return asyncio.get_running_loop().time()

    def _wall(self, at: float) -> dt.datetime:
        return self._clock.now() + dt.timedelta(seconds=at - self._time())
