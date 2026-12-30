"""로컬 모의 서버 3종. 화면 구조를 정확히 알고 있어 모든 상태를 구분한다."""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote, urlencode, urljoin

from ticket_assistant.adapters.base import (
    BLOCKED_STATUSES,
    AvailabilitySource,
    PageAssessment,
    PageKind,
    PageSnapshot,
    Probe,
    ProviderAdapter,
)
from ticket_assistant.adapters.generic import open_and_alert
from ticket_assistant.core.errors import AccessRestrictedError, AvailabilityReadError
from ticket_assistant.core.policy import (
    Capability,
    CapabilityDeclaration,
    PolicyStatus,
    ProviderPolicy,
)
from ticket_assistant.models import (
    AvailabilityStatus,
    ReservationPlan,
    ReservationType,
    SlotAvailability,
    SlotQuery,
    SlotReading,
    WatchProduct,
)

_LOCAL = "이 PC 안의 모의 서버입니다."

_MOCK_POLICY = ProviderPolicy.of(
    (
        *open_and_alert(),
        CapabilityDeclaration(Capability.OBSERVE_PAGE, PolicyStatus.ALLOWED, _LOCAL),
        CapabilityDeclaration(Capability.READ_AVAILABILITY, PolicyStatus.ALLOWED, _LOCAL),
        CapabilityDeclaration(Capability.WATCH_AVAILABILITY, PolicyStatus.ALLOWED, _LOCAL),
        CapabilityDeclaration(Capability.LOCAL_AUTOMATION, PolicyStatus.ALLOWED, _LOCAL),
    )
)

_NUMBER = re.compile(r"\d[\d,]*")


def _selectors(name: str) -> tuple[str, ...]:
    """화면 구조가 바뀌어 시험용 속성이 사라져도 접근성 이름으로 찾는다."""
    return (f'[data-testid="{name}"]', f'[aria-label="{name}"]')


def _probe(name: str, fields: Mapping[str, str] | None = None) -> Probe:
    return Probe(name, _selectors(name), fields or {})


def _number(text: str) -> int | None:
    match = _NUMBER.search(text)
    return int(match.group().replace(",", "")) if match else None


def _slot(item: Mapping[str, str]) -> SlotAvailability | None:
    try:
        time = dt.time.fromisoformat(item["time"])
        status = AvailabilityStatus(item["status"])
    except (KeyError, ValueError):
        return None
    return SlotAvailability(
        time=time,
        status=status,
        remaining=_number(item.get("remaining", "")),
        price=_number(item.get("price", "")),
        label=item.get("label", ""),
    )


# 앞에 있을수록 먼저 판정한다.
_MARKERS = (
    ("page-login", PageKind.LOGIN),
    ("page-queue", PageKind.QUEUE),
    ("page-auth", PageKind.AUTH),
    ("page-expired", PageKind.EXPIRED),
    ("page-completed", PageKind.COMPLETED),
    ("page-checkout", PageKind.CHECKOUT),
    ("page-seats", PageKind.SEAT_MAP),
    ("page-slots", PageKind.SLOT_LIST),
)


class _MockAdapter(ProviderAdapter):
    is_local = True
    strict_layout = True
    policy = _MOCK_POLICY
    probes = (
        *(_probe(name) for name, _ in _MARKERS),
        _probe("book-button"),
        _probe("queue-position"),
        _probe("queue-total"),
        _probe("selected-count"),
        _probe("sold-out"),
        _probe(
            "slot",
            {
                "time": "data-time",
                "status": "data-status",
                "remaining": "data-remaining",
                "price": "data-price",
                "label": "",
            },
        ),
    )

    def login_url(self, plan: ReservationPlan) -> str:
        return urljoin(plan.reservation_url, "/login")

    def classify(self, snapshot: PageSnapshot) -> PageAssessment:
        def result(kind: PageKind, **extra) -> PageAssessment:
            return PageAssessment(kind, snapshot.url, used_fallback=snapshot.used_fallback, **extra)

        if snapshot.http_status in BLOCKED_STATUSES:
            return result(PageKind.BLOCKED, detail=f"HTTP {snapshot.http_status}")
        if snapshot.http_status is not None and snapshot.http_status >= 500:
            return result(PageKind.ERROR, detail=f"HTTP {snapshot.http_status}")
        for name, kind in _MARKERS:
            if not snapshot.visible(name):
                continue
            if kind is PageKind.QUEUE:
                return result(
                    kind,
                    queue_position=_number(snapshot.text_of("queue-position")),
                    queue_total=_number(snapshot.text_of("queue-total")),
                )
            if kind is PageKind.SEAT_MAP:
                if snapshot.visible("sold-out"):
                    return result(PageKind.SOLD_OUT)
                return result(kind, selected_count=_number(snapshot.text_of("selected-count")) or 0)
            if kind is PageKind.SLOT_LIST:
                slots = tuple(filter(None, map(_slot, snapshot.items("slot"))))
                if slots:
                    return result(kind, slots=slots)
                return result(PageKind.NOT_OPEN if not snapshot.visible("slot") else kind)
            return result(kind)
        if snapshot.visible("book-button"):
            return result(PageKind.OPEN if snapshot.enabled("book-button") else PageKind.NOT_OPEN)
        return result(PageKind.UNKNOWN)


class MockTicketAdapter(_MockAdapter):
    id = "mock_ticket"
    display_name = "모의 공연 예매"
    reservation_types = (ReservationType.SEAT_BASED,)


class MockEscapeSource(AvailabilitySource):
    """모의 방탈출 사이트가 다른 프로그램에 열어 둔 주소로 회차를 읽는다."""

    min_interval = dt.timedelta(seconds=1)
    request_gap = dt.timedelta(0)

    def __init__(self, site_url: str) -> None:
        self._site = site_url.rstrip("/")

    def products(self) -> tuple[WatchProduct, ...]:
        try:
            return tuple(WatchProduct(**item) for item in self._read("/api/products")["products"])
        except (KeyError, TypeError, ValueError) as error:
            raise AvailabilityReadError("지점과 테마를 알아보지 못했습니다.") from error

    def read(self, query: SlotQuery) -> SlotReading:
        data = self._read(f"/api/slots/{quote(query.product, safe='')}/{query.date}")
        try:
            return SlotReading(tuple(self._slot(item) for item in data["slots"]))
        except (KeyError, TypeError, ValueError) as error:
            raise AvailabilityReadError("회차 목록을 알아보지 못했습니다.") from error

    def booking_url(self, query: SlotQuery) -> str:
        return f"{self._site}/?{urlencode({'product': query.product, 'date': query.date})}"

    def _read(self, path: str) -> Any:
        response = self._fetch(self._site + path)
        page = response.body.decode("utf-8", "replace")
        if any(f'"{name}"' in page for name in ("page-login", "page-queue", "page-auth")):
            raise AccessRestrictedError("로그인이나 대기열, 보안문자를 거치라고 답했습니다.")
        try:
            return response.json()
        except ValueError as error:
            raise AvailabilityReadError("응답을 알아보지 못했습니다.") from error

    @staticmethod
    def _slot(item: Mapping[str, Any]) -> SlotAvailability:
        try:
            status = AvailabilityStatus(item["status"])
        except ValueError:
            status = AvailabilityStatus.UNKNOWN
        return SlotAvailability(
            time=dt.time.fromisoformat(item["time"]),
            status=status,
            remaining=item.get("remaining"),
            price=item.get("price"),
        )


class MockEscapeAdapter(_MockAdapter):
    id = "mock_escape"
    display_name = "모의 방탈출 예약"
    reservation_types = (ReservationType.TIME_SLOT_BASED,)

    def availability_source(self, site_url: str) -> AvailabilitySource | None:
        return MockEscapeSource(site_url) if self.accepts_url(site_url) else None


class MockBookingAdapter(_MockAdapter):
    id = "mock_booking"
    display_name = "모의 식당·시설 예약"
    reservation_types = (ReservationType.CAPACITY_BASED, ReservationType.DATE_BASED)
