"""사이트별 차이를 감싸는 Adapter의 공통 형태.

Adapter는 화면을 읽고 해석하는 방법만 안다. 클릭이나 입력을 하는 함수는 여기에 없다.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import ClassVar
from urllib.parse import urlsplit

from ticket_assistant.core.policy import Capability, PolicyStatus, ProviderPolicy, is_loopback_url
from ticket_assistant.models import (
    OpeningRule,
    ReservationPlan,
    ReservationType,
    SlotAvailability,
)


class PageKind(StrEnum):
    LOGIN = "login"
    NOT_OPEN = "not_open"
    OPEN = "open"
    QUEUE = "queue"
    AUTH = "auth"
    SEAT_MAP = "seat_map"
    SLOT_LIST = "slot_list"
    CHECKOUT = "checkout"
    COMPLETED = "completed"
    EXPIRED = "expired"
    SOLD_OUT = "sold_out"
    BLOCKED = "blocked"
    ERROR = "error"
    CLOSED = "closed"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class Probe:
    """화면에서 찾을 요소 하나. 앞의 선택자부터 차례로 찾는다."""

    name: str
    selectors: tuple[str, ...]
    fields: Mapping[str, str] = field(default_factory=dict)
    """목록 요소에서 읽을 속성. 예: {"time": "data-time"}. 값이 빈 문자열이면 글자를 읽는다."""


@dataclass(frozen=True, slots=True)
class ElementState:
    visible: bool
    enabled: bool
    text: str = ""
    selector_index: int = 0
    items: tuple[Mapping[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class PageSnapshot:
    url: str
    title: str = ""
    http_status: int | None = None
    elements: Mapping[str, ElementState] = field(default_factory=dict)
    text: str = ""

    def visible(self, name: str) -> bool:
        element = self.elements.get(name)
        return element is not None and element.visible

    def enabled(self, name: str) -> bool:
        element = self.elements.get(name)
        return element is not None and element.visible and element.enabled

    def text_of(self, name: str) -> str:
        element = self.elements.get(name)
        return element.text if element else ""

    def items(self, name: str) -> tuple[Mapping[str, str], ...]:
        element = self.elements.get(name)
        return element.items if element else ()

    @property
    def used_fallback(self) -> bool:
        """첫 번째 선택자가 아닌 대체 선택자로 찾은 요소가 있는지."""
        return any(e.selector_index > 0 for e in self.elements.values())


@dataclass(frozen=True, slots=True)
class PageAssessment:
    """화면 하나를 해석한 결과."""

    kind: PageKind
    url: str = ""
    detail: str = ""
    queue_position: int | None = None
    queue_total: int | None = None
    selected_count: int = 0
    slots: tuple[SlotAvailability, ...] = ()
    used_fallback: bool = False


class ProviderAdapter(ABC):
    id: ClassVar[str]
    display_name: ClassVar[str]
    reservation_types: ClassVar[tuple[ReservationType, ...]]
    policy: ClassVar[ProviderPolicy]
    official_url: ClassVar[str] = ""
    hosts: ClassVar[tuple[str, ...]] = ()
    """예약 주소로 받아들일 도메인. 하위 도메인을 포함한다. 비어 있으면 제한하지 않는다."""
    is_local: ClassVar[bool] = False
    strict_layout: ClassVar[bool] = False
    """화면 구조를 정확히 알고 있어, 모르는 화면이 이어지면 중단해야 하는지."""
    needs_login: ClassVar[bool] = True
    wants_text: ClassVar[bool] = False
    probes: ClassVar[tuple[Probe, ...]] = ()
    opening_rules: ClassVar[tuple[OpeningRule, ...]] = ()
    """공식 페이지에서 옮긴 지점별 오픈 시각. 처음 한 번 저장소에 넣고, 그 뒤로는 사용자가 고친다."""

    def __init__(self) -> None:
        automation = self.policy.status(Capability.LOCAL_AUTOMATION)
        if automation is not PolicyStatus.PROHIBITED and not self.is_local:
            raise ValueError(f"{self.id}: 자동 조작은 로컬 모의 서버 Adapter만 선언할 수 있습니다.")

    def accepts_url(self, url: str) -> bool:
        if self.is_local:
            return is_loopback_url(url)
        parts = urlsplit(url)
        host = parts.hostname or ""
        if not self.hosts:
            return parts.scheme in ("http", "https") and bool(host)
        return parts.scheme == "https" and any(
            host == allowed or host.endswith(f".{allowed}") for allowed in self.hosts
        )

    def login_url(self, plan: ReservationPlan) -> str:
        """오픈 전에 로그인하도록 열어 줄 주소."""
        return self.official_url or plan.reservation_url

    @abstractmethod
    def classify(self, snapshot: PageSnapshot) -> PageAssessment: ...
