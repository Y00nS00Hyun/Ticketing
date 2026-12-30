"""구조를 미리 알지 못하는 예약 사이트.

화면 읽기를 켰을 때만 글자를 보고 단계를 짐작한다. 짐작하지 못하면 UNKNOWN으로 두고
사용자가 앱에서 직접 단계를 넘기게 한다.
"""

from __future__ import annotations

import re

from ticket_assistant.adapters.base import (
    PageAssessment,
    PageKind,
    PageSnapshot,
    Probe,
    ProviderAdapter,
)
from ticket_assistant.core.policy import (
    Capability,
    CapabilityDeclaration,
    PolicyStatus,
    ProviderPolicy,
)
from ticket_assistant.models import ReservationType

_BLOCKED = re.compile(
    r"비정상적?인?\s*(?:접근|접속|이용)|(?:접근|접속|이용)이\s*(?:제한|차단)|"
    r"access denied|too many requests",
    re.IGNORECASE,
)
_AUTH = re.compile(r"보안\s*문자|자동\s*입력\s*방지|캡차|captcha", re.IGNORECASE)
_QUEUE = re.compile(r"대기\s*(?:순서|순번|번호|인원)|접속\s*대기")
_QUEUE_POSITION = re.compile(r"대기\s*(?:순서|순번|번호)[^\d]{0,20}([\d,]+)")
_COMPLETED = re.compile(r"(?:예매|예약|결제)(?:가|이)?\s*(?:정상적으로\s*)?(?:완료|확정)되었습니다")
_SOLD_OUT = re.compile(r"(?:전\s*석\s*)?매진되었습니다|전\s*석\s*매진|예약이\s*마감")
_CHECKOUT = re.compile(r"결제\s*(?:수단|방법|방식)")

BLOCKED_STATUSES = frozenset({403, 429, 451})


def open_and_alert() -> tuple[CapabilityDeclaration, ...]:
    """사용자가 등록한 주소를 여는 것과 앱 안에서 알리는 것은 사이트를 조작하지 않는다."""
    return (
        CapabilityDeclaration(
            Capability.OPEN_PAGE,
            PolicyStatus.ALLOWED,
            "사용자가 등록한 공식 주소를 정해진 시각에 한 번 엽니다.",
        ),
        CapabilityDeclaration(
            Capability.ALERT, PolicyStatus.ALLOWED, "앱 안에서만 일어나는 동작입니다."
        ),
    )


def reading(
    status: PolicyStatus, basis: str, source_url: str = "", checked_on=None
) -> tuple[CapabilityDeclaration, ...]:
    """화면 읽기와 예약 가능 여부 읽기를 같은 근거로 선언한다."""
    return tuple(
        CapabilityDeclaration(capability, status, basis, source_url, checked_on)
        for capability in (Capability.OBSERVE_PAGE, Capability.READ_AVAILABILITY)
    )


def watching(
    status: PolicyStatus, basis: str, source_url: str = "", checked_on=None
) -> CapabilityDeclaration:
    """취소표 감시. 앱이 사람 없이 되풀이해 묻는 일이라 화면 읽기와 따로 판정한다."""
    return CapabilityDeclaration(
        Capability.WATCH_AVAILABILITY, status, basis, source_url, checked_on
    )


class GenericAdapter(ProviderAdapter):
    id = "generic"
    display_name = "일반 예약 사이트"
    reservation_types = tuple(ReservationType)
    policy = ProviderPolicy.of(
        (
            *open_and_alert(),
            *reading(
                PolicyStatus.UNVERIFIED,
                "사이트마다 규칙이 다릅니다. 이용약관을 직접 확인한 뒤 켜 주세요.",
            ),
            watching(
                PolicyStatus.PROHIBITED,
                "어느 사이트인지 미리 알 수 없어, 되풀이해 조회해도 되는지 확인할 수 없습니다.",
            ),
        )
    )
    wants_text = True
    probes = (Probe("password", ("input[type=password]",)),)

    def classify(self, snapshot: PageSnapshot) -> PageAssessment:
        text = snapshot.text

        def result(kind: PageKind, **extra) -> PageAssessment:
            return PageAssessment(kind, snapshot.url, **extra)

        if snapshot.http_status in BLOCKED_STATUSES:
            return result(PageKind.BLOCKED, detail=f"HTTP {snapshot.http_status}")
        if _BLOCKED.search(text):
            return result(PageKind.BLOCKED, detail="접근 제한 안내")
        if snapshot.http_status is not None and snapshot.http_status >= 500:
            return result(PageKind.ERROR, detail=f"HTTP {snapshot.http_status}")
        if snapshot.visible("password"):
            return result(PageKind.LOGIN)
        if _AUTH.search(text):
            return result(PageKind.AUTH)
        if _QUEUE.search(text):
            match = _QUEUE_POSITION.search(text)
            position = int(match.group(1).replace(",", "")) if match else None
            return result(PageKind.QUEUE, queue_position=position)
        if _COMPLETED.search(text):
            return result(PageKind.COMPLETED)
        if _SOLD_OUT.search(text):
            return result(PageKind.SOLD_OUT)
        if _CHECKOUT.search(text):
            return result(PageKind.CHECKOUT)
        return result(PageKind.UNKNOWN)
