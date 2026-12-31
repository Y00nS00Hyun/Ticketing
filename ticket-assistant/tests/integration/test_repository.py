import datetime as dt
import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest

from tests.support import NOON, make_plan
from ticket_assistant.adapters.generic import GenericAdapter
from ticket_assistant.adapters.keyescape import OPEN_TIMES
from ticket_assistant.adapters.registry import ProviderRegistry
from ticket_assistant.config.settings import AppSettings, BrowserKind, ProviderSettings
from ticket_assistant.models import HistoryEntry, HistoryStep, OpeningRule, ReservationPreset
from ticket_assistant.services.opening_rules import seed_opening_rules
from ticket_assistant.services.repository import DatabaseVersionError, Repository


@pytest.fixture
def repository(tmp_path):
    return Repository(tmp_path / "한글 폴더" / "예약.db")


def test_plans_are_saved_updated_ordered_and_deleted(repository):
    later = make_plan(product_name="나중", opening_datetime=NOON + dt.timedelta(days=1))
    sooner = make_plan(product_name="먼저")
    for plan in (later, sooner):
        repository.save_plan(plan)
    assert [p.product_name for p in repository.plans()] == ["먼저", "나중"]

    repository.save_plan(sooner.model_copy(update={"party_size": 3, "armed": True}))
    stored = repository.plan(sooner.id)
    assert (stored.party_size, stored.armed) == (3, True)

    repository.delete_plan(sooner.id)
    assert repository.plan(sooner.id) is None


def test_waiting_mark_changes_nothing_else(repository):
    plan = make_plan(product_name="한글 '이름'", price_limit=30_000, memo="줄\n바꿈")
    repository.save_plan(plan)
    repository.set_armed(plan.id, True)
    assert repository.plan(plan.id) == plan.model_copy(update={"armed": True})
    repository.set_armed(plan.id, False)
    assert repository.plan(plan.id) == plan
    repository.delete_plan(plan.id)
    repository.set_armed(plan.id, True)
    assert repository.plans() == []


def test_plans_in_different_time_zones_sort_by_the_real_moment(repository):
    utc = make_plan(product_name="UTC", opening_datetime=dt.datetime(2027, 1, 20, 2, tzinfo=dt.UTC))
    repository.save_plan(make_plan(product_name="KST"))  # 2027-01-20 12:00 KST = 03:00 UTC
    repository.save_plan(utc)
    assert [p.product_name for p in repository.plans()] == ["UTC", "KST"]


def test_preset_with_the_same_name_is_replaced(repository):
    for party_size in (2, 4):
        plan = make_plan(party_size=party_size)
        repository.save_preset(ReservationPreset.from_plan("주말", plan))
    presets = repository.presets()
    assert [p.party_size for p in presets] == [4]
    repository.delete_preset(presets[0].id)
    assert repository.presets() == []


def test_history_keeps_steps_and_newest_first(repository):
    for minutes in (0, 5):
        at = NOON + dt.timedelta(minutes=minutes)
        repository.add_history(
            HistoryEntry(
                plan_id="p",
                provider="mock_ticket",
                title=str(minutes),
                final_state="COMPLETED",
                started_at=NOON,
                finished_at=at,
                steps=[HistoryStep(at=at, from_state="IDLE", to_state="INITIALIZING")],
            )
        )
    entries = repository.history()
    assert [e.title for e in entries] == ["5", "0"]
    assert entries[0].steps[0].to_state == "INITIALIZING"
    repository.clear_history()
    assert repository.history() == []


def test_settings_round_trip_and_defaults(repository):
    assert repository.load_settings() == AppSettings()
    changed = AppSettings(
        browser=BrowserKind.EDGE,
        providers={"keyescape": ProviderSettings(capabilities={"observe_page": True})},
    )
    repository.save_settings(changed)
    assert repository.load_settings() == changed


def test_opening_rules_are_seeded_once_and_user_edits_survive(repository):
    seed_opening_rules(repository)
    rules = {r.branch: r for r in repository.opening_rules("keyescape")}
    assert set(rules) == set(OPEN_TIMES)
    assert rules["홍대점"].open_time == dt.time(20)
    assert rules["홍대점"].days_before is None

    repository.save_opening_rule(rules["홍대점"].model_copy(update={"days_before": 7}))
    repository.delete_opening_rule(rules["강남점"].id)
    seed_opening_rules(repository)
    after = {r.branch: r for r in repository.opening_rules("keyescape")}
    assert after["홍대점"].days_before == 7
    assert "강남점" not in after


def test_rules_of_a_provider_added_later_are_seeded_too(repository):
    """앱을 쓰던 PC에 새 예약처가 들어와도 그 규칙이 보인다. 사용자가 먼저 넣은 것은 그대로 둔다."""
    seed_opening_rules(repository)
    own = OpeningRule(provider="new", branch="본점", open_time=dt.time(9))
    repository.save_opening_rule(own)

    class New(GenericAdapter):
        id = "new"
        opening_rules = tuple(
            OpeningRule(provider="new", branch=branch, open_time=dt.time(20))
            for branch in ("본점", "2호점")
        )

    seed_opening_rules(repository, ProviderRegistry([New()]))
    hours = {rule.branch: rule.open_time.hour for rule in repository.opening_rules("new")}
    assert hours == {"본점": 9, "2호점": 20}


def test_rule_for_the_same_branch_is_replaced(repository):
    for hour in (18, 19):
        repository.save_opening_rule(
            OpeningRule(provider="generic", branch="A", open_time=dt.time(hour))
        )
    assert [r.open_time.hour for r in repository.opening_rules("generic")] == [19]


def test_reopening_keeps_data_and_newer_schema_is_refused(tmp_path):
    path = tmp_path / "x.db"
    plan = make_plan()
    Repository(path).save_plan(plan)
    assert Repository(path).plans() == [plan]

    db = sqlite3.connect(path)
    db.execute("PRAGMA user_version = 99")
    db.close()
    with pytest.raises(DatabaseVersionError, match="업데이트"):
        Repository(path)


@pytest.fixture
def version_one(tmp_path) -> Path:
    """버전 1의 앱이 쓰던 자료 파일."""
    path = tmp_path / "reservations.db"
    dump = Path(__file__).parents[1] / "fixtures" / "reservations_v1.sql"
    with closing(sqlite3.connect(path)) as db:
        db.executescript(dump.read_text(encoding="utf-8"))
    return path


def tables(path: Path) -> set[str]:
    with closing(sqlite3.connect(path)) as db:
        return {name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def test_data_from_the_first_version_is_kept_and_backed_up(version_one):
    before = tables(version_one)
    repository = Repository(version_one)
    assert repository.plans()[0].product_name == "쓰던 예약"
    assert repository.plans()[0].armed
    assert repository.presets()[0].name == "주말"
    assert repository.history()[0].title == "지난 예약"
    assert repository.load_settings().login_lead_minutes == 25
    assert len(repository.opening_rules()) == 3
    assert {"watch_tasks", "availability_snapshots", "notification_history"} <= tables(version_one)

    backup = version_one.with_name("reservations.v1.db")
    assert tables(backup) == before
    with closing(sqlite3.connect(backup)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (1,)
        assert db.execute("SELECT count(*) FROM plans").fetchone() == (1,)
    assert {p.name for p in version_one.parent.iterdir()} == {version_one.name, backup.name}


def test_reopening_does_not_back_up_again(version_one):
    Repository(version_one)
    backup = version_one.with_name("reservations.v1.db")
    backup.unlink()
    assert len(Repository(version_one).plans()) == 1
    assert not backup.exists()


def test_new_file_needs_no_backup(tmp_path):
    Repository(tmp_path / "reservations.db")
    assert [p.name for p in tmp_path.iterdir()] == ["reservations.db"]


def test_data_is_untouched_when_the_backup_cannot_be_made(version_one, monkeypatch):
    def fail(*_):
        raise PermissionError("사본을 만들 수 없다")

    monkeypatch.setattr(os, "replace", fail)
    before = tables(version_one)
    with pytest.raises(PermissionError):
        Repository(version_one)
    assert tables(version_one) == before


def test_backup_is_deleted_after_a_month_or_with_the_history(version_one):
    repository = Repository(version_one)
    backup = version_one.with_name("reservations.v1.db")
    made = dt.datetime.fromtimestamp(backup.stat().st_mtime, dt.UTC)
    repository.delete_backups(older_than=made)
    assert backup.exists()
    repository.delete_backups(older_than=made + dt.timedelta(seconds=1))
    assert not backup.exists()

    backup.write_bytes(b"")
    repository.clear_history()
    assert not backup.exists()


def test_two_threads_can_write_together(repository):
    plans = [make_plan(product_name=str(n)) for n in range(60)]
    with ThreadPoolExecutor(6) as pool:
        list(pool.map(repository.save_plan, plans))
    assert len(repository.plans()) == 60
