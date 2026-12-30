"""감시 작업, 그리고 조회와 예약처의 대기 시각.

응답 하나로 바뀌는 것을 한꺼번에 저장해야 하므로, 쓰는 함수는 열려 있는 연결을 받는다.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
from dataclasses import dataclass

from ticket_assistant.models import SlotQuery, WatchTask
from ticket_assistant.services.repository import Repository, utc_text


@dataclass(frozen=True, slots=True)
class QueryRecord:
    """조회 하나를 마지막으로 물은 시각과 잇따른 실패 수."""

    asked_at: dt.datetime
    failures: int = 0


@dataclass(frozen=True, slots=True)
class SiteHold:
    """예약처에 이 시각 전에는 묻지 않는다."""

    retry_at: dt.datetime
    reason: str = ""


class WatchRepository:
    def __init__(self, database: Repository) -> None:
        self._database = database

    # 감시 작업 ------------------------------------------------------------

    def tasks(self) -> tuple[list[WatchTask], dict[str, ValueError]]:
        """(만든 순서대로 읽은 작업, 읽을 수 없는 작업의 id와 까닭)"""
        with self._database.connect() as db:
            rows = db.execute("SELECT id, payload FROM watch_tasks ORDER BY rowid").fetchall()
        tasks, unreadable = [], {}
        for task_id, payload in rows:
            try:
                tasks.append(WatchTask.model_validate_json(payload))
            except ValueError as error:
                unreadable[task_id] = error
        return tasks, unreadable

    def save_task(self, db: sqlite3.Connection, task: WatchTask) -> None:
        db.execute(
            "INSERT INTO watch_tasks (id, provider, status, payload) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (id) DO UPDATE SET provider = excluded.provider, "
            "status = excluded.status, payload = excluded.payload",
            (task.id, task.preference.provider, task.status, task.model_dump_json()),
        )

    def delete_task(self, db: sqlite3.Connection, task_id: str) -> None:
        db.execute("DELETE FROM watch_tasks WHERE id = ?", (task_id,))

    # 조회와 예약처의 대기 시각 ------------------------------------------------

    def queries(self) -> dict[SlotQuery, QueryRecord]:
        with self._database.connect() as db:
            rows = db.execute("SELECT query, asked_at, failures FROM watch_queries").fetchall()
        return {
            SlotQuery.parse(query): QueryRecord(dt.datetime.fromisoformat(asked_at), failures)
            for query, asked_at, failures in rows
        }

    def save_query(self, db: sqlite3.Connection, query: SlotQuery, record: QueryRecord) -> None:
        db.execute(
            "INSERT INTO watch_queries (query, site_url, asked_at, failures) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (query) DO UPDATE SET asked_at = excluded.asked_at, "
            "failures = excluded.failures",
            (str(query), query.site_url, utc_text(record.asked_at), record.failures),
        )

    def holds(self) -> dict[str, SiteHold]:
        with self._database.connect() as db:
            rows = db.execute("SELECT site_url, retry_at, payload FROM watch_sites").fetchall()
        return {
            site_url: SiteHold(dt.datetime.fromisoformat(retry_at), reason)
            for site_url, retry_at, reason in rows
        }

    def save_hold(self, db: sqlite3.Connection, site_url: str, hold: SiteHold) -> None:
        db.execute(
            "INSERT INTO watch_sites (site_url, retry_at, payload) VALUES (?, ?, ?) "
            "ON CONFLICT (site_url) DO UPDATE SET retry_at = excluded.retry_at, "
            "payload = excluded.payload",
            (site_url, utc_text(hold.retry_at), hold.reason),
        )

    # 정리 -----------------------------------------------------------------

    def delete_site(self, db: sqlite3.Connection, site_url: str) -> None:
        db.execute("DELETE FROM watch_queries WHERE site_url = ?", (site_url,))
        db.execute("DELETE FROM watch_sites WHERE site_url = ?", (site_url,))

    def tidy(self, db: sqlite3.Connection, now: dt.datetime) -> None:
        """지난 날짜의 조회와 지난 대기 시각을 지운다. 조회의 이름은 날짜로 끝난다."""
        today = now.date().isoformat()
        db.execute("DELETE FROM watch_queries WHERE substr(query, -10) < ?", (today,))
        db.execute("DELETE FROM watch_sites WHERE retry_at < ?", (utc_text(now),))
