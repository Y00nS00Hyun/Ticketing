from __future__ import annotations

import datetime as dt

from ticket_assistant.adapters.generic import GenericAdapter, open_and_alert, reading
from ticket_assistant.core.policy import PolicyStatus, ProviderPolicy
from ticket_assistant.models import ReservationType


class KeyescapeAdapter(GenericAdapter):
    id = "keyescape"
    display_name = "키이스케이프"
    reservation_types = (ReservationType.TIME_SLOT_BASED,)
    official_url = "https://www.keyescape.com/reservation.php"
    hosts = ("keyescape.com",)
    needs_login = False
    policy = ProviderPolicy.of(
        (
            *open_and_alert(),
            *reading(
                PolicyStatus.UNVERIFIED,
                "예약 페이지가 '매크로 사용 등 비정상적인 예약 행위'를 제한한다고 안내합니다. "
                "화면을 읽기만 하는 것이 허용되는지는 확인하지 못했습니다.",
                "https://www.keyescape.com/reservation.php",
                dt.date(2026, 12, 29),
            ),
        )
    )
