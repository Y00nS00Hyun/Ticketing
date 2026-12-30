"""취소표 감시 작업과 회차 우선순위."""

from __future__ import annotations

import datetime as dt
from enum import StrEnum
from uuid import uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from ticket_assistant.models.availability import SlotKey, SlotQuery, WatchProduct
from ticket_assistant.models.reservation import KST

LONGEST_INTERVAL = 1800
"""조회 간격으로 고를 수 있는 가장 긴 값이자, 실패가 이어질 때 늘리는 한계(초)."""


class MatchMode(StrEnum):
    STRICT_PRIORITY = "STRICT_PRIORITY"
    BEST_AVAILABLE = "BEST_AVAILABLE"
    FIRST_AVAILABLE = "FIRST_AVAILABLE"
    ALL_AVAILABLE = "ALL_AVAILABLE"

    @property
    def label(self) -> str:
        return {
            MatchMode.STRICT_PRIORITY: "1순위만",
            MatchMode.BEST_AVAILABLE: "가장 높은 순위",
            MatchMode.FIRST_AVAILABLE: "하나라도 열리면",
            MatchMode.ALL_AVAILABLE: "모두",
        }[self]

    @property
    def hint(self) -> str:
        return {
            MatchMode.STRICT_PRIORITY: "1순위 회차가 열릴 때만 알립니다.",
            MatchMode.BEST_AVAILABLE: "열린 회차 가운데 순위가 가장 높은 것을 알리고, "
            "그보다 높은 순위가 열리면 다시 알립니다.",
            MatchMode.FIRST_AVAILABLE: "처음 열린 회차를 알리고, 그 회차가 열려 있는 동안은 "
            "다시 알리지 않습니다.",
            MatchMode.ALL_AVAILABLE: "희망 회차가 열릴 때마다 알립니다.",
        }[self]


class WatchStatus(StrEnum):
    READY = "READY"
    ACTIVE = "ACTIVE"
    PAUSED = "PAUSED"
    BLOCKED = "BLOCKED"
    FINISHED = "FINISHED"

    @property
    def label(self) -> str:
        return {
            WatchStatus.READY: "시작 전",
            WatchStatus.ACTIVE: "감시 중",
            WatchStatus.PAUSED: "일시정지",
            WatchStatus.BLOCKED: "접근 제한",
            WatchStatus.FINISHED: "종료",
        }[self]


class ChannelId(StrEnum):
    APP = "app"
    DESKTOP = "desktop"
    SOUND = "sound"

    @property
    def label(self) -> str:
        return {
            ChannelId.APP: "앱 화면",
            ChannelId.DESKTOP: "데스크톱 알림",
            ChannelId.SOUND: "소리",
        }[self]


class SlotPriority(BaseModel):
    """우선순위 목록의 항목 하나. 여기에 드는 회차는 모두 순위가 같다."""

    model_config = ConfigDict(frozen=True)

    product: WatchProduct
    dates: tuple[dt.date, ...] = Field(min_length=1, max_length=31)
    start: dt.time
    end: dt.time | None = None
    """시간 범위의 끝. 이 시각에 시작하는 회차도 들어간다. 없으면 start 하나만 본다."""

    @field_validator("dates")
    @classmethod
    def _sort_dates(cls, value: tuple[dt.date, ...]) -> tuple[dt.date, ...]:
        return tuple(sorted(set(value)))

    @model_validator(mode="after")
    def _check_range(self) -> SlotPriority:
        if self.end is not None and self.end < self.start:
            raise ValueError("시간 범위의 끝이 시작보다 빠릅니다. 자정을 넘으면 둘로 나눠 주세요.")
        return self

    @property
    def last(self) -> dt.time:
        return self.end or self.start

    def covers(self, slot: SlotKey) -> bool:
        return (
            slot.query.product == self.product.id
            and slot.query.date in self.dates
            and self.start <= slot.time <= self.last
        )

    def dates_left(self, now: dt.datetime) -> tuple[dt.date, ...]:
        """희망 시각이 아직 남은 날짜."""
        return tuple(
            day for day in self.dates if dt.datetime.combine(day, self.last, tzinfo=KST) > now
        )


class ReservationPreference(BaseModel):
    """예약처 하나에서 바라는 회차와 알리는 방식."""

    model_config = ConfigDict(frozen=True)

    provider: str
    site_url: str
    """연습 사이트는 켤 때마다 주소가 바뀌므로 작업이 기억한다."""
    mode: MatchMode = MatchMode.BEST_AVAILABLE
    priorities: tuple[SlotPriority, ...] = Field(min_length=1, max_length=50)
    """앞에 있을수록 순위가 높다."""

    @property
    def used(self) -> tuple[SlotPriority, ...]:
        """알림에 쓰이는 항목. '1순위만'은 나머지 항목을 조회할 까닭이 없다."""
        return self.priorities[:1] if self.mode is MatchMode.STRICT_PRIORITY else self.priorities

    def rank_of(self, slot: SlotKey) -> int | None:
        """0이 1순위다. 여러 항목에 걸리면 가장 높은 순위를 따른다."""
        if slot.query.site_url != self.site_url:
            return None
        return next((i for i, item in enumerate(self.priorities) if item.covers(slot)), None)

    def queries(self, now: dt.datetime) -> dict[SlotQuery, int]:
        """(조회 -> 그 조회가 걸린 가장 높은 순위). 희망 시각이 모두 지난 날짜는 뺀다."""
        found: dict[SlotQuery, int] = {}
        for rank, item in enumerate(self.used):
            for day in item.dates_left(now):
                found.setdefault(SlotQuery(self.site_url, item.product.id, day), rank)
        return found


class WatchTask(BaseModel):
    """감시 작업 하나."""

    model_config = ConfigDict(frozen=True)

    id: str = Field(default_factory=lambda: uuid4().hex)
    preference: ReservationPreference
    interval_seconds: int = Field(default=60, ge=1, le=LONGEST_INTERVAL)
    starts_at: AwareDatetime | None = None
    ends_at: AwareDatetime | None = None
    channels: tuple[ChannelId, ...] = tuple(ChannelId)
    status: WatchStatus = WatchStatus.READY
    reason: str = ""
    """멈췄거나 끝난 까닭."""
    run: int = 1
    """몇 번째로 시작한 감시인지. 끝난 작업을 다시 시작하면 열린 회차를 처음부터 다시 알린다."""

    @field_validator("channels")
    @classmethod
    def _always_in_app(cls, value: tuple[ChannelId, ...]) -> tuple[ChannelId, ...]:
        return tuple(
            channel for channel in ChannelId if channel is ChannelId.APP or channel in value
        )

    @model_validator(mode="after")
    def _check_period(self) -> WatchTask:
        if self.starts_at and self.ends_at and self.ends_at <= self.starts_at:
            raise ValueError("감시를 끝내는 시각이 시작하는 시각보다 뒤여야 합니다.")
        return self

    @property
    def title(self) -> str:
        names = list(dict.fromkeys(item.product.title for item in self.preference.priorities))
        return names[0] if len(names) == 1 else f"{names[0]} 외 {len(names) - 1}개"

    def is_running(self, now: dt.datetime) -> bool:
        """지금 묻고 알려야 하는지."""
        started = self.starts_at is None or self.starts_at <= now
        return self.status is WatchStatus.ACTIVE and started and not self.is_over(now)

    def is_over(self, now: dt.datetime) -> bool:
        """더 볼 것이 없는지. 고치기 전에는 다시 시작할 수 없다."""
        return bool(self.over_reason(now))

    def over_reason(self, now: dt.datetime) -> str:
        if self.ends_at is not None and self.ends_at <= now:
            return "정해 둔 종료 시각이 됐습니다."
        if not self.preference.queries(now):
            return "희망 시각이 모두 지났습니다."
        return ""
