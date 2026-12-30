"""사용자가 바꿀 수 있는 앱 설정."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from ticket_assistant.models.seating import SeatPreferences


class BrowserKind(StrEnum):
    CHROMIUM = "chromium"
    CHROME = "chrome"
    EDGE = "msedge"

    @property
    def label(self) -> str:
        return {
            BrowserKind.CHROMIUM: "Chromium (앱 전용)",
            BrowserKind.CHROME: "설치된 Chrome",
            BrowserKind.EDGE: "설치된 Edge",
        }[self]


class OpenWith(StrEnum):
    APP_BROWSER = "app"
    SYSTEM_BROWSER = "system"

    @property
    def label(self) -> str:
        return {
            OpenWith.APP_BROWSER: "앱이 관리하는 브라우저",
            OpenWith.SYSTEM_BROWSER: "평소 쓰는 기본 브라우저",
        }[self]


class ProviderSettings(BaseModel):
    """Provider별 켜짐 여부와 기능별 사용자 선택."""

    enabled: bool = True
    capabilities: dict[str, bool] = Field(default_factory=dict)


class AppSettings(BaseModel):
    model_config = ConfigDict(validate_assignment=True)

    open_with: OpenWith = OpenWith.APP_BROWSER
    browser: BrowserKind = BrowserKind.CHROMIUM
    keep_login: bool = False
    """로그인 쿠키를 앱 전용 프로필에 남긴다. 창 모드에서만 허용된다."""
    login_lead_minutes: int = Field(default=10, ge=0, le=120)
    """오픈 몇 분 전에 로그인 화면을 열지."""
    use_time_correction: bool = True
    resume_armed_plans: bool = True
    seat_preferences: SeatPreferences = Field(default_factory=SeatPreferences)
    """새 예약의 처음 값이자, 예약을 고르지 않고 배치도를 볼 때 쓰는 기준."""
    party_size: int = Field(default=2, ge=1, le=10)
    providers: dict[str, ProviderSettings] = Field(default_factory=dict)

    def provider(self, provider_id: str) -> ProviderSettings:
        return self.providers.get(provider_id, ProviderSettings())
