"""SQLite 저장소. 계정, 비밀번호, 결제 정보를 담는 열은 두지 않는다."""

from __future__ import annotations

import datetime as dt
import sqlite3
from collections.abc import Generator, Iterable
from contextlib import contextmanager
from pathlib import Path

from ticket_assistant.config.settings import AppSettings
from ticket_assistant.models import HistoryEntry, OpeningRule, ReservationPlan, ReservationPreset

SCHEMA_VERSION = 1

_SCHEMA = """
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


class DatabaseVersionError(RuntimeError):
    """더 새로운 버전의 앱이 만든 데이터베이스."""


def _utc(value: dt.datetime) -> str:
    return value.astimezone(dt.UTC).isoformat(timespec="microseconds")


class Repository:
    """호출마다 연결을 열어 GUI 스레드와 엔진 스레드에서 함께 쓸 수 있다."""

    def __init__(self, path: Path) -> None:
        self._path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode = WAL")
        self._migrate()

    @contextmanager
    def _connect(self) -> Generator[sqlite3.Connection]:
        db = sqlite3.connect(self._path, timeout=5)
        try:
            with db:
                yield db
        finally:
            db.close()

    def _migrate(self) -> None:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise DatabaseVersionError(
                    f"더 새로운 버전의 앱이 만든 자료입니다(버전 {version}). 앱을 업데이트해 주세요."
                )
            if version == 0:
                for statement in _SCHEMA.split(";"):
                    if statement.strip():
                        db.execute(statement)
                db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    # 예약 계획 -----------------------------------------------------------

    def save_plan(self, plan: ReservationPlan) -> None:
        with self._connect() as db:
            db.execute(
                "INSERT INTO plans (id, provider, opening_at, armed, payload) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT (id) DO UPDATE SET provider = excluded.provider, "
                "opening_at = excluded.opening_at, armed = excluded.armed, "
                "payload = excluded.payload",
                (
                    plan.id,
                    plan.provider,
                    _utc(plan.opening_datetime),
                    plan.armed,
                    plan.model_dump_json(),
                ),
            )

    def set_armed(self, plan_id: str, armed: bool) -> None:
        """기다리는 중인지만 바꾼다. 그 사이 다른 스레드가 고치거나 지운 내용을 되돌리지 않는다."""
        with self._connect() as db:
            db.execute(
                "UPDATE plans SET armed = ?, payload = json_set(payload, '$.armed', json(?)) "
                "WHERE id = ?",
                (armed, "true" if armed else "false", plan_id),
            )

    def plans(self) -> list[ReservationPlan]:
        with self._connect() as db:
            rows = db.execute("SELECT payload FROM plans ORDER BY opening_at, id").fetchall()
        return [ReservationPlan.model_validate_json(row[0]) for row in rows]

    def plan(self, plan_id: str) -> ReservationPlan | None:
        with self._connect() as db:
            row = db.execute("SELECT payload FROM plans WHERE id = ?", (plan_id,)).fetchone()
        return ReservationPlan.model_validate_json(row[0]) if row else None

    def delete_plan(self, plan_id: str) -> None:
        with self._connect() as db:
            db.execute("DELETE FROM plans WHERE id = ?", (plan_id,))

    # 조건 프리셋 ---------------------------------------------------------

    def save_preset(self, preset: ReservationPreset) -> None:
        """같은 이름이 있으면 덮어쓴다."""
        with self._connect() as db:
            db.execute(
                "INSERT INTO presets (id, name, payload) VALUES (?, ?, ?) "
                "ON CONFLICT (name) DO UPDATE SET id = excluded.id, payload = excluded.payload",
                (preset.id, preset.name, preset.model_dump_json()),
            )

    def presets(self) -> list[ReservationPreset]:
        with self._connect() as db:
            rows = db.execute("SELECT payload FROM presets ORDER BY name").fetchall()
        return [ReservationPreset.model_validate_json(row[0]) for row in rows]

    def delete_preset(self, preset_id: str) -> None:
        with self._connect() as db:
            db.execute("DELETE FROM presets WHERE id = ?", (preset_id,))

    # 지점별 오픈 규칙 ----------------------------------------------------

    def save_opening_rule(self, rule: OpeningRule) -> None:
        with self._connect() as db:
            db.execute(
                "INSERT INTO opening_rules (id, provider, branch, payload) VALUES (?, ?, ?, ?) "
                "ON CONFLICT (provider, branch) DO UPDATE SET id = excluded.id, "
                "payload = excluded.payload",
                (rule.id, rule.provider, rule.branch, rule.model_dump_json()),
            )

    def add_opening_rules(self, rules: Iterable[OpeningRule]) -> None:
        """처음 보는 규칙만 넣는다. 사용자가 넣거나 고치거나 지운 것은 건드리지 않는다."""
        with self._connect() as db:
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
        with self._connect() as db:
            rows = db.execute(
                "SELECT payload FROM opening_rules WHERE ? IS NULL OR provider = ? "
                "ORDER BY provider, branch",
                (provider, provider),
            ).fetchall()
        return [OpeningRule.model_validate_json(row[0]) for row in rows]

    def delete_opening_rule(self, rule_id: str) -> None:
        with self._connect() as db:
            db.execute("DELETE FROM opening_rules WHERE id = ?", (rule_id,))

    # 이력 ----------------------------------------------------------------

    def add_history(self, entry: HistoryEntry) -> None:
        with self._connect() as db:
            db.execute(
                "INSERT INTO history (id, plan_id, finished_at, final_state, payload) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    entry.id,
                    entry.plan_id,
                    _utc(entry.finished_at),
                    entry.final_state,
                    entry.model_dump_json(),
                ),
            )

    def history(self, limit: int = 500) -> list[HistoryEntry]:
        with self._connect() as db:
            rows = db.execute(
                "SELECT payload FROM history ORDER BY finished_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [HistoryEntry.model_validate_json(row[0]) for row in rows]

    def clear_history(self) -> None:
        with self._connect() as db:
            db.execute("DELETE FROM history")

    # 설정 ----------------------------------------------------------------

    def load_settings(self) -> AppSettings:
        with self._connect() as db:
            row = db.execute("SELECT payload FROM settings WHERE key = 'app'").fetchone()
        return AppSettings.model_validate_json(row[0]) if row else AppSettings()

    def save_settings(self, settings: AppSettings) -> None:
        with self._connect() as db:
            db.execute(
                "INSERT INTO settings (key, payload) VALUES ('app', ?) "
                "ON CONFLICT (key) DO UPDATE SET payload = excluded.payload",
                (settings.model_dump_json(),),
            )
