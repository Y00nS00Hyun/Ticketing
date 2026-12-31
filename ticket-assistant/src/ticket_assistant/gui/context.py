"""여러 화면이 함께 쓰는 자료와 신호."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from PySide6.QtCore import QObject, QTimer, Signal

from ticket_assistant.config.paths import AppPaths
from ticket_assistant.config.settings import AppSettings
from ticket_assistant.core.events import (
    BrowserStatusChanged,
    Event,
    GuidanceChanged,
    ObservationChanged,
    QueueProgress,
    SessionFinished,
    SlotsUpdated,
    StateChanged,
    TabInfo,
    WatchChanged,
)
from ticket_assistant.core.session import UserCommand, available_commands
from ticket_assistant.core.state_machine import State
from ticket_assistant.engine import Engine
from ticket_assistant.gui.bridge import NO_FLAGS, EngineBridge, SessionFlags
from ticket_assistant.models import (
    ReservationPlan,
    SeatPreferences,
    SlotAvailability,
    WatchStatus,
    WatchTask,
)
from ticket_assistant.services.availability_watcher import refusal
from ticket_assistant.services.repository import Repository
from ticket_assistant.services.watch_report import WatchReport

WATCH_REFRESH_MS = 150
"""감시 사건이 몰려도 이만큼에 한 번만 다시 읽는다."""


@dataclass(slots=True)
class LiveStatus:
    """예약 하나의 현재 진행 상황."""

    state: State = State.IDLE
    passed: tuple[State, ...] = ()
    message: str = ""
    active: bool = False
    flags: SessionFlags = NO_FLAGS
    queue: tuple[int, int | None] | None = None
    slots: tuple[SlotAvailability, ...] = ()

    @property
    def commands(self) -> tuple[UserCommand, ...]:
        if not self.active:
            return ()
        return available_commands(
            self.state,
            opened=self.flags.opened,
            observing=self.flags.observing,
            can_observe=self.flags.can_observe,
        )


class AppContext(QObject):
    plans_changed = Signal()
    status_changed = Signal(str)
    """진행 상황이 바뀐 예약의 id"""
    settings_changed = Signal()
    seat_target_leaving = Signal()
    """좌석 선호를 볼 예약이 바뀌기 직전. 아직 저장하지 않은 변경은 이때 저장한다."""
    seat_target_changed = Signal()
    history_changed = Signal()
    watches_changed = Signal()
    watch_starting = Signal(object)
    """사용자가 막 시작한 감시 작업"""
    edit_watch = Signal(object)
    """고칠 감시 작업. None이면 새 작업"""
    notice = Signal(str, str)
    """(info·attention·danger, 글)"""
    go_to = Signal(str)
    chosen = Signal(str)
    """대시보드에서 보여 줄 예약의 id"""
    edit_plan = Signal(object)
    """고칠 예약. None이면 새 예약"""

    def __init__(
        self, engine: Engine, repository: Repository, paths: AppPaths, settings: AppSettings
    ) -> None:
        super().__init__()
        self.repository = repository
        self.paths = paths
        self.settings = settings
        self.registry = engine.registry
        self.clock = engine.clock
        self.bridge = EngineBridge(engine, self)
        self.bridge.happened.connect(self._on_event)
        self.bridge.failed.connect(lambda message: self.notice.emit("danger", message))
        self.plans: list[ReservationPlan] = repository.plans()
        self.pages: tuple[TabInfo, ...] = ()
        """앱의 브라우저에 떠 있는 페이지. 빈 탭은 뺀다."""
        self.seat_target = ""
        """좌석 선호를 볼 예약의 id. 비어 있으면 기본값."""
        self._live: dict[str, LiveStatus] = {}
        # 사건이 한꺼번에 몰려도 화면은 한 번만 다시 그린다.
        self._changed: set[str] = set()
        self._announcer = QTimer(self)
        self._announcer.setSingleShot(True)
        self._announcer.timeout.connect(self._announce)
        self.watches: tuple[WatchReport, ...] = ()
        self.practice_sites: dict[str, str] = {}
        """취소표 감시를 연습하려고 열어 둔 사이트. (예약처의 id → 주소)"""
        self._watch_timer = QTimer(self)
        self._watch_timer.setSingleShot(True)
        self._watch_timer.setInterval(WATCH_REFRESH_MS)
        self._watch_timer.timeout.connect(self.refresh_watches)

    def close(self) -> None:
        for timer in (self._announcer, self._watch_timer):
            timer.stop()
        self.bridge.close()

    # 예약 -------------------------------------------------------------------

    def now(self) -> dt.datetime:
        return self.clock.now()

    def live(self, plan_id: str) -> LiveStatus:
        return self._live.setdefault(plan_id, LiveStatus())

    @property
    def active_plans(self) -> list[ReservationPlan]:
        return [plan for plan in self.plans if self.live(plan.id).active]

    def plan(self, plan_id: str) -> ReservationPlan | None:
        return next((plan for plan in self.plans if plan.id == plan_id), None)

    def reload_plans(self) -> None:
        self.plans = self.repository.plans()
        if self.seat_target and self.plan(self.seat_target) is None:
            self.set_seat_target("")
        self.plans_changed.emit()

    def save_plan(self, plan: ReservationPlan) -> None:
        self.repository.save_plan(plan)
        self.reload_plans()

    def delete_plan(self, plan_id: str) -> None:
        self.repository.delete_plan(plan_id)
        self._live.pop(plan_id, None)
        self.reload_plans()

    def start(self, plan: ReservationPlan) -> None:
        self._live[plan.id] = LiveStatus()
        self.bridge.start(plan)

    # 취소표 감시 --------------------------------------------------------------

    def watch(self, task_id: str) -> WatchReport | None:
        return next((report for report in self.watches if report.task.id == task_id), None)

    @property
    def active_watches(self) -> list[WatchTask]:
        return [r.task for r in self.watches if r.task.status is WatchStatus.ACTIVE]

    def is_practice(self, task: WatchTask) -> bool:
        provider = task.preference.provider
        return provider in self.registry and self.registry.get(provider).is_local

    def watch_sites(self) -> dict[str, str]:
        """취소표를 감시할 수 있는 예약처. (id → 주소)"""
        sites = {a.id: a.official_url for a in self.registry if a.official_url}
        return {
            provider: url
            for provider, url in (sites | self.practice_sites).items()
            if not refusal(self.registry, self.settings, provider, url)
        }

    def set_practice_site(self, provider: str, url: str) -> None:
        """취소표 감시를 연습할 사이트를 열었다. url이 비어 있으면 닫았다."""
        self.practice_sites.pop(provider, None)
        if url:
            self.practice_sites[provider] = url
        self.watches_changed.emit()

    def save_watch(self, task: WatchTask, start: bool = False) -> None:
        if start:
            self.watch_starting.emit(task)
        self.bridge.save_watch(task, start)

    def start_watch(self, task: WatchTask) -> None:
        self.watch_starting.emit(task)
        self.bridge.start_watch(task.id)

    def refresh_watches(self) -> None:
        self.bridge.watch_reports(self._show_watches)

    def _show_watches(self, reports: tuple[WatchReport, ...]) -> None:
        self.watches = reports
        self.watches_changed.emit()

    # 설정 -------------------------------------------------------------------

    def save_settings(self, **changes) -> None:
        # 고르기 상자는 열거형을 그냥 문자열로 돌려준다. 다시 검사해 제 형식으로 되돌린다.
        self.settings = AppSettings(**(dict(self.settings) | changes))
        self.repository.save_settings(self.settings)
        self.bridge.apply_settings(self.settings)
        self.settings_changed.emit()

    # 좌석 선호 ----------------------------------------------------------------

    def set_seat_target(self, plan_id: str) -> None:
        if plan_id != self.seat_target:
            self.seat_target_leaving.emit()
            self.seat_target = plan_id
            self.seat_target_changed.emit()

    def seat_preferences(self) -> tuple[SeatPreferences, int]:
        """(좌석 선호, 인원)"""
        plan = self.plan(self.seat_target)
        if plan is None:
            return self.settings.seat_preferences, self.settings.party_size
        return plan.seat_preferences, plan.party_size

    def save_seat_preferences(self, preferences: SeatPreferences, party_size: int) -> None:
        changes = {"seat_preferences": preferences, "party_size": party_size}
        if not self.seat_target:
            self.save_settings(**changes)
        elif plan := self.plan(self.seat_target):
            self.save_plan(plan.model_copy(update=changes))
        self.seat_target_changed.emit()

    # 엔진의 사건 ---------------------------------------------------------------

    def _on_event(self, event: Event, flags: SessionFlags | None) -> None:
        if isinstance(event, BrowserStatusChanged):
            self.pages = tuple(tab for tab in event.tabs if tab.url != "about:blank")
        if isinstance(event, WatchChanged) and not self._watch_timer.isActive():
            self._watch_timer.start()
        plan_id = getattr(event, "plan_id", "")
        if not plan_id:
            return
        status = self.live(plan_id)
        if flags is not None:
            status.flags = flags
        match event:
            case StateChanged(transition=step):
                status.active = not step.target.terminal
                status.state = step.target
                status.passed = (*status.passed, step.target)
                if step.target is not State.QUEUE_WAITING:
                    status.queue = None
                if step.target.terminal:
                    status.message = step.reason
                if step.target is State.INITIALIZING:
                    self.reload_plans()
            case GuidanceChanged(message=message) if not status.state.terminal:
                status.message = message
            case QueueProgress(position=position, total=total):
                status.queue = (position, total)
            case SlotsUpdated(slots=slots):
                status.slots = slots
            case ObservationChanged():
                pass
            case SessionFinished(replaced=replaced):
                status.active = status.active and replaced
                self.reload_plans()
                self.history_changed.emit()
            case _:
                return
        self._changed.add(plan_id)
        self._announcer.start()

    def _announce(self) -> None:
        changed, self._changed = self._changed, set()
        for plan_id in changed:
            self.status_changed.emit(plan_id)
