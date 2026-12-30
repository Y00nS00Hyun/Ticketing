"""날짜와 시각을 사람이 읽는 글로 바꾼다. 화면과 알림이 함께 쓴다."""

from __future__ import annotations

import datetime as dt

from ticket_assistant.models import KST

_WEEKDAYS = "월화수목금토일"


def short_day(day: dt.date) -> str:
    return f"{day.month}월 {day.day}일 ({_WEEKDAYS[day.weekday()]})"


def clock_text(time: dt.time) -> str:
    return f"{time:%H:%M:%S}" if time.second else f"{time:%H:%M}"


def moment_text(moment: dt.datetime) -> str:
    local = moment.astimezone(KST)
    return f"{short_day(local.date())} {clock_text(local.time())}"
