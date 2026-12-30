from __future__ import annotations

import datetime as dt

from ticket_assistant.adapters.generic import GenericAdapter, open_and_alert, reading, watching
from ticket_assistant.core.policy import PolicyStatus, ProviderPolicy
from ticket_assistant.models import ReservationType


class TicketlinkAdapter(GenericAdapter):
    id = "ticketlink"
    display_name = "티켓링크"
    reservation_types = (ReservationType.SEAT_BASED,)
    official_url = "https://www.ticketlink.co.kr/"
    hosts = ("ticketlink.co.kr",)
    policy = ProviderPolicy.of(
        (
            *open_and_alert(),
            *reading(
                PolicyStatus.PROHIBITED,
                "robots.txt가 자동화 도구의 /reserve 접근을 막고 있습니다.",
                "https://www.ticketlink.co.kr/robots.txt",
                dt.date(2026, 12, 29),
            ),
            watching(
                PolicyStatus.PROHIBITED,
                "robots.txt가 자동화 도구의 /reserve 접근을 막고 있습니다.",
                "https://www.ticketlink.co.kr/robots.txt",
                dt.date(2026, 12, 29),
            ),
        )
    )
