"""감시 자료의 저장과 정리."""

import dataclasses
import datetime as dt

import pytest

from tests.support import NOON
from tests.unit.test_watch_models import LAB, SITE, item, slot, wish
from ticket_assistant.models import (
    AlertContent,
    AlertStatus,
    AvailabilityEvent,
    AvailabilityStatus,
    ChannelId,
    SlotState,
    WatchEventKind,
    WatchStatus,
    WatchTask,
)
from ticket_assistant.repositories import (
    AlertRow,
    EventRepository,
    QueryRecord,
    SiteHold,
    WatchRepository,
)
from ticket_assistant.services.repository import Repository

DAY = dt.timedelta(days=1)
LONG_AGO = NOON - 100 * DAY


@pytest.fixture
def database(tmp_path):
    return Repository(tmp_path / "예약.db")


@pytest.fixture
def watches(database):
    return WatchRepository(database)


@pytest.fixture
def events(database):
    return EventRepository(database)


def row(key=None, task="t", *, channel=ChannelId.APP, alert="a", at=NOON, **changes) -> AlertRow:
    content = AlertContent(
        provider="mock_escape", provider_name="모의 방탈출 예약", product=LAB.title
    )
    if key is None:
        return AlertRow(alert, channel, content, at, **changes)
    values = {"run": 1, "opening": 1} | changes
    return AlertRow(alert, channel, content, at, task, slot=key, **values)


def test_tasks_keep_their_order_and_changes(database, watches):
    tasks = [WatchTask(preference=wish(item(time))) for time in ("19:00", "16:00", "17:00")]
    with database.connect() as db:
        for task in tasks:
            watches.save_task(db, task)
        tasks[0] = tasks[0].model_copy(update={"status": WatchStatus.ACTIVE, "run": 3})
        watches.save_task(db, tasks[0])
        watches.delete_task(db, tasks[1].id)
    assert watches.tasks() == ([tasks[0], tasks[2]], {})


def test_one_broken_task_does_not_hide_the_others(database, watches):
    good = WatchTask(preference=wish(item("19:00")))
    with database.connect() as db:
        db.execute("INSERT INTO watch_tasks VALUES ('broken', 'mock_escape', 'ACTIVE', '{}')")
        watches.save_task(db, good)
    tasks, unreadable = watches.tasks()
    assert tasks == [good]
    assert list(unreadable) == ["broken"]


def test_waiting_times_are_remembered_and_forgotten(database, watches):
    old, new = slot("19:00", day=NOON.date() - DAY).query, slot("19:00", day=NOON.date()).query
    with database.connect() as db:
        for query in (old, new):
            watches.save_query(db, query, QueryRecord(NOON, 2))
        watches.save_query(db, new, QueryRecord(NOON, 3))
        watches.save_hold(db, SITE, SiteHold(NOON + DAY, "HTTP 403"))
        watches.save_hold(db, "http://127.0.0.1:10", SiteHold(NOON - DAY))
    assert watches.queries() == {old: QueryRecord(NOON, 2), new: QueryRecord(NOON, 3)}
    with database.connect() as db:
        watches.tidy(db, NOON)
    assert watches.queries() == {new: QueryRecord(NOON, 3)}
    assert watches.holds() == {SITE: SiteHold(NOON + DAY, "HTTP 403")}
    with database.connect() as db:
        watches.delete_site(db, SITE)
    assert (watches.queries(), watches.holds()) == ({}, {})


def test_slot_states_come_back_as_they_were(database, events):
    states = {
        slot("16:00"): SlotState(seen=AvailabilityStatus.ERROR, misses=2),
        slot("19:00"): SlotState(
            AvailabilityStatus.AVAILABLE,
            NOON,
            opening=2,
            opened_from=AvailabilityStatus.SOLD_OUT,
            absences=1,
            misses=1,
        ),
    }
    other = {slot("19:00", site="http://127.0.0.1:10"): SlotState()}
    with database.connect() as db:
        events.save_states(db, states | other)
        assert events.states(db, [slot("19:00").query]) == states
        events.delete_site(db, SITE)
        assert events.states(db, [slot("19:00").query]) == {}
        assert events.states(db, [next(iter(other)).query]) == other


def test_same_opening_is_kept_once_per_channel(database, events):
    task = WatchTask(id="t", preference=wish(item("19:00")))
    key = slot("19:00")
    with database.connect() as db:
        events.add_rows(db, [row(key), row(key, channel=ChannelId.SOUND)])
        events.add_rows(db, [row(key, alert="b", status=AlertStatus.SENT, attempts=1)])
        events.add_rows(db, [row(key, run=2), row(key, opening=2), row(key, "other")])
        found = events.alert_rows(db, task)
    assert [(r.opening, r.channel, r.status) for r in found] == [
        (1, ChannelId.APP, AlertStatus.SENT),
        (1, ChannelId.SOUND, AlertStatus.PENDING),
        (2, ChannelId.APP, AlertStatus.PENDING),
    ]


def test_problem_alerts_do_not_collide(database, events):
    with database.connect() as db:
        events.add_rows(db, [row(alert="a"), row(alert="b")])
        assert len(events.pending(db, "a", ChannelId.APP)) == 1
        assert events.unsent(db) == []


def test_alerts_left_too_long_are_dropped_when_the_app_starts(database, events):
    started, coming = slot("11:59", day=NOON.date()), slot("12:01", day=NOON.date())
    with database.connect() as db:
        events.add_rows(db, [row(alert="problem"), row(started), row(coming)])
        events.tidy(db, NOON)
        assert [left.slot for left in events.unsent(db)] == [coming]
        assert [left.alert_id for left in events.unsent_problems(db)] == ["problem"]
        assert db.execute("SELECT count(*) FROM notification_history").fetchone() == (3,)


def test_changing_a_task_only_forgets_what_nobody_heard(database, events):
    """앱 화면에 이미 나온 회차는 다시 고르지 않으므로, 못 보낸 채널을 이력에 남긴다."""
    heard, unheard = slot("19:00"), slot("20:30")
    with database.connect() as db:
        events.add_rows(
            db,
            [
                row(heard, status=AlertStatus.SENT),
                row(heard, channel=ChannelId.SOUND),
                row(unheard),
                row(unheard, channel=ChannelId.SOUND),
                row(unheard, "other"),
            ],
        )
        events.forget_pending(db, "t", NOON)
        found = db.execute(
            "SELECT task_id, slot, channel, status FROM notification_history ORDER BY id"
        ).fetchall()
    assert found == [
        ("t", str(heard), "app", "SENT"),
        ("t", str(heard), "sound", "SKIPPED"),
        ("other", str(unheard), "app", "PENDING"),
    ]


def test_finished_rows_are_not_changed_again(database, events):
    key = slot("19:00")
    with database.connect() as db:
        events.add_rows(db, [row(key)])
        [pending] = events.pending(db, "a", ChannelId.APP)
        events.skip_task(db, "t", NOON)
        failed = dataclasses.replace(pending, status=AlertStatus.FAILED, attempts=1)
        assert not events.update_row(db, failed)
        events.forget_pending(db, "t", NOON)
        assert len(events.alert_rows(db, WatchTask(id="t", preference=wish(item("19:00"))))) == 1


def test_history_shows_events_and_alerts_newest_first(database, events):
    keys = [slot("19:00"), slot("20:30")]
    minute = dt.timedelta(minutes=1)
    with database.connect() as db:
        events.add_events(
            db,
            [
                AvailabilityEvent(at=NOON, kind=WatchEventKind.CANCELLATION, title="첫째"),
                AvailabilityEvent(at=NOON + 2 * minute, kind=WatchEventKind.CLOSED, title="셋째"),
            ],
        )
        events.add_rows(db, [row(key, at=NOON + minute, status=AlertStatus.SENT) for key in keys])
    lines = events.history()
    assert [line.event.title if line.event else len(line.alert) for line in lines] == [
        "셋째",
        2,
        "첫째",
    ]
    assert len(events.history(limit=1)) == 1


def test_old_records_are_tidied_but_never_those_still_needed(database, events):
    past, future = slot("19:00", day=NOON.date() - DAY), slot("19:00", day=NOON.date() + DAY)
    with database.connect() as db:
        events.save_states(db, {past: SlotState(), future: SlotState()})
        events.add_events(
            db,
            [
                AvailabilityEvent(at=at, kind=WatchEventKind.ERROR, title="")
                for at in (LONG_AGO, NOON)
            ],
        )
        events.add_rows(db, [row(past, at=LONG_AGO), row(future, at=LONG_AGO), row(at=LONG_AGO)])
        events.tidy(db, NOON)
        assert list(events.states(db, [past.query, future.query])) == [future]
        left = db.execute("SELECT slot FROM notification_history").fetchall()
    assert left == [(str(future),)]
    assert len([line for line in events.history() if line.event]) == 1


def test_clearing_history_keeps_what_prevents_repeated_alerts(database, events):
    key, past = slot("19:00"), slot("19:00", day=NOON.date() - DAY)
    running = WatchTask(id="t", preference=wish(item("19:00")), run=2)
    with database.connect() as db:
        events.add_events(db, [AvailabilityEvent(at=NOON, kind=WatchEventKind.ERROR, title="")])
        events.add_rows(
            db, [row(key, run=2), row(key, run=1), row(past, run=2), row(key, "finished"), row()]
        )
    assert events.clear([running], NOON) == 1
    [line] = events.history()
    assert [(r.task_id, r.run, r.slot) for r in line.alert] == [("t", 2, key)]


def test_nothing_is_saved_when_one_part_fails(database, watches, events):
    """응답 하나로 바뀌는 것은 모두 저장되거나 하나도 저장되지 않는다."""

    def save() -> None:
        with database.connect() as db:
            watches.save_query(db, slot("19:00").query, QueryRecord(NOON))
            events.save_states(db, {slot("19:00"): SlotState()})
            raise RuntimeError

    with pytest.raises(RuntimeError):
        save()
    assert watches.queries() == {}
