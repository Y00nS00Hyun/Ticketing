"""감시 작업과 우선순위 목록."""

import datetime as dt

import pytest
from pydantic import ValidationError

from ticket_assistant.models import (
    KST,
    ChannelId,
    MatchMode,
    ReservationPreference,
    SlotKey,
    SlotPriority,
    SlotQuery,
    WatchProduct,
    WatchStatus,
    WatchTask,
)

SITE = "http://127.0.0.1:9"
LAB = WatchProduct(id="lab", branch="연습 1호점", name="사라진 연구원")
TRAIN = WatchProduct(id="train", name="자정의 열차")
SATURDAY, SUNDAY = dt.date(2027, 1, 30), dt.date(2027, 1, 31)


def item(start, end=None, *, product=LAB, dates=(SATURDAY,)) -> SlotPriority:
    time = dt.time.fromisoformat
    return SlotPriority(
        product=product, dates=dates, start=time(start), end=time(end) if end else None
    )


def slot(time, *, product="lab", day=SATURDAY, site=SITE) -> SlotKey:
    return SlotKey(SlotQuery(site, product, day), dt.time.fromisoformat(time))


def wish(*items, mode=MatchMode.BEST_AVAILABLE) -> ReservationPreference:
    return ReservationPreference(provider="mock_escape", site_url=SITE, priorities=items, mode=mode)


def at(day, time) -> dt.datetime:
    return dt.datetime.combine(day, dt.time.fromisoformat(time), tzinfo=KST)


def test_range_includes_both_ends():
    evening = item("18:00", "20:00")
    assert [
        t for t in ("17:59", "18:00", "19:10", "20:00", "20:01") if evening.covers(slot(t))
    ] == [
        "18:00",
        "19:10",
        "20:00",
    ]


def test_range_over_midnight_is_refused():
    with pytest.raises(ValidationError, match="둘로 나눠"):
        item("23:00", "01:00")


def test_dates_are_sorted_once():
    assert item("19:00", dates=(SUNDAY, SATURDAY, SUNDAY)).dates == (SATURDAY, SUNDAY)
    with pytest.raises(ValidationError):
        item("19:00", dates=())


def test_slot_in_several_items_takes_the_highest_rank():
    wishes = wish(item("19:00"), item("17:00", "20:00"), item("18:00", product=TRAIN))
    assert wishes.rank_of(slot("19:00")) == 0
    assert wishes.rank_of(slot("17:30")) == 1
    assert wishes.rank_of(slot("18:00", product="train")) == 2
    assert wishes.rank_of(slot("21:00")) is None
    assert wishes.rank_of(slot("19:00", day=SUNDAY)) is None
    assert wishes.rank_of(slot("19:00", site="http://127.0.0.1:10")) is None


def test_order_can_differ_between_dates():
    wishes = wish(
        item("19:00", dates=(SATURDAY,)),
        item("16:00", dates=(SUNDAY,)),
        item("16:00", dates=(SATURDAY,)),
        item("19:00", dates=(SUNDAY,)),
    )
    assert wishes.rank_of(slot("19:00")) < wishes.rank_of(slot("16:00"))
    assert wishes.rank_of(slot("16:00", day=SUNDAY)) < wishes.rank_of(slot("19:00", day=SUNDAY))


def test_same_date_is_asked_once_with_the_highest_rank():
    wishes = wish(item("19:00", dates=(SUNDAY,)), item("16:00", dates=(SATURDAY, SUNDAY)))
    assert wishes.queries(at(SATURDAY, "09:00")) == {
        SlotQuery(SITE, "lab", SUNDAY): 0,
        SlotQuery(SITE, "lab", SATURDAY): 1,
    }


def test_strict_mode_asks_only_for_the_first_item():
    wishes = wish(item("19:00"), item("16:00", dates=(SUNDAY,)), mode=MatchMode.STRICT_PRIORITY)
    assert wishes.queries(at(SATURDAY, "09:00")) == {SlotQuery(SITE, "lab", SATURDAY): 0}


def test_past_dates_are_no_longer_asked():
    wishes = wish(item("10:00", "11:00", dates=(SATURDAY, SUNDAY)))
    assert len(wishes.queries(at(SATURDAY, "10:59"))) == 2
    assert list(wishes.queries(at(SATURDAY, "11:00"))) == [SlotQuery(SITE, "lab", SUNDAY)]
    assert wishes.queries(at(SUNDAY, "11:00")) == {}


def test_task_runs_only_between_its_times():
    task = WatchTask(
        preference=wish(item("19:00")),
        status=WatchStatus.ACTIVE,
        starts_at=at(SATURDAY, "09:00"),
        ends_at=at(SATURDAY, "12:00"),
    )
    assert [task.is_running(at(SATURDAY, t)) for t in ("08:59", "09:00", "11:59", "12:00")] == [
        False,
        True,
        True,
        False,
    ]
    assert not task.model_copy(update={"status": WatchStatus.PAUSED}).is_running(
        at(SATURDAY, "10:00")
    )
    assert "종료 시각" in task.over_reason(at(SATURDAY, "12:00"))
    assert "희망 시각" in WatchTask(preference=wish(item("19:00"))).over_reason(
        at(SATURDAY, "19:00")
    )


def test_period_must_not_be_reversed():
    with pytest.raises(ValidationError, match="뒤여야"):
        WatchTask(
            preference=wish(item("19:00")),
            starts_at=at(SATURDAY, "12:00"),
            ends_at=at(SATURDAY, "12:00"),
        )


def test_in_app_alert_cannot_be_dropped():
    task = WatchTask(preference=wish(item("19:00")), channels=(ChannelId.SOUND,))
    assert task.channels == (ChannelId.APP, ChannelId.SOUND)


@pytest.mark.parametrize("seconds", [0, 1801])
def test_interval_has_limits(seconds):
    with pytest.raises(ValidationError):
        WatchTask(preference=wish(item("19:00")), interval_seconds=seconds)


def test_task_survives_being_written_down():
    task = WatchTask(
        preference=wish(
            item("19:00"), item("17:00", "18:00", product=TRAIN, dates=(SUNDAY, SATURDAY))
        ),
        starts_at=at(SATURDAY, "09:00"),
    )
    assert WatchTask.model_validate_json(task.model_dump_json()) == task
    assert task.title == "연습 1호점 · 사라진 연구원 외 1개"


def test_names_of_queries_and_slots_can_be_read_back():
    key = slot("19:05")
    assert SlotKey.parse(str(key)) == key
    assert SlotQuery.parse(str(key.query)) == key.query
    assert key.starts_at == at(SATURDAY, "19:05")
    with pytest.raises(ValidationError):
        WatchProduct(id="a|b", name="구분 기호가 든 이름")
