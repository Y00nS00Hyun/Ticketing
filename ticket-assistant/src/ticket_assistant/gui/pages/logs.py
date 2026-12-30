"""실행 로그."""

from __future__ import annotations

import logging

from PySide6.QtCore import QTimer, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import QApplication, QCheckBox, QComboBox, QLineEdit, QPlainTextEdit

from ticket_assistant.gui import theme
from ticket_assistant.gui.context import AppContext
from ticket_assistant.gui.log_feed import MAX_LINES, LogFeed
from ticket_assistant.gui.widgets import Card, Page, button, label, row

LEVELS = (("모두", logging.INFO), ("주의부터", logging.WARNING), ("오류만", logging.ERROR))


class LogsPage(Page):
    def __init__(self, context: AppContext, feed: LogFeed) -> None:
        super().__init__(
            "실행 로그",
            "상태 변화와 오류를 기록합니다. 비밀번호, 토큰, 전화번호, 카드 번호는 가린 뒤 남깁니다.",
            button("로그 폴더 열기", lambda: self._open_folder(context)),
            button("보이는 내용 복사", self._copy),
        )
        self._feed = feed
        self._lines: list[tuple[int, str]] = []
        self.level = QComboBox()
        self.level.setAccessibleName("로그 수준")
        for name, value in LEVELS:
            self.level.addItem(name, value)
        self.search = QLineEdit()
        self.search.setPlaceholderText("찾을 글")
        self.search.setMinimumWidth(240)
        self.search.setClearButtonEnabled(True)
        self.follow = QCheckBox("새 기록 따라가기")
        self.follow.setChecked(True)
        self.view = QPlainTextEdit()
        self.view.setReadOnly(True)
        self.view.setMaximumBlockCount(MAX_LINES)
        self.view.setAccessibleName("실행 로그")
        self.level.currentIndexChanged.connect(self._rebuild)
        self.search.textChanged.connect(self._rebuild)
        card = Card()
        card.body.addLayout(
            row(label("보기"), self.level, self.search, None, self.follow, spacing=10)
        )
        card.body.addWidget(self.view, 1)
        self.layout_.addWidget(card, 1)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.collect)
        self._timer.start(250)

    def collect(self) -> None:
        lines = self._feed.take()
        if lines:
            self._lines = (self._lines + lines)[-MAX_LINES:]
            self._append([line for line in lines if self._shown(line)])

    def _shown(self, line: tuple[int, str]) -> bool:
        level, text = line
        return level >= self.level.currentData() and self.search.text().lower() in text.lower()

    def _rebuild(self) -> None:
        self.view.clear()
        self._append([line for line in self._lines if self._shown(line)])

    def _append(self, lines: list[tuple[int, str]]) -> None:
        if not lines:
            return
        cursor = QTextCursor(self.view.document())
        cursor.movePosition(QTextCursor.MoveOperation.End)
        # 묶지 않으면 한 줄마다 글 배치를 다시 계산해서, 기록이 몰릴 때 화면이 버벅인다.
        cursor.beginEditBlock()
        for level, text in lines:
            style = QTextCharFormat()
            color = theme.INK
            if level >= logging.ERROR:
                color = theme.DANGER
            elif level >= logging.WARNING:
                color = theme.ATTENTION
            style.setForeground(QColor(color))
            prefix = "\n" if self.view.document().characterCount() > 1 else ""
            cursor.insertText(prefix + text, style)
        cursor.endEditBlock()
        if self.follow.isChecked():
            bar = self.view.verticalScrollBar()
            bar.setValue(bar.maximum())

    def _copy(self) -> None:
        QApplication.clipboard().setText(self.view.toPlainText())

    @staticmethod
    def _open_folder(context: AppContext) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(context.paths.logs)))
