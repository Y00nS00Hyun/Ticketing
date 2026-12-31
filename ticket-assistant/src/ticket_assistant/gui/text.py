"""날짜, 시각, 금액을 화면에 보일 글로 바꾼다."""

from __future__ import annotations

import colorsys
import datetime as dt
from collections.abc import Sequence

from PySide6.QtCore import QDate, QTime

from ticket_assistant.core.wording import clock_text, moment_text, short_day
from ticket_assistant.models import KST, AlertMessage, ReservationPlan

__all__ = ["clock_text", "moment_text", "short_day"]


def won_text(amount: int | None) -> str:
    return "" if amount is None else f"{amount:,}원"


def times_text(times: list[dt.time]) -> str:
    return ", ".join(clock_text(t) for t in times)


def when_text(moment: dt.datetime, now: dt.datetime) -> str:
    """오늘이면 시각만 적는다."""
    local = moment.astimezone(KST)
    if local.date() == now.astimezone(KST).date():
        return f"{local:%H:%M:%S}"
    return moment_text(moment)


def days_text(days: Sequence[dt.date]) -> str:
    """days는 이른 날부터다."""
    first, last = days[0], days[-1]
    if first == last:
        return short_day(first)
    text = f"{short_day(first)} ~ {short_day(last)}"
    return text if len(days) == (last - first).days + 1 else f"{text} 가운데 {len(days)}일"


def span_text(start: dt.time, end: dt.time | None) -> str:
    return clock_text(start) if end is None else f"{clock_text(start)}~{clock_text(end)}"


def alert_line(message: AlertMessage) -> str:
    """취소표 알림의 내용을 한 줄로. 주소는 화면에서 단추가 대신한다."""
    lines = message.body.splitlines()
    return " · ".join(line.removeprefix("- ") for line in lines if line != message.url)


def conditions(plan: ReservationPlan) -> list[str]:
    """예약 화면이 열렸을 때 보면서 고를 조건."""
    lines = []
    if plan.reservation_date:
        lines.append(f"이용일 {short_day(plan.reservation_date)}")
    if plan.alternative_dates:
        lines.append("대체 날짜 " + ", ".join(short_day(day) for day in plan.alternative_dates))
    if plan.preferred_time_slots:
        lines.append(f"희망 {times_text(plan.preferred_time_slots)}")
    if plan.alternative_time_slots:
        lines.append(f"대체 {times_text(plan.alternative_time_slots)}")
    people = f"인원 {plan.party_size}명"
    if plan.price_limit is not None:
        people += f", 1인 {won_text(plan.price_limit)}까지"
    return [*lines, people]


_HUES = (
    (15, "빨간색"),
    (42, "주황색"),
    (68, "노란색"),
    (100, "연두색"),
    (165, "초록색"),
    (195, "청록색"),
    (250, "파란색"),
    (292, "보라색"),
    (342, "분홍색"),
    (360, "빨간색"),
)


def color_name(color: str) -> str:
    """#rrggbb를 색 이름으로. 색을 구별하기 어려워도 등급을 알아볼 수 있게 한다."""
    red, green, blue = (int(color[i : i + 2], 16) / 255 for i in (1, 3, 5))
    hue, light, vivid = colorsys.rgb_to_hls(red, green, blue)
    if vivid < 0.13:
        shades = ((0.2, "검은색"), (0.7, "회색"), (0.94, "밝은 회색"), (1.0, "흰색"))
        return next(name for limit, name in shades if light <= limit)
    name = next(name for limit, name in _HUES if hue * 360 <= limit)
    if name == "주황색" and light < 0.42:
        return "갈색"
    return f"연한 {name}" if light > 0.77 else name


def to_date(value: QDate) -> dt.date:
    return dt.date(value.year(), value.month(), value.day())


def to_time(value: QTime) -> dt.time:
    return dt.time(value.hour(), value.minute(), value.second())


def to_qdate(value: dt.date) -> QDate:
    return QDate(value.year, value.month, value.day)


def to_qtime(value: dt.time) -> QTime:
    return QTime(value.hour, value.minute, value.second)
