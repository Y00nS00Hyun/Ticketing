"""Provider가 허용하는 기능의 선언과 판정."""

from __future__ import annotations

import datetime as dt
import ipaddress
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from urllib.parse import urlsplit

from ticket_assistant.core.errors import PolicyViolationError


class Capability(StrEnum):
    OPEN_PAGE = "open_page"
    ALERT = "alert"
    OBSERVE_PAGE = "observe_page"
    READ_AVAILABILITY = "read_availability"
    WATCH_AVAILABILITY = "watch_availability"
    LOCAL_AUTOMATION = "local_automation"

    @property
    def label(self) -> str:
        return {
            Capability.OPEN_PAGE: "공식 페이지 열기",
            Capability.ALERT: "일정 알림",
            Capability.OBSERVE_PAGE: "화면 상태 읽기",
            Capability.READ_AVAILABILITY: "예약 가능 여부 읽기",
            Capability.WATCH_AVAILABILITY: "취소표 감시",
            Capability.LOCAL_AUTOMATION: "자동 선택·결제 (모의 서버 시험용)",
        }[self]


NEEDS_PERMISSION = frozenset({Capability.WATCH_AVAILABILITY})
"""사람 없이 예약처에 되풀이해 묻는 기능. 허용된다는 근거가 없으면 사용자가 동의해도 켤 수 없다."""


class PolicyStatus(StrEnum):
    ALLOWED = "allowed"
    UNVERIFIED = "unverified"
    PROHIBITED = "prohibited"

    @property
    def label(self) -> str:
        return {
            PolicyStatus.ALLOWED: "허용",
            PolicyStatus.UNVERIFIED: "미확인",
            PolicyStatus.PROHIBITED: "금지",
        }[self]


@dataclass(frozen=True, slots=True)
class CapabilityDeclaration:
    capability: Capability
    status: PolicyStatus
    basis: str
    source_url: str = ""
    checked_on: dt.date | None = None


@dataclass(frozen=True)
class ProviderPolicy:
    """선언하지 않은 기능은 켤 수 없다."""

    declarations: Mapping[Capability, CapabilityDeclaration] = field(default_factory=dict)

    @classmethod
    def of(cls, declarations: Iterable[CapabilityDeclaration]) -> ProviderPolicy:
        return cls({item.capability: item for item in declarations})

    def status(self, capability: Capability) -> PolicyStatus:
        declaration = self.declarations.get(capability)
        return declaration.status if declaration else PolicyStatus.PROHIBITED

    def can_toggle(self, capability: Capability) -> bool:
        if capability in NEEDS_PERMISSION:
            return self.status(capability) is PolicyStatus.ALLOWED
        return self.status(capability) is not PolicyStatus.PROHIBITED

    def is_enabled(self, capability: Capability, overrides: Mapping[str, bool]) -> bool:
        """사용자 설정을 반영한 최종 판정. 금지된 기능은 설정으로 켤 수 없다."""
        if not self.can_toggle(capability):
            return False
        match self.status(capability):
            case PolicyStatus.ALLOWED:
                return overrides.get(capability, True)
            case PolicyStatus.UNVERIFIED:
                return overrides.get(capability, False)
            case _:
                return False


def _host_of(url: str) -> str:
    """http(s) 주소의 호스트. 주소가 이상하거나 계정 정보가 들어 있으면 빈 문자열."""
    try:
        parts = urlsplit(url)
        usable = parts.scheme in ("http", "https") and parts.username is None
        return (parts.hostname or "") if usable else ""
    except ValueError:
        return ""


def is_loopback_url(url: str) -> bool:
    """브라우저가 이 PC로만 접속하는 주소인지 엄격하게 판정한다."""
    host = _host_of(url)
    if not host:
        return False
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def require_loopback(url: str) -> None:
    if not is_loopback_url(url):
        where = _host_of(url) or "알 수 없는 주소"
        raise PolicyViolationError(f"자동 조작은 로컬 모의 서버에서만 할 수 있습니다: {where}")
