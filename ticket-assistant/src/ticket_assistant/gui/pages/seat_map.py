"""좌석 배치도: 사용자가 준 그림에서 좌석을 찾고 추천을 표시한다."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QImage, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QListWidgetItem,
    QProgressBar,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ticket_assistant.gui import theme
from ticket_assistant.gui.analysis import AnalysisResult, SeatAnalyzer
from ticket_assistant.gui.context import AppContext
from ticket_assistant.gui.seat_view import SeatMapView, from_qimage, rank_color
from ticket_assistant.gui.target_box import SeatTargetBox
from ticket_assistant.gui.text import color_name
from ticket_assistant.gui.widgets import (
    Card,
    ListBox,
    Page,
    button,
    guard_wheel,
    icon_button,
    label,
    row,
    scrollable,
)
from ticket_assistant.models import NormalizedRect, SeatPreferences, StageSide
from ticket_assistant.vision import SeatStatus
from ticket_assistant.vision.seat_detector import SAME_COLOR, color_distance

FILE_FILTER = "이미지 (*.png *.jpg *.jpeg *.webp *.bmp *.tif *.tiff)"


class SeatMapPage(Page):
    def __init__(self, context: AppContext) -> None:
        self.open_button = button("파일 열기", self._open_file, "primary")
        self.paste_button = button("붙여넣기", self.paste, tip="Ctrl+V")
        self.save_button = button("표시한 그림 저장", self._save)
        super().__init__(
            "좌석 배치도",
            "배치도 그림에서 좌석을 찾아 조건에 맞는 자리를 표시합니다. 실제 좌석은 브라우저에서 직접 선택해 주세요.",
            self.open_button,
            self.paste_button,
            self.save_button,
        )
        self._context = context
        self._statuses: dict[str, SeatStatus] = {}
        self.result: AnalysisResult | None = None
        self.analyzer = SeatAnalyzer(self)
        self.analyzer.finished.connect(self._show)
        self.analyzer.failed.connect(self._show_failure)
        self.analyzer.busy_changed.connect(self._show_busy)

        self.view = SeatMapView()
        self.view.area_drawn.connect(self._area_drawn)
        self.view.image_dropped.connect(self._dropped)
        self._busy = QProgressBar()
        self._busy.setRange(0, 0)
        self._busy.setTextVisible(False)
        keep = self._busy.sizePolicy()
        keep.setRetainSizeWhenHidden(True)
        self._busy.setSizePolicy(keep)
        self._busy.hide()
        self.area_button = button("선호 구역 그리기")
        self.area_button.setCheckable(True)
        self.area_button.toggled.connect(self.view.draw_area)
        self._area_clear = button("구역 지우기", self._clear_area, "quiet")
        self._all_seats = QCheckBox("찾은 좌석 모두 표시")
        self._all_seats.toggled.connect(self.view.show_all_seats)
        map_card = Card()
        map_card.body.addWidget(self.view, 1)
        map_card.body.addWidget(self._busy)
        map_card.body.addLayout(
            row(
                self.area_button,
                self._area_clear,
                None,
                icon_button("minus", "축소", lambda: self.view.zoom(1 / 1.25)),
                icon_button("plus", "확대", lambda: self.view.zoom(1.25)),
                button("맞춤", self.view.fit, "quiet", "그림 전체가 보이게 맞춥니다."),
                spacing=4,
            )
        )

        # 오른쪽: 조건과 결과
        self.target = SeatTargetBox(context)
        self.party = QSpinBox()
        self.party.setRange(1, 10)
        self.party.setSuffix("명")
        self.party.setAccessibleName("인원")
        self.side = QComboBox()
        self.side.setAccessibleName("무대 방향")
        for side in StageSide:
            self.side.addItem(side.label, side)
        self.party.valueChanged.connect(self._quick_change)
        self.side.currentIndexChanged.connect(self._quick_change)
        options = Card("조건")
        options.body.addWidget(self.target)
        options.body.addLayout(row(label("인원"), self.party, 8, label("무대"), self.side, None))
        options.body.addLayout(
            row(button("좌석 선호 자세히", lambda: context.go_to.emit("preferences")), None)
        )
        self._summary = label("", "muted", wrap=True)
        self._summary.hide()
        self.choices = ListBox("추천 좌석", "배치도를 넣으면 추천 좌석이 나옵니다.")
        self.choices.setMinimumHeight(170)
        self.choices.currentRowChanged.connect(self._focus)
        found = Card("추천 좌석")
        found.body.addWidget(self._summary)
        found.body.addWidget(self.choices, 1)
        self._colors = QVBoxLayout()
        self._colors.setSpacing(6)
        color_card = Card("좌석 색상")
        color_card.body.addWidget(
            label(
                "색의 뜻이 다르면 고쳐 주세요. 회색 계열은 예매 불가로 봅니다.", "muted", wrap=True
            )
        )
        color_card.body.addWidget(self._all_seats)
        color_card.body.addLayout(self._colors)
        side_content = QWidget()
        side_layout = QVBoxLayout(side_content)
        side_layout.setContentsMargins(0, 0, 4, 0)
        side_layout.setSpacing(12)
        side_layout.addWidget(options)
        side_layout.addWidget(found, 1)
        side_layout.addWidget(color_card)
        side_area = scrollable(side_content)
        side_area.setFixedWidth(330)

        body = QHBoxLayout()
        body.setSpacing(14)
        body.addWidget(map_card, 1)
        body.addWidget(side_area)
        self.layout_.addLayout(body, 1)

        # 숫자를 연달아 바꿀 때마다 다시 계산하지 않도록 잠시 모은다.
        self._later = QTimer(self)
        self._later.setSingleShot(True)
        self._later.setInterval(150)
        self._later.timeout.connect(self._analyse_again)
        shortcut = QShortcut(QKeySequence.StandardKey.Paste, self)
        shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        shortcut.activated.connect(self.paste)
        context.seat_target_changed.connect(self._preferences_changed)
        self._preferences_changed()
        self._update_buttons()

    # 그림 열기 ----------------------------------------------------------------

    def _open_file(self) -> None:
        name, _ = QFileDialog.getOpenFileName(self, "배치도 그림 열기", "", FILE_FILTER)
        if name:
            self.load(Path(name))

    def paste(self) -> None:
        data = QApplication.clipboard().mimeData()
        if data is not None and data.hasImage():
            self.load(from_qimage(QApplication.clipboard().image()))
        elif data is not None and data.hasUrls() and data.urls()[0].isLocalFile():
            self.load(Path(data.urls()[0].toLocalFile()))
        else:
            self._context.notice.emit(
                "attention", "클립보드에 그림이 없습니다. Win+Shift+S로 배치도를 잘라 내 주세요."
            )

    def _dropped(self, source: str | QImage) -> None:
        self.load(Path(source) if isinstance(source, str) else from_qimage(source))

    def load(self, source) -> None:
        """파일 경로나 BGR 배열을 새로 분석한다."""
        self._statuses = {}
        preferences, party = self._context.seat_preferences()
        self.analyzer.analyse(source, self._statuses, preferences, party)

    def _analyse_again(self) -> None:
        preferences, party = self._context.seat_preferences()
        self.analyzer.analyse(None, self._statuses, preferences, party)

    # 조건 --------------------------------------------------------------------

    def _preferences_changed(self) -> None:
        preferences, party = self._context.seat_preferences()
        for widget in (self.party, self.side):
            widget.blockSignals(True)
        self.party.setValue(party)
        self.side.setCurrentIndex(self.side.findData(preferences.stage_side))
        for widget in (self.party, self.side):
            widget.blockSignals(False)
        self.view.show_area(preferences.preferred_area if self.result else None)
        self._area_clear.setEnabled(preferences.preferred_area is not None)
        if self.result is not None:
            self._later.start()

    def _save_preferences(self, **changes) -> None:
        preferences, _ = self._context.seat_preferences()
        self._context.save_seat_preferences(
            SeatPreferences(**(preferences.model_dump() | changes)), self.party.value()
        )

    def _quick_change(self) -> None:
        self._save_preferences(stage_side=self.side.currentData())

    def _area_drawn(self, area: NormalizedRect) -> None:
        self.area_button.setChecked(False)
        self._save_preferences(preferred_area=area)

    def _clear_area(self) -> None:
        self._save_preferences(preferred_area=None)

    # 결과 --------------------------------------------------------------------

    def _show_busy(self, busy: bool) -> None:
        self._busy.setVisible(busy)

    def _show_failure(self, message: str) -> None:
        self._context.notice.emit("danger", message)

    def _update_buttons(self) -> None:
        ready = self.result is not None
        for widget in (self.save_button, self.area_button, self._all_seats):
            widget.setEnabled(ready)

    def _show(self, result: AnalysisResult) -> None:
        self.result = result
        if result.fresh_image:
            self.view.show_image(result.image)
        preferences, party = self._context.seat_preferences()
        self.view.show_area(preferences.preferred_area)
        self.view.show_result(result.seat_map, result.choices)
        self._summary.setText(self._describe(result, party))
        self._summary.show()
        self.choices.empty_text = "조건에 맞는 자리가 없습니다."
        self.choices.blockSignals(True)
        self.choices.clear()
        for index, choice in enumerate(result.choices):
            item = QListWidgetItem(
                f"{index + 1}. {choice.label}  ({choice.score:.0f}점)\n{choice.explanation}"
            )
            item.setIcon(theme.swatch(rank_color(index).name()))
            self.choices.addItem(item)
        self.choices.blockSignals(False)
        self._show_colors(result)
        self._update_buttons()

    @staticmethod
    def _describe(result: AnalysisResult, party: int) -> str:
        total, free = len(result.seat_map.seats), len(result.seat_map.available)
        if not total:
            return "좌석을 찾지 못했습니다. 좌석이 또렷하게 보이도록 배치도만 크게 잘라서 다시 넣어 주세요."
        text = f"좌석 {total:,}개를 찾았고 {free:,}개가 예매 가능해 보입니다."
        if result.seat_map.stage is None:
            text += " 무대를 찾지 못했습니다. 무대 방향이 맞는지 확인해 주세요."
        if not result.choices:
            return f"{text} {party}명이 나란히 앉을 자리는 없습니다."
        return f"{text} 구역은 왼쪽부터, 줄은 무대부터 센 번호입니다."

    def _show_colors(self, result: AnalysisResult) -> None:
        while (item := self._colors.takeAt(0)) is not None:
            if widget := item.widget():
                widget.hide()
                widget.deleteLater()
        for group in result.seat_map.colors[:12]:
            chip = QFrame()
            chip.setFixedSize(18, 18)
            chip.setStyleSheet(
                f"background: {group.color}; border: 1px solid {theme.LINE}; border-radius: 4px;"
            )
            box = QComboBox()
            name = color_name(group.color)
            box.setAccessibleName(f"{name} 좌석의 뜻")
            for status in SeatStatus:
                box.addItem(status.label, status)
            box.setCurrentIndex(box.findData(group.status))
            box.currentIndexChanged.connect(
                lambda _, color=group.color, box=box: self._override(
                    color, SeatStatus(box.currentData())
                )
            )
            line = QWidget()
            line.setLayout(row(chip, label(f"{name} {group.count:,}석"), None, box))
            guard_wheel(line)
            self._colors.addWidget(line)

    def _override(self, color: str, status: SeatStatus) -> None:
        # 다시 분석하면 대표색이 조금 달라질 수 있어 비슷한 색은 같은 것으로 본다.
        self._statuses = {
            old: value
            for old, value in self._statuses.items()
            if color_distance(old, color) >= SAME_COLOR
        } | {color: status}
        self._analyse_again()

    def _focus(self, index: int) -> None:
        if self.result is not None:
            self.view.show_result(self.result.seat_map, self.result.choices, index)

    def _save(self) -> None:
        name, _ = QFileDialog.getSaveFileName(
            self, "표시한 그림 저장", "추천 좌석.png", "PNG (*.png)"
        )
        if name and not self.view.rendered().save(name):
            self._context.notice.emit("danger", "그림을 저장하지 못했습니다.")
