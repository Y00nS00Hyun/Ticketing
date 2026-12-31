"""배치도 그림과 추천 좌석 표시."""

from __future__ import annotations

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsItem,
    QGraphicsPixmapItem,
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsView,
    QToolTip,
)

from ticket_assistant.gui import theme
from ticket_assistant.models import NormalizedRect
from ticket_assistant.vision import Recommendation, Seat, SeatMap, SeatStatus

_INTRO = (
    "배치도 그림을 여기에 끌어다 놓으세요.\n\n"
    "화면에서 바로 가져오려면 Win+Shift+S로 배치도를 잘라 낸 뒤 Ctrl+V를 누르세요."
)
RANK_COLORS = ("#C2185B", "#1565C0", "#6A1B9A", "#00695C", "#5D4037")


def rank_color(index: int) -> QColor:
    return QColor(RANK_COLORS[index % len(RANK_COLORS)])


def to_qimage(image: np.ndarray) -> QImage:
    height, width = image.shape[:2]
    data = np.ascontiguousarray(image)
    # copy()로 numpy 메모리와의 연결을 끊는다.
    return QImage(data.data, width, height, 3 * width, QImage.Format.Format_BGR888).copy()


def from_qimage(image: QImage) -> np.ndarray:
    """클립보드 그림을 분석용 배열로 바꾼다. 투명한 곳은 흰색이 된다."""
    if image.hasAlphaChannel():
        flat = QImage(image.size(), QImage.Format.Format_RGB32)
        flat.fill(Qt.GlobalColor.white)
        painter = QPainter(flat)
        painter.drawImage(QRectF(flat.rect()), image, QRectF(image.rect()))
        painter.end()
        image = flat
    image = image.convertToFormat(QImage.Format.Format_BGR888)
    height, width = image.height(), image.width()
    lines = np.frombuffer(image.constBits(), np.uint8).reshape(height, image.bytesPerLine())
    return lines[:, : width * 3].reshape(height, width, 3).copy()


class _Overlay(QGraphicsItem):
    """좌석 표시를 한 번에 그린다. 좌석이 수천 개여도 항목은 하나다."""

    def __init__(self) -> None:
        super().__init__()
        self._map = SeatMap(0, 0)
        self._choices: tuple[Recommendation, ...] = ()
        self._focus = -1
        self.show_all = False

    def show(self, seat_map: SeatMap, choices: tuple[Recommendation, ...], focus: int) -> None:
        self.prepareGeometryChange()
        self._map, self._choices, self._focus = seat_map, choices, focus
        self.update()

    def boundingRect(self) -> QRectF:
        return QRectF(0, 0, self._map.width, self._map.height)

    @staticmethod
    def _box(seat: Seat, margin: float = 0.0) -> QRectF:
        width, height = seat.width + 2 * margin, seat.height + 2 * margin
        return QRectF(seat.x - width / 2, seat.y - height / 2, width, height)

    def paint(self, painter: QPainter, option, widget=None) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if self._map.stage is not None:
            pen = QPen(QColor(theme.BOARD_ACCENT), 2, Qt.PenStyle.DashLine)
            pen.setCosmetic(True)
            painter.setPen(pen)
            painter.drawRect(QRectF(*self._map.stage))
        if self.show_all:
            for status, color in (
                (SeatStatus.AVAILABLE, theme.PRIMARY),
                (SeatStatus.UNAVAILABLE, "#8D9893"),
            ):
                pen = QPen(QColor(color), 1)
                pen.setCosmetic(True)
                painter.setPen(pen)
                painter.drawRects([self._box(s) for s in self._map.seats if s.status is status])
        # 1순위가 맨 위에 보이도록 뒤에서부터 그린다.
        for index in reversed(range(len(self._choices))):
            self._draw_choice(painter, index)

    def _draw_choice(self, painter: QPainter, index: int) -> None:
        choice, color = self._choices[index], rank_color(index)
        focused = index == self._focus
        size = max(choice.seats[0].width, choice.seats[0].height)
        margin = size * 0.18
        pen = QPen(color, size * (0.26 if focused else 0.16))
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for seat in choice.seats:
            painter.drawRoundedRect(self._box(seat, margin), size * 0.2, size * 0.2)
        # 좌석 색을 가리지 않도록 순위는 첫 좌석의 왼쪽 위에 붙인다.
        first = self._box(choice.seats[0], margin)
        radius = size * (0.62 if focused else 0.5)
        center = QPointF(first.left(), first.top())
        painter.setPen(QPen(QColor(theme.SURFACE), size * 0.08))
        painter.setBrush(color)
        painter.drawEllipse(center, radius, radius)
        font = QFont(theme.NUMBER_FAMILIES)
        font.setPixelSize(max(1, round(radius * 1.3)))
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QColor(theme.SURFACE))
        area = QRectF(center.x() - radius, center.y() - radius, 2 * radius, 2 * radius)
        painter.drawText(area, Qt.AlignmentFlag.AlignCenter, str(index + 1))


class SeatMapView(QGraphicsView):
    area_drawn = Signal(object)
    """사용자가 그린 선호 구역(NormalizedRect)"""
    image_dropped = Signal(object)
    """끌어다 놓은 파일 경로(str) 또는 그림(QImage)"""

    def __init__(self) -> None:
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setBackgroundBrush(QColor("#E3E8E5"))
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setAcceptDrops(True)
        self.setMouseTracking(True)
        self.setAccessibleName("좌석 배치도")
        self._pixmap = QGraphicsPixmapItem()
        self._pixmap.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
        self._overlay = _Overlay()
        self._area = QGraphicsRectItem()
        pen = QPen(QColor(theme.PRIMARY), 2, Qt.PenStyle.DashLine)
        pen.setCosmetic(True)
        self._area.setPen(pen)
        self._area.setBrush(QColor(15, 107, 87, 28))
        for item in (self._pixmap, self._area, self._overlay):
            self.scene().addItem(item)
        self._map = SeatMap(0, 0)
        self._drawing = False
        self._corner: QPointF | None = None
        self._fitted = True

    # 그림 -------------------------------------------------------------------

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self._pixmap.pixmap().isNull():
            painter = QPainter(self.viewport())
            painter.setPen(QColor(theme.MUTED))
            flags = Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap
            painter.drawText(self.viewport().rect(), flags, _INTRO)

    def show_image(self, image: np.ndarray) -> None:
        self._pixmap.setPixmap(QPixmap.fromImage(to_qimage(image)))
        self.scene().setSceneRect(self._pixmap.boundingRect())
        self.fit()

    def show_result(
        self, seat_map: SeatMap, choices: tuple[Recommendation, ...], focus: int = -1
    ) -> None:
        self._map = seat_map
        self._overlay.show(seat_map, choices, focus)

    def show_all_seats(self, shown: bool) -> None:
        self._overlay.show_all = shown
        self._overlay.update()

    def show_area(self, area: NormalizedRect | None) -> None:
        self._area.setVisible(area is not None)
        if area is not None:
            full = self.scene().sceneRect()
            self._area.setRect(
                QRectF(
                    QPointF(area.left * full.width(), area.top * full.height()),
                    QPointF(area.right * full.width(), area.bottom * full.height()),
                )
            )

    def fit(self) -> None:
        self._fitted = True
        self.fitInView(self.scene().sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)

    def zoom(self, factor: float) -> None:
        scale = self.transform().m11() * factor
        if 0.05 < scale < 40:
            self._fitted = False
            self.scale(factor, factor)

    def rendered(self) -> QImage:
        """표시까지 포함한 원래 크기의 그림."""
        area = self.scene().sceneRect()
        image = QImage(area.size().toSize(), QImage.Format.Format_RGB32)
        image.fill(Qt.GlobalColor.white)
        painter = QPainter(image)
        self.scene().render(painter, QRectF(image.rect()), area)
        painter.end()
        return image

    # 선호 구역 ----------------------------------------------------------------

    def draw_area(self, active: bool) -> None:
        self._drawing = active
        self._corner = None
        mode = QGraphicsView.DragMode
        self.setDragMode(mode.NoDrag if active else mode.ScrollHandDrag)
        self.viewport().setCursor(
            Qt.CursorShape.CrossCursor if active else Qt.CursorShape.OpenHandCursor
        )

    def mousePressEvent(self, event) -> None:
        if self._drawing and event.button() is Qt.MouseButton.LeftButton:
            self._corner = self.mapToScene(event.position().toPoint())
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        here = self.mapToScene(event.position().toPoint())
        if self._corner is not None:
            box = QRectF(self._corner, here).normalized()
            self._area.setRect(box.intersected(self.scene().sceneRect()))
            self._area.setVisible(True)
            return
        self._explain(here, event)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self._corner is None:
            super().mouseReleaseEvent(event)
            return
        self._corner = None
        full, box = self.scene().sceneRect(), self._area.rect()
        if box.width() < 4 or box.height() < 4 or full.isEmpty():
            return
        self.area_drawn.emit(
            NormalizedRect(
                left=box.left() / full.width(),
                top=box.top() / full.height(),
                right=min(1.0, box.right() / full.width()),
                bottom=min(1.0, box.bottom() / full.height()),
            )
        )

    def _explain(self, here: QPointF, event) -> None:
        """마우스 아래 좌석이 어디인지 알려 준다."""
        for seat in self._map.seats:
            if abs(seat.x - here.x()) <= seat.width / 2 and abs(seat.y - here.y()) <= (
                seat.height / 2
            ):
                text = f"{seat.label} · {seat.status.label}"
                QToolTip.showText(event.globalPosition().toPoint(), text, self)
                return
        QToolTip.hideText()

    # 확대와 끌어다 놓기 ----------------------------------------------------------

    def wheelEvent(self, event) -> None:
        self.zoom(1.2 if event.angleDelta().y() > 0 else 1 / 1.2)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._fitted and not self.scene().sceneRect().isEmpty():
            self.fit()

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasUrls() or event.mimeData().hasImage():
            event.acceptProposedAction()

    def dragMoveEvent(self, event) -> None:
        event.acceptProposedAction()

    def dropEvent(self, event) -> None:
        data = event.mimeData()
        local = [url.toLocalFile() for url in data.urls() if url.isLocalFile()]
        if local:
            self.image_dropped.emit(local[0])
        elif data.hasImage():
            self.image_dropped.emit(QImage(data.imageData()))
        event.acceptProposedAction()
