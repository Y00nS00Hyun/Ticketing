"""회차 하나의 상태와, 그 상태가 바뀌었을 때 남기고 알리는 내용."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from ticket_assistant.models.reservation import KST, AvailabilityStatus, SlotAvailability

CLOSED_STATUSES = frozenset(
    {AvailabilityStatus.SOLD_OUT, AvailabilityStatus.NOT_OPEN, AvailabilityStatus.CLOSED}
)
"""예약할 수 없다고 확실히 읽은 상태. 예약 가능도 아니고 여기에도 없으면 모르는 것이다."""


class WatchProduct(BaseModel):
    """고를 수 있는 지점·테마 하나."""

    model_config = ConfigDict(frozen=True)

    id: Annotated[str, Field(min_length=1, max_length=100, pattern=r"^[^|]+$")]
    """예약처가 쓰는 이름. '|'는 저장할 때 구분 기호로 쓴다."""
    branch: str = Field(default="", max_length=100)
    name: Annotated[str, Field(min_length=1, max_length=200)]

    @property
    def title(self) -> str:
        return f"{self.branch} · {self.name}" if self.branch else self.name


@dataclass(frozen=True, slots=True, order=True)
class SlotQuery:
    """조회 하나. 한 번 물으면 그날의 회차를 모두 알 수 있다."""

    site_url: str
    product: str
    date: dt.date

    def __str__(self) -> str:
        return f"{self.site_url}|{self.product}|{self.date}"

    @classmethod
    def parse(cls, text: str) -> SlotQuery:
        site_url, product, date = text.rsplit("|", 2)
        return cls(site_url, product, dt.date.fromisoformat(date))


@dataclass(frozen=True, slots=True, order=True)
class SlotKey:
    """회차 하나."""

    query: SlotQuery
    time: dt.time

    def __str__(self) -> str:
        return f"{self.query}|{self.time.isoformat()}"

    @classmethod
    def parse(cls, text: str) -> SlotKey:
        query, time = text.rsplit("|", 1)
        return cls(SlotQuery.parse(query), dt.time.fromisoformat(time))

    @property
    def starts_at(self) -> dt.datetime:
        return dt.datetime.combine(self.query.date, self.time, tzinfo=KST)


@dataclass(frozen=True, slots=True)
class SlotReading:
    """조회 한 번의 응답. 알아보지 못한 회차는 UNKNOWN으로 둔다."""

    slots: tuple[SlotAvailability, ...]


@dataclass(frozen=True, slots=True)
class SlotState:
    """회차 하나에 대해 기억하는 것. 모든 감시 작업이 함께 쓴다."""

    status: AvailabilityStatus | None = None
    """마지막으로 확실히 읽은 상태. 모름은 이 값을 덮어쓰지 않는다."""
    confirmed_at: dt.datetime | None = None
    opening: int = 0
    """예약 가능해질 때마다 1씩 오른다. 같은 열림을 두 번 알리지 않는 데 쓴다."""
    opened_from: AvailabilityStatus | None = None
    """지금의 열림 바로 앞에 확실히 읽은 상태."""
    misses: int = 0
    """잇따라 확인하지 못한 횟수."""
    absences: int = 0
    """잇따라 목록에 없던 횟수."""
    seen: AvailabilityStatus = AvailabilityStatus.UNKNOWN
    """마지막 조회의 결과 그대로. 화면에 보여 준다."""

    @property
    def is_open(self) -> bool:
        return self.status is not None and self.status.bookable


class WatchEventKind(StrEnum):
    """감시 이력에 남기는 일."""

    CANCELLATION = "cancellation"
    OPENED = "opened"
    AVAILABLE = "available"
    CLOSED = "closed"
    STARTED = "started"
    PAUSED = "paused"
    FINISHED = "finished"
    BLOCKED = "blocked"
    ERROR = "error"
    GAP = "gap"

    @property
    def label(self) -> str:
        return {
            WatchEventKind.CANCELLATION: "취소표",
            WatchEventKind.OPENED: "예약 오픈",
            WatchEventKind.AVAILABLE: "예약 가능",
            WatchEventKind.CLOSED: "예약 마감",
            WatchEventKind.STARTED: "감시 시작",
            WatchEventKind.PAUSED: "일시정지",
            WatchEventKind.FINISHED: "감시 종료",
            WatchEventKind.BLOCKED: "접근 제한",
            WatchEventKind.ERROR: "오류",
            WatchEventKind.GAP: "확인 공백",
        }[self]


class AvailabilityEvent(BaseModel):
    """감시 이력 한 줄."""

    model_config = ConfigDict(frozen=True)

    at: AwareDatetime
    kind: WatchEventKind
    title: str
    """예약처와 지점·테마"""
    detail: str = ""
    task_id: str | None = None
    slot: str | None = None


class AlertStatus(StrEnum):
    PENDING = "PENDING"
    SENT = "SENT"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"

    @property
    def label(self) -> str:
        return {
            AlertStatus.PENDING: "보내는 중",
            AlertStatus.SENT: "보냄",
            AlertStatus.FAILED: "보내지 못함",
            AlertStatus.SKIPPED: "보내지 않음",
        }[self]


class AlertContent(BaseModel):
    """알림 기록에 함께 저장하는 내용. 앱이 꺼졌다 켜져도 이것으로 이어서 보낸다."""

    model_config = ConfigDict(frozen=True)

    provider: str
    provider_name: str
    product: str = ""
    """지점과 테마. 문제 알림이면 비어 있다."""
    rank: int = 0
    from_sold_out: bool = False
    """매진이던 회차가 풀린 것인지."""
    url: str = ""
    title: str = ""
    """문제 알림의 제목과 글. 회차 알림의 글은 보내는 때에 만든다."""
    text: str = ""
    error: str = ""
    """보내지 못한 까닭."""


class AlertSlot(BaseModel):
    """알림에 적는 회차 하나."""

    model_config = ConfigDict(frozen=True)

    time: dt.time
    rank: int
    """0이 1순위다."""


@dataclass(frozen=True, slots=True)
class AlertMessage:
    """채널 하나로 보낼 알림 한 통."""

    alert_id: str
    title: str
    body: str
    provider: str
    """예약처의 id"""
    task_id: str = ""
    """문제 알림은 작업 하나의 일이 아니므로 비워 둔다."""
    url: str = ""
    """누르면 열 예약 페이지"""
    slots: tuple[AlertSlot, ...] = ()

    @property
    def is_problem(self) -> bool:
        return not self.task_id
