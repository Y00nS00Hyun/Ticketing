"""예약 이력."""

from __future__ import annotations

from PySide6.QtWidgets import QSplitter

from ticket_assistant.core.state_machine import State
from ticket_assistant.gui.context import AppContext
from ticket_assistant.gui.text import moment_text, short_day
from ticket_assistant.gui.widgets import Card, Page, Table, button, confirm, label
from ticket_assistant.models import KST, HistoryEntry


def _state_label(value: str) -> str:
    return State(value).label if value in State.__members__ else value


class HistoryPage(Page):
    def __init__(self, context: AppContext) -> None:
        self.clear_button = button("이력 모두 지우기", self._clear)
        super().__init__(
            "예약 이력",
            "끝난 예약의 결과와 단계별 시각입니다. 이 PC에만 저장합니다.",
            self.clear_button,
        )
        self._context = context
        self._entries: list[HistoryEntry] = []
        self.table = Table(
            "예약 이력",
            ("끝난 시각", "예약", "결과"),
            stretch=1,
            empty="아직 끝난 예약이 없습니다.",
        )
        self.table.itemSelectionChanged.connect(self._show_steps)
        self.steps = Table("단계별 기록", ("시각", "단계", "까닭"), stretch=2)
        upper = Card()
        upper.body.addWidget(self.table, 1)
        self._outcome = label("", "muted", wrap=True)
        lower = Card("단계별 기록")
        lower.body.addWidget(self._outcome)
        lower.body.addWidget(self.steps, 1)
        splitter = QSplitter()
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(14)
        splitter.addWidget(upper)
        splitter.addWidget(lower)
        splitter.setSizes([500, 500])
        self.layout_.addWidget(splitter, 1)
        context.history_changed.connect(self.refresh)
        self.refresh()

    def refresh(self) -> None:
        self._entries = self._context.repository.history()
        self.table.fill(
            [
                (
                    moment_text(entry.finished_at),
                    entry.title
                    + (f" ({short_day(entry.reservation_date)})" if entry.reservation_date else ""),
                    _state_label(entry.final_state),
                )
                for entry in self._entries
            ],
            [entry.id for entry in self._entries],
        )
        self.clear_button.setEnabled(bool(self._entries))
        if self._entries and not self.table.chosen_key():
            self.table.selectRow(0)

    def _show_steps(self) -> None:
        key = self.table.chosen_key()
        entry = next((e for e in self._entries if e.id == key), None)
        self._outcome.setVisible(entry is not None)
        if entry is not None:
            provider = self._context.registry.name_of(entry.provider)
            self._outcome.setText(f"{provider} · {entry.party_size}명\n{entry.reason}")
        self.steps.fill(
            [
                (f"{s.at.astimezone(KST):%H:%M:%S}", _state_label(s.to_state), s.reason)
                for s in (entry.steps if entry else [])
            ]
        )

    def _clear(self) -> None:
        if confirm(
            self,
            "이력 지우기",
            "예약 이력을 모두 지울까요? 되돌릴 수 없습니다.",
            "지우기",
            danger=True,
        ):
            self._context.repository.clear_history()
            self.refresh()
