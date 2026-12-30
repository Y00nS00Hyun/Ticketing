"""좌석 선호: 추천 점수를 매기는 기준."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QGridLayout,
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QSlider,
    QSpinBox,
    QVBoxLayout,
)

from ticket_assistant.gui import theme
from ticket_assistant.gui.context import AppContext
from ticket_assistant.gui.target_box import SeatTargetBox
from ticket_assistant.gui.text import color_name
from ticket_assistant.gui.widgets import Card, Page, button, label, row
from ticket_assistant.models import SeatPreferences, StageSide
from ticket_assistant.vision import SeatStatus
from ticket_assistant.vision.seat_detector import SAME_COLOR, ColorGroup, color_distance

WEIGHTS = {
    "weight_stage": ("무대와 가까움", "무대까지의 거리가 짧을수록 높은 점수"),
    "weight_center": ("중앙", "무대 가운데에서 덜 벗어날수록 높은 점수"),
    "weight_aisle": ("통로 옆", "줄의 끝자리에 가까울수록 높은 점수"),
    "weight_grade": ("선호 등급", "아래에서 정한 등급 색 순서를 따름"),
    "weight_area": ("선호 구역", "배치도에 그린 구역 안이면 높은 점수"),
}


class PreferencesPage(Page):
    def __init__(self, context: AppContext) -> None:
        super().__init__(
            "좌석 선호",
            "여기서 정한 기준으로 배치도의 추천 순서가 바뀝니다. 0으로 두면 그 기준은 쓰지 않습니다.",
        )
        self._context = context
        self._colors: tuple[ColorGroup, ...] = ()
        self._loading = False

        self.target = SeatTargetBox(context)
        self.target.setMinimumWidth(320)
        self.layout_.addLayout(row(label("적용할 예약"), self.target, None))

        self.sliders: dict[str, QSlider] = {}
        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(12)
        grid.setColumnStretch(1, 1)
        for r, (name, (title, hint)) in enumerate(WEIGHTS.items()):
            slider = QSlider(Qt.Orientation.Horizontal)
            slider.setRange(0, 100)
            slider.setPageStep(10)
            slider.setMinimumWidth(220)
            slider.setAccessibleName(title)
            number = label("0")
            number.setMinimumWidth(28)
            number.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            slider.valueChanged.connect(lambda value, number=number: number.setText(str(value)))
            slider.valueChanged.connect(self._schedule)
            self.sliders[name] = slider
            texts = QVBoxLayout()
            texts.setSpacing(0)
            texts.addWidget(label(title))
            texts.addWidget(label(hint, "muted"))
            grid.addLayout(texts, r, 0)
            grid.addWidget(slider, r, 1)
            grid.addWidget(number, r, 2)
        weights = Card("무엇이 중요한가요")
        weights.body.addLayout(grid)
        weights.body.addStretch(1)

        self.party = QSpinBox()
        self.party.setRange(1, 10)
        self.party.setSuffix("명")
        self.adjacent = QCheckBox("나란히 붙은 자리만 추천")
        self.side = QComboBox()
        for side in StageSide:
            self.side.addItem(side.label, side)
        self.count = QSpinBox()
        self.count.setRange(1, 20)
        self.count.setSuffix("곳")
        seats = Card("자리")
        seats.body.addLayout(row(label("인원"), self.party, None))
        seats.body.addWidget(self.adjacent)
        seats.body.addLayout(row(label("무대 방향"), self.side, None))
        seats.body.addLayout(row(label("추천 개수"), self.count, None))
        self._area_note = label("", "muted", wrap=True)
        self._area_clear = button("선호 구역 지우기", self._clear_area)
        seats.body.addWidget(self._area_note)
        seats.body.addLayout(row(self._area_clear, None))
        seats.body.addStretch(1)
        self.party.valueChanged.connect(self._schedule)
        self.adjacent.toggled.connect(self._schedule)
        self.side.currentIndexChanged.connect(self._schedule)
        self.count.valueChanged.connect(self._schedule)

        self.grades = QListWidget()
        self.grades.setAccessibleName("등급 색 우선순위")
        self.grades.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.grades.setFixedHeight(150)
        self.grades.model().rowsMoved.connect(self._schedule)
        self.grades.itemChanged.connect(self._schedule)
        grades = Card(
            "선호 등급",
            button("위로", lambda: self._move(-1), "quiet"),
            button("아래로", lambda: self._move(1), "quiet"),
        )
        self._grades_note = label("", "muted", wrap=True)
        grades.body.addWidget(self._grades_note)
        grades.body.addWidget(self.grades)

        right = QVBoxLayout()
        right.setSpacing(14)
        right.addWidget(seats)
        right.addWidget(grades)
        body = QHBoxLayout()
        body.setSpacing(14)
        body.addWidget(weights, 3)
        body.addLayout(right, 2)
        self.layout_.addLayout(body)
        self.layout_.addStretch(1)

        self._later = QTimer(self)
        self._later.setSingleShot(True)
        self._later.setInterval(200)
        self._later.timeout.connect(self._save)
        context.seat_target_leaving.connect(self.flush)
        context.seat_target_changed.connect(self.refresh)
        self.refresh()

    def show_colors(self, colors: tuple[ColorGroup, ...]) -> None:
        """마지막으로 분석한 배치도의 좌석 색을 등급 후보로 쓴다."""
        self._colors = tuple(c for c in colors if c.status is SeatStatus.AVAILABLE)
        self._fill_grades(self._context.seat_preferences()[0])

    def refresh(self) -> None:
        # 저장하기 전의 변경이 있으면 덮어쓰지 않는다.
        if self._later.isActive():
            return
        preferences, party = self._context.seat_preferences()
        self._loading = True
        for name, slider in self.sliders.items():
            slider.setValue(getattr(preferences, name))
        self.party.setValue(party)
        self.adjacent.setChecked(preferences.require_adjacent)
        self.side.setCurrentIndex(self.side.findData(preferences.stage_side))
        self.count.setValue(preferences.max_candidates)
        self._loading = False
        area = preferences.preferred_area is not None
        self._area_clear.setEnabled(area)
        self._area_note.setText(
            "선호 구역을 그려 두었습니다."
            if area
            else "선호 구역은 '좌석 배치도' 화면에서 그릴 수 있습니다."
        )
        self._fill_grades(preferences)

    def _fill_grades(self, preferences: SeatPreferences) -> None:
        chosen = list(preferences.grade_priority)
        others = [
            group.color
            for group in self._colors
            if not any(color_distance(group.color, c) < SAME_COLOR for c in chosen)
        ]
        counts = {group.color: group.count for group in self._colors}
        self._loading = True
        self.grades.clear()
        for color in (*chosen, *others):
            count = next(
                (n for c, n in counts.items() if color_distance(c, color) < SAME_COLOR), None
            )
            text = color_name(color) if count is None else f"{color_name(color)}  ({count:,}석)"
            item = QListWidgetItem(theme.swatch(color), text)
            item.setData(Qt.ItemDataRole.UserRole, color)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                Qt.CheckState.Checked if color in chosen else Qt.CheckState.Unchecked
            )
            self.grades.addItem(item)
        self._loading = False
        self._grades_note.setText(
            "좋아하는 등급의 색을 고르고 순서를 정하세요. 위에 있을수록 먼저 추천합니다."
            if self.grades.count()
            else "배치도를 분석하면 등급별 색이 여기에 나옵니다."
        )

    def _move(self, step: int) -> None:
        index = self.grades.currentRow()
        if index >= 0 and 0 <= index + step < self.grades.count():
            self.grades.insertItem(index + step, self.grades.takeItem(index))
            self.grades.setCurrentRow(index + step)
            self._schedule()

    def _schedule(self) -> None:
        if not self._loading:
            self._later.start()

    def flush(self) -> None:
        """잠시 모아 둔 변경이 있으면 바로 저장한다."""
        if self._later.isActive():
            self._later.stop()
            self._save()

    def _current(self) -> SeatPreferences:
        items = [self.grades.item(i) for i in range(self.grades.count())]
        priority = tuple(
            item.data(Qt.ItemDataRole.UserRole)
            for item in items
            if item.checkState() is Qt.CheckState.Checked
        )
        previous, _ = self._context.seat_preferences()
        return SeatPreferences(
            stage_side=self.side.currentData(),
            grade_priority=priority,
            preferred_area=previous.preferred_area,
            require_adjacent=self.adjacent.isChecked(),
            max_candidates=self.count.value(),
            **{name: slider.value() for name, slider in self.sliders.items()},
        )

    def _save(self) -> None:
        self._context.save_seat_preferences(self._current(), self.party.value())

    def _clear_area(self) -> None:
        preferences = self._current().model_copy(update={"preferred_area": None})
        self._context.save_seat_preferences(preferences, self.party.value())
