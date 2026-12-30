from __future__ import annotations

import datetime as dt

from ticket_assistant.adapters.generic import GenericAdapter, open_and_alert, reading, watching
from ticket_assistant.core.policy import PolicyStatus, ProviderPolicy
from ticket_assistant.models import ReservationType


class NaverBookingAdapter(GenericAdapter):
    id = "naver_booking"
    display_name = "네이버 예약"
    reservation_types = (
        ReservationType.CAPACITY_BASED,
        ReservationType.TIME_SLOT_BASED,
        ReservationType.DATE_BASED,
    )
    official_url = "https://booking.naver.com/"
    hosts = ("naver.com", "naver.me")
    policy = ProviderPolicy.of(
        (
            *open_and_alert(),
            *reading(
                PolicyStatus.UNVERIFIED,
                "이용약관과 robots.txt를 열지 못해 자동화 조항을 확인하지 못했습니다.",
                "https://policy.naver.com/rules/service.html",
                dt.date(2026, 12, 29),
            ),
            watching(
                PolicyStatus.UNVERIFIED,
                "약관의 자동화 조항을 확인하지 못해, 허용된다는 답변을 받기 전에는 켤 수 없습니다.",
            ),
        )
    )
