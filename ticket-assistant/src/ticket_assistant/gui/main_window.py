"""메인 창: 화면 목록, 현재 시각, 긴급 중단, 알림."""

from __future__ import annotations

import datetime as dt
import logging
import time
from collections.abc import Callable, Iterable
from functools import partial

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
    LocalAlert,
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
from ticket_assistant.gui.pages.event_history import WatchHistoryPage
from ticket_assistant.gui.pages.history import HistoryPage
from ticket_assistant.gui.pages.logs import LogsPage
from ticket_assistant.gui.pages.plan_editor import PlanEditor
from ticket_assistant.gui.pages.practice import PracticePage
from ticket_assistant.gui.pages.preferences import PreferencesPage
from ticket_assistant.gui.pages.priority_editor import WatchEditor
from ticket_assistant.gui.pages.schedule import SchedulePage
from ticket_assistant.gui.pages.seat_map import SeatMapPage
from ticket_assistant.gui.pages.settings import SettingsPage
from ticket_assistant.gui.pages.slots import SlotsPage
from ticket_assistant.gui.pages.watch_dashboard import WatchPage
from ticket_assistant.gui.text import alert_line
from ticket_assistant.gui.widgets import button, guard_wheel, label, open_at, row, set_role
from ticket_assistant.models import AlertMessage, ChannelId, ReservationPlan, WatchTask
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
TOAST_KEPT = 60.0
"""문제를 알리는 데스크톱 알림이 떠도, 이만큼(초) 안에 뜬 취소표 알림은 눌러서 열 수 있다."""
SHORTCUTS = (
    "dashboard",
    "schedule",
    "slots",
    "seat_map",
    "preferences",
    "browser",
    "history",
    "logs",
    "settings",
    "practice",
)
"""Ctrl+1부터 Ctrl+0까지로 여는 화면. 숫자가 모자라 나머지 화면에는 달지 않는다."""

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
    AlertKind.AVAILABLE: "attention",
}


class NoticeBar(QFrame):
    """화면 위쪽의 한 줄 안내."""

    def __init__(self) -> None:
        super().__init__()
        self._text = label("", wrap=True)
        self.plan_id = ""
        """어느 예약의 알림인지. 그 예약이 다음 단계로 가면 지난 알림을 치운다."""
        self._link = button("", self._follow, "quiet")
        self._go: Callable[[], object] | None = None
        close = button("닫기", self.hide, "quiet")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(24, 7, 12, 7)
        layout.addWidget(self._text, 1)
        layout.addWidget(self._link)
        layout.addWidget(close)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)
        self.hide()

    @property
    def text(self) -> str:
        return self._text.text()

    def show_message(
        self,
        kind: str,
        text: str,
        plan_id: str = "",
        link: tuple[str, Callable[[], object]] | None = None,
    ) -> None:
        """link는 (단추의 글, 누르면 할 일)."""
        self.plan_id = plan_id
        name, self._go = link or ("", None)
        self._link.setText(name)
        self._link.setVisible(link is not None)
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

    def _follow(self) -> None:
        if self._go is not None:
            self._go()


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
        # 1920x1080 화면을 175%로 쓰는 노트북에도 들어가는 크기다.
        self.setMinimumSize(1040, 560)
        open_at(self, 1240, 800)
        self.context = AppContext(engine, repository, paths, settings)
        self._sounds = sounds or SoundPlayer(paths.sounds)
        self._quitting = False
        self._closed = False
        self._toast_action: Callable[[], object] = self.bring_up
        """마지막으로 띄운 데스크톱 알림을 누르면 할 일"""
        self._page_toasted = -TOAST_KEPT
        """예약 페이지를 여는 알림을 마지막으로 띄운 때"""

        self.dashboard = DashboardPage(self.context)
        self.schedule = SchedulePage(self.context)
        self.watch = WatchPage(self.context)
        self.slots = SlotsPage(self.context)
        self.seat_map = SeatMapPage(self.context)
        self.preferences = PreferencesPage(self.context)
        self.browser = BrowserPage(self.context)
        self.history = HistoryPage(self.context)
        self.watch_history = WatchHistoryPage(self.context)
        self.logs = LogsPage(self.context, feed)
        self.settings_page = SettingsPage(self.context)
        self.practice = PracticePage(self.context)
        self.pages: dict[str, tuple[str, QWidget]] = {
            "dashboard": ("대시보드", self.dashboard),
            "schedule": ("예약 일정", self.schedule),
            "watch": ("취소표 감시", self.watch),
            "slots": ("회차 비교", self.slots),
            "seat_map": ("좌석 배치도", self.seat_map),
            "preferences": ("좌석 선호", self.preferences),
            "browser": ("브라우저 상태", self.browser),
            "history": ("예약 이력", self.history),
            "watch_history": ("감시 이력", self.watch_history),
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
        for name, (title, page) in self.pages.items():
            item = QListWidgetItem(theme.nav_icon(name), title)
            item.setSizeHint(QSize(0, 40))
            if name in SHORTCUTS:
                key = f"Ctrl+{(SHORTCUTS.index(name) + 1) % 10}"
                item.setToolTip(key)
                QShortcut(QKeySequence(key), self, partial(self.go_to, name))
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
            f"진행 중인 예약과 감시를 모두 즉시 멈춥니다 ({STOP_SHORTCUT}). "
            "브라우저 창은 닫지 않습니다.",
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
        self.context.edit_watch.connect(self.edit_watch)
        self.context.watch_starting.connect(lambda task: self._check_watch_sound([task]))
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
        # Qt는 어느 알림을 눌렀는지 알려 주지 않는다. 마지막에 띄운 것으로 본다.
        tray.messageClicked.connect(lambda: self._toast_action())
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

    def edit_watch(self, task: WatchTask | None) -> None:
        editor = WatchEditor(self.context, task, self)
        editor.exec()
        editor.deleteLater()
        if editor.saved is not None:
            self.context.save_watch(editor.saved, editor.start_requested)
            self.watch.select(editor.saved.id)
            self.go_to("watch")

    def resume_waiting(self) -> None:
        """지난번에 기다리던 예약과 감시를 이어 간다. 연습은 서버가 사라졌으므로 지운다."""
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
        told = f"기다리던 예약 {resumed}건을 이어서 기다립니다." if resumed else ""
        if told:
            self.notice.show_message("info", told)

        def watching(tasks: tuple[WatchTask, ...]) -> None:
            if tasks:
                text = f"{told} 취소표 감시 {len(tasks)}건을 이어 갑니다.".strip()
                self.notice.show_message("info", text)
                self._check_watch_sound(tasks)

        self.context.bridge.resume_watches(self.context.settings.resume_armed_plans, watching)

    def emergency_stop(self) -> None:
        def done(stopped: tuple[int, int]) -> None:
            plans, watches = stopped
            parts = [f"예약 {plans}건"] if plans else []
            parts += [f"감시 {watches}건"] if watches else []
            text = f"{'과 '.join(parts)}을 멈췄습니다." if parts else "진행 중인 예약이 없습니다."
            if plans:
                text += " 브라우저 창은 그대로 있습니다."
            self.notice.show_message("attention" if parts else "info", text)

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
        elif isinstance(event, LocalAlert):
            self._deliver(event)
        elif isinstance(event, AlertRaised):
            self.notice.show_message(
                _ALERT_NOTICE[event.kind], f"{event.title} — {event.message}", event.plan_id
            )
            if event.sound:
                self._sounds.play(event.kind)
            if event.desktop:
                self._toast(event.title, event.message)

    def _toast(
        self, title: str, message: str, on_click: Callable[[], object] | None = None
    ) -> None:
        """누르면 on_click을 한다. 주지 않으면 앱 창을 연다."""
        self._toast_action = on_click or self.bring_up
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

    def _deliver(self, event: LocalAlert) -> None:
        """감시가 부탁한 알림을 내보내고, 이력에 남게 결과를 돌려준다."""
        send = {
            ChannelId.APP: self._show_watch_notice,
            ChannelId.DESKTOP: self._show_watch_toast,
            ChannelId.SOUND: self._play_watch_sound,
        }[event.channel]
        problem = send(event.message)
        self.context.bridge.alert_done(event.channel, event.message.alert_id, problem)

    def _booking_opener(self, message: AlertMessage) -> Callable[[], None]:
        return partial(self.context.bridge.open_booking, message.provider, message.url)

    def _show_watch_notice(self, message: AlertMessage) -> str:
        link = ("감시 보기", self._show_watches)
        if message.url:
            link = ("예약 페이지 열기", self._booking_opener(message))
        self.notice.show_message(
            "danger" if message.is_problem else _ALERT_NOTICE[AlertKind.AVAILABLE],
            f"{message.title} — {alert_line(message)}",
            link=link,
        )
        return ""

    def _show_watch_toast(self, message: AlertMessage) -> str:
        if self.tray is None:
            return "작업 표시줄에 아이콘이 없어 데스크톱 알림을 띄우지 못했습니다."
        now = time.monotonic()
        if message.url:
            self._page_toasted = now
            on_click: Callable[[], object] = self._booking_opener(message)
        elif now - self._page_toasted < TOAST_KEPT:
            on_click = self._toast_action
        else:
            on_click = self._show_watches
        self._toast(message.title, message.body, on_click)
        return ""

    def _play_watch_sound(self, message: AlertMessage) -> str:
        if not self._sounds.has_output():
            return "소리를 낼 장치가 없습니다."
        kind = AlertKind.PROBLEM if message.is_problem else AlertKind.AVAILABLE
        return "" if self._sounds.play(kind) else "알림음을 재생하지 못했습니다."

    def _show_watches(self) -> None:
        self.go_to("watch")
        self.bring_up()

    def _check_sound(self, plan_id: str) -> None:
        plan = self.context.plan(plan_id)
        if plan is not None and plan.notification_preferences.sound:
            self._warn_if_silent()

    def _check_watch_sound(self, tasks: Iterable[WatchTask]) -> None:
        if any(ChannelId.SOUND in task.channels for task in tasks):
            self._warn_if_silent()

    def _warn_if_silent(self) -> None:
        """기다리기 시작할 때 알림음이 날 수 있는지 미리 알려 준다."""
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
        waiting, watching = len(self.context.active_plans), self.context.active_watches
        # 앱이 연 브라우저는 앱과 함께 닫힌다. 결제하던 창이 말없이 사라지면 안 된다.
        browsing = bool(self.context.pages)
        if (waiting or watching or browsing) and not self._quitting:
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
        watching = self.context.active_watches
        details = []
        if waiting:
            details.append(
                "종료하면 오픈 알림이 울리지 않습니다. 다음에 앱을 열면 이어서 기다립니다."
            )
        practice = [task for task in watching if self.context.is_practice(task)]
        if len(practice) < len(watching):
            text = "종료하면 취소표가 나와도 알 수 없습니다."
            if self.context.settings.resume_armed_plans:
                text += " 다음에 앱을 열면 이어서 감시합니다."
            details.append(text)
        if practice:
            details.append("연습 사이트의 감시는 종료하면 지워집니다.")
        if browsing:
            details.append(
                "앱이 연 브라우저 창도 함께 닫힙니다. 예약이나 결제를 하는 중이면 먼저 마쳐 주세요."
            )
        box = QMessageBox(self)
        box.setWindowTitle("Ticket Assistant 닫기")
        parts = [f"예약이 {waiting}건"] if waiting else []
        parts += [f"취소표 감시가 {len(watching)}건"] if watching else []
        box.setText(
            f"진행 중인 {', '.join(parts)} 있습니다."
            if parts
            else "예약 페이지가 아직 열려 있습니다."
        )
        box.setInformativeText("\n\n".join(details))
        tray = None
        if (waiting or watching) and self.tray is not None:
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
        self.practice.close_servers(leaving=True)
        self.seat_map.analyzer.close()
        self.context.close()
        if self.tray is not None:
            self.tray.hide()
