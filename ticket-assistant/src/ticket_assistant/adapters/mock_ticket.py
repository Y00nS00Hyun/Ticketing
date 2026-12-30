"""로컬 모의 서버 3종. 화면 구조를 정확히 알고 있어 모든 상태를 구분한다."""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Mapping
from urllib.parse import urljoin

from ticket_assistant.adapters.base import (
    PageAssessment,
    PageKind,
    PageSnapshot,
    Probe,
    ProviderAdapter,
)
from ticket_assistant.adapters.generic import BLOCKED_STATUSES, open_and_alert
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


class MockEscapeAdapter(_MockAdapter):
    id = "mock_escape"
    display_name = "모의 방탈출 예약"
    reservation_types = (ReservationType.TIME_SLOT_BASED,)


class MockBookingAdapter(_MockAdapter):
    id = "mock_booking"
    display_name = "모의 식당·시설 예약"
    reservation_types = (ReservationType.CAPACITY_BASED, ReservationType.DATE_BASED)
