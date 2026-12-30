"""모든 예약 유형이 함께 쓰는 데이터 모델."""

from __future__ import annotations

import datetime as dt
from enum import StrEnum
from typing import Annotated
from urllib.parse import urlsplit
from uuid import uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from ticket_assistant.core.redaction import contains_card_number
from ticket_assistant.models.seating import SeatPreferences

# 한국은 서머타임이 없어 고정 오프셋으로 충분하다. Windows에는 zoneinfo 자료가 없다.
KST = dt.timezone(dt.timedelta(hours=9), "KST")

MAX_LEAD_SECONDS = 7 * 24 * 3600


class ReservationType(StrEnum):
    SEAT_BASED = "SEAT_BASED"
    TIME_SLOT_BASED = "TIME_SLOT_BASED"
    CAPACITY_BASED = "CAPACITY_BASED"
    DATE_BASED = "DATE_BASED"

    @property
    def label(self) -> str:
        return {
            ReservationType.SEAT_BASED: "좌석 (공연·콘서트)",
            ReservationType.TIME_SLOT_BASED: "회차 (방탈출·체험)",
            ReservationType.CAPACITY_BASED: "인원 (식당·단체)",
            ReservationType.DATE_BASED: "날짜 (숙박·시설)",
        }[self]


class AvailabilityStatus(StrEnum):
    UNKNOWN = "UNKNOWN"
    NOT_OPEN = "NOT_OPEN"
    AVAILABLE = "AVAILABLE"
    LIMITED = "LIMITED"
    SOLD_OUT = "SOLD_OUT"
    CLOSED = "CLOSED"

    @property
    def label(self) -> str:
        return {
            AvailabilityStatus.UNKNOWN: "확인 안 됨",
            AvailabilityStatus.NOT_OPEN: "오픈 전",
            AvailabilityStatus.AVAILABLE: "예약 가능",
            AvailabilityStatus.LIMITED: "마감 임박",
            AvailabilityStatus.SOLD_OUT: "매진",
            AvailabilityStatus.CLOSED: "예약 종료",
        }[self]

    @property
    def bookable(self) -> bool:
        return self in (AvailabilityStatus.AVAILABLE, AvailabilityStatus.LIMITED)


class NotificationPreferences(BaseModel):
    model_config = ConfigDict(frozen=True)

    lead_seconds: tuple[int, ...] = (600, 180, 60, 10)
    """오픈 몇 초 전에 알릴지."""
    desktop: bool = True
    sound: bool = True

    @field_validator("lead_seconds")
    @classmethod
    def _normalize(cls, value: tuple[int, ...]) -> tuple[int, ...]:
        if any(v <= 0 or v > MAX_LEAD_SECONDS for v in value):
            raise ValueError("알림은 오픈 1초 전부터 7일 전 사이로 정해 주세요.")
        return tuple(sorted(set(value), reverse=True))


def _unique(values: list) -> list:
    return list(dict.fromkeys(values))


class ReservationPlan(BaseModel):
    """예약 한 건의 계획."""

    model_config = ConfigDict(validate_assignment=True, str_strip_whitespace=True)

    id: str = Field(default_factory=lambda: uuid4().hex)
    provider: str
    reservation_type: ReservationType
    branch: str = Field(default="", max_length=100)
    product_name: Annotated[str, Field(min_length=1, max_length=200)]
    reservation_date: dt.date | None = None
    alternative_dates: list[dt.date] = Field(default_factory=list)
    opening_datetime: AwareDatetime
    preferred_time_slots: list[dt.time] = Field(default_factory=list)
    alternative_time_slots: list[dt.time] = Field(default_factory=list)
    party_size: int = Field(default=1, ge=1, le=100)
    price_limit: int | None = Field(default=None, ge=0)
    """1인 기준 최대 금액(원)."""
    reservation_url: str
    availability_status: AvailabilityStatus = AvailabilityStatus.UNKNOWN
    notification_preferences: NotificationPreferences = Field(
        default_factory=NotificationPreferences
    )
    seat_preferences: SeatPreferences = Field(default_factory=SeatPreferences)
    memo: str = Field(default="", max_length=1000)
    armed: bool = False
    """켜져 있으면 앱을 다시 열었을 때 자동으로 대기를 이어 간다."""

    @field_validator("reservation_url")
    @classmethod
    def _check_url(cls, value: str) -> str:
        parts = urlsplit(value)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("예약 주소는 http:// 또는 https://로 시작해야 합니다.")
        if parts.username or parts.password:
            raise ValueError("예약 주소에 아이디나 비밀번호를 넣을 수 없습니다.")
        return value

    @field_validator("memo")
    @classmethod
    def _no_card_numbers(cls, value: str) -> str:
        if contains_card_number(value):
            raise ValueError("메모에 카드 번호로 보이는 숫자가 있습니다. 지우고 저장해 주세요.")
        return value

    @field_validator("preferred_time_slots", "alternative_time_slots", "alternative_dates")
    @classmethod
    def _dedupe(cls, value: list) -> list:
        return _unique(value)

    @model_validator(mode="after")
    def _no_overlap(self) -> ReservationPlan:
        overlap = set(self.preferred_time_slots) & set(self.alternative_time_slots)
        if overlap:
            names = ", ".join(sorted(t.strftime("%H:%M") for t in overlap))
            raise ValueError(f"같은 시간이 희망과 대체에 모두 있습니다: {names}")
        if self.reservation_date is not None and self.reservation_date in self.alternative_dates:
            raise ValueError("희망 날짜가 대체 날짜에도 들어 있습니다.")
        return self

    @property
    def ranked_time_slots(self) -> list[dt.time]:
        """희망 회차 다음에 대체 회차가 오는 우선순위 목록."""
        return [*self.preferred_time_slots, *self.alternative_time_slots]

    @property
    def ranked_dates(self) -> list[dt.date]:
        first = [self.reservation_date] if self.reservation_date else []
        return [*first, *self.alternative_dates]

    @property
    def title(self) -> str:
        return f"{self.branch} · {self.product_name}" if self.branch else self.product_name


class ReservationPreset(BaseModel):
    """자주 쓰는 예약 조건."""

    id: str = Field(default_factory=lambda: uuid4().hex)
    name: Annotated[str, Field(min_length=1, max_length=60)]
    provider: str
    reservation_type: ReservationType
    branch: str = ""
    product_name: str = ""
    preferred_time_slots: list[dt.time] = Field(default_factory=list)
    alternative_time_slots: list[dt.time] = Field(default_factory=list)
    party_size: int = Field(default=1, ge=1, le=100)
    price_limit: int | None = Field(default=None, ge=0)
    reservation_url: str = ""
    notification_preferences: NotificationPreferences = Field(
        default_factory=NotificationPreferences
    )
    seat_preferences: SeatPreferences = Field(default_factory=SeatPreferences)

    @classmethod
    def from_plan(cls, name: str, plan: ReservationPlan) -> ReservationPreset:
        shared = cls.model_fields.keys() - {"id", "name"}
        return cls(name=name, **{key: getattr(plan, key) for key in shared})


class OpeningRule(BaseModel):
    """지점별 예약 오픈 규칙. 예: 이용일 7일 전 18:00."""

    id: str = Field(default_factory=lambda: uuid4().hex)
    provider: str
    branch: Annotated[str, Field(min_length=1, max_length=100)]
    days_before: int | None = Field(default=None, ge=0, le=365)
    """모르면 None. 이때는 오픈 시각을 자동으로 계산하지 않는다."""
    open_time: dt.time
    source: str = ""
    checked_on: dt.date | None = None

    def opening_for(self, reservation_date: dt.date) -> dt.datetime | None:
        if self.days_before is None:
            return None
        day = reservation_date - dt.timedelta(days=self.days_before)
        return dt.datetime.combine(day, self.open_time, tzinfo=KST)


class SlotAvailability(BaseModel):
    """예약 페이지에서 읽은 시간대 하나의 상태."""

    model_config = ConfigDict(frozen=True)

    time: dt.time
    status: AvailabilityStatus
    remaining: int | None = None
    price: int | None = None
    label: str = ""


class HistoryStep(BaseModel):
    model_config = ConfigDict(frozen=True)

    at: AwareDatetime
    from_state: str
    to_state: str
    reason: str = ""


class HistoryEntry(BaseModel):
    """끝난 예약 세션 하나의 기록."""

    id: str = Field(default_factory=lambda: uuid4().hex)
    plan_id: str
    provider: str
    title: str
    reservation_date: dt.date | None = None
    party_size: int = 1
    final_state: str
    reason: str = ""
    started_at: AwareDatetime
    finished_at: AwareDatetime
    steps: list[HistoryStep] = Field(default_factory=list)
