"""지점별 예약 오픈 규칙의 처음 값."""

from __future__ import annotations

import datetime as dt

from ticket_assistant.models import OpeningRule
from ticket_assistant.services.repository import Repository

KEYESCAPE_SOURCE = "https://www.keyescape.com/reservation.php"
KEYESCAPE_CHECKED_ON = dt.date(2026, 12, 29)

# 공식 예약 페이지의 "지점별 예약 오픈 시간"을 옮긴 값이다.
# 며칠 전에 여는지는 글로 안내돼 있지 않아 비워 두고 사용자가 채운다.
KEYESCAPE_OPEN_TIMES = {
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


def seed_opening_rules(repository: Repository) -> None:
    """처음 실행할 때 한 번만 넣는다. 이후 사용자가 고친 값은 건드리지 않는다."""
    if repository.flag("opening-rules-seeded"):
        return
    for branch, time in KEYESCAPE_OPEN_TIMES.items():
        repository.save_opening_rule(
            OpeningRule(
                provider="keyescape",
                branch=branch,
                open_time=dt.time.fromisoformat(time),
                source=KEYESCAPE_SOURCE,
                checked_on=KEYESCAPE_CHECKED_ON,
            )
        )
    repository.set_flag("opening-rules-seeded")
