"""메인 창: 화면 목록, 현재 시각, 긴급 중단, 알림."""

from __future__ import annotations

import datetime as dt
import logging

from PySide6.QtCore import QSize, QTimer
from PySide6.QtGui import QAction, QCloseEvent, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from ticket_assistant.config.paths import AppPaths
from ticket_assistant.config.settings import AppSettings
from ticket_assistant.core.events import (
    AlertKind,
    AlertRaised,
    Event,
    FileDownloaded,
    StateChanged,
)
from ticket_assistant.core.state_machine import State
from ticket_assistant.engine import Engine
from ticket_assistant.gui import theme
from ticket_assistant.gui.analysis import AnalysisResult
from ticket_assistant.gui.context import AppContext
from ticket_assistant.gui.log_feed import LogFeed
from ticket_assistant.gui.pages.browser import BrowserPage
from ticket_assistant.gui.pages.dashboard import DashboardPage
from ticket_assistant.gui.pages.history import HistoryPage
from ticket_assistant.gui.pages.logs import LogsPage
from ticket_assistant.gui.pages.plan_editor import PlanEditor
from ticket_assistant.gui.pages.practice import PracticePage
from ticket_assistant.gui.pages.preferences import PreferencesPage
from ticket_assistant.gui.pages.schedule import SchedulePage
from ticket_assistant.gui.pages.seat_map import SeatMapPage
from ticket_assistant.gui.pages.settings import SettingsPage
from ticket_assistant.gui.pages.slots import SlotsPage
from ticket_assistant.gui.widgets import button, guard_wheel, label, row, set_role
from ticket_assistant.models import ReservationPlan
from ticket_assistant.services.clock import ClockWatch, SyncLevel, TimeSyncStatus
from ticket_assistant.services.notification import SoundPlayer
from ticket_assistant.services.repository import Repository

logger = logging.getLogger(__name__)

STOP_SHORTCUT = "Ctrl+Shift+X"
TIME_CHECK_MS = 30 * 60 * 1000
TIME_RETRY_MS = 10_000
"""시각 확인이 실패했을 때 처음 다시 해 보기까지의 시간. 계속 안 되면 두 배씩 늘린다."""
# 앱이 꺼져 있던 사이에 오픈 시각이 지났어도 이만큼까지는 이어서 연다.
RESUME_LIMIT = dt.timedelta(minutes=5)

_NOTICE_COLORS = {
    "info": (theme.PRIMARY_DARK, theme.PRIMARY_SOFT),
    "attention": (theme.ATTENTION, theme.ATTENTION_SOFT),
    "danger": (theme.DANGER, theme.DANGER_SOFT),
}
_ALERT_NOTICE = {
    AlertKind.BEFORE_OPEN: "info",
    AlertKind.OPENED: "info",
    AlertKind.ACTION: "attention",
    AlertKind.PROBLEM: "danger",
}


class NoticeBar(QFrame):
    """화면 위쪽의 한 줄 안내."""

    def __init__(self) -> None:
        super().__init__()
        self._text = label("", wrap=True)
        self.plan_id = ""
        """어느 예약의 알림인지. 그 예약이 다음 단계로 가면 지난 알림을 치운다."""
        close = button("닫기", self.hide, "quiet")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(24, 7, 12, 7)
        layout.addWidget(self._text, 1)
        layout.addWidget(close)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)
        self.hide()

    @property
    def text(self) -> str:
        return self._text.text()

    def show_message(self, kind: str, text: str, plan_id: str = "") -> None:
        self.plan_id = plan_id
        color, background = _NOTICE_COLORS[kind]
        self.setStyleSheet(
            f"NoticeBar {{ background: {background}; }} QLabel {{ color: {color}; }}"
        )
        self._text.setText(text)
        self.show()
        if kind == "info":
            self._timer.start(8000)
        else:
            self._timer.stop()


class MainWindow(QMainWindow):
    def __init__(
        self,
        engine: Engine,
        repository: Repository,
        paths: AppPaths,
        settings: AppSettings,
        feed: LogFeed,
        sounds: SoundPlayer | None = None,
    ) -> None:
        super().__init__()
        self.setWindowTitle("Ticket Assistant")
        self.resize(1240, 800)
        # 1920x1080 화면을 150%로 쓰는 노트북에도 들어가는 크기다.
        self.setMinimumSize(1040, 640)
        self.context = AppContext(engine, repository, paths, settings)
        self._sounds = sounds or SoundPlayer(paths.sounds)
        self._quitting = False
        self._closed = False

        self.dashboard = DashboardPage(self.context)
        self.schedule = SchedulePage(self.context)
        self.slots = SlotsPage(self.context)
        self.seat_map = SeatMapPage(self.context)
        self.preferences = PreferencesPage(self.context)
        self.browser = BrowserPage(self.context)
        self.history = HistoryPage(self.context)
        self.logs = LogsPage(self.context, feed)
        self.settings_page = SettingsPage(self.context)
        self.practice = PracticePage(self.context)
        self.pages: dict[str, tuple[str, QWidget]] = {
            "dashboard": ("대시보드", self.dashboard),
            "schedule": ("예약 일정", self.schedule),
            "slots": ("회차 비교", self.slots),
            "seat_map": ("좌석 배치도", self.seat_map),
            "preferences": ("좌석 선호", self.preferences),
            "browser": ("브라우저 상태", self.browser),
            "history": ("예약 이력", self.history),
            "logs": ("실행 로그", self.logs),
            "settings": ("설정", self.settings_page),
            "practice": ("연습하기", self.practice),
        }
        self.nav = QListWidget()
        self.nav.setObjectName("nav")
        self.nav.setFixedWidth(168)
        self.nav.setIconSize(QSize(20, 20))
        self.nav.setAccessibleName("화면 목록")
        self.stack = QStackedWidget()
        for index, (name, (title, page)) in enumerate(self.pages.items()):
            item = QListWidgetItem(theme.nav_icon(name), title)
            key = f"Ctrl+{(index + 1) % 10}"
            item.setToolTip(key)
            item.setSizeHint(QSize(0, 40))
            QShortcut(QKeySequence(key), self, lambda name=name: self.go_to(name))
            self.nav.addItem(item)
            self.stack.addWidget(page)
            guard_wheel(page)
        self.nav.currentRowChanged.connect(self.stack.setCurrentIndex)
        self.nav.setCurrentRow(0)

        self.notice = NoticeBar()
        self.stop_button = button(
            "긴급 중단",
            self.emergency_stop,
            "danger",
            f"진행 중인 예약을 모두 즉시 멈춥니다 ({STOP_SHORTCUT}). 브라우저 창은 닫지 않습니다.",
        )
        self._add_stop_key(self)
        QApplication.instance().focusWindowChanged.connect(self._add_stop_key_to_dialog)
        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(0)
        right.addWidget(self._top_bar())
        right.addWidget(self.notice)
        right.addWidget(self.stack, 1)
        center = QWidget()
        layout = QHBoxLayout(center)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.nav)
        layout.addLayout(right, 1)
        self.setCentralWidget(center)

        self.tray = self._make_tray()
        self.context.notice.connect(lambda kind, text: self.notice.show_message(kind, text))
        self.context.go_to.connect(self.go_to)
        self.context.chosen.connect(self.dashboard.select)
        self.context.edit_plan.connect(self.edit_plan)
        self.context.bridge.happened.connect(self._on_event)
        self.seat_map.analyzer.finished.connect(self._share_colors)

        self._clock_timer = QTimer(self)
        self._clock_timer.timeout.connect(self._tick)
        self._clock_timer.start(100)
        self._clock_watch = ClockWatch()
        self._sync_timer = QTimer(self)
        self._sync_timer.timeout.connect(self.check_time)
        self._sync_timer.start(TIME_CHECK_MS)
        self._time_retry = TIME_RETRY_MS
        self._tick()

    # 화면 구성 ----------------------------------------------------------------

    def _add_stop_key(self, window: QWidget) -> None:
        QShortcut(QKeySequence(STOP_SHORTCUT), window, self.emergency_stop).setObjectName("stop")

    def _add_stop_key_to_dialog(self) -> None:
        """편집 창이나 확인 창이 떠 있는 동안 본 창의 단축키는 듣지 않는다. 그 창에도 달아 준다."""
        dialog = QApplication.activeModalWidget()
        if dialog is not None and dialog.findChild(QShortcut, "stop") is None:
            self._add_stop_key(dialog)

    def _top_bar(self) -> QFrame:
        self._now = label()
        self._now.setFont(theme.number_font(19))
        self._sync = label("표준 시각을 아직 확인하지 않았습니다.", "muted")
        bar = QFrame()
        bar.setObjectName("topbar")
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(24, 9, 24, 9)
        layout.addLayout(
            row(self._now, 6, self._sync, button("다시 확인", self.check_time, "quiet"), None)
        )
        layout.addWidget(self.stop_button)
        return bar

    def _make_tray(self) -> QSystemTrayIcon | None:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return None
        tray = QSystemTrayIcon(theme.app_icon(), self)
        tray.setToolTip("Ticket Assistant")
        menu = QMenu(self)
        for title, action in (
            ("창 열기", self.bring_up),
            ("긴급 중단", self.emergency_stop),
            ("종료", self.close),
        ):
            entry = QAction(title, menu)
            entry.triggered.connect(lambda _=False, action=action: action())
            menu.addAction(entry)
        tray.setContextMenu(menu)
        clicked = QSystemTrayIcon.ActivationReason.Trigger
        tray.activated.connect(lambda reason: self.bring_up() if reason == clicked else None)
        tray.messageClicked.connect(self.bring_up)
        tray.show()
        return tray

    def go_to(self, name: str) -> None:
        self.nav.setCurrentRow(list(self.pages).index(name))

    def bring_up(self) -> None:
        self.showNormal() if self.isMinimized() else self.show()
        self.raise_()
        self.activateWindow()

    # 시각 --------------------------------------------------------------------

    def _tick(self) -> None:
        if self._clock_watch.moved():
            logger.info("PC 시계가 바뀌어 표준 시각을 다시 확인합니다.")
            self._time_retry = TIME_RETRY_MS
            self.check_time()
        text = f"{self.context.now():%H:%M:%S}"
        if text != self._now.text():
            self._now.setText(text)

    def check_time(self) -> None:
        self.context.bridge.check_time(self._show_time)

    def _show_time(self, status: TimeSyncStatus) -> None:
        if status.offset_seconds is None:
            self._sync_timer.start(self._time_retry)
            self._time_retry = min(self._time_retry * 2, TIME_CHECK_MS)
        else:
            self._sync_timer.start(TIME_CHECK_MS)
            self._time_retry = TIME_RETRY_MS
        text = status.message
        corrected = self.context.settings.use_time_correction and status.offset_seconds is not None
        if corrected and status.level is not SyncLevel.GOOD:
            text += " 카운트다운에 반영했습니다."
        self._sync.setText(text)
        set_role(self._sync, "muted" if status.level is SyncLevel.GOOD else "attention")
        self.settings_page.show_time(status)

    # 예약 --------------------------------------------------------------------

    def edit_plan(self, plan: ReservationPlan | None) -> None:
        editor = PlanEditor(self.context, plan, self)
        editor.exec()
        editor.deleteLater()  # 지우지 않으면 버튼에 연결된 함수가 붙들어 앱을 끌 때까지 남는다
        if editor.saved is not None:
            self.context.save_plan(editor.saved)
            self.dashboard.select(editor.saved.id)
            if editor.start_requested:
                self.context.start(editor.saved)
                self.go_to("dashboard")

    def resume_waiting(self) -> None:
        """지난번에 기다리던 예약을 이어 간다. 연습 예약은 서버가 사라졌으므로 지운다."""
        resumed = 0
        for plan in list(self.context.plans):
            if plan.provider not in self.context.registry:
                continue
            if self.context.registry.get(plan.provider).is_local:
                self.context.delete_plan(plan.id)
            elif plan.armed:
                late = self.context.now() - plan.opening_datetime
                if self.context.settings.resume_armed_plans and late < RESUME_LIMIT:
                    self.context.start(plan)
                    resumed += 1
                else:
                    self.context.save_plan(plan.model_copy(update={"armed": False}))
        if resumed:
            self.notice.show_message("info", f"기다리던 예약 {resumed}건을 이어서 기다립니다.")

    def emergency_stop(self) -> None:
        def done(count: int) -> None:
            text = (
                f"예약 {count}건을 멈췄습니다. 브라우저 창은 그대로 있습니다."
                if count
                else "진행 중인 예약이 없습니다."
            )
            self.notice.show_message("attention" if count else "info", text)

        self.context.bridge.emergency_stop(done)

    # 알림 --------------------------------------------------------------------

    def _on_event(self, event: Event, _) -> None:
        if isinstance(event, StateChanged):
            if event.plan_id == self.notice.plan_id:
                self.notice.hide()
            if event.transition.target is State.INITIALIZING:
                self._check_sound(event.plan_id)
        elif isinstance(event, FileDownloaded):
            self._tell_download(event)
        elif isinstance(event, AlertRaised):
            self.notice.show_message(
                _ALERT_NOTICE[event.kind], f"{event.title} — {event.message}", event.plan_id
            )
            if event.sound:
                self._sounds.play(event.kind)
            if event.desktop:
                self._toast(event.title, event.message)

    def _toast(self, title: str, message: str) -> None:
        if self.tray is not None:
            self.tray.showMessage(title, message, theme.app_icon(), 10_000)
        QApplication.alert(self)

    def _tell_download(self, event: FileDownloaded) -> None:
        if event.path is not None:
            kind, title, message = "info", "받은 파일을 저장했습니다", str(event.path)
        else:
            kind, title, message = (
                "danger",
                f"'{event.name}' 파일을 저장하지 못했습니다",
                "다 받기 전에 브라우저가 닫혔거나 다운로드 폴더에 쓸 수 없습니다. 다시 받아 주세요.",
            )
        self.notice.show_message(kind, f"{title} — {message}")
        self._toast(title, message)

    def _check_sound(self, plan_id: str) -> None:
        """기다리기 시작할 때 알림음이 날 수 있는지 미리 알려 준다."""
        plan = self.context.plan(plan_id)
        if plan is None or not plan.notification_preferences.sound:
            return
        if not self._sounds.has_output():
            self.notice.show_message(
                "attention",
                "소리를 낼 장치가 없어 알림음이 나지 않습니다. 스피커나 이어폰을 연결해 주세요.",
            )

    def _share_colors(self, result: AnalysisResult) -> None:
        self.preferences.show_colors(result.seat_map.colors)

    # 닫기 --------------------------------------------------------------------

    def quit(self) -> None:
        """묻지 않고 끝낸다."""
        self._quitting = True
        self.close()

    def closeEvent(self, event: QCloseEvent) -> None:
        waiting = len(self.context.active_plans)
        # 앱이 연 브라우저는 앱과 함께 닫힌다. 결제하던 창이 말없이 사라지면 안 된다.
        browsing = bool(self.context.pages)
        if (waiting or browsing) and not self._quitting:
            choice = self._ask_closing(waiting, browsing)
            if choice != "quit":
                event.ignore()
                if choice == "tray":
                    self.hide()
                return
        self.shut_down()
        event.accept()
        QApplication.quit()

    def _ask_closing(self, waiting: int, browsing: bool) -> str:
        self.bring_up()
        details = []
        if waiting:
            details.append(
                "종료하면 오픈 알림이 울리지 않습니다. 다음에 앱을 열면 이어서 기다립니다."
            )
        if browsing:
            details.append(
                "앱이 연 브라우저 창도 함께 닫힙니다. 예약이나 결제를 하는 중이면 먼저 마쳐 주세요."
            )
        box = QMessageBox(self)
        box.setWindowTitle("Ticket Assistant 닫기")
        box.setText(
            f"진행 중인 예약이 {waiting}건 있습니다."
            if waiting
            else "예약 페이지가 아직 열려 있습니다."
        )
        box.setInformativeText("\n\n".join(details))
        tray = None
        if waiting and self.tray is not None:
            tray = box.addButton("트레이에서 계속 기다리기", QMessageBox.ButtonRole.AcceptRole)
            tray.setProperty("kind", "primary")
            box.setDefaultButton(tray)
        leave = box.addButton("종료", QMessageBox.ButtonRole.DestructiveRole)
        box.addButton("취소", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        chosen = box.clickedButton()
        if chosen is leave:
            return "quit"
        return "tray" if tray is not None and chosen is tray else "cancel"

    def shut_down(self) -> None:
        if self._closed:
            return
        self._closed = True
        QApplication.instance().focusWindowChanged.disconnect(self._add_stop_key_to_dialog)
        for timer in (self._clock_timer, self._sync_timer):
            timer.stop()
        self.preferences.flush()
        self.practice.close_servers()
        self.seat_map.analyzer.close()
        self.context.bridge.close()
        if self.tray is not None:
            self.tray.hide()
