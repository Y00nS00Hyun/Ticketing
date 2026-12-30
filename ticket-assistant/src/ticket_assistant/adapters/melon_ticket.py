from __future__ import annotations

import datetime as dt

from ticket_assistant.adapters.generic import GenericAdapter, open_and_alert, reading, watching
from ticket_assistant.core.policy import PolicyStatus, ProviderPolicy
from ticket_assistant.models import ReservationType


class MelonTicketAdapter(GenericAdapter):
    id = "melon_ticket"
    display_name = "멜론티켓"
    reservation_types = (ReservationType.SEAT_BASED,)
    official_url = "https://ticket.melon.com/"
    hosts = ("melon.com",)
    policy = ProviderPolicy.of(
        (
            *open_and_alert(),
            *reading(
                PolicyStatus.UNVERIFIED,
                "robots.txt가 없고 약관의 자동화 조항을 확인하지 못했습니다.",
                "https://ticket.melon.com/robots.txt",
                dt.date(2026, 12, 29),
            ),
            watching(
                PolicyStatus.UNVERIFIED,
                "약관의 자동화 조항을 확인하지 못해, 허용된다는 답변을 받기 전에는 켤 수 없습니다.",
            ),
        )
    )
