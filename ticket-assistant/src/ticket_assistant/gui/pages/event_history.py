"""감시 이력: 취소표, 상태 변경, 알림의 결과, 오류와 중단."""

from __future__ import annotations

from PySide6.QtCore import QTimer
from PySide6.QtGui import QColor, QShowEvent
from PySide6.QtWidgets import QComboBox

from ticket_assistant.gui import theme
from ticket_assistant.gui.context import AppContext
from ticket_assistant.gui.text import clock_text, moment_text, short_day
from ticket_assistant.gui.widgets import Card, Page, Table, button, confirm, label, row
from ticket_assistant.models import AlertStatus, WatchEventKind
from ticket_assistant.repositories.event_repository import AlertRow, EventRepository, HistoryLine

REFRESH_MS = 5000

_Kind = WatchEventKind
_PROBLEMS = (_Kind.ERROR, _Kind.BLOCKED, _Kind.GAP)
_FILTERS: dict[str, tuple[tuple[WatchEventKind, ...], tuple[AlertStatus, ...]]] = {
    "모두": (tuple(WatchEventKind), tuple(AlertStatus)),
    "취소표와 상태 변경": ((_Kind.CANCELLATION, _Kind.OPENED, _Kind.AVAILABLE, _Kind.CLOSED), ()),
    "알림": ((), tuple(AlertStatus)),
    "오류와 중단": ((*_PROBLEMS, _Kind.PAUSED), (AlertStatus.FAILED,)),
    "감시 시작과 끝": ((_Kind.STARTED, _Kind.PAUSED, _Kind.FINISHED), ()),
}


def _alert_cells(rows: tuple[AlertRow, ...]) -> tuple[str, str, str]:
    """(종류, 예약처와 지점·테마, 내용)"""
    first = rows[0]
    content = first.content
    parts = [first.channel.label]
    if first.slot is None:
        parts.append(content.title)
    else:
        times = ", ".join(
            f"{clock_text(row.slot.time)} ({row.content.rank + 1}순위)"
            for row in sorted(rows, key=lambda row: (row.content.rank, row.slot))
        )
        parts.append(f"{short_day(first.slot.query.date)} {times}")
    parts.append(content.error)
    target = " · ".join(filter(None, (content.provider_name, content.product)))
    return f"알림 {first.status.label}", target, " · ".join(filter(None, parts))


def _cells(line: HistoryLine) -> tuple[str, str, str, str]:
    at = moment_text(line.at)
    if line.event is not None:
        return at, line.event.kind.label, line.event.title, line.event.detail
    return at, *_alert_cells(line.alert)


def _is_problem(line: HistoryLine) -> bool:
    if line.event is not None:
        return line.event.kind in _PROBLEMS
    return line.alert[0].status is AlertStatus.FAILED


class WatchHistoryPage(Page):
    def __init__(self, context: AppContext) -> None:
        self.clear_button = button("이력 모두 지우기", self._clear)
        super().__init__(
            "감시 이력",
            "감시하면서 일어난 일과 알림의 결과입니다. 이 PC에만 90일 동안 저장합니다.",
            self.clear_button,
        )
        self._context = context
        self._events = EventRepository(context.repository)
        self.filter = QComboBox()
        self.filter.setAccessibleName("보여 줄 이력")
        self.filter.addItems(list(_FILTERS))
        self.filter.currentIndexChanged.connect(self.refresh)
        self.table = Table(
            "감시 이력",
            ("시각", "종류", "예약처와 지점·테마", "내용"),
            stretch=3,
            empty="아직 남은 이력이 없습니다.",
        )
        card = Card()
        card.body.addLayout(row(label("보기"), self.filter, None))
        card.body.addWidget(self.table, 1)
        self.layout_.addWidget(card, 1)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._refresh_if_visible)
        self._timer.start(REFRESH_MS)
        context.watches_changed.connect(self._refresh_if_visible)

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self.refresh()

    def _refresh_if_visible(self) -> None:
        if self.isVisible():
            self.refresh()

    def refresh(self) -> None:
        kinds, statuses = _FILTERS[self.filter.currentText()]
        lines = self._events.history(kinds=kinds, statuses=statuses)
        self.table.fill([_cells(line) for line in lines])
        for r, line in enumerate(lines):
            color = QColor(theme.DANGER if _is_problem(line) else theme.INK)
            for c in range(self.table.columnCount()):
                self.table.item(r, c).setForeground(color)

    def _clear(self) -> None:
        if confirm(
            self,
            "감시 이력 지우기",
            "감시 이력을 모두 지울까요? 되돌릴 수 없습니다.",
            "지우기",
            danger=True,
        ):
            self._context.bridge.clear_watch_history(self._cleared)

    def _cleared(self, kept: int) -> None:
        self.refresh()
        if kept:
            text = f"이미 알린 회차를 다시 알리지 않으려고 알림 기록 {kept}건은 남겼습니다."
            self._context.notice.emit("info", text)
