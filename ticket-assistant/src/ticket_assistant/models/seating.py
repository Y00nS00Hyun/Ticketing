"""좌석 선호 조건."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator


class StageSide(StrEnum):
    """무대가 배치도의 어느 쪽에 있는지."""

    AUTO = "auto"
    TOP = "top"
    BOTTOM = "bottom"
    LEFT = "left"
    RIGHT = "right"

    @property
    def label(self) -> str:
        return {
            StageSide.AUTO: "자동 찾기",
            StageSide.TOP: "위쪽",
            StageSide.BOTTOM: "아래쪽",
            StageSide.LEFT: "왼쪽",
            StageSide.RIGHT: "오른쪽",
        }[self]


class NormalizedRect(BaseModel):
    """이미지 크기와 무관한 0~1 좌표의 사각형."""

    model_config = ConfigDict(frozen=True)

    left: float = Field(ge=0, le=1)
    top: float = Field(ge=0, le=1)
    right: float = Field(ge=0, le=1)
    bottom: float = Field(ge=0, le=1)

    @model_validator(mode="after")
    def _ordered(self) -> NormalizedRect:
        if self.right <= self.left or self.bottom <= self.top:
            raise ValueError("선호 구역의 크기가 0입니다.")
        return self


class SeatPreferences(BaseModel):
    """좌석 점수를 매기는 기준. 가중치는 서로의 비율만 의미가 있다."""

    model_config = ConfigDict(frozen=True)

    stage_side: StageSide = StageSide.AUTO
    weight_stage: int = Field(default=60, ge=0, le=100)
    weight_center: int = Field(default=40, ge=0, le=100)
    weight_aisle: int = Field(default=0, ge=0, le=100)
    weight_grade: int = Field(default=0, ge=0, le=100)
    weight_area: int = Field(default=50, ge=0, le=100)
    grade_priority: tuple[str, ...] = ()
    """선호하는 등급 색상(#RRGGBB). 앞에 있을수록 우선한다."""
    preferred_area: NormalizedRect | None = None
    require_adjacent: bool = True
    max_candidates: int = Field(default=5, ge=1, le=20)
