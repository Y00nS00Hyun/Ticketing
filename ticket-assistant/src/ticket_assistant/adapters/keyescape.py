from __future__ import annotations

import datetime as dt

from ticket_assistant.adapters.generic import GenericAdapter, open_and_alert, reading, watching
from ticket_assistant.core.policy import PolicyStatus, ProviderPolicy
from ticket_assistant.models import OpeningRule, ReservationType

RESERVATION_PAGE = "https://www.keyescape.com/reservation.php"
CHECKED_ON = dt.date(2026, 12, 29)

# 공식 예약 페이지의 "지점별 예약 오픈 시간"을 옮긴 값이다.
# 며칠 전에 여는지는 글로 안내돼 있지 않아 비워 두고 사용자가 채운다.
OPEN_TIMES = {
    "백산방역": "09:30",
    "더오름점": "10:00",
    "우주라이크점": "10:00",
    "LOG_IN 1": "10:00",
    "LOG_IN 2": "10:00",
    "메모리컴퍼니": "10:30",
    "후즈데어": "11:00",
    "STATION": "11:30",
    "무비무드": "13:30",
    "강남점": "18:00",
    "부산점": "18:00",
    "전주점": "18:00",
    "홍대점": "20:00",
}


class KeyescapeAdapter(GenericAdapter):
    id = "keyescape"
    display_name = "키이스케이프"
    reservation_types = (ReservationType.TIME_SLOT_BASED,)
    official_url = RESERVATION_PAGE
    hosts = ("keyescape.com",)
    needs_login = False
    opening_rules = tuple(
        OpeningRule(
            provider="keyescape",
            branch=branch,
            open_time=dt.time.fromisoformat(time),
            source=RESERVATION_PAGE,
            checked_on=CHECKED_ON,
        )
        for branch, time in OPEN_TIMES.items()
    )
    policy = ProviderPolicy.of(
        (
            *open_and_alert(),
            *reading(
                PolicyStatus.UNVERIFIED,
                "예약 페이지가 '매크로 사용 등 비정상적인 예약 행위'를 제한한다고 안내합니다. "
                "화면을 읽기만 하는 것이 허용되는지는 확인하지 못했습니다.",
                RESERVATION_PAGE,
                CHECKED_ON,
            ),
            watching(
                PolicyStatus.UNVERIFIED,
                "예약 페이지가 매크로 사용을 제한한다고 안내합니다. 되풀이해 조회하기만 하는 것도 "
                "해당하는지 확인하지 못해, 허용된다는 답변을 받기 전에는 켤 수 없습니다.",
                RESERVATION_PAGE,
                CHECKED_ON,
            ),
        )
    )
