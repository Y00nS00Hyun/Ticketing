"""지점별 예약 오픈 규칙을 고치는 창."""

from __future__ import annotations

from PySide6.QtCore import QTime
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFormLayout,
    QLineEdit,
    QSpinBox,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from ticket_assistant.gui.context import AppContext
from ticket_assistant.gui.text import clock_text, to_qtime, to_time
from ticket_assistant.gui.widgets import Table, button, label, open_at, row
from ticket_assistant.models import OpeningRule

_UNKNOWN = -1


class RulesDialog(QDialog):
    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("지점별 오픈 규칙")
        open_at(self, 720, 560)
        self._context = context
        self.table = Table(
            "지점별 오픈 규칙",
            ("예약처", "지점", "며칠 전", "여는 시각", "확인한 날"),
            stretch=1,
            empty="저장한 규칙이 없습니다.",
        )
        self.table.itemSelectionChanged.connect(self._load)

        self.provider = QComboBox()
        for adapter in context.registry:
            if not adapter.is_local:
                self.provider.addItem(adapter.display_name, adapter.id)
        self.branch = QLineEdit()
        self.branch.setPlaceholderText("예: 강남점")
        self.branch.setMaxLength(100)
        self.days = QSpinBox()
        self.days.setRange(_UNKNOWN, 365)
        self.days.setValue(_UNKNOWN)
        self.days.setSpecialValueText("모름")
        self.days.setSuffix("일 전")
        self.time = QTimeEdit(QTime(10, 0))
        self.time.setDisplayFormat("HH:mm:ss")
        self.save_button = button("저장", self._save, "primary")
        self.delete_button = button("삭제", self._delete)
        self.branch.textChanged.connect(self._update_buttons)

        form = QFormLayout()
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(8)
        form.addRow("예약처", self.provider)
        form.addRow("지점", self.branch)
        form.addRow("예약이 열리는 날", self.days)
        form.addRow("여는 시각", self.time)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)
        layout.addWidget(
            label(
                "이용일 며칠 전 몇 시에 예약이 열리는지 적어 두면 예약을 추가할 때 오픈 시각을 계산합니다. "
                "처음부터 들어 있는 시각은 예약처의 공식 페이지에서 옮긴 값입니다. "
                "며칠 전에 여는지 '모름'으로 나오면 직접 확인해 채워 주세요.",
                "muted",
                wrap=True,
            )
        )
        layout.addWidget(self.table, 1)
        layout.addLayout(form)
        layout.addLayout(
            row(self.delete_button, None, button("닫기", self.accept), self.save_button)
        )
        self.refresh()

    def refresh(self) -> None:
        self._rules = self._context.repository.opening_rules()
        rows = [
            (
                self._context.registry.name_of(rule.provider),
                rule.branch,
                "모름" if rule.days_before is None else f"{rule.days_before}일 전",
                clock_text(rule.open_time),
                f"{rule.checked_on}" if rule.checked_on else "",
            )
            for rule in self._rules
        ]
        self.table.fill(rows, [rule.id for rule in self._rules])
        self._update_buttons()

    def _chosen(self) -> OpeningRule | None:
        key = self.table.chosen_key()
        return next((rule for rule in self._rules if rule.id == key), None)

    def _load(self) -> None:
        if rule := self._chosen():
            self.provider.setCurrentIndex(self.provider.findData(rule.provider))
            self.branch.setText(rule.branch)
            self.days.setValue(_UNKNOWN if rule.days_before is None else rule.days_before)
            self.time.setTime(to_qtime(rule.open_time))
        self._update_buttons()

    def _update_buttons(self) -> None:
        self.save_button.setEnabled(bool(self.branch.text().strip()))
        self.delete_button.setEnabled(self._chosen() is not None)

    def _save(self) -> None:
        provider, branch = self.provider.currentData(), self.branch.text().strip()
        old = next((r for r in self._rules if (r.provider, r.branch) == (provider, branch)), None)
        rule = OpeningRule(
            provider=provider,
            branch=branch,
            days_before=None if self.days.value() == _UNKNOWN else self.days.value(),
            open_time=to_time(self.time.time()),
            source=old.source if old else "",
            checked_on=self._context.now().date(),
        )
        self._context.repository.save_opening_rule(rule)
        self.refresh()
        self.table.choose(rule.id)

    def _delete(self) -> None:
        if rule := self._chosen():
            self._context.repository.delete_opening_rule(rule.id)
            self.branch.clear()
            self.refresh()
