"""회차 상태, 감시 이력, 알림 기록.

응답 하나로 바뀌는 것을 한꺼번에 저장해야 하므로, 쓰는 함수는 열려 있는 연결을 받는다.
"""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from ticket_assistant.models import (
    AlertContent,
    AlertStatus,
    AvailabilityEvent,
    AvailabilityStatus,
    ChannelId,
    SlotKey,
    SlotQuery,
    SlotState,
    WatchEventKind,
    WatchTask,
)
from ticket_assistant.services.repository import Repository, utc_text

KEPT = dt.timedelta(days=90)
"""이력과 알림 기록을 두는 기간."""

_SELECT_ROWS = (
    "SELECT id, alert_id, channel, status, attempts, updated_at, task_id, run, slot, opening, "
    "payload FROM notification_history "
)
_WITH_STATUS = "WHERE status IN (SELECT value FROM json_each(?)) "


@dataclass(frozen=True, slots=True)
class AlertRow:
    """채널 하나로 보내는 회차 하나. 문제 알림이면 작업부터 열림 번호까지 비어 있다."""

    alert_id: str
    channel: ChannelId
    content: AlertContent
    updated_at: dt.datetime
    task_id: str | None = None
    run: int | None = None
    slot: SlotKey | None = None
    opening: int | None = None
    status: AlertStatus = AlertStatus.PENDING
    attempts: int = 0
    id: int | None = None

    @property
    def key(self) -> tuple[str | None, int | None, SlotKey | None, int | None, ChannelId]:
        return self.task_id, self.run, self.slot, self.opening, self.channel

    @classmethod
    def of(cls, row: tuple) -> AlertRow:
        row_id, alert_id, channel, status, attempts, updated, task_id, run, slot, opening, text = (
            row
        )
        return cls(
            alert_id,
            ChannelId(channel),
            AlertContent.model_validate_json(text),
            dt.datetime.fromisoformat(updated),
            task_id,
            run,
            SlotKey.parse(slot) if slot else None,
            opening,
            AlertStatus(status),
            attempts,
            row_id,
        )


@dataclass(frozen=True, slots=True)
class HistoryLine:
    """감시 이력 화면의 한 줄. 사건이거나, 채널 하나로 보낸 알림 한 통이다."""

    at: dt.datetime
    event: AvailabilityEvent | None = None
    alert: tuple[AlertRow, ...] = ()


def _time(text: str | None) -> dt.datetime | None:
    return dt.datetime.fromisoformat(text) if text else None


def _status(text: str | None) -> AvailabilityStatus | None:
    return AvailabilityStatus(text) if text else None


class EventRepository:
    def __init__(self, database: Repository) -> None:
        self._database = database

    # 회차 상태 --------------------------------------------------------------

    def states(
        self, db: sqlite3.Connection, queries: Iterable[SlotQuery]
    ) -> dict[SlotKey, SlotState]:
        found = {}
        for query in queries:
            for slot, status, confirmed, opening, misses, absences, payload in db.execute(
                "SELECT slot, status, confirmed_at, opening, misses, absences, payload "
                "FROM availability_snapshots WHERE query = ? ORDER BY starts_at",
                (str(query),),
            ):
                extra = json.loads(payload)
                found[SlotKey.parse(slot)] = SlotState(
                    status=_status(status),
                    confirmed_at=_time(confirmed),
                    opening=opening,
                    opened_from=_status(extra.get("opened_from")),
                    misses=misses,
                    absences=absences,
                    seen=AvailabilityStatus(extra["seen"]),
                )
        return found

    def save_states(self, db: sqlite3.Connection, states: Mapping[SlotKey, SlotState]) -> None:
        db.executemany(
            "INSERT INTO availability_snapshots (slot, query, starts_at, status, confirmed_at, "
            "opening, misses, absences, payload) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (slot) DO UPDATE SET status = excluded.status, "
            "confirmed_at = excluded.confirmed_at, opening = excluded.opening, "
            "misses = excluded.misses, absences = excluded.absences, payload = excluded.payload",
            [
                (
                    str(slot),
                    str(slot.query),
                    utc_text(slot.starts_at),
                    state.status,
                    utc_text(state.confirmed_at) if state.confirmed_at else None,
                    state.opening,
                    state.misses,
                    state.absences,
                    json.dumps({"seen": state.seen, "opened_from": state.opened_from}),
                )
                for slot, state in states.items()
            ],
        )

    # 이력 -----------------------------------------------------------------

    def add_events(self, db: sqlite3.Connection, events: Iterable[AvailabilityEvent]) -> None:
        db.executemany(
            "INSERT INTO availability_events (at, kind, task_id, slot, payload) "
            "VALUES (?, ?, ?, ?, ?)",
            [
                (utc_text(event.at), event.kind, event.task_id, event.slot, event.model_dump_json())
                for event in events
            ],
        )

    def history(
        self,
        limit: int = 500,
        kinds: Sequence[WatchEventKind] = tuple(WatchEventKind),
        statuses: Sequence[AlertStatus] = tuple(AlertStatus),
    ) -> list[HistoryLine]:
        """고른 종류의 사건과 알림을 최근 것부터. 한 통에 담은 회차는 한 줄로 묶는다."""
        with self._database.connect() as db:
            events = db.execute(
                "SELECT payload FROM availability_events WHERE kind IN "
                "(SELECT value FROM json_each(?)) ORDER BY at DESC, id DESC LIMIT ?",
                (json.dumps(kinds), limit),
            ).fetchall()
            rows = db.execute(
                _SELECT_ROWS + _WITH_STATUS + "ORDER BY updated_at DESC, id LIMIT ?",
                (json.dumps(statuses), limit),
            ).fetchall()
        lines = []
        for (payload,) in events:
            event = AvailabilityEvent.model_validate_json(payload)
            lines.append(HistoryLine(event.at, event))
        alerts: dict[tuple, list[AlertRow]] = {}
        for row in map(AlertRow.of, rows):
            alerts.setdefault((row.alert_id, row.channel, row.status), []).append(row)
        lines += [
            HistoryLine(max(r.updated_at for r in a), None, tuple(a)) for a in alerts.values()
        ]
        return sorted(lines, key=lambda line: line.at, reverse=True)[:limit]

    # 알림 기록 --------------------------------------------------------------

    def alert_rows(self, db: sqlite3.Connection, task: WatchTask) -> list[AlertRow]:
        """이번 감시에서 알린(또는 알리려는) 회차."""
        found = db.execute(
            _SELECT_ROWS + "WHERE task_id = ? AND run = ? ORDER BY id", (task.id, task.run)
        )
        return [AlertRow.of(row) for row in found]

    def unsent(self, db: sqlite3.Connection) -> list[AlertRow]:
        """아직 보내지 못한 회차 알림."""
        found = db.execute(
            _SELECT_ROWS + "WHERE status = ? AND slot IS NOT NULL ORDER BY id",
            (AlertStatus.PENDING,),
        )
        return [AlertRow.of(row) for row in found]

    def unsent_problems(self, db: sqlite3.Connection) -> list[AlertRow]:
        """아직 보내지 못한 문제 알림."""
        found = db.execute(
            _SELECT_ROWS + "WHERE status = ? AND slot IS NULL ORDER BY id", (AlertStatus.PENDING,)
        )
        return [AlertRow.of(row) for row in found]

    def pending(self, db: sqlite3.Connection, alert_id: str, channel: ChannelId) -> list[AlertRow]:
        found = db.execute(
            _SELECT_ROWS + "WHERE alert_id = ? AND channel = ? AND status = ? ORDER BY id",
            (alert_id, channel, AlertStatus.PENDING),
        )
        return [AlertRow.of(row) for row in found]

    def add_rows(self, db: sqlite3.Connection, rows: Iterable[AlertRow]) -> None:
        db.executemany(
            "INSERT INTO notification_history (alert_id, channel, status, attempts, updated_at, "
            "task_id, run, slot, opening, payload) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            # 고친 사이에 보내기를 마친 알림은 행이 지워진 뒤에 다시 들어온다.
            "ON CONFLICT (task_id, run, slot, opening, channel) DO UPDATE SET "
            "status = excluded.status, attempts = excluded.attempts, "
            "updated_at = excluded.updated_at",
            [
                (
                    row.alert_id,
                    row.channel,
                    row.status,
                    row.attempts,
                    utc_text(row.updated_at),
                    row.task_id,
                    row.run,
                    str(row.slot) if row.slot else None,
                    row.opening,
                    row.content.model_dump_json(),
                )
                for row in rows
            ],
        )

    def update_row(self, db: sqlite3.Connection, row: AlertRow) -> bool:
        """아직 보내는 중인 행만 바꾼다. 그사이 지워졌거나 끝난 행은 그대로 둔다."""
        changed = db.execute(
            "UPDATE notification_history SET status = ?, attempts = ?, updated_at = ?, payload = ? "
            "WHERE id = ? AND status = ?",
            (
                row.status,
                row.attempts,
                utc_text(row.updated_at),
                row.content.model_dump_json(),
                row.id,
                AlertStatus.PENDING,
            ),
        )
        return changed.rowcount > 0

    def skip(self, db: sqlite3.Connection, row_ids: Iterable[int], now: dt.datetime) -> None:
        db.executemany(
            "UPDATE notification_history SET status = ?, updated_at = ? WHERE id = ? AND status = ?",
            [(AlertStatus.SKIPPED, utc_text(now), i, AlertStatus.PENDING) for i in row_ids],
        )

    def skip_task(self, db: sqlite3.Connection, task_id: str, now: dt.datetime) -> None:
        db.execute(
            "UPDATE notification_history SET status = ?, updated_at = ? "
            "WHERE status = ? AND task_id = ?",
            (AlertStatus.SKIPPED, utc_text(now), AlertStatus.PENDING, task_id),
        )

    def forget_pending(self, db: sqlite3.Connection, task_id: str, now: dt.datetime) -> None:
        """조건을 고쳤으므로 아직 보내지 않은 것은 처음부터 다시 고른다.

        이미 다른 채널로 알린 열림은 다시 고르지 않으므로, 지우지 않고 보내지 않았다고 남긴다.
        """
        db.execute(
            "UPDATE notification_history AS mine SET status = ?, updated_at = ? "
            "WHERE task_id = ? AND status = ? AND EXISTS ("
            "SELECT 1 FROM notification_history AS other "
            "WHERE (other.task_id, other.run, other.slot, other.opening) "
            "= (mine.task_id, mine.run, mine.slot, mine.opening) AND other.status IN (?, ?))",
            (
                AlertStatus.SKIPPED,
                utc_text(now),
                task_id,
                AlertStatus.PENDING,
                AlertStatus.SENT,
                AlertStatus.FAILED,
            ),
        )
        db.execute(
            "DELETE FROM notification_history WHERE task_id = ? AND status = ?",
            (task_id, AlertStatus.PENDING),
        )

    # 정리 -----------------------------------------------------------------

    def delete_site(self, db: sqlite3.Connection, site_url: str) -> None:
        """회차 상태를 지운다. 이력은 사용자가 볼 수 있게 남긴다."""
        for (query,) in db.execute("SELECT DISTINCT query FROM availability_snapshots").fetchall():
            if SlotQuery.parse(query).site_url == site_url:
                db.execute("DELETE FROM availability_snapshots WHERE query = ?", (query,))

    def tidy(self, db: sqlite3.Connection, now: dt.datetime) -> None:
        """앱을 켤 때 지난 날짜의 회차 상태와 오래된 이력을 지우고, 때가 지난 알림을 버린다."""
        today = dt.datetime.combine(now.date(), dt.time(), tzinfo=now.tzinfo)
        old = utc_text(now - KEPT)
        db.execute("DELETE FROM availability_snapshots WHERE starts_at < ?", (utc_text(today),))
        db.execute("DELETE FROM availability_events WHERE at < ?", (old,))
        rows = db.execute(
            "SELECT id, slot FROM notification_history WHERE updated_at < ?", (old,)
        ).fetchall()
        # 아직 지나지 않은 회차의 기록을 지우면 이미 알린 회차를 또 알린다.
        self._delete_rows(
            db, [i for i, slot in rows if slot is None or SlotKey.parse(slot).starts_at < now]
        )
        self.skip(db, [row.id for row in self.unsent(db) if row.slot.starts_at <= now], now)

    def clear(self, tasks: Iterable[WatchTask], now: dt.datetime) -> int:
        """이력을 지우고, 남긴 알림 기록의 수를 돌려준다. tasks는 끝나지 않은 작업이다."""
        runs = {(task.id, task.run) for task in tasks}
        with self._database.connect() as db:
            db.execute("DELETE FROM availability_events")
            rows = db.execute("SELECT id, task_id, run, slot FROM notification_history").fetchall()
            kept = {
                i
                for i, task_id, run, slot in rows
                if (task_id, run) in runs and SlotKey.parse(slot).starts_at > now
            }
            self._delete_rows(db, [row[0] for row in rows if row[0] not in kept])
        return len(kept)

    def _delete_rows(self, db: sqlite3.Connection, row_ids: Iterable[int]) -> None:
        db.executemany("DELETE FROM notification_history WHERE id = ?", [(i,) for i in row_ids])
