"""명세의 시나리오 11개. 모의 방탈출 사이트를 감시하고, 기다릴 시간은 건너뛴다."""

import asyncio
import datetime as dt

import pytest

from mock_server.catalog import create_server
from mock_server.scenario import Fault, Scenario
from mock_server.slots import BASE_DATE, SlotApp
from tests.watching import Lookout, hope, virtual
from ticket_assistant.models import (
    AlertStatus,
    AvailabilityStatus,
    ChannelId,
    MatchMode,
    WatchEventKind,
    WatchStatus,
)

STRICT, BEST, FIRST, ALL = MatchMode
PATH = f"/api/slots/lab/{BASE_DATE}"
WISHES = ("19:00", "20:30", "17:30")


class Site:
    """매진된 채로 시작하는 모의 방탈출 사이트."""

    def __init__(self, server) -> None:
        self.server = server
        self.url = server.base_url
        for time in ("10:00", "11:30", "13:00", "14:30", "16:00", *WISHES):
            self.sell(time)

    def sell(self, time: str) -> None:
        self.server.app.sell(SlotApp.key("lab", BASE_DATE, time))

    def cancel(self, *times: str) -> None:
        for time in times:
            assert self.server.app.ledger.cancel_someone(SlotApp.key("lab", BASE_DATE, time))

    def fail(self, kind: str, times: int, path: str = PATH, **changes) -> None:
        self.server.app.faults.add(Fault(kind, path, times, **changes))

    @property
    def hits(self) -> int:
        return self.server.hits(PATH)

    def hope(self, *times: str, mode: MatchMode = BEST):
        return hope(*(times or WISHES), site=self.url, day=BASE_DATE, mode=mode)


@pytest.fixture
def site():
    with create_server("escape", Scenario()) as server:
        yield Site(server)


def times(messages) -> list[list[str]]:
    """알림마다 들어 있는 회차."""
    return [[f"{slot.time:%H:%M}" for slot in message.slots] for message in messages]


def status(app: Lookout, time: str) -> AvailabilityStatus:
    [report] = app.watcher.reports()
    return next(s.state.status for s in report.slots if s.key.time == dt.time.fromisoformat(time))


@virtual
async def test_cancelled_slot_is_announced_at_the_next_lookup(tmp_path, site):
    app = Lookout(tmp_path / "x.db", site.server)
    app.add(site.hope())
    await asyncio.sleep(30)
    assert app.shown == []
    site.cancel("19:00")
    await asyncio.sleep(20)
    assert app.shown == [], "묻기 전에는 알 수 없다"
    await asyncio.sleep(20)
    assert [channel for channel, _ in app.shown] == list(ChannelId)
    [message] = app.messages()
    assert message.title == "취소표가 나왔습니다: 19:00 (1순위)"
    assert message.body.splitlines() == [
        "허락한 방탈출 · 연습 1호점 · 사라진 연구원",
        "1월 27일 (수)",
        "- 19:00 (1순위)",
        f"{site.url}/?product=lab&date={BASE_DATE}",
        "12:01:00에 확인했습니다. 그사이 매진됐을 수 있습니다.",
    ]
    assert message.url == f"{site.url}/?product=lab&date={BASE_DATE}"
    await app.watcher.shutdown()


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        (STRICT, [["19:00"]]),
        (BEST, [["19:00"]]),
        (FIRST, [["19:00", "20:30", "17:30"]]),
        (ALL, [["19:00", "20:30", "17:30"]]),
    ],
)
def test_several_slots_opening_together(tmp_path, site, mode, expected):
    @virtual
    async def play():
        app = Lookout(tmp_path / "x.db", site.server)
        app.add(site.hope(mode=mode))
        await asyncio.sleep(30)
        site.cancel(*WISHES)
        await asyncio.sleep(200)
        assert times(app.messages()) == expected
        await app.watcher.shutdown()

    play()


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        (STRICT, [["19:00"]]),
        (BEST, [["17:30"], ["19:00"]]),
        (FIRST, [["17:30"]]),
        (ALL, [["17:30"], ["19:00"]]),
    ],
)
def test_the_best_slot_opens_later(tmp_path, site, mode, expected):
    @virtual
    async def play():
        app = Lookout(tmp_path / "x.db", site.server)
        app.add(site.hope(mode=mode))
        await asyncio.sleep(30)
        site.cancel("17:30")
        await asyncio.sleep(100)
        site.cancel("19:00")
        await asyncio.sleep(200)
        assert times(app.messages()) == expected
        await app.watcher.shutdown()

    play()


@virtual
async def test_slot_sold_again_only_changes_the_status(tmp_path, site):
    app = Lookout(tmp_path / "x.db", site.server)
    app.add(site.hope())
    site.cancel("19:00")
    await asyncio.sleep(30)
    assert status(app, "19:00") is AvailabilityStatus.AVAILABLE
    site.sell("19:00")
    await asyncio.sleep(60)
    assert status(app, "19:00") is AvailabilityStatus.SOLD_OUT
    assert len(app.messages()) == 1
    newest = app.history()[0].event
    assert (newest.kind, newest.detail) == (
        WatchEventKind.CLOSED,
        "1월 27일 (수) 19:00 · 예약 가능 → 매진",
    )
    await app.watcher.shutdown()


@virtual
async def test_slot_cancelled_again_and_again(tmp_path, site):
    app = Lookout(tmp_path / "x.db", site.server)
    app.add(site.hope("19:00"))
    await asyncio.sleep(30)
    for _ in range(3):
        site.cancel("19:00")
        await asyncio.sleep(60)
        site.sell("19:00")
        await asyncio.sleep(60)
    assert times(app.messages()) == [["19:00"]] * 3
    rows = [row for line in app.history() for row in line.alert if row.channel is ChannelId.APP]
    assert sorted(row.opening for row in rows) == [1, 2, 3]
    await app.watcher.shutdown()


@virtual
async def test_open_slot_is_announced_only_once(tmp_path, site):
    app = Lookout(tmp_path / "x.db", site.server)
    app.add(site.hope(mode=ALL))
    site.cancel("19:00")
    await asyncio.sleep(10 * 60 - 1)
    assert site.hits == 10
    assert len(app.messages()) == 1
    await app.watcher.shutdown()


@virtual
async def test_network_trouble_and_recovery(tmp_path, site):
    app = Lookout(tmp_path / "x.db", site.server)
    app.add(site.hope())
    await asyncio.sleep(30)
    site.fail("reset", 1)
    site.fail("error503", 1)
    await asyncio.sleep(60)
    assert (site.hits, status(app, "19:00")) == (2, AvailabilityStatus.SOLD_OUT)
    site.cancel("19:00")  # 다음 조회도 실패하므로 아직 모른다
    await asyncio.sleep(120)
    assert (site.hits, app.messages()) == (3, [])
    [report] = app.watcher.reports()
    assert report.note == "2번 잇따라 확인하지 못했습니다. HTTP 503 응답을 받았습니다."
    assert report.interval == 240
    await asyncio.sleep(239)
    assert site.hits == 4
    assert times(app.messages()) == [["19:00"]]
    await asyncio.sleep(60)
    assert site.hits == 5, "한 번 성공하면 간격이 되돌아온다"
    await app.watcher.shutdown()


@virtual
async def test_everything_survives_a_restart(tmp_path, site):
    app = Lookout(tmp_path / "x.db", site.server)
    task_id = app.add(site.hope(mode=ALL), interval_seconds=90)
    site.cancel("17:30")
    await asyncio.sleep(30)
    [before] = app.watcher.reports()
    assert times(app.messages()) == [["17:30"]]

    async def hang(message):
        await asyncio.sleep(1000)

    app.watcher._dispatcher._channels[ChannelId.APP].deliver = hang  # 화면이 답하기 전에 꺼진다
    site.cancel("20:30")
    await asyncio.sleep(65)
    app.shown.clear()
    await app.watcher.shutdown()
    site.cancel("19:00")
    await asyncio.sleep(600)
    app.open()
    [after] = app.watcher.reports()
    assert after.task == before.task
    assert after.task.status is WatchStatus.ACTIVE
    await asyncio.sleep(10)
    assert times(app.messages(task_id)) == [["20:30"], ["19:00"]], "못 보낸 것과 새로 풀린 것"
    await asyncio.sleep(300)
    assert len(app.messages()) == 2
    await app.watcher.shutdown()


@virtual
async def test_two_tasks_share_one_lookup(tmp_path, site):
    app = Lookout(tmp_path / "x.db", site.server)
    first = app.add(site.hope("19:00"), interval_seconds=300)
    second = app.add(site.hope("20:30", "19:00"))
    await asyncio.sleep(30)
    site.cancel("19:00")
    await asyncio.sleep(60)
    assert site.hits == 2
    [one], [other] = app.messages(first), app.messages(second)
    assert (one.slots[0].rank, other.slots[0].rank) == (0, 1)
    await app.watcher.shutdown()


@virtual
async def test_priorities_changed_while_the_answer_is_on_its_way(tmp_path, site):
    async def slowly(function, *args):
        answer = function(*args)
        await asyncio.sleep(3)
        return answer

    app = Lookout(tmp_path / "x.db", site.server)
    task_id = app.add(site.hope())
    await app.restart(execute=slowly)
    await asyncio.sleep(30)
    site.cancel("19:00", "20:30")
    await asyncio.sleep(31)
    task = app.watcher.reports()[0].task
    turned = task.model_copy(update={"preference": site.hope("20:30", "19:00", "17:30")})
    app.watcher.save(turned)
    await asyncio.sleep(5)
    [message] = app.messages(task_id)
    assert message.title == "취소표가 나왔습니다: 20:30 (1순위)"
    app.watcher.save(task)
    await asyncio.sleep(10)
    assert len(app.messages()) == 1
    await asyncio.sleep(60)
    assert times(app.messages())[1:] == [["19:00"]], "되돌리면 19:00이 다시 1순위다"
    app.watcher.save(turned)
    await asyncio.sleep(200)
    assert len(app.messages()) == 2, "이미 알린 회차는 순위를 바꿔도 다시 알리지 않는다"
    await app.watcher.shutdown()


@pytest.mark.parametrize("kind", ["blocked403", "limited429", "moved302"])
def test_refused_access_stops_the_whole_site(tmp_path, site, kind):
    @virtual
    async def play():
        app = Lookout(tmp_path / "x.db", site.server)
        app.add(site.hope("19:00"), channels=(ChannelId.APP,))
        app.add(site.hope("20:30"), channels=(ChannelId.SOUND,))
        idle = app.add(site.hope("17:30"), start=False)
        await asyncio.sleep(30)
        site.fail(kind, 1, retry_after="3600")
        site.cancel("19:00")
        await asyncio.sleep(3000)
        assert site.hits == 2
        states = [report.task.status for report in app.watcher.reports()]
        assert states == [WatchStatus.BLOCKED, WatchStatus.BLOCKED, WatchStatus.READY]
        assert [channel for channel, _ in app.shown] == [ChannelId.APP, ChannelId.SOUND]
        [message] = app.messages()
        assert message.is_problem
        assert message.title == "취소표 감시를 멈췄습니다"
        assert "1월 20일 (수) 13:02부터 다시 물을 수 있습니다." in message.body

        await app.restart()
        app.watcher.start(idle)
        await asyncio.sleep(600)
        assert site.hits == 2, "다른 작업을 시작해도 기다리라는 시간은 지킨다"
        assert app.watcher.reports()[2].note.startswith("1월 20일 (수) 13:02까지 기다립니다.")
        await asyncio.sleep(60)
        assert site.hits == 3
        assert len(app.messages()) == 1
        await app.watcher.shutdown()

    play()


def test_failed_alerts_are_kept_in_the_history(tmp_path, site):
    @virtual
    async def play():
        app = Lookout(tmp_path / "x.db", site.server)
        app.problem = "소리 장치가 없습니다."
        site.cancel("19:00")
        app.add(site.hope(), channels=())
        await asyncio.sleep(100)
        [row] = [row for line in app.history() for row in line.alert]
        assert (row.status, row.content.error) == (AlertStatus.FAILED, "소리 장치가 없습니다.")
        assert len(app.messages()) == 1, "이 PC에서 알리는 채널은 다시 시도하지 않는다"
        await app.watcher.shutdown()

    play()
