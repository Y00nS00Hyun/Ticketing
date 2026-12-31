"""앱의 색, 글꼴, 아이콘, 스타일시트."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QByteArray, QDir, QLibraryInfo, QLocale, QRectF, Qt, QTranslator
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPalette, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication

ASSETS = Path(__file__).parent / "assets"

BACKGROUND = "#F1F4F2"
SURFACE = "#FFFFFF"
LINE = "#D5DCD8"
INK = "#17211D"
MUTED = "#5C6964"
PRIMARY = "#0F6B57"
PRIMARY_DARK = "#0A5142"
PRIMARY_SOFT = "#DDEDE7"
ATTENTION = "#8A5200"
ATTENTION_SOFT = "#FFEFD0"
DANGER = "#B3261E"
DANGER_DARK = "#8C1D17"
DANGER_SOFT = "#FBE6E4"
DISABLED = "#A9B3AF"

# 카운트다운이 있는 어두운 안내판
BOARD = "#13231E"
BOARD_RAISED = "#1F352D"
BOARD_LINE = "#3A5148"
BOARD_INK = "#F3F8F5"
BOARD_MUTED = "#A9BDB4"
BOARD_ACCENT = "#F2B84B"

TEXT_FAMILIES = ["Malgun Gothic", "Apple SD Gothic Neo", "Noto Sans CJK KR", "sans-serif"]
NUMBER_FAMILIES = ["Bahnschrift", "DIN Alternate", *TEXT_FAMILIES]


def number_font(pixels: int, weight: QFont.Weight = QFont.Weight.DemiBold) -> QFont:
    """시각과 남은 시간에 쓰는 글꼴. 숫자 폭이 같아 값이 바뀌어도 흔들리지 않는다."""
    font = QFont(NUMBER_FAMILIES)
    font.setPixelSize(pixels)
    font.setWeight(weight)
    font.setFeature(QFont.Tag("tnum"), 1)
    return font


@lru_cache(maxsize=128)
def pixmap(name: str, color: str, size: int = 20, ratio: float = 2.0) -> QPixmap:
    source = (ASSETS / f"{name}.svg").read_text(encoding="utf-8").replace("currentColor", color)
    image = QPixmap(round(size * ratio), round(size * ratio))
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    QSvgRenderer(QByteArray(source.encode())).render(
        painter, QRectF(0, 0, image.width(), image.height())
    )
    painter.end()
    image.setDevicePixelRatio(ratio)
    return image


def nav_icon(name: str) -> QIcon:
    icon = QIcon(pixmap(name, MUTED))
    icon.addPixmap(pixmap(name, PRIMARY_DARK), QIcon.Mode.Selected)
    return icon


def swatch(color: str) -> QIcon:
    """목록에서 색을 보여 주는 작은 네모."""
    image = QPixmap(14, 14)
    image.fill(QColor(color))
    return QIcon(image)


def app_icon() -> QIcon:
    icon = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        icon.addPixmap(pixmap("app", INK, size, 1.0))
    return icon


def _palette() -> QPalette:
    palette = QPalette()
    role = QPalette.ColorRole
    for name, color in {
        role.Window: BACKGROUND,
        role.WindowText: INK,
        role.Base: SURFACE,
        role.AlternateBase: "#F7F9F8",
        role.Text: INK,
        role.Button: SURFACE,
        role.ButtonText: INK,
        role.BrightText: SURFACE,
        role.Highlight: PRIMARY,
        role.HighlightedText: SURFACE,
        role.Accent: PRIMARY,
        role.Link: PRIMARY,
        role.PlaceholderText: "#7A8681",
        role.ToolTipBase: INK,
        role.ToolTipText: SURFACE,
        role.Mid: LINE,
        role.Dark: "#B9C3BE",
        role.Shadow: "#8D9893",
    }.items():
        palette.setColor(name, QColor(color))
    for name in (role.WindowText, role.Text, role.ButtonText):
        palette.setColor(QPalette.ColorGroup.Disabled, name, QColor(DISABLED))
    palette.setColor(QPalette.ColorGroup.Disabled, role.Highlight, QColor(DISABLED))
    return palette


STYLE = f"""
QWidget {{ color: {INK}; }}
QMainWindow, QDialog, QStackedWidget > QWidget, QScrollArea > QWidget > QWidget {{ background: {BACKGROUND}; }}
QScrollArea {{ border: 0; background: transparent; }}
QToolTip {{ color: {SURFACE}; background: {INK}; border: 0; padding: 5px 8px; }}

QLabel[role="title"] {{ font-size: 21px; font-weight: 700; }}
QLabel[role="section"] {{ font-size: 15px; font-weight: 700; }}
QLabel[role="muted"] {{ color: {MUTED}; }}
QLabel[role="danger"] {{ color: {DANGER}; }}
QLabel[role="attention"] {{ color: {ATTENTION}; }}

QFrame[role="card"] {{ background: {SURFACE}; border: 1px solid {LINE}; border-radius: 8px; }}
QFrame[role="line"] {{ background: {LINE}; border: 0; max-height: 1px; min-height: 1px; }}

QPushButton {{ background: {SURFACE}; border: 1px solid {LINE}; border-radius: 6px;
  padding: 6px 14px; min-height: 20px; }}
QPushButton:hover {{ border-color: {PRIMARY}; color: {PRIMARY_DARK}; }}
QPushButton:pressed, QPushButton:checked {{ background: {PRIMARY_SOFT}; border-color: {PRIMARY};
  color: {PRIMARY_DARK}; }}
QPushButton:focus {{ border: 2px solid {PRIMARY}; padding: 5px 13px; }}
QPushButton:disabled {{ color: {DISABLED}; background: {BACKGROUND}; border-color: {LINE}; }}
QPushButton[kind="primary"] {{ background: {PRIMARY}; border-color: {PRIMARY}; color: {SURFACE};
  font-weight: 700; }}
QPushButton[kind="primary"]:hover {{ background: {PRIMARY_DARK}; }}
QPushButton[kind="primary"]:focus {{ border: 2px solid {INK}; }}
QPushButton[kind="primary"]:disabled {{ background: {DISABLED}; border-color: {DISABLED}; color: {SURFACE}; }}
QPushButton[kind="danger"] {{ background: {DANGER}; border-color: {DANGER}; color: {SURFACE};
  font-weight: 700; }}
QPushButton[kind="danger"]:hover {{ background: {DANGER_DARK}; }}
QPushButton[kind="danger"]:focus {{ border: 2px solid {INK}; }}
QPushButton[kind="quiet"] {{ background: transparent; border-color: transparent; color: {PRIMARY_DARK}; }}
QPushButton[kind="quiet"]:hover {{ background: {PRIMARY_SOFT}; }}
QPushButton[kind="quiet"]:disabled {{ color: {DISABLED}; }}

QLineEdit, QPlainTextEdit, QTextEdit, QAbstractSpinBox, QComboBox {{ background: {SURFACE};
  border: 1px solid {LINE}; border-radius: 6px; padding: 5px 8px; min-height: 20px;
  selection-background-color: {PRIMARY}; selection-color: {SURFACE}; }}
QLineEdit:hover, QAbstractSpinBox:hover, QComboBox:hover {{ border-color: {DISABLED}; }}
QLineEdit:focus, QPlainTextEdit:focus, QAbstractSpinBox:focus, QComboBox:focus {{ border-color: {PRIMARY}; }}
QLineEdit:disabled, QAbstractSpinBox:disabled, QComboBox:disabled {{ color: {DISABLED}; background: {BACKGROUND}; }}
QComboBox::drop-down {{ border: 0; width: 24px; }}
QComboBox::down-arrow {{ image: url(icons:chevron-down.svg); width: 12px; height: 12px; }}
QComboBox QAbstractItemView {{ background: {SURFACE}; border: 1px solid {LINE}; padding: 4px; outline: 0;
  selection-background-color: {PRIMARY_SOFT}; selection-color: {INK}; }}
QAbstractSpinBox::up-button, QAbstractSpinBox::down-button {{ border: 0; width: 20px; background: transparent; }}
QAbstractSpinBox::up-arrow {{ image: url(icons:chevron-up.svg); width: 10px; height: 10px; }}
QAbstractSpinBox::down-arrow {{ image: url(icons:chevron-down.svg); width: 10px; height: 10px; }}
QDateTimeEdit[calendarPopup="true"]::drop-down {{ border: 0; width: 24px; }}
QDateTimeEdit[calendarPopup="true"]::down-arrow {{ image: url(icons:chevron-down.svg);
  width: 12px; height: 12px; }}

QCheckBox, QRadioButton {{ spacing: 8px; }}
QCheckBox::indicator {{ width: 16px; height: 16px; border: 1px solid #8D9893; border-radius: 4px;
  background: {SURFACE}; }}
QCheckBox::indicator:hover, QCheckBox::indicator:focus {{ border-color: {PRIMARY}; }}
QCheckBox::indicator:checked {{ background: {PRIMARY}; border-color: {PRIMARY}; image: url(icons:check.svg); }}
QCheckBox::indicator:disabled {{ background: {BACKGROUND}; border-color: {LINE}; }}
QCheckBox::indicator:checked:disabled {{ background: {DISABLED}; }}
QRadioButton::indicator {{ width: 16px; height: 16px; border: 1px solid #8D9893; border-radius: 9px;
  background: {SURFACE}; }}
QRadioButton::indicator:hover, QRadioButton::indicator:focus {{ border-color: {PRIMARY}; }}
QRadioButton::indicator:checked {{ width: 8px; height: 8px; border: 5px solid {PRIMARY}; }}
QRadioButton::indicator:disabled {{ background: {BACKGROUND}; border-color: {LINE}; }}
QCheckBox:disabled, QRadioButton:disabled {{ color: {DISABLED}; }}

QSlider {{ min-height: 24px; }}
QSlider::groove:horizontal {{ height: 4px; background: {LINE}; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {PRIMARY}; border-radius: 2px; }}
QSlider::handle:horizontal {{ width: 16px; height: 16px; margin: -7px 0; border-radius: 8px;
  background: {SURFACE}; border: 2px solid {PRIMARY}; }}
QSlider::handle:horizontal:focus {{ background: {PRIMARY_SOFT}; }}

QTableWidget, QListWidget {{ background: {SURFACE}; outline: 0; }}
QTableWidget {{ border: 0; }}
QListWidget {{ border: 1px solid {LINE}; border-radius: 8px; }}
QTableWidget::item {{ padding: 4px 8px; border-bottom: 1px solid #E8ECEA; }}
QTableWidget::item:selected, QListWidget::item:selected {{ background: {PRIMARY_SOFT}; color: {INK}; }}
QListWidget::item {{ padding: 6px 8px; }}
QHeaderView::section {{ background: {SURFACE}; color: {MUTED}; border: 0;
  border-bottom: 1px solid {LINE}; padding: 7px 8px 7px 11px; }}
QTableCornerButton::section {{ background: {SURFACE}; border: 0; }}

QCalendarWidget QWidget#qt_calendar_navigationbar {{ background: {SURFACE}; }}
QCalendarWidget QToolButton {{ background: transparent; border: 0; border-radius: 6px; padding: 5px 8px;
  font-weight: 700; }}
QCalendarWidget QToolButton:hover {{ background: {PRIMARY_SOFT}; }}
QCalendarWidget QToolButton::menu-indicator {{ image: none; }}
QCalendarWidget QToolButton#qt_calendar_prevmonth {{ qproperty-icon: url(icons:chevron-left.svg); }}
QCalendarWidget QToolButton#qt_calendar_nextmonth {{ qproperty-icon: url(icons:chevron-right.svg); }}
QCalendarWidget QAbstractItemView {{ border: 0; }}

QScrollBar:vertical {{ width: 10px; background: transparent; margin: 2px; }}
QScrollBar:horizontal {{ height: 10px; background: transparent; margin: 2px; }}
QScrollBar::handle {{ background: #BCC6C1; border-radius: 3px; min-height: 28px; min-width: 28px; }}
QScrollBar::handle:hover {{ background: #8D9893; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

QProgressBar {{ background: {BOARD_LINE}; border: 0; border-radius: 3px; max-height: 6px; min-height: 6px; }}
QProgressBar::chunk {{ background: {BOARD_ACCENT}; border-radius: 3px; }}

#nav {{ background: {SURFACE}; border: 0; border-right: 1px solid {LINE}; border-radius: 0; padding: 8px; }}
#nav::item {{ padding: 0 10px; margin: 1px 0; border-radius: 6px; }}
#nav::item:hover {{ background: {BACKGROUND}; }}
#nav::item:selected {{ background: {PRIMARY_SOFT}; color: {PRIMARY_DARK}; font-weight: 700; }}
#topbar {{ background: {SURFACE}; border: 0; border-bottom: 1px solid {LINE}; }}

#board {{ background: {BOARD}; border-radius: 10px; }}
#board QLabel {{ color: {BOARD_INK}; background: transparent; }}
#board QLabel[role="muted"] {{ color: {BOARD_MUTED}; }}
#board QPushButton {{ background: {BOARD_RAISED}; border-color: {BOARD_LINE}; color: {BOARD_INK}; }}
#board QPushButton:hover {{ border-color: {BOARD_ACCENT}; color: {BOARD_ACCENT}; }}
#board QPushButton:focus {{ border: 2px solid {BOARD_ACCENT}; }}
#board QPushButton[kind="primary"] {{ background: {BOARD_ACCENT}; border-color: {BOARD_ACCENT}; color: {BOARD}; }}
#board QPushButton[kind="primary"]:hover {{ background: #FFD27A; color: {BOARD}; }}
#board QPushButton[kind="primary"]:focus {{ border: 2px solid {BOARD_INK}; }}
"""


def apply_theme(app: QApplication) -> None:
    QDir.addSearchPath("icons", str(ASSETS))
    QLocale.setDefault(QLocale(QLocale.Language.Korean, QLocale.Country.SouthKorea))
    app.setStyle("Fusion")
    # 창 바탕을 직접 정하므로 Windows가 어두운 모드여도 같은 색을 쓴다.
    app.styleHints().setColorScheme(Qt.ColorScheme.Light)
    app.setPalette(_palette())
    font = QFont(TEXT_FAMILIES)
    font.setPixelSize(13)
    app.setFont(font)
    app.setStyleSheet(STYLE)
    app.setWindowIcon(app_icon())
    translator = QTranslator(app)
    folder = QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)
    if translator.load("qtbase_ko", folder):
        app.installTranslator(translator)
