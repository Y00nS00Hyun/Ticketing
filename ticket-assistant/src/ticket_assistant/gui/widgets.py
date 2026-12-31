"""여러 화면에서 쓰는 작은 부품."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Sequence
from typing import Any

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFontMetrics, QIcon, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QAbstractSpinBox,
    QComboBox,
    QDateEdit,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QTableWidget,
    QTableWidgetItem,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from ticket_assistant.core.state_machine import State
from ticket_assistant.gui import theme
from ticket_assistant.gui.text import to_qdate

BADGE_COLORS = {
    State.IDLE: (theme.MUTED, "#E8ECEA"),
    State.INITIALIZING: (theme.PRIMARY_DARK, theme.PRIMARY_SOFT),
    State.WAITING_FOR_OPEN: (theme.PRIMARY_DARK, theme.PRIMARY_SOFT),
    State.QUEUE_WAITING: (theme.PRIMARY_DARK, theme.PRIMARY_SOFT),
    State.LOGIN_REQUIRED: (theme.ATTENTION, theme.ATTENTION_SOFT),
    State.AUTH_REQUIRED: (theme.ATTENTION, theme.ATTENTION_SOFT),
    State.SEAT_MAP_READY: (theme.ATTENTION, theme.ATTENTION_SOFT),
    State.USER_SELECTION: (theme.ATTENTION, theme.ATTENTION_SOFT),
    State.USER_CONFIRMATION: (theme.ATTENTION, theme.ATTENTION_SOFT),
    State.COMPLETED: (theme.SURFACE, theme.PRIMARY),
    State.FAILED: (theme.DANGER, theme.DANGER_SOFT),
    State.STOPPED: (theme.MUTED, "#E8ECEA"),
}


def label(text: str = "", role: str = "", *, wrap: bool = False) -> QLabel:
    widget = QLabel(text)
    if role:
        widget.setProperty("role", role)
    if wrap:
        widget.setWordWrap(True)
        # 여러 줄이 되어도 옆 부품에 밀려 잘리지 않게 한다.
        widget.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
    return widget


def set_role(widget: QWidget, role: str) -> None:
    _restyle(widget, "role", role)


def set_kind(widget: QPushButton, kind: str) -> None:
    """이미 만든 단추의 모양을 바꾼다."""
    _restyle(widget, "kind", kind)


def _restyle(widget: QWidget, name: str, value: str) -> None:
    """스타일시트가 바뀐 값을 다시 읽게 한다."""
    if widget.property(name) != value:
        widget.setProperty(name, value)
        widget.style().unpolish(widget)
        widget.style().polish(widget)


def button(
    text: str, on_click: Callable[[], object] | None = None, kind: str = "", tip: str = ""
) -> QPushButton:
    widget = QPushButton(text)
    # 켜 두면 대화 상자에서 글을 쓰다 Enter를 눌렀을 때 첫 단추('삭제'일 수도 있다)가 눌린다.
    widget.setAutoDefault(False)
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    if kind:
        widget.setProperty("kind", kind)
    if tip:
        widget.setToolTip(tip)
    if on_click is not None:
        # clicked가 넘기는 checked 값은 쓰지 않는다.
        widget.clicked.connect(lambda _=False: on_click())
    return widget


def icon_button(icon: str, name: str, on_click: Callable[[], object]) -> QPushButton:
    """글 대신 그림을 쓰는 단추. 이름은 도움말과 화면 읽기 프로그램에 쓰인다."""
    widget = button("", on_click, "quiet", name)
    widget.setIcon(QIcon(theme.pixmap(icon, theme.INK, 14)))
    widget.setAccessibleName(name)
    return widget


def row(*items: QWidget | int | None, spacing: int = 8) -> QHBoxLayout:
    """가로로 놓는다. None은 늘어나는 빈칸, 숫자는 고정 간격이다.

    여러 줄이 되거나 좁으면 줄어드는 글은 남는 폭을 쓴다.
    """
    layout = QHBoxLayout()
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(spacing)
    for item in items:
        if item is None:
            layout.addStretch(1)
        elif isinstance(item, int):
            layout.addSpacing(item)
        else:
            wraps = isinstance(item, QLabel) and item.wordWrap()
            layout.addWidget(item, 1 if wraps or isinstance(item, ElidedLabel) else 0)
    return layout


class Card(QFrame):
    """제목이 있는 흰 상자."""

    def __init__(self, title: str = "", *actions: QWidget) -> None:
        super().__init__()
        self.setProperty("role", "card")
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(16, 14, 16, 16)
        self.body.setSpacing(10)
        if title or actions:
            self.body.addLayout(row(label(title, "section"), None, *actions))


class Page(QWidget):
    """제목 줄과 내용이 있는 화면 하나. 창이 작으면 내용을 누르지 않고 스크롤한다."""

    def __init__(self, title: str, hint: str = "", *actions: QWidget) -> None:
        super().__init__()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 18, 0, 0)
        outer.setSpacing(14)
        head = QVBoxLayout()
        head.setContentsMargins(0, 0, 24, 0)
        head.setSpacing(2)
        head.addLayout(row(label(title, "title"), None, *actions))
        if hint:
            head.addWidget(label(hint, "muted", wrap=True))
        outer.addLayout(head)
        self.content = QWidget()
        self.layout_ = QVBoxLayout(self.content)
        self.layout_.setContentsMargins(0, 0, 24, 20)
        self.layout_.setSpacing(14)
        outer.addWidget(scrollable(self.content), 1)


class _WheelGuard(QObject):
    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Wheel and not watched.hasFocus():
            event.ignore()
            return True
        return False


def guard_wheel(root: QWidget) -> None:
    """화면을 스크롤하다가 지나가는 입력칸의 값이 바뀌지 않게 한다. 누른 칸만 휠로 바뀐다."""
    guard = _WheelGuard(root)
    for kind in (QComboBox, QAbstractSpinBox, QSlider):
        for child in root.findChildren(kind):
            child.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            child.installEventFilter(guard)


def scrollable(content: QWidget) -> QScrollArea:
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    area.setWidget(content)
    return area


class Badge(QLabel):
    def __init__(self) -> None:
        super().__init__()
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def show_text(self, text: str, color: str, background: str) -> None:
        self.setText(text)
        self.setStyleSheet(
            f"color: {color}; background: {background}; border-radius: 9px;"
            "padding: 2px 10px; font-size: 12px; font-weight: 700;"
        )

    def show_state(self, state: State) -> None:
        self.show_text(state.label, *BADGE_COLORS[state])


class ElidedLabel(QLabel):
    """좁으면 끝을 줄임표로 바꾸고, 마우스를 올리면 전체를 보여 준다."""

    def __init__(self, text: str = "", role: str = "") -> None:
        super().__init__()
        self._full = ""
        self.setMinimumWidth(40)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        if role:
            self.setProperty("role", role)
        self.setText(text)

    def setText(self, text: str) -> None:
        self._full = text
        self._elide()

    def text(self) -> str:
        return self._full

    def _elide(self) -> None:
        shown = QFontMetrics(self.font()).elidedText(
            self._full, Qt.TextElideMode.ElideRight, max(40, self.width())
        )
        super().setText(shown)
        self.setToolTip(self._full if shown != self._full else "")

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._elide()


class StageTrack(QWidget):
    """예약 단계를 한 줄로 보여 준다. 지나온 단계는 채우고 현재 단계는 강조한다."""

    def __init__(self) -> None:
        super().__init__()
        self._steps: Sequence[str] = ()
        self._current = -1
        self._passed: frozenset[int] = frozenset()
        self._ended = ""
        self.setMinimumHeight(46)

    def show_steps(
        self, steps: Sequence[str], current: int, passed: frozenset[int], ended: str = ""
    ) -> None:
        """ended는 실패나 중단으로 끝났을 때의 색."""
        self._steps, self._current, self._passed, self._ended = steps, current, passed, ended
        self.setAccessibleName(
            f"진행 단계 {steps[current]}" if 0 <= current < len(steps) else "시작 전"
        )
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(560, 46)

    def paintEvent(self, _) -> None:
        count = len(self._steps)
        if not count:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        width = self.width() / count
        y = 11.0
        centers = [QPointF(width * (i + 0.5), y) for i in range(count)]
        painter.setPen(QPen(QColor(theme.BOARD_LINE), 2))
        painter.drawLine(centers[0], centers[-1])
        font = painter.font()
        font.setPixelSize(12)
        for index, center in enumerate(centers):
            now = index == self._current
            accent = QColor(self._ended or theme.BOARD_ACCENT)
            if now:
                painter.setPen(QPen(accent, 2))
                painter.setBrush(accent)
                radius = 7.0
            elif index in self._passed:
                painter.setPen(QPen(QColor(theme.BOARD_MUTED), 2))
                painter.setBrush(QColor(theme.BOARD_MUTED))
                radius = 4.5
            else:
                painter.setPen(QPen(QColor(theme.BOARD_LINE), 2))
                painter.setBrush(QColor(theme.BOARD))
                radius = 4.5
            painter.drawEllipse(center, radius, radius)
            font.setBold(now)
            painter.setFont(font)
            painter.setPen(QColor(theme.BOARD_INK if now else theme.BOARD_MUTED))
            area = QRectF(width * index, 24, width, 20)
            painter.drawText(area, Qt.AlignmentFlag.AlignHCenter, self._steps[index])


class _EmptyText:
    """줄이 하나도 없으면 까닭이나 할 일을 대신 보여 준다."""

    empty_text = ""

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self.empty_text and not self.model().rowCount():
            painter = QPainter(self.viewport())
            painter.setPen(QColor(theme.MUTED))
            area = self.viewport().rect().adjusted(16, 12, -16, -12)
            flags = Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap
            painter.drawText(area, flags, self.empty_text)


class ListBox(_EmptyText, QListWidget):
    def __init__(self, name: str, empty: str) -> None:
        super().__init__()
        self.empty_text = empty
        self.setAccessibleName(name)
        self.setWordWrap(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # 폭이 바뀌면 줄바꿈도 다시 계산한다.
        self.setResizeMode(QListWidget.ResizeMode.Adjust)


class Table(_EmptyText, QTableWidget):
    """읽기 전용 표. 한 줄씩 고른다."""

    def __init__(self, name: str, headers: Sequence[str], stretch: int, empty: str = "") -> None:
        super().__init__(0, len(headers))
        self._stretch = stretch
        self._content: tuple = ()
        self._rows: tuple[int, int] | None = None
        self.empty_text = empty
        self.setAccessibleName(name)
        self.setHorizontalHeaderLabels(list(headers))
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(36)
        self.setShowGrid(False)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        # 칸은 화살표로 옮긴다. Tab까지 칸을 옮기면 키보드로는 표를 벗어날 수 없다.
        self.setTabKeyNavigation(False)
        header = self.horizontalHeader()
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header.setHighlightSections(False)
        self._fit_columns()

    def _fit_columns(self) -> None:
        header = self.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(self._stretch, QHeaderView.ResizeMode.Stretch)

    def fit_rows(self, least: int, most: int) -> None:
        """높이를 줄 수에 맞춘다. most보다 많으면 표 안에서 스크롤한다."""
        self._rows = least, most
        self._fit()

    def _fit(self) -> None:
        if self._rows is not None:
            least, most = self._rows
            lines = min(max(self.rowCount(), least), most)
            line = self.verticalHeader().defaultSectionSize()
            self.setFixedHeight(self.horizontalHeader().sizeHint().height() + lines * line)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        # 머리글의 높이는 모양을 입은 뒤에야 정해진다.
        self._fit()

    def fill(self, rows: Sequence[Sequence[str]], keys: Sequence[str] | None = None) -> None:
        """표를 새로 채운다. keys를 주면 고르고 있던 줄을 유지한다."""
        content = ([tuple(values) for values in rows], list(keys or ()))
        if content != self._content:
            self._content = content
            self._rebuild(rows, keys)
        self.itemSelectionChanged.emit()

    def _rebuild(self, rows: Sequence[Sequence[str]], keys: Sequence[str] | None) -> None:
        chosen = self.chosen_key()
        blocked = self.blockSignals(True)
        # 폭을 글에 맞추는 칸은 글이 하나 바뀔 때마다 모든 줄을 다시 잰다. 다 채운 뒤에 한 번만 잰다.
        self.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.setRowCount(len(rows))
        for r, values in enumerate(rows):
            for c, value in enumerate(values):
                item = QTableWidgetItem(value)
                if keys is not None and c == 0:
                    item.setData(Qt.ItemDataRole.UserRole, keys[r])
                self.setItem(r, c, item)
        self._fit_columns()
        self._fit()
        self.clearSelection()
        if keys is not None and chosen in keys:
            # 고른 줄을 다시 고르느라, 사용자가 넘겨 보던 자리에서 튀지 않게 한다.
            self.setAutoScroll(False)
            self.selectRow(keys.index(chosen))
            self.setAutoScroll(True)
        self.blockSignals(blocked)

    def chosen_key(self) -> str:
        rows = self.selectionModel().selectedRows() if self.selectionModel() else []
        item = self.item(rows[0].row(), 0) if rows else None
        return (item.data(Qt.ItemDataRole.UserRole) or "") if item else ""

    def choose(self, key: str) -> None:
        for r in range(self.rowCount()):
            if self.item(r, 0).data(Qt.ItemDataRole.UserRole) == key:
                self.selectRow(r)
                return

    def viewportEvent(self, event) -> bool:
        """칸이 좁아 잘린 글은 마우스를 올리면 모두 보여 준다."""
        if event.type() != QEvent.Type.ToolTip:
            return super().viewportEvent(event)
        item = self.itemAt(event.pos())
        if item is not None and (
            self.fontMetrics().horizontalAdvance(item.text()) > self.columnWidth(item.column()) - 22
        ):
            QToolTip.showText(event.globalPos(), item.text(), self)
        else:
            QToolTip.hideText()
        return True


class OrderedList(QWidget):
    """순서가 있는 목록. 위에 있을수록 먼저 고려하고, 끌어서 순서를 바꾼다."""

    changed = Signal()

    def __init__(
        self,
        name: str,
        source: QWidget,
        read: Callable[[], Any],
        show: Callable[[Any], str],
        *,
        ranked: bool = False,
    ) -> None:
        """source는 넣을 값을 고르는 칸이다. read는 그 값을 읽고, 넣을 수 없는 값이면 None을 준다.

        ranked면 줄마다 순위를 붙이고, 고른 줄을 다른 값으로 바꿀 수 있게 한다.
        """
        super().__init__()
        self._read, self._show, self._ranked = read, show, ranked
        self.view = QListWidget()
        self.view.setAccessibleName(name)
        self.view.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.view.model().rowsMoved.connect(self._renew)
        self.add_button = button("추가", self.add)
        self.replace_button = button("고른 항목 바꾸기", self.replace)
        self.replace_button.setVisible(ranked)
        self.replace_button.setEnabled(False)
        self.view.itemSelectionChanged.connect(
            lambda: self.replace_button.setEnabled(bool(self.view.selectedItems()))
        )
        if ranked:
            self.view.setMinimumHeight(150)
        else:
            self.view.setFixedHeight(104)
        if isinstance(source, QAbstractSpinBox):
            # 날짜·시각 입력칸은 자신의 returnPressed를 내지 않는다.
            source.lineEdit().returnPressed.connect(self.add)
        buttons = QVBoxLayout()
        buttons.setSpacing(4)
        buttons.addWidget(button("위로", lambda: self._move(-1), "quiet"))
        buttons.addWidget(button("아래로", lambda: self._move(1), "quiet"))
        buttons.addWidget(button("빼기", self._remove, "quiet"))
        buttons.addStretch(1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        if not ranked:
            layout.addWidget(label(name))
        top = QHBoxLayout()
        top.addWidget(source, 1)
        for choice in (self.add_button, self.replace_button):
            top.addWidget(choice, 0, Qt.AlignmentFlag.AlignBottom)
        layout.addLayout(top)
        bottom = QHBoxLayout()
        bottom.addWidget(self.view, 1)
        bottom.addLayout(buttons)
        layout.addLayout(bottom)

    @property
    def values(self) -> list:
        return [self.view.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.view.count())]

    @property
    def chosen(self) -> int:
        """고른 줄. 없으면 -1. 키보드로 목록에 들어오기만 한 줄은 고른 것이 아니다."""
        found = self.view.selectedIndexes()
        return found[0].row() if found else -1

    def set_values(self, values: Sequence) -> None:
        self.view.clear()
        for value in values:
            self._append(value)
        self._renew()

    def _append(self, value: Any) -> None:
        item = QListWidgetItem(self._show(value))
        item.setData(Qt.ItemDataRole.UserRole, value)
        self.view.addItem(item)

    def _renew(self) -> None:
        if self._ranked:
            for rank, value in enumerate(self.values):
                self.view.item(rank).setText(f"{rank + 1}순위   {self._show(value)}")
        self.changed.emit()

    def add(self) -> None:
        value = self._read()
        if value is not None and value not in self.values:
            self._append(value)
            self._renew()

    def replace(self) -> None:
        index, value = self.chosen, self._read()
        if index >= 0 and value is not None and value not in self.values:
            self.view.item(index).setData(Qt.ItemDataRole.UserRole, value)
            self._renew()

    def _remove(self) -> None:
        if (index := self.chosen) >= 0:
            self.view.takeItem(index)
            self._renew()

    def _move(self, step: int) -> None:
        index = self.chosen
        if index >= 0 and 0 <= index + step < self.view.count():
            # 줄을 뺐다 넣는 사이 옆줄이 잠깐 골라진다. 그것을 알리면 입력칸에 적던 값이 바뀐다.
            blocked = self.view.blockSignals(True)
            self.view.insertItem(index + step, self.view.takeItem(index))
            self.view.setCurrentRow(index + step)
            self.view.blockSignals(blocked)
            self._renew()


def open_at(window: QWidget, width: int, height: int) -> None:
    """창의 처음 크기. 작은 화면에서는 제목 줄과 맨 아래 단추까지 보이도록 줄인다."""
    room = window.screen().availableSize()
    window.resize(min(width, room.width() - 40), min(height, room.height() - 60))


def date_edit(day: dt.date) -> QDateEdit:
    edit = QDateEdit(to_qdate(day))
    edit.setCalendarPopup(True)
    edit.setDisplayFormat("yyyy년 M월 d일 (ddd)")
    return edit


def confirm(parent: QWidget, title: str, text: str, yes: str, *, danger: bool = False) -> bool:
    box = QMessageBox(parent)
    box.setWindowTitle(title)
    box.setText(text)
    accept = box.addButton(yes, QMessageBox.ButtonRole.AcceptRole)
    accept.setProperty("kind", "danger" if danger else "primary")
    cancel = box.addButton("취소", QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(cancel if danger else accept)
    box.exec()
    return box.clickedButton() is accept
