"""사이트별 차이를 감싸는 Adapter의 공통 형태.

Adapter는 화면을 읽고 해석하는 방법만 안다. 클릭이나 입력을 하는 함수는 여기에 없다.
"""

from __future__ import annotations

import datetime as dt
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import ClassVar
from urllib.parse import urlsplit

from ticket_assistant.core.errors import AccessRestrictedError, AvailabilityReadError
from ticket_assistant.core.http_client import HttpError, HttpResponse, get
from ticket_assistant.core.policy import Capability, PolicyStatus, ProviderPolicy, is_loopback_url
from ticket_assistant.models import (
    OpeningRule,
    ReservationPlan,
    ReservationType,
    SlotAvailability,
    SlotQuery,
    SlotReading,
    WatchProduct,
)

BLOCKED_STATUSES = frozenset({403, 429, 451})
"""사이트가 접근을 막았다고 답한 것. 다시 시도하지 않는다."""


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


class AvailabilitySource(ABC):
    """예약처 하나의 회차 목록을 읽는다. 누르거나 입력하는 함수는 없다.

    products()와 read()는 응답이 올 때까지 돌아오지 않으므로 작업 스레드에서 부른다.
    """

    min_interval: ClassVar[dt.timedelta] = dt.timedelta(seconds=60)
    """같은 조회를 되풀이하는 가장 짧은 간격"""
    request_gap: ClassVar[dt.timedelta] = dt.timedelta(seconds=2)
    """요청과 요청 사이"""

    @abstractmethod
    def products(self) -> tuple[WatchProduct, ...]:
        """고를 수 있는 지점·테마."""

    @abstractmethod
    def read(self, query: SlotQuery) -> SlotReading:
        """접근을 막으면 AccessRestrictedError, 그 밖의 실패는 AvailabilityReadError를 던진다."""

    @abstractmethod
    def booking_url(self, query: SlotQuery) -> str:
        """사용자가 열 예약 페이지."""

    def _fetch(self, url: str) -> HttpResponse:
        """주소 하나를 읽는다. 접근을 막은 것과 그 밖의 실패를 구별해 오류로 바꾼다."""
        try:
            response = get(url)
        except HttpError as error:
            raise AvailabilityReadError(str(error)) from error
        if response.status == 200:
            return response
        wait = response.retry_after
        if 300 <= response.status < 400:
            # 로그인이나 대기열로 보내는 경우가 많고, 따라가지 않으므로 어디인지 알 수 없다.
            raise AccessRestrictedError("다른 주소로 이동하라고 답했습니다.", wait)
        text = f"HTTP {response.status} 응답을 받았습니다."
        if response.status == 401 or response.status in BLOCKED_STATUSES:
            raise AccessRestrictedError(text, wait)
        raise AvailabilityReadError(text, wait)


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
        watching = self.policy.declarations.get(Capability.WATCH_AVAILABILITY)
        allowed = watching is not None and watching.status is PolicyStatus.ALLOWED
        if allowed and not self.is_local and not (watching.source_url and watching.checked_on):
            raise ValueError(
                f"{self.id}: 취소표 감시를 허용하려면 근거 주소와 확인한 날짜가 있어야 합니다."
            )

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

    def availability_source(self, site_url: str) -> AvailabilitySource | None:
        """취소표를 감시할 때 회차를 읽는 방법. 허용된다는 근거가 있는 예약처에만 만든다."""
        return None

    @abstractmethod
    def classify(self, snapshot: PageSnapshot) -> PageAssessment: ...
