"""SQLite 저장소. 계정, 비밀번호, 결제 정보를 담는 열은 두지 않는다."""

from __future__ import annotations

import datetime as dt
import logging
import os
import sqlite3
from collections.abc import Generator, Iterable
from contextlib import closing, contextmanager
from pathlib import Path

from ticket_assistant.config.settings import AppSettings
from ticket_assistant.models import HistoryEntry, OpeningRule, ReservationPlan, ReservationPreset

logger = logging.getLogger(__name__)

BACKUP_KEPT = dt.timedelta(days=30)

_PLANS = """
CREATE TABLE plans (
    id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    opening_at TEXT NOT NULL,
    armed INTEGER NOT NULL,
    payload TEXT NOT NULL
);
CREATE INDEX plans_by_opening ON plans(opening_at);
CREATE TABLE presets (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    payload TEXT NOT NULL
);
CREATE TABLE opening_rules (
    id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    branch TEXT NOT NULL,
    payload TEXT NOT NULL,
    UNIQUE (provider, branch)
);
CREATE TABLE history (
    id TEXT PRIMARY KEY,
    plan_id TEXT NOT NULL,
    finished_at TEXT NOT NULL,
    final_state TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE INDEX history_by_time ON history(finished_at);
CREATE TABLE settings (
    key TEXT PRIMARY KEY,
    payload TEXT NOT NULL
);
"""

# 이 표들은 repositories 폴더의 저장소가 쓴다. 파일 하나에 버전이 하나뿐이라 여기서 함께 만든다.
_WATCHES = """
CREATE TABLE watch_tasks (
    id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    status TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE TABLE watch_queries (
    query TEXT PRIMARY KEY,
    site_url TEXT NOT NULL,
    asked_at TEXT NOT NULL,
    failures INTEGER NOT NULL
);
CREATE TABLE watch_sites (
    site_url TEXT PRIMARY KEY,
    retry_at TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE TABLE availability_snapshots (
    slot TEXT PRIMARY KEY,
    query TEXT NOT NULL,
    starts_at TEXT NOT NULL,
    status TEXT,
    confirmed_at TEXT,
    opening INTEGER NOT NULL,
    misses INTEGER NOT NULL,
    absences INTEGER NOT NULL,
    payload TEXT NOT NULL
);
CREATE INDEX snapshots_by_query ON availability_snapshots(query);
CREATE TABLE availability_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    kind TEXT NOT NULL,
    task_id TEXT,
    slot TEXT,
    payload TEXT NOT NULL
);
CREATE INDEX events_by_time ON availability_events(at);
CREATE TABLE notification_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    alert_id TEXT NOT NULL,
    channel TEXT NOT NULL,
    status TEXT NOT NULL,
    attempts INTEGER NOT NULL,
    updated_at TEXT NOT NULL,
    task_id TEXT,
    run INTEGER,
    slot TEXT,
    opening INTEGER,
    payload TEXT NOT NULL,
    UNIQUE (task_id, run, slot, opening, channel)
);
CREATE INDEX notifications_by_alert ON notification_history(alert_id);
"""

# 버전 0에서 1로, 1에서 2로. 이미 쓰는 자료가 있으므로 앞의 것은 고치지 않고 뒤에 더한다.
_STEPS = (_PLANS, _WATCHES)
SCHEMA_VERSION = len(_STEPS)


class DatabaseVersionError(RuntimeError):
    """더 새로운 버전의 앱이 만든 데이터베이스."""


def utc_text(value: dt.datetime) -> str:
    """시간대가 달라도 글자 순서가 시간 순서와 같게 적는다."""
    return value.astimezone(dt.UTC).isoformat(timespec="microseconds")


class Repository:
    """호출마다 연결을 열어 GUI 스레드와 엔진 스레드에서 함께 쓸 수 있다."""

    def __init__(self, path: Path) -> None:
        self._path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode = WAL")
        self._back_up()
        self._migrate()

    @contextmanager
    def connect(self) -> Generator[sqlite3.Connection]:
        """안에서 한 일을 끝날 때 한꺼번에 저장한다. 오류가 나면 모두 되돌린다."""
        db = sqlite3.connect(self._path, timeout=5)
        try:
            with db:
                yield db
        finally:
            db.close()

    def _backup_path(self, version: int) -> Path:
        return self._path.with_name(f"{self._path.stem}.v{version}{self._path.suffix}")

    def _back_up(self) -> None:
        """자료의 구조를 바꾸기 전에 사본을 남긴다. 구조를 바꾸면 이전 버전의 앱이 열지 못한다.

        구조를 바꾸는 연결에서 사본을 만들면 자기가 건 잠금을 기다리며 멈추므로 연결을 따로 연다.
        """
        with closing(sqlite3.connect(self._path, timeout=5)) as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if not 0 < version < SCHEMA_VERSION:
                return
            target = self._backup_path(version)
            unfinished = target.with_suffix(".part")
            unfinished.unlink(missing_ok=True)
            with closing(sqlite3.connect(unfinished)) as copy:
                db.backup(copy)
        os.replace(unfinished, target)
        logger.info("자료의 구조를 바꾸기 전에 사본을 남겼습니다: %s", target.name)

    def _migrate(self) -> None:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise DatabaseVersionError(
                    f"더 새로운 버전의 앱이 만든 자료입니다(버전 {version}). 앱을 업데이트해 주세요."
                )
            for step in _STEPS[version:]:
                for statement in step.split(";"):
                    if statement.strip():
                        db.execute(statement)
            if version < SCHEMA_VERSION:
                db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def delete_backups(self, older_than: dt.datetime | None = None) -> None:
        """구조를 바꾸기 전의 사본을 지운다. 사본에도 지난 예약과 이력이 들어 있다."""
        for version in range(1, SCHEMA_VERSION):
            path = self._backup_path(version)
            try:
                made = dt.datetime.fromtimestamp(path.stat().st_mtime, dt.UTC)
                if older_than is None or made < older_than:
                    path.unlink()
            except FileNotFoundError:
                continue
            except OSError as error:
                logger.warning("자료의 사본을 지우지 못했습니다: %s", error)

    # 예약 계획 -----------------------------------------------------------

    def save_plan(self, plan: ReservationPlan) -> None:
        with self.connect() as db:
            db.execute(
                "INSERT INTO plans (id, provider, opening_at, armed, payload) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT (id) DO UPDATE SET provider = excluded.provider, "
                "opening_at = excluded.opening_at, armed = excluded.armed, "
                "payload = excluded.payload",
                (
                    plan.id,
                    plan.provider,
                    utc_text(plan.opening_datetime),
                    plan.armed,
                    plan.model_dump_json(),
                ),
            )

    def set_armed(self, plan_id: str, armed: bool) -> None:
        """기다리는 중인지만 바꾼다. 그 사이 다른 스레드가 고치거나 지운 내용을 되돌리지 않는다."""
        with self.connect() as db:
            db.execute(
                "UPDATE plans SET armed = ?, payload = json_set(payload, '$.armed', json(?)) "
                "WHERE id = ?",
                (armed, "true" if armed else "false", plan_id),
            )

    def plans(self) -> list[ReservationPlan]:
        with self.connect() as db:
            rows = db.execute("SELECT payload FROM plans ORDER BY opening_at, id").fetchall()
        return [ReservationPlan.model_validate_json(row[0]) for row in rows]

    def plan(self, plan_id: str) -> ReservationPlan | None:
        with self.connect() as db:
            row = db.execute("SELECT payload FROM plans WHERE id = ?", (plan_id,)).fetchone()
        return ReservationPlan.model_validate_json(row[0]) if row else None

    def delete_plan(self, plan_id: str) -> None:
        with self.connect() as db:
            db.execute("DELETE FROM plans WHERE id = ?", (plan_id,))

    # 조건 프리셋 ---------------------------------------------------------

    def save_preset(self, preset: ReservationPreset) -> None:
        """같은 이름이 있으면 덮어쓴다."""
        with self.connect() as db:
            db.execute(
                "INSERT INTO presets (id, name, payload) VALUES (?, ?, ?) "
                "ON CONFLICT (name) DO UPDATE SET id = excluded.id, payload = excluded.payload",
                (preset.id, preset.name, preset.model_dump_json()),
            )

    def presets(self) -> list[ReservationPreset]:
        with self.connect() as db:
            rows = db.execute("SELECT payload FROM presets ORDER BY name").fetchall()
        return [ReservationPreset.model_validate_json(row[0]) for row in rows]

    def delete_preset(self, preset_id: str) -> None:
        with self.connect() as db:
            db.execute("DELETE FROM presets WHERE id = ?", (preset_id,))

    # 지점별 오픈 규칙 ----------------------------------------------------

    def save_opening_rule(self, rule: OpeningRule) -> None:
        with self.connect() as db:
            db.execute(
                "INSERT INTO opening_rules (id, provider, branch, payload) VALUES (?, ?, ?, ?) "
                "ON CONFLICT (provider, branch) DO UPDATE SET id = excluded.id, "
                "payload = excluded.payload",
                (rule.id, rule.provider, rule.branch, rule.model_dump_json()),
            )

    def add_opening_rules(self, rules: Iterable[OpeningRule]) -> None:
        """처음 보는 규칙만 넣는다. 사용자가 넣거나 고치거나 지운 것은 건드리지 않는다."""
        with self.connect() as db:
            for rule in rules:
                noted = db.execute(
                    "INSERT OR IGNORE INTO settings (key, payload) VALUES (?, 'true')",
                    (f"opening-rule:{rule.provider}:{rule.branch}",),
                )
                if noted.rowcount:
                    db.execute(
                        "INSERT OR IGNORE INTO opening_rules (id, provider, branch, payload) "
                        "VALUES (?, ?, ?, ?)",
                        (rule.id, rule.provider, rule.branch, rule.model_dump_json()),
                    )

    def opening_rules(self, provider: str | None = None) -> list[OpeningRule]:
        with self.connect() as db:
            rows = db.execute(
                "SELECT payload FROM opening_rules WHERE ? IS NULL OR provider = ? "
                "ORDER BY provider, branch",
                (provider, provider),
            ).fetchall()
        return [OpeningRule.model_validate_json(row[0]) for row in rows]

    def delete_opening_rule(self, rule_id: str) -> None:
        with self.connect() as db:
            db.execute("DELETE FROM opening_rules WHERE id = ?", (rule_id,))

    # 이력 ----------------------------------------------------------------

    def add_history(self, entry: HistoryEntry) -> None:
        with self.connect() as db:
            db.execute(
                "INSERT INTO history (id, plan_id, finished_at, final_state, payload) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    entry.id,
                    entry.plan_id,
                    utc_text(entry.finished_at),
                    entry.final_state,
                    entry.model_dump_json(),
                ),
            )

    def history(self, limit: int = 500) -> list[HistoryEntry]:
        with self.connect() as db:
            rows = db.execute(
                "SELECT payload FROM history ORDER BY finished_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [HistoryEntry.model_validate_json(row[0]) for row in rows]

    def clear_history(self) -> None:
        with self.connect() as db:
            db.execute("DELETE FROM history")
        self.delete_backups()

    # 설정 ----------------------------------------------------------------

    def load_settings(self) -> AppSettings:
        with self.connect() as db:
            row = db.execute("SELECT payload FROM settings WHERE key = 'app'").fetchone()
        return AppSettings.model_validate_json(row[0]) if row else AppSettings()

    def save_settings(self, settings: AppSettings) -> None:
        with self.connect() as db:
            db.execute(
                "INSERT INTO settings (key, payload) VALUES ('app', ?) "
                "ON CONFLICT (key) DO UPDATE SET payload = excluded.payload",
                (settings.model_dump_json(),),
            )
