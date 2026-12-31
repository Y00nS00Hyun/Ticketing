"""여러 화면에서 함께 쓰는 부품."""

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLineEdit, QVBoxLayout, QWidget

from tests.gui.desk import rows
from ticket_assistant.gui.widgets import ElidedLabel, Table, button, open_at, row


class Measured(Table):
    """칸의 폭을 몇 번 재는지 세는 표."""

    count = 0

    def sizeHintForColumn(self, column: int) -> int:
        self.count += 1
        return super().sizeHintForColumn(column)


@pytest.fixture
def table(qtbot) -> Measured:
    result = Measured("시험", ["이름", "상태", "설명"], stretch=2)
    qtbot.addWidget(result)
    result.resize(600, 300)
    result.show()
    return result


def lines(count: int, status: str = "매진") -> tuple[list[list[str]], list[str]]:
    keys = [str(n) for n in range(count)]
    return [[f"{n}번", status, "설명"] for n in keys], keys


def test_long_table_is_not_measured_for_every_cell(table):
    """글이 하나 바뀔 때마다 모든 줄의 폭을 다시 재면, 줄이 많은 표를 채우는 동안 화면이 몇 초씩 멈춘다."""
    for status in ("매진", "예약 가능"):
        table.count = 0
        table.fill(*lines(300, status))
        assert rows(table)[299] == ["299번", status, "설명"]
        assert table.count < 30
    assert table.columnWidth(0) >= table.sizeHintForColumn(0), "폭이 글에 맞지 않는다"


def test_refilled_table_stays_where_the_user_looks(table):
    cells, keys = lines(100)
    table.fill(cells, keys)
    table.choose("0")
    bar = table.verticalScrollBar()
    bar.setValue(bar.maximum())
    table.fill([["새 줄", "예약 가능", "설명"], *cells], ["새 줄", *keys])
    assert table.chosen_key() == "0"
    assert bar.value() > bar.maximum() - 100, "보던 자리에서 고른 줄로 튀었다"


def test_tab_leaves_the_table(qtbot):
    """Tab이 칸을 옮기면 키보드로는 표를 벗어날 수 없다."""
    page, table, after = QWidget(), Table("시험", ["이름", "상태", "설명"], stretch=2), QLineEdit()
    qtbot.addWidget(page)
    layout = QVBoxLayout(page)
    layout.addWidget(table)
    layout.addWidget(after)
    table.fill(*lines(5))
    page.show()
    page.activateWindow()
    table.setFocus()
    qtbot.waitUntil(table.hasFocus)
    QTest.keyClick(table, Qt.Key.Key_Tab)
    assert after.hasFocus()


def test_button_beside_a_shortened_text_is_not_stretched(qtbot):
    page, press = QWidget(), button("자료 폴더 열기")
    qtbot.addWidget(page)
    page.setLayout(row(ElidedLabel("C:/아주/긴/폴더/경로" * 9), press))
    page.resize(900, 60)
    page.show()
    assert press.width() == press.sizeHint().width()


def test_first_size_of_a_window_fits_the_screen(qtbot):
    window = QWidget()
    qtbot.addWidget(window)
    open_at(window, 300, 200)
    assert (window.width(), window.height()) == (300, 200)
    open_at(window, 9000, 9000)
    room = window.screen().availableSize()
    assert room.width() - 60 < window.width() < room.width()
    assert room.height() - 80 < window.height() < room.height(), "제목 줄이 들어갈 자리가 없다"
