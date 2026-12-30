"""좌석 조건을 어느 예약에 적용할지 고르는 상자. 배치도와 좌석 선호 화면이 함께 쓴다."""

from __future__ import annotations

from PySide6.QtWidgets import QComboBox

from ticket_assistant.gui.context import AppContext
from ticket_assistant.models import ReservationType


class SeatTargetBox(QComboBox):
    def __init__(self, context: AppContext) -> None:
        super().__init__()
        self._context = context
        self.setAccessibleName("좌석 조건을 적용할 예약")
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.setMinimumContentsLength(16)
        self.currentIndexChanged.connect(self._choose)
        context.plans_changed.connect(self.refresh)
        context.seat_target_changed.connect(self.refresh)
        self.refresh()

    def refresh(self) -> None:
        self.blockSignals(True)
        self.clear()
        self.addItem("기본 조건 (새 예약에 적용)", "")
        for plan in self._context.plans:
            if plan.reservation_type is ReservationType.SEAT_BASED:
                self.addItem(plan.title, plan.id)
        self.setCurrentIndex(max(0, self.findData(self._context.seat_target)))
        self.blockSignals(False)

    def _choose(self) -> None:
        self._context.set_seat_target(self.currentData() or "")
