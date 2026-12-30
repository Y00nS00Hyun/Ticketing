"""회차 비교: 예약할 수 있는 시간을 희망 순서와 견주어 본다."""

from __future__ import annotations

import datetime as dt

from PySide6.QtGui import QColor
from PySide6.QtWidgets import QComboBox, QSpinBox, QTimeEdit

from ticket_assistant.gui import theme
from ticket_assistant.gui.context import AppContext
from ticket_assistant.gui.text import clock_text, conditions, to_qtime, to_time, won_text
from ticket_assistant.gui.widgets import Card, Page, Table, button, label, row
from ticket_assistant.models import (
    AvailabilityStatus,
    ReservationPlan,
    ReservationType,
    SlotAvailability,
)
from ticket_assistant.services.slot_comparison import SlotComparison, compare_slots

_UNKNOWN = -1


class SlotsPage(Page):
    def __init__(self, context: AppContext) -> None:
        super().__init__(
            "회차 비교",
            "희망·대체 시간, 인원, 가격 한도에 맞춰 순서를 매깁니다. 실제 선택은 브라우저에서 직접 해 주세요.",
        )
        self._context = context
        self._typed: dict[str, dict[dt.time, SlotAvailability]] = {}
        self.plan_box = QComboBox()
        self.plan_box.setMinimumWidth(320)
        self.plan_box.setAccessibleName("비교할 예약")
        self.plan_box.currentIndexChanged.connect(self.refresh)
        self._wishes = label("", "muted", wrap=True)
        self._summary = label("", "section", wrap=True)
        self.table = Table(
            "회차 비교표", ("희망 순서", "시간", "상태", "남은 자리", "가격", "판단"), stretch=5
        )
        self._source = label("", "muted", wrap=True)
        card = Card()
        card.body.addLayout(row(label("예약"), self.plan_box, 12, self._wishes))
        card.body.addWidget(self._summary)
        card.body.addWidget(self.table, 1)
        card.body.addWidget(self._source)
        self.layout_.addWidget(card, 1)

        self.time = QTimeEdit(to_qtime(dt.time(19, 0)))
        self.time.setDisplayFormat("HH:mm")
        self.status = QComboBox()
        for status in (
            AvailabilityStatus.AVAILABLE,
            AvailabilityStatus.LIMITED,
            AvailabilityStatus.SOLD_OUT,
        ):
            self.status.addItem(status.label, status)
        self.remaining = QSpinBox()
        self.remaining.setRange(_UNKNOWN, 999)
        self.remaining.setValue(_UNKNOWN)
        self.remaining.setSpecialValueText("모름")
        self.remaining.setSuffix("명")
        self.price = QSpinBox()
        self.price.setRange(_UNKNOWN, 10_000_000)
        self.price.setValue(_UNKNOWN)
        self.price.setSingleStep(1000)
        self.price.setSpecialValueText("모름")
        self.price.setSuffix("원")
        self.add_button = button("회차 추가", self._add, "primary")
        self.clear_button = button("입력 지우기", self._clear)
        typed = Card("화면에서 본 회차 직접 넣기", self.clear_button)
        typed.body.addLayout(
            row(
                label("시간"),
                self.time,
                label("상태"),
                self.status,
                label("남은 자리"),
                self.remaining,
                label("가격"),
                self.price,
                self.add_button,
                None,
            )
        )
        self.layout_.addWidget(typed)
        context.plans_changed.connect(self._load_plans)
        context.status_changed.connect(self._status_changed)
        self._load_plans()

    def _load_plans(self) -> None:
        chosen = self.plan_box.currentData()
        self.plan_box.blockSignals(True)
        self.plan_box.clear()
        # 좌석을 고르는 공연에는 비교할 회차가 없다.
        for plan in self._context.plans:
            if plan.reservation_type is not ReservationType.SEAT_BASED:
                self.plan_box.addItem(plan.title, plan.id)
        if (index := self.plan_box.findData(chosen)) >= 0:
            self.plan_box.setCurrentIndex(index)
        self.plan_box.blockSignals(False)
        self.refresh()

    def choose(self, plan_id: str) -> None:
        if (index := self.plan_box.findData(plan_id)) >= 0:
            self.plan_box.setCurrentIndex(index)

    def _status_changed(self, plan_id: str) -> None:
        if plan_id == self.plan_box.currentData():
            self.refresh()

    def _plan(self) -> ReservationPlan | None:
        return self._context.plan(self.plan_box.currentData() or "")

    def rows(self) -> list[SlotComparison]:
        plan = self._plan()
        if plan is None:
            return []
        read = {slot.time: slot for slot in self._context.live(plan.id).slots}
        slots = read | self._typed.get(plan.id, {})
        return compare_slots(
            plan,
            slots.values(),
            uses_capacity=plan.reservation_type is ReservationType.CAPACITY_BASED,
        )

    def refresh(self) -> None:
        plan = self._plan()
        for widget in (self.add_button, self.clear_button):
            widget.setEnabled(plan is not None)
        if plan is None:
            self._wishes.setText("")
            self._summary.setText("비교할 예약이 없습니다")
            self._source.setText(
                "방탈출, 체험, 식당처럼 시간을 고르는 예약을 추가하면 여기에서 비교합니다."
            )
            self.table.fill([])
            return
        self._wishes.setText(" · ".join(conditions(plan)))
        rows = self.rows()
        self.table.fill(
            [
                (
                    row_.wish or "-",
                    clock_text(row_.slot.time),
                    row_.slot.status.label,
                    "" if row_.slot.remaining is None else f"{row_.slot.remaining}",
                    won_text(row_.slot.price),
                    ("추천 · " if row_.recommended else "") + row_.note,
                )
                for row_ in rows
            ]
        )
        for r, item in enumerate(rows):
            for c in range(self.table.columnCount()):
                cell = self.table.item(r, c)
                if item.recommended:
                    cell.setBackground(QColor(theme.PRIMARY_SOFT))
                elif not item.fits:
                    cell.setForeground(QColor(theme.MUTED))
        self._summary.setText(self._summarize(plan, rows))
        read = bool(self._context.live(plan.id).slots)
        self._source.setText(
            "예약 화면에서 읽은 회차입니다. 화면이 바뀌면 표도 바뀝니다."
            if read
            else "이 사이트는 화면을 읽지 않습니다. 브라우저에서 본 회차를 아래에 넣으면 비교해 드립니다."
        )

    @staticmethod
    def _summarize(plan: ReservationPlan, rows: list[SlotComparison]) -> str:
        if not rows:
            return "아직 비교할 회차가 없습니다"
        if best := next((r for r in rows if r.recommended), None):
            return f"추천: {clock_text(best.slot.time)} ({best.wish})"
        others = [clock_text(r.slot.time) for r in rows if r.fits]
        if not others:
            return "조건에 맞는 회차가 없습니다"
        if not plan.ranked_time_slots:
            return f"예약할 수 있는 시간: {', '.join(others)}"
        return f"희망·대체 시간은 모두 어렵습니다. 다른 시간: {', '.join(others)}"

    def _add(self) -> None:
        plan = self._plan()
        if plan is None:
            return
        remaining, price = self.remaining.value(), self.price.value()
        slot = SlotAvailability(
            time=to_time(self.time.time()),
            status=self.status.currentData(),
            remaining=None if remaining == _UNKNOWN else remaining,
            price=None if price == _UNKNOWN else price,
        )
        self._typed.setdefault(plan.id, {})[slot.time] = slot
        self.refresh()

    def _clear(self) -> None:
        if plan := self._plan():
            self._typed.pop(plan.id, None)
            self.refresh()
