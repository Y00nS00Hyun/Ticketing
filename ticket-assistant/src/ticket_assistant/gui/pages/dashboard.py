"""대시보드: 가장 급한 예약의 남은 시간, 진행 단계, 지금 할 일."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QListWidgetItem,
    QProgressBar,
    QStackedLayout,
    QVBoxLayout,
    QWidget,
)

from ticket_assistant.core.events import AlertKind, AlertRaised, Event, LocalAlert
from ticket_assistant.core.session import UserCommand
from ticket_assistant.core.state_machine import State
from ticket_assistant.gui import theme
from ticket_assistant.gui.context import AppContext, LiveStatus
from ticket_assistant.gui.text import alert_line, conditions, moment_text
from ticket_assistant.gui.widgets import (
    Badge,
    Card,
    ElidedLabel,
    ListBox,
    Page,
    StageTrack,
    Table,
    button,
    confirm,
    label,
    row,
)
from ticket_assistant.models import ChannelId, ReservationPlan, ReservationType
from ticket_assistant.services.scheduler import format_remaining

COMMAND_LABELS = {
    UserCommand.CONFIRM_LOGIN: "로그인 완료",
    UserCommand.SELECTION_DONE: "선택 완료",
    UserCommand.BACK_TO_SELECTION: "다시 선택",
    UserCommand.MARK_COMPLETED: "예약 완료로 기록",
    UserCommand.MARK_FAILED: "예약 실패로 기록",
    UserCommand.REOPEN_PAGE: "페이지 다시 열기",
    UserCommand.TAKE_CONTROL: "화면 읽기 멈추기",
    UserCommand.RESUME_OBSERVING: "화면 읽기 다시 시작",
}
_STEP_OF = {
    State.LOGIN_REQUIRED: 0,
    State.INITIALIZING: 1,
    State.WAITING_FOR_OPEN: 1,
    State.QUEUE_WAITING: 2,
    State.AUTH_REQUIRED: 3,
    State.SEAT_MAP_READY: 4,
    State.USER_SELECTION: 4,
    State.USER_CONFIRMATION: 5,
    State.COMPLETED: 6,
}


_CHOICES = {ReservationType.SEAT_BASED: "좌석 선택", ReservationType.DATE_BASED: "날짜 선택"}


def steps_for(kind: ReservationType) -> tuple[str, ...]:
    choice = _CHOICES.get(kind, "시간 선택")
    return ("로그인", "오픈 대기", "대기열", "보안 인증", choice, "최종 확인", "완료")


class BigNumber(QWidget):
    """지금 가장 중요한 숫자. 오픈까지 남은 시간이고, 대기열에서는 내 앞의 인원이다."""

    def __init__(self) -> None:
        super().__init__()
        self._lead = label("", "muted")
        self._days = label()
        self._days.setFont(theme.number_font(30, QFont.Weight.Normal))
        self._number = label("--:--:--")
        self._number.setFont(theme.number_font(64))
        line = QHBoxLayout()
        line.setSpacing(14)
        line.addWidget(self._days, 0, Qt.AlignmentFlag.AlignBottom)
        line.addWidget(self._number, 0, Qt.AlignmentFlag.AlignBottom)
        line.addStretch(1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._lead)
        layout.addLayout(line)

    @property
    def text(self) -> str:
        return " ".join(filter(None, (self._lead.text(), self._days.text(), self._number.text())))

    def show_remaining(self, seconds: float) -> None:
        shown = format_remaining(seconds if seconds > 0 else int(-seconds))
        days, _, clock = shown.rpartition(" ")
        self._show("오픈까지" if seconds > 0 else "오픈 후 지난 시간", days, clock)

    def show_queue(self, position: int) -> None:
        self._show("내 앞에서 기다리는 사람 수", "", f"{position:,}")

    def _show(self, lead: str, days: str, number: str) -> None:
        # 0.1초마다 불리므로 바뀐 것만 다시 그린다.
        for widget, text in ((self._lead, lead), (self._days, days), (self._number, number)):
            if widget.text() != text:
                widget.setText(text)
        self._days.setVisible(bool(days))


class Board(QFrame):
    """고른 예약 하나를 크게 보여 주는 안내판."""

    def __init__(self, context: AppContext) -> None:
        super().__init__()
        self.setObjectName("board")
        self._context = context
        self._plan: ReservationPlan | None = None
        self._buttons_for: tuple = ()

        self._title = ElidedLabel()
        title_font = QFont(self._title.font())
        title_font.setPixelSize(19)
        title_font.setBold(True)
        self._title.setFont(title_font)
        self._badge = Badge()
        self._opening = label("", "muted")
        self.number = BigNumber()
        self._conditions = label()
        self._track = StageTrack()
        self._queue_bar = QProgressBar()
        self._queue_bar.setTextVisible(False)
        self._message = label("", wrap=True)
        message_font = QFont(self._message.font())
        message_font.setPixelSize(15)
        self._message.setFont(message_font)
        self._actions = QHBoxLayout()
        self._actions.setSpacing(8)

        head = QHBoxLayout()
        head.addWidget(self._title, 1)
        head.addWidget(self._badge)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(26, 22, 26, 22)
        layout.setSpacing(6)
        layout.addLayout(head)
        layout.addWidget(self._opening)
        layout.addSpacing(8)
        layout.addLayout(row(self.number, None, self._conditions))
        layout.addSpacing(10)
        layout.addWidget(self._track)
        layout.addWidget(self._queue_bar)
        layout.addSpacing(6)
        layout.addWidget(self._message)
        layout.addSpacing(6)
        layout.addLayout(self._actions)

    def show_plan(self, plan: ReservationPlan) -> None:
        self._plan = plan
        status = self._context.live(plan.id)
        provider = self._context.registry.name_of(plan.provider)
        self._title.setText(plan.title)
        self._opening.setText(f"{provider} · {moment_text(plan.opening_datetime)} 오픈")
        self._conditions.setText("\n".join(conditions(plan)))
        self._badge.show_state(status.state)
        self._show_track(plan, status)
        self._show_queue(status)
        self._message.setText(
            status.message
            or "'대기 시작'을 누르면 오픈 전에 알리고, 오픈 시각에 예약 페이지를 엽니다."
        )
        self._show_actions(plan, status)
        self.tick()

    def tick(self) -> None:
        if self._plan is None:
            return
        if queue := self._context.live(self._plan.id).queue:
            self.number.show_queue(queue[0])
        else:
            left = self._plan.opening_datetime - self._context.now()
            self.number.show_remaining(left.total_seconds())

    def _show_track(self, plan: ReservationPlan, status: LiveStatus) -> None:
        passed = [_STEP_OF[s] for s in status.passed if s in _STEP_OF]
        current, ended = _STEP_OF.get(status.state, -1), ""
        if status.state in (State.FAILED, State.STOPPED):
            current = passed[-1] if passed else -1
            ended = "#E5736B" if status.state is State.FAILED else theme.BOARD_MUTED
        self._track.show_steps(
            steps_for(plan.reservation_type), current, frozenset(passed) - {current}, ended
        )

    def _show_queue(self, status: LiveStatus) -> None:
        position, total = status.queue or (0, None)
        self._queue_bar.setVisible(bool(total))
        if total:
            self._queue_bar.setRange(0, total)
            self._queue_bar.setValue(max(0, total - position))

    def _show_actions(self, plan: ReservationPlan, status: LiveStatus) -> None:
        key = (plan.id, status.active, status.state, status.flags)
        if key == self._buttons_for:
            return
        self._buttons_for = key
        while (item := self._actions.takeAt(0)) is not None:
            if widget := item.widget():
                widget.hide()
                widget.deleteLater()
        for text, action, kind in self._entries(plan, status):
            self._actions.addWidget(button(text, action, kind))
        self._actions.addStretch(1)

    def _entries(
        self, plan: ReservationPlan, status: LiveStatus
    ) -> list[tuple[str, Callable[[], object], str]]:
        """지금 할 수 있는 일. 맨 앞이 가장 먼저 할 일이다."""
        if not status.active:
            again = "다시 시작" if status.state.terminal else "대기 시작"
            return [
                (again, lambda: self._start(plan), "primary"),
                ("예약 내용 고치기", lambda: self._context.edit_plan.emit(plan), ""),
            ]
        bridge, flags = self._context.bridge, status.flags
        entries = [
            (COMMAND_LABELS[command], partial(self._send, plan, command))
            for command in status.commands
        ]
        if flags.app_browser and (flags.opened or status.state is State.LOGIN_REQUIRED):
            # 화면을 읽는 동안에는 단계가 저절로 바뀌므로 사용자가 할 일은 브라우저에 있다.
            place = 0 if flags.opened and flags.observing else 1
            entries.insert(place, ("브라우저 보기", lambda: self._show_browser(plan, flags.opened)))
        shown = [(text, action, "" if i else "primary") for i, (text, action) in enumerate(entries)]
        return [*shown, ("이 예약 중단", partial(bridge.stop, plan.id), "")]

    def _send(self, plan: ReservationPlan, command: UserCommand) -> None:
        showing = any(page.plan_id == plan.id for page in self._context.pages)
        if command is UserCommand.REOPEN_PAGE and showing:
            text = (
                "지금 떠 있는 화면 대신 예약 페이지를 처음부터 엽니다. "
                "대기 순서, 고른 좌석, 결제하던 내용이 있으면 사라집니다."
            )
            if not confirm(self, "페이지 다시 열기", text, "다시 열기", danger=True):
                return
        self._context.bridge.send(plan.id, command)

    def _start(self, plan: ReservationPlan) -> None:
        # 표에 보이는 것이 아니라 저장된 최신 내용으로 시작한다.
        self._context.start(self._context.plan(plan.id) or plan)

    def _show_browser(self, plan: ReservationPlan, opened: bool) -> None:
        def done(shown: bool) -> None:
            if not shown:
                self._context.notice.emit(
                    "attention",
                    "예약 탭이 닫혀 있습니다. '페이지 다시 열기'를 눌러 주세요."
                    if opened
                    else "로그인 탭이 닫혀 있습니다. 예약 페이지는 오픈 시각에 새로 엽니다.",
                )

        self._context.bridge.show_browser(plan.id, done)


class DashboardPage(Page):
    def __init__(self, context: AppContext) -> None:
        self._add = button("예약 추가", lambda: context.edit_plan.emit(None), "primary")
        super().__init__("대시보드", "", self._add)
        self._context = context
        self._chosen = ""

        self.board = Board(context)
        empty = Card()
        empty.body.addStretch(1)
        empty.body.addWidget(label("등록한 예약이 없습니다", "section"))
        empty.body.addWidget(
            label(
                "예약 일정을 추가하면 오픈까지 남은 시간과 진행 단계를 여기에서 볼 수 있습니다. "
                "처음이라면 이 PC 안의 연습용 사이트로 전체 과정을 먼저 따라 해 보세요.",
                "muted",
                wrap=True,
            )
        )
        empty.body.addLayout(
            row(
                button("예약 추가", lambda: context.edit_plan.emit(None), "primary"),
                button("연습해 보기", lambda: context.go_to.emit("practice")),
                None,
            )
        )
        empty.body.addStretch(1)
        self._top = QStackedLayout()
        self._top.addWidget(empty)
        self._top.addWidget(self.board)
        holder = QWidget()
        holder.setLayout(self._top)
        self.layout_.addWidget(holder)

        self.upcoming = Table(
            "다가오는 오픈",
            ("오픈까지", "예약", "오픈 일시", "상태"),
            stretch=1,
            empty="예약을 추가하면 오픈이 가까운 순서로 나옵니다.",
        )
        self.upcoming.itemSelectionChanged.connect(self._choose)
        self.upcoming.setMinimumHeight(110)
        upcoming_card = Card("다가오는 오픈")
        upcoming_card.body.addWidget(self.upcoming)
        self.alerts = ListBox("최근 알림", "오픈 전 알림과 해야 할 일이 여기에 남습니다.")
        alerts_card = Card("최근 알림")
        alerts_card.body.addWidget(self.alerts)
        lower = QHBoxLayout()
        lower.setSpacing(14)
        lower.addWidget(upcoming_card, 3)
        lower.addWidget(alerts_card, 2)
        self.layout_.addLayout(lower, 1)

        context.plans_changed.connect(self.refresh)
        context.status_changed.connect(self._status_changed)
        context.bridge.happened.connect(self._note_alert)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(100)
        self.refresh()

    # 예약 고르기 --------------------------------------------------------------

    def _listed(self) -> list[ReservationPlan]:
        """진행 중이거나 아직 열리지 않은 예약을 가까운 순서로."""
        now = self._context.now()
        plans = [
            p
            for p in self._context.plans
            if self._context.live(p.id).active
            or self._context.live(p.id).state.terminal
            or p.opening_datetime > now
        ]
        return plans or self._context.plans[-5:]

    def current(self) -> ReservationPlan | None:
        listed = self._listed()
        chosen = next((p for p in listed if p.id == self._chosen), None)
        active = next((p for p in listed if self._context.live(p.id).active), None)
        return chosen or active or (listed[0] if listed else None)

    def select(self, plan_id: str) -> None:
        self._chosen = plan_id
        self.refresh()

    def _choose(self) -> None:
        if (key := self.upcoming.chosen_key()) and key != self._chosen:
            self._chosen = key
            if plan := self._context.plan(key):
                self.board.show_plan(plan)

    def _status_changed(self, plan_id: str) -> None:
        plan = self.current()
        if plan is not None and plan.id == plan_id:
            self.board.show_plan(plan)
        self._fill()

    def refresh(self) -> None:
        plan = self.current()
        self._top.setCurrentIndex(0 if plan is None else 1)
        self._add.setVisible(plan is not None)
        if plan is not None:
            self.board.show_plan(plan)
        self._fill()

    def _fill(self) -> None:
        plans = self._listed()
        rows = [
            (
                self._left(plan),
                plan.title,
                moment_text(plan.opening_datetime),
                self._context.live(plan.id).state.label,
            )
            for plan in plans
        ]
        self.upcoming.blockSignals(True)
        self.upcoming.fill(rows, [plan.id for plan in plans])
        self.upcoming.blockSignals(False)

    def _left(self, plan: ReservationPlan) -> str:
        seconds = (plan.opening_datetime - self._context.now()).total_seconds()
        return format_remaining(seconds) if seconds > 0 else "오픈됨"

    def _tick(self) -> None:
        if not self.isVisible():
            return
        self.board.tick()
        for r, plan in enumerate(self._listed()):
            item = self.upcoming.item(r, 0)
            if item is not None and item.text() != (text := self._left(plan)):
                item.setText(text)

    # 알림 -------------------------------------------------------------------

    def _note_alert(self, event: Event, _) -> None:
        if isinstance(event, AlertRaised):
            self._add_alert(event.title, event.message, event.kind is AlertKind.PROBLEM)
        elif isinstance(event, LocalAlert) and event.channel is ChannelId.APP:
            message = event.message
            self._add_alert(message.title, alert_line(message), message.is_problem)

    def _add_alert(self, title: str, text: str, problem: bool) -> None:
        item = QListWidgetItem(f"{self._context.now():%H:%M:%S}  {title}\n{text}")
        if problem:
            item.setForeground(Qt.GlobalColor.darkRed)
        self.alerts.insertItem(0, item)
        while self.alerts.count() > 50:
            self.alerts.takeItem(self.alerts.count() - 1)
