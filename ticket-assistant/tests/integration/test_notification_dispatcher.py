"""알림을 저장하고 보내는 일. 기다릴 시간은 건너뛴다."""

import asyncio
import dataclasses
import datetime as dt
import sqlite3

import pytest

from tests.support import NOON
from tests.unit.test_watch_models import LAB, item, slot, wish
from tests.watching import LoopClock, Phone, virtual
from ticket_assistant.core.errors import DeliveryError
from ticket_assistant.core.events import EventBus, LocalAlert
from ticket_assistant.models import (
    AlertContent,
    AlertStatus,
    AvailabilityStatus,
    ChannelId,
    SlotState,
    WatchTask,
)
from ticket_assistant.repositories import AlertRow, EventRepository
from ticket_assistant.services.notification_dispatcher import (
    LocalChannel,
    NotificationDispatcher,
    compose,
)
from ticket_assistant.services.repository import Repository

PENDING, SENT, FAILED, SKIPPED = AlertStatus
APP, DESKTOP, SOUND = ChannelId
OUTSIDE = SOUND
"""tests.watching.Phone이 쓰는 채널. 실패하면 다시 보낸다."""
CONTENT = AlertContent(
    provider="mock_escape",
    provider_name="모의 방탈출 예약",
    product=LAB.title,
    from_sold_out=True,
    url="http://127.0.0.1/?product=lab",
)


def row(time: str = "19:00", rank: int = 0, *, channel=OUTSIDE, alert="a", **changes) -> AlertRow:
    content = CONTENT.model_copy(update={"rank": rank} | changes)
    return AlertRow(alert, channel, content, NOON, "t", 1, slot(time), 1)


class Desk:
    def __init__(self, tmp_path) -> None:
        self.database = Repository(tmp_path / "x.db")
        self.events = EventRepository(self.database)
        self.clock = LoopClock()
        self.phone = Phone()
        self.shown = []
        self.running = True
        self.errors = []
        self.task = WatchTask(id="t", preference=wish(item("19:00")))
        bus = EventBus()
        self.local = {channel: LocalChannel(channel, bus) for channel in (APP, DESKTOP)}
        bus.subscribe(LocalAlert, self._show)
        self.answers = True
        self.dispatcher = NotificationDispatcher(
            self.database,
            self.events,
            self.clock,
            [self.phone, *self.local.values()],
            is_running=lambda task_id: self.running,
            on_error=lambda *error: self.errors.append(error),
        )

    def _show(self, event: LocalAlert) -> None:
        self.shown.append((event.channel, event.message.title))
        if self.answers:
            self.local[event.channel].answer(event.message.alert_id, "")

    def see(self, *times: str, **changes) -> None:
        """회차가 열려 있는 것을 방금 확인했다."""
        state = SlotState(AvailabilityStatus.AVAILABLE, self.clock.now(), opening=1)
        with self.database.connect() as db:
            states = {slot(time): dataclasses.replace(state, **changes) for time in times}
            self.events.save_states(db, states)

    def send(self, *rows: AlertRow) -> None:
        with self.database.connect() as db:
            self.events.add_rows(db, rows)
        self.dispatcher.send(rows)

    def rows(self) -> list[AlertRow]:
        with self.database.connect() as db:
            return self.events.alert_rows(db, self.task)

    def statuses(self) -> list[AlertStatus]:
        return [found.status for found in self.rows()]


# 글 -----------------------------------------------------------------------


def test_message_lists_slots_from_the_highest_rank():
    message = compose([row("20:30", 1), row("19:00", 0)], NOON)
    assert message.title == "취소표가 나왔습니다: 19:00 (1순위) 외 1개"
    assert message.body.splitlines() == [
        "모의 방탈출 예약 · 연습 1호점 · 사라진 연구원",
        "1월 30일 (토)",
        "- 19:00 (1순위)",
        "- 20:30 (2순위)",
        "http://127.0.0.1/?product=lab",
        "12:00:00에 확인했습니다. 그사이 매진됐을 수 있습니다.",
    ]
    assert (message.task_id, message.url) == ("t", "http://127.0.0.1/?product=lab")
    assert [slot.rank for slot in message.slots] == [0, 1]


def test_not_every_opening_is_a_cancellation():
    message = compose([row("19:00"), row("20:30", from_sold_out=False)], NOON)
    assert message.title == "예약할 수 있습니다: 19:00 (1순위) 외 1개"


def test_short_message_for_the_desktop():
    rows = [row(f"{hour}:00", hour - 10) for hour in range(10, 15)]
    lines = compose(rows, NOON, brief=True).body.splitlines()
    assert lines[2:-1] == ["- 10:00 (1순위)", "- 11:00 (2순위)", "- 12:00 (3순위)", "- 그 밖에 2개"]
    assert len(compose(rows, NOON).body.splitlines()) == 9


# 보내기 --------------------------------------------------------------------


@virtual
async def test_failed_message_is_sent_again_twice(tmp_path):
    desk = Desk(tmp_path)
    desk.phone.problems = [DeliveryError("연결하지 못했습니다."), DeliveryError("또 실패")]
    desk.see("19:00")
    desk.send(row())
    await asyncio.sleep(1)
    [waiting] = desk.rows()
    assert (waiting.status, waiting.attempts) == (PENDING, 1)
    assert waiting.content.error == "연결하지 못했습니다."
    await asyncio.sleep(60)
    began = desk.phone.tried[0]
    assert [at - began for at in desk.phone.tried] == [0, 5, 35]
    [sent] = desk.rows()
    assert (sent.status, sent.attempts, sent.content.error) == (SENT, 3, "")
    assert desk.shown == []


@virtual
async def test_giving_up_is_told_on_this_pc(tmp_path):
    desk = Desk(tmp_path)
    desk.phone.problems = [DeliveryError("토큰이 틀립니다. token=abc123")] * 9
    desk.see("19:00")
    desk.send(row())
    await asyncio.sleep(600)
    assert len(desk.phone.tried) == 3
    [failed] = desk.rows()
    assert (failed.status, failed.attempts) == (FAILED, 3)
    assert desk.shown == [(APP, "알림을 보내지 못했습니다"), (DESKTOP, "알림을 보내지 못했습니다")]
    assert "abc123" not in failed.content.error


@virtual
async def test_waits_longer_when_the_channel_asks_to(tmp_path):
    desk = Desk(tmp_path)
    desk.phone.problems = [DeliveryError("너무 잦습니다.", retry_after=90)]
    desk.see("19:00")
    desk.send(row())
    await asyncio.sleep(60)
    desk.see("19:00")
    desk.dispatcher.send(desk.rows())
    await asyncio.sleep(140)
    assert [at - desk.phone.tried[0] for at in desk.phone.tried] == [0, 90]
    assert desk.statuses() == [SENT]


@virtual
async def test_old_news_waits_for_the_next_answer(tmp_path):
    """다시 보내려고 기다리는 사이에 PC가 절전에 들어갔다 깨어났다."""
    desk = Desk(tmp_path)
    desk.phone.problems = [DeliveryError("연결하지 못했습니다.")]
    desk.see("19:00")
    desk.send(row())
    await asyncio.sleep(1)
    asyncio.get_running_loop().skipping.now += 3600
    await asyncio.sleep(60)
    assert (len(desk.phone.tried), desk.statuses()) == (1, [PENDING])
    desk.see("19:00")
    desk.dispatcher.send(desk.rows())
    await asyncio.sleep(1)
    [message] = desk.phone.received
    assert message.body.endswith("13:01:01에 확인했습니다. 그사이 매진됐을 수 있습니다.")


@virtual
async def test_screen_that_does_not_answer_is_not_asked_again(tmp_path):
    desk = Desk(tmp_path)
    desk.answers = False
    desk.see("19:00")
    desk.send(row(channel=APP))
    await asyncio.sleep(60)
    [failed] = desk.rows()
    assert (failed.status, failed.attempts) == (FAILED, 1)
    assert failed.content.error == "화면이 제때 답하지 않았습니다."
    assert len(desk.shown) == 1
    desk.local[APP].answer("a", "")  # 늦은 답은 버린다


@virtual
async def test_bug_in_a_channel_counts_as_a_failure(tmp_path):
    desk = Desk(tmp_path)
    desk.phone.problems = [KeyError("x")]
    desk.see("19:00")
    desk.send(row())
    await asyncio.sleep(10)
    assert desk.statuses() == [SENT]
    assert desk.errors == []


@pytest.mark.parametrize(
    "change",
    [
        {"status": AvailabilityStatus.SOLD_OUT},
        {"misses": 1},
        {"opening": 2},
        {"confirmed_at": NOON - dt.timedelta(minutes=1)},
        {"started": True},
        {"paused": True},
    ],
    ids=str,
)
def test_everything_is_looked_at_again_right_before_sending(tmp_path, change):
    """한 통에 묶인 두 회차 가운데 하나만 달라졌으면 그것만 빼고 보낸다."""

    @virtual
    async def play():
        desk = Desk(tmp_path)
        desk.phone.problems = [DeliveryError("연결하지 못했습니다.")]
        desk.see("19:00", "20:30")
        desk.send(row("19:00"), row("20:30", 1))
        await asyncio.sleep(1)
        if "started" in change:
            desk.clock.start = slot("19:00").starts_at - dt.timedelta(
                seconds=asyncio.get_running_loop().time()
            )
            desk.see("19:00", "20:30")
        elif "paused" in change:
            desk.running = False
        else:
            desk.see("19:00", **change)
        await asyncio.sleep(60)
        sent = [[f"{s.time:%H:%M}" for s in message.slots] for message in desk.phone.received]
        assert sent == ([] if "paused" in change else [["20:30"]])
        assert desk.statuses() == [PENDING, PENDING if "paused" in change else SENT]

    play()


@virtual
async def test_sent_message_is_recorded_even_if_the_user_changed_the_task(tmp_path):
    desk = Desk(tmp_path)
    desk.phone.takes = 3
    desk.see("19:00")
    desk.send(row())
    await asyncio.sleep(1)
    with desk.database.connect() as db:
        desk.events.forget_pending(db, "t", desk.clock.now())
    desk.dispatcher.hold_back("t")
    assert [found.slot for found in desk.dispatcher.carrying(desk.task)] == [slot("19:00")]
    await asyncio.sleep(60)
    assert desk.statuses() == [SENT]
    assert desk.dispatcher.carrying(desk.task) == []


@virtual
async def test_failure_after_a_change_is_not_retried(tmp_path):
    desk = Desk(tmp_path)
    desk.phone.takes = 3
    desk.phone.problems = [DeliveryError("연결하지 못했습니다.")]
    desk.see("19:00")
    desk.send(row())
    await asyncio.sleep(1)
    with desk.database.connect() as db:
        desk.events.forget_pending(db, "t", desk.clock.now())
    await asyncio.sleep(60)
    assert (len(desk.phone.tried), desk.rows()) == (1, [])


@virtual
async def test_pause_stops_the_retry_and_keeps_the_record(tmp_path):
    desk = Desk(tmp_path)
    desk.phone.problems = [DeliveryError("연결하지 못했습니다.")]
    desk.see("19:00")
    desk.send(row())
    await asyncio.sleep(1)
    desk.dispatcher.hold_back("t")
    await asyncio.sleep(600)
    assert (len(desk.phone.tried), desk.statuses()) == (1, [PENDING])
    desk.see("19:00")
    desk.dispatcher.send(desk.rows())
    await asyncio.sleep(1)
    assert desk.statuses() == [SENT]


@virtual
async def test_same_message_is_not_carried_twice_at_once(tmp_path):
    desk = Desk(tmp_path)
    desk.phone.takes = 3
    desk.see("19:00")
    desk.send(row())
    await asyncio.sleep(1)
    desk.dispatcher.send(desk.rows())
    await asyncio.sleep(60)
    assert len(desk.phone.tried) == 1


@virtual
async def test_channels_do_not_wait_for_each_other(tmp_path):
    desk = Desk(tmp_path)
    desk.phone.takes = 30
    desk.see("19:00")
    desk.send(row(), row(channel=APP))
    await asyncio.sleep(1)
    assert desk.statuses() == [PENDING, SENT]
    await desk.dispatcher.shutdown()
    assert desk.statuses() == [PENDING, SENT]


@virtual
async def test_problem_is_told_even_when_it_cannot_be_saved(tmp_path, monkeypatch):
    desk = Desk(tmp_path)

    def refuse(*_):
        raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(desk.events, "add_rows", refuse)
    desk.dispatcher.report("mock_escape", "모의 방탈출 예약", "멈췄습니다", "까닭", [APP, DESKTOP])
    await asyncio.sleep(1)
    assert desk.shown == [(APP, "멈췄습니다"), (DESKTOP, "멈췄습니다")]
    assert desk.dispatcher._jobs == {}


@virtual
async def test_unexpected_error_is_passed_on(tmp_path, monkeypatch):
    desk = Desk(tmp_path)
    desk.see("19:00")
    monkeypatch.setattr(desk.events, "pending", lambda *_: 1 / 0)
    desk.send(row())
    await asyncio.sleep(1)
    [(error, task_id)] = desk.errors
    assert (type(error), task_id) == (ZeroDivisionError, "t")
    assert desk.dispatcher._jobs == {}
