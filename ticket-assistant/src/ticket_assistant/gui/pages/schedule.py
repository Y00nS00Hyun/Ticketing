"""예약 일정: 오픈 캘린더와 예약 목록."""

from __future__ import annotations

import datetime as dt
from collections import defaultdict

from PySide6.QtCore import QDate, QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen, QTextCharFormat
from PySide6.QtWidgets import QCalendarWidget, QCheckBox, QHBoxLayout

from ticket_assistant.gui import theme
from ticket_assistant.gui.context import AppContext
from ticket_assistant.gui.pages.rules_dialog import RulesDialog
from ticket_assistant.gui.text import conditions, moment_text, short_day, to_date, to_qdate
from ticket_assistant.gui.widgets import Card, Page, Table, button, confirm, icon_button, label, row
from ticket_assistant.models import KST, ReservationPlan


class OpeningCalendar(QCalendarWidget):
    """예약이 열리는 날에 점을 찍는 달력."""

    def __init__(self) -> None:
        super().__init__()
        self.openings: dict[dt.date, int] = {}
        self._today: dt.date | None = None
        self.setNavigationBarVisible(False)
        self.setVerticalHeaderFormat(QCalendarWidget.VerticalHeaderFormat.NoVerticalHeader)
        self.setFirstDayOfWeek(Qt.DayOfWeek.Sunday)
        self.setMinimumHeight(282)
        for day, color in (
            (Qt.DayOfWeek.Saturday, theme.INK),
            (Qt.DayOfWeek.Sunday, theme.DANGER),
        ):
            style = QTextCharFormat()
            style.setForeground(QColor(color))
            self.setWeekdayTextFormat(day, style)

    def show_openings(self, openings: dict[dt.date, int], today: dt.date) -> None:
        self.openings, self._today = openings, today
        self.updateCells()

    def paintCell(self, painter: QPainter, rect: QRect, date: QDate) -> None:
        day, chosen = to_date(date), date == self.selectedDate()
        if chosen:
            ink = theme.SURFACE
        elif date.month() != self.monthShown():
            ink = theme.DISABLED
        else:
            ink = theme.DANGER if day.weekday() == 6 else theme.INK
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(rect, QColor(theme.SURFACE))
        box = QRectF(rect).adjusted(3, 1.5, -3, -1.5)
        if chosen or day == self._today:
            painter.setPen(QPen(QColor(theme.PRIMARY), 1.5))
            painter.setBrush(QColor(theme.PRIMARY if chosen else theme.SURFACE))
            painter.drawRoundedRect(box, 6, 6)
        painter.setPen(QColor(ink))
        painter.drawText(box.adjusted(0, 2, 0, -9), Qt.AlignmentFlag.AlignCenter, str(day.day))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(theme.BOARD_ACCENT if chosen else theme.PRIMARY))
        dots = min(self.openings.get(day, 0), 3)
        for index in range(dots):
            x = box.center().x() + (index - (dots - 1) / 2) * 8
            painter.drawEllipse(QPointF(x, box.bottom() - 7), 2.6, 2.6)
        painter.restore()


class SchedulePage(Page):
    def __init__(self, context: AppContext) -> None:
        super().__init__(
            "예약 일정",
            "오픈 시각에 맞춰 알리고 예약 페이지를 엽니다. 좌석·시간 선택과 결제는 브라우저에서 직접 합니다.",
            button("예약 추가", lambda: context.edit_plan.emit(None), "primary"),
        )
        self._context = context
        self.calendar = OpeningCalendar()
        self.calendar.selectionChanged.connect(self.refresh)
        self._month = label("", "section")
        self.calendar.currentPageChanged.connect(self._show_month)
        self._show_month(self.calendar.yearShown(), self.calendar.monthShown())
        self.only_day = QCheckBox("고른 날짜에 열리는 예약만 보기")
        self.only_day.toggled.connect(self.refresh)
        calendar_card = Card()
        calendar_card.body.addLayout(
            row(
                self._month,
                None,
                button("오늘", self._go_today, "quiet"),
                icon_button("chevron-left", "이전 달", self.calendar.showPreviousMonth),
                icon_button("chevron-right", "다음 달", self.calendar.showNextMonth),
                spacing=2,
            )
        )
        calendar_card.body.addWidget(self.calendar)
        calendar_card.body.addWidget(self.only_day)
        calendar_card.body.addWidget(label("점이 있는 날에 예약이 열립니다.", "muted"))
        calendar_card.body.addStretch(1)
        calendar_card.body.addWidget(button("지점별 오픈 규칙", self._open_rules))
        calendar_card.setFixedWidth(300)

        self.table = Table("예약 목록", ("오픈 일시", "예약", "이용 날짜", "상태"), stretch=1)
        self._detail = label("", "muted", wrap=True)
        self.table.itemSelectionChanged.connect(self._update_buttons)
        self.table.cellDoubleClicked.connect(lambda *_: self._edit())
        self.start_button = button("대기 시작", self._start, "primary")
        self.stop_button = button("중단", self._stop)
        self.edit_button = button("고치기", self._edit)
        self.copy_button = button("복제", self._copy)
        self.delete_button = button("삭제", self._delete)
        list_card = Card("예약 목록")
        list_card.body.addWidget(self.table, 1)
        list_card.body.addWidget(self._detail)
        list_card.body.addLayout(
            row(
                self.start_button,
                self.stop_button,
                None,
                self.edit_button,
                self.copy_button,
                self.delete_button,
            )
        )
        body = QHBoxLayout()
        body.setSpacing(14)
        body.addWidget(calendar_card)
        body.addWidget(list_card, 1)
        self.layout_.addLayout(body, 1)

        context.plans_changed.connect(self.refresh)
        context.status_changed.connect(lambda _: self.refresh())
        self.refresh()

    def refresh(self) -> None:
        openings: dict[dt.date, int] = defaultdict(int)
        for plan in self._context.plans:
            openings[self._opening_day(plan)] += 1
        self.calendar.show_openings(dict(openings), self._context.now().date())

        plans = self._context.plans
        if self.only_day.isChecked():
            day = to_date(self.calendar.selectedDate())
            plans = [p for p in plans if self._opening_day(p) == day]
        rows = [
            (
                moment_text(plan.opening_datetime),
                plan.title,
                short_day(plan.reservation_date) if plan.reservation_date else "",
                self._context.live(plan.id).state.label,
            )
            for plan in plans
        ]
        self.table.empty_text = (
            "고른 날짜에 열리는 예약이 없습니다."
            if self._context.plans
            else "등록한 예약이 없습니다. '예약 추가'를 눌러 시작하세요."
        )
        self.table.fill(rows, [plan.id for plan in plans])

    @staticmethod
    def _opening_day(plan: ReservationPlan) -> dt.date:
        return plan.opening_datetime.astimezone(KST).date()

    def _show_month(self, year: int, month: int) -> None:
        self._month.setText(f"{year}년 {month}월")

    def _go_today(self) -> None:
        self.calendar.setSelectedDate(to_qdate(self._context.now().date()))
        self.calendar.showSelectedDate()

    def _chosen(self) -> ReservationPlan | None:
        return self._context.plan(self.table.chosen_key())

    def _update_buttons(self) -> None:
        plan = self._chosen()
        self._detail.setText(self._describe(plan))
        active = plan is not None and self._context.live(plan.id).active
        self.start_button.setEnabled(plan is not None and not active)
        self.stop_button.setEnabled(active)
        # 진행 중인 예약은 이미 시작할 때의 내용으로 움직이므로 고치지 못하게 한다.
        self.edit_button.setEnabled(plan is not None and not active)
        self.copy_button.setEnabled(plan is not None)
        self.delete_button.setEnabled(plan is not None and not active)

    def _describe(self, plan: ReservationPlan | None) -> str:
        if plan is None:
            return "예약을 고르면 조건이 여기에 나옵니다." if self._context.plans else ""
        provider = self._context.registry.name_of(plan.provider)
        return "\n".join(filter(None, (" · ".join([provider, *conditions(plan)]), plan.memo)))

    def _start(self) -> None:
        if plan := self._chosen():
            self._context.start(plan)
            self._context.chosen.emit(plan.id)

    def _stop(self) -> None:
        if plan := self._chosen():
            self._context.bridge.stop(plan.id)

    def _edit(self) -> None:
        plan = self._chosen()
        if plan is not None and not self._context.live(plan.id).active:
            self._context.edit_plan.emit(plan)

    def _copy(self) -> None:
        if plan := self._chosen():
            fresh = ReservationPlan(
                **plan.model_dump(exclude={"id", "armed", "availability_status"})
            )
            self._context.save_plan(fresh)
            self.table.choose(fresh.id)

    def _delete(self) -> None:
        plan = self._chosen()
        if plan is not None and confirm(
            self, "예약 삭제", f"'{plan.title}' 예약을 삭제할까요?", "삭제", danger=True
        ):
            self._context.delete_plan(plan.id)

    def _open_rules(self) -> None:
        dialog = RulesDialog(self._context, self)
        dialog.exec()
        dialog.deleteLater()
