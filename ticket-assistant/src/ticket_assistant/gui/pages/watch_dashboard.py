"""취소표 감시: 작업마다 지금 어떤지, 바라는 회차가 어떤 상태인지."""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence

from PySide6.QtCore import QTimer
from PySide6.QtGui import QColor, QShowEvent
from PySide6.QtWidgets import QComboBox, QDialog, QRadioButton, QVBoxLayout, QWidget

from ticket_assistant.gui import theme
from ticket_assistant.gui.context import AppContext
from ticket_assistant.gui.text import clock_text, days_text, moment_text, short_day, when_text
from ticket_assistant.gui.widgets import Card, Page, Table, button, confirm, label, row
from ticket_assistant.models import SlotState, WatchStatus, WatchTask
from ticket_assistant.services.scheduler import format_lead
from ticket_assistant.services.watch_report import WatchReport, WatchSlot

REFRESH_MS = 5000
"""바뀐 것이 없어도 이만큼에 한 번은 다시 읽는다. 확인이 밀리는 것은 사건으로 오지 않는다."""


def status_text(report: WatchReport, now: dt.datetime) -> str:
    task = report.task
    if task.status is WatchStatus.ACTIVE:
        if task.starts_at is not None and task.starts_at > now:
            return "시작 예정"
        if report.late:
            return "확인 지연"
    return task.status.label


def slot_text(state: SlotState) -> str:
    """마지막으로 확실히 읽은 상태. 지금은 알 수 없으면 그것도 적는다."""
    if state.status is None:
        return state.seen.label
    if state.misses:
        return f"{state.status.label} (지금은 {state.seen.label})"
    return state.status.label


def slot_name(slot: WatchSlot) -> str:
    return f"{short_day(slot.key.query.date)} {clock_text(slot.key.time)}"


def task_name(task: WatchTask) -> str:
    """지점과 테마, 날짜. 같은 테마를 날짜만 달리해 감시해도 구별된다."""
    days = sorted({day for item in task.preference.priorities for day in item.dates})
    return f"{task.title} · {days_text(days)}"


def warnings(report: WatchReport) -> list[str]:
    """사용자가 알아차려야 하는 것."""
    found = []
    if report.unmatched:
        ranks = ", ".join(f"{rank + 1}순위" for rank in report.unmatched)
        found.append(f"{ranks}에 맞는 회차가 없습니다. 날짜와 시각을 확인해 주세요.")
    if report.late:
        found.append("확인이 밀리고 있습니다. 마지막으로 확인한 지 조회 간격의 두 배가 지났습니다.")
    return found


class BookedDialog(QDialog):
    """예약한 회차를 고르고, 감시를 끝낼지 더 높은 순위만 계속 볼지 정한다."""

    def __init__(
        self, slots: Sequence[WatchSlot], chosen: str, parent: QWidget | None = None
    ) -> None:
        """chosen은 먼저 골라 둘 회차. 비어 있으면 사용자가 고를 때까지 기다린다."""
        super().__init__(parent)
        self.setWindowTitle("예약 완료")
        self._slots = slots
        self.slot = QComboBox()
        self.slot.setAccessibleName("예약한 회차")
        self.slot.setPlaceholderText("회차 고르기")
        for item in slots:
            self.slot.addItem(f"{item.rank + 1}순위 · {item.product} · {slot_name(item)}")
        keys = [str(item.key) for item in slots]
        self.finish = QRadioButton("감시 끝내기")
        self.finish.setChecked(True)
        self.keep = QRadioButton("이보다 높은 순위만 계속 감시하기")
        self._ok = button("확인", self.accept, "primary")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(10)
        layout.addWidget(label("예약한 회차를 골라 주세요."))
        layout.addWidget(self.slot)
        layout.addSpacing(4)
        layout.addWidget(self.finish)
        layout.addWidget(self.keep)
        layout.addSpacing(8)
        layout.addLayout(row(None, button("취소", self.reject), self._ok))
        self.slot.currentIndexChanged.connect(self._update)
        self.slot.setCurrentIndex(keys.index(chosen) if chosen in keys else -1)
        self._update()

    def _update(self) -> None:
        self._ok.setEnabled(self.booked is not None)
        # 1순위를 예약했으면 더 볼 것이 없다.
        self.keep.setEnabled(self.booked is not None and self.booked.rank > 0)
        if not self.keep.isEnabled():
            self.finish.setChecked(True)

    @property
    def booked(self) -> WatchSlot | None:
        index = self.slot.currentIndex()
        return self._slots[index] if index >= 0 else None


class WatchPage(Page):
    def __init__(self, context: AppContext) -> None:
        self.add_button = button("감시 추가", lambda: context.edit_watch.emit(None), "primary")
        super().__init__(
            "취소표 감시",
            "매진된 회차가 풀리면 우선순위에 따라 알립니다. 예약은 브라우저에서 직접 합니다. "
            "앱을 끄거나 PC가 절전에 들어간 동안에는 확인하지 못합니다.",
            self.add_button,
        )
        self._context = context
        self._wanted = ""
        """목록에 나타나면 고를 작업의 id"""
        self._proposed = ""
        """사용자가 고르기 전에 대신 골라 둔 회차"""
        self._shown = ""
        """희망 회차에 보이는 작업의 id"""

        self._nowhere = Card("지금 감시할 수 있는 예약처가 없습니다")
        self._nowhere.body.addWidget(
            label(
                "프로그램으로 되풀이해 조회해도 된다는 근거를 찾은 예약처가 아직 없습니다. "
                "이 PC 안의 연습 사이트를 열면 취소표 알림까지 그대로 해 볼 수 있습니다.",
                "muted",
                wrap=True,
            )
        )
        self._nowhere.body.addLayout(
            row(button("연습해 보기", lambda: context.go_to.emit("practice"), "primary"), None)
        )
        self.layout_.addWidget(self._nowhere)

        self.table = Table(
            "감시 작업",
            ("지점·테마와 날짜", "상태", "마지막 확인", "다음 확인", "조회 간격"),
            stretch=0,
            empty="감시 작업이 없습니다.",
        )
        self.table.fit_rows(2, 5)
        self.table.itemSelectionChanged.connect(self._show_chosen)
        self.table.cellDoubleClicked.connect(lambda *_: self._edit())
        self._detail = label("", "muted", wrap=True)
        self._warning = label("", "attention", wrap=True)
        self.start_button = button("감시 시작", self._start, "primary")
        self.pause_button = button("일시정지", self._pause)
        self.finish_button = button("끝내기", self._finish)
        self.edit_button = button("고치기", self._edit)
        self.delete_button = button("삭제", self._delete)
        tasks = Card("감시 작업")
        tasks.body.addWidget(self.table)
        tasks.body.addWidget(self._detail)
        tasks.body.addWidget(self._warning)
        tasks.body.addLayout(
            row(
                self.start_button,
                self.pause_button,
                self.finish_button,
                None,
                self.edit_button,
                self.delete_button,
            )
        )
        self.layout_.addWidget(tasks)

        self.slots = Table(
            "희망 회차",
            ("순위", "지점·테마", "날짜", "시각", "상태", "확인 시각"),
            stretch=1,
            empty="회차를 확인하면 여기에 나옵니다.",
        )
        self.slots.setMinimumHeight(150)
        self.slots.itemSelectionChanged.connect(self._update_slot_buttons)
        self.slots.cellDoubleClicked.connect(lambda *_: self._open())
        self.open_button = button("예약 페이지 열기", self._open, "primary")
        self.booked_button = button(
            "예약 완료", self._book, tip="예약을 마쳤으면 눌러 주세요. 앱은 스스로 알 수 없습니다."
        )
        wishes = Card("희망 회차")
        wishes.body.addWidget(self.slots, 1)
        wishes.body.addLayout(row(self.open_button, self.booked_button, None))
        self.layout_.addWidget(wishes, 1)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._poll)
        self._timer.start(REFRESH_MS)
        context.watches_changed.connect(self.refresh)
        context.settings_changed.connect(self.refresh)
        self.refresh()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._context.refresh_watches()

    def _poll(self) -> None:
        if self.isVisible():
            self._context.refresh_watches()

    def select(self, task_id: str) -> None:
        """방금 저장해서 아직 목록에 없어도 된다."""
        self._wanted = task_id
        self._choose_wanted()

    def _choose_wanted(self) -> None:
        if self._context.watch(self._wanted) is not None:
            self.table.choose(self._wanted)
            self._wanted = ""

    # 보여 주기 ----------------------------------------------------------------

    def refresh(self) -> None:
        now, reports = self._context.now(), self._context.watches
        possible = bool(self._context.watch_sites())
        self.add_button.setEnabled(possible)
        self._nowhere.setVisible(not possible and not reports)
        self.table.fill(
            [
                (
                    task_name(report.task),
                    status_text(report, now),
                    when_text(report.last_checked, now) if report.last_checked else "-",
                    when_text(report.next_check, now) if report.next_check else "-",
                    format_lead(round(report.interval or report.task.interval_seconds)),
                )
                for report in reports
            ],
            [report.task.id for report in reports],
        )
        self._choose_wanted()
        if reports and not self.table.chosen_key():
            self.table.selectRow(0)

    @property
    def chosen(self) -> WatchReport | None:
        return self._context.watch(self.table.chosen_key())

    def _show_chosen(self) -> None:
        report = self.chosen
        task = report.task if report else None
        active = task is not None and task.status is WatchStatus.ACTIVE
        self.start_button.setEnabled(task is not None and not active)
        self.pause_button.setEnabled(active)
        self.finish_button.setEnabled(task is not None and task.status is not WatchStatus.FINISHED)
        self.edit_button.setEnabled(
            task is not None and task.preference.provider in self._context.registry
        )
        self.delete_button.setEnabled(task is not None)
        self._show_detail(report)
        self._show_slots(report)

    def _show_detail(self, report: WatchReport | None) -> None:
        lines, alarms = [], []
        if report is not None:
            task, wants = report.task, report.task.preference
            channels = ", ".join(channel.label for channel in task.channels)
            lines.append(f"{report.provider_name} · {wants.mode.label} · {channels}")
            if period := self._period(task):
                lines.append(period)
            running = task.is_running(self._context.now())
            wrong = running or task.status is WatchStatus.BLOCKED
            (alarms if wrong else lines).append(report.note)
            alarms += warnings(report)
        for widget, texts in ((self._detail, lines), (self._warning, alarms)):
            text = "\n".join(filter(None, texts))
            widget.setText(text)
            widget.setVisible(bool(text))

    @staticmethod
    def _period(task: WatchTask) -> str:
        parts = []
        if task.starts_at is not None:
            parts.append(f"{moment_text(task.starts_at)}부터")
        if task.ends_at is not None:
            parts.append(f"{moment_text(task.ends_at)}까지")
        return f"{' '.join(parts)} 감시" if parts else ""

    def _show_slots(self, report: WatchReport | None) -> None:
        now, slots = self._context.now(), report.slots if report else ()
        shown = report.task.id if report else ""
        if shown != self._shown:
            # 두 감시에 같은 회차가 있으면 앞의 감시에서 고른 것이 남는다.
            self._shown, self._proposed = shown, ""
            self.slots.clearSelection()
        self.slots.fill(
            [
                (
                    f"{slot.rank + 1}순위",
                    slot.product,
                    short_day(slot.key.query.date),
                    clock_text(slot.key.time),
                    slot_text(slot.state),
                    when_text(slot.state.confirmed_at, now) if slot.state.confirmed_at else "-",
                )
                for slot in slots
            ],
            [str(slot.key) for slot in slots],
        )
        for r, slot in enumerate(slots):
            color = theme.MUTED if slot.key.starts_at <= now else theme.INK
            if slot.is_open(now):
                color = theme.PRIMARY
            for c in range(self.slots.columnCount()):
                self.slots.item(r, c).setForeground(QColor(color))
        if slots and self.slots.chosen_key() in ("", self._proposed):
            self._propose(slots, now)

    def _propose(self, slots: Sequence[WatchSlot], now: dt.datetime) -> None:
        """사용자가 고르기 전에는 열려 있는 회차를 골라 둔다. 다시 매진돼도 다른 회차로 옮기지 않는다."""
        chosen = self.slots.chosen_key()
        best = next((r for r, slot in enumerate(slots) if slot.is_open(now)), None)
        if best is None:
            if chosen:
                return
            best = 0
        self._proposed = str(slots[best].key)
        if self._proposed != chosen:
            self.slots.selectRow(best)
            self.slots.scrollToItem(self.slots.item(best, 0))

    def _update_slot_buttons(self) -> None:
        slot, report = self._chosen_slot(), self.chosen
        self.open_button.setEnabled(slot is not None and bool(slot.url))
        self.booked_button.setEnabled(
            slot is not None
            and report is not None
            and report.task.status is not WatchStatus.FINISHED
        )

    def _chosen_slot(self) -> WatchSlot | None:
        report, key = self.chosen, self.slots.chosen_key()
        slots = report.slots if report else ()
        return next((slot for slot in slots if str(slot.key) == key), None)

    # 동작 --------------------------------------------------------------------

    def _start(self) -> None:
        if report := self.chosen:
            self._context.start_watch(report.task)

    def _pause(self) -> None:
        if report := self.chosen:
            self._context.bridge.pause_watch(report.task.id)

    def _finish(self) -> None:
        if report := self.chosen:
            self._context.bridge.finish_watch(report.task.id, "사용자가 끝냈습니다.")

    def _edit(self) -> None:
        if self.edit_button.isEnabled() and (report := self.chosen):
            self._context.edit_watch.emit(report.task)

    def _delete(self) -> None:
        report = self.chosen
        if report is not None and confirm(
            self,
            "감시 삭제",
            f"'{task_name(report.task)}' 감시를 삭제할까요? 감시 이력은 남습니다.",
            "삭제",
            danger=True,
        ):
            self._context.bridge.delete_watch(report.task.id)

    def _open(self) -> None:
        report, slot = self.chosen, self._chosen_slot()
        if report is not None and slot is not None and slot.url:
            self._context.bridge.open_booking(report.task.preference.provider, slot.url)

    def _book(self) -> None:
        report = self.chosen
        if report is None or not report.slots:
            return
        chosen = self.slots.chosen_key()
        if chosen == self._proposed:
            # 앱이 골라 둔 줄이다. 예약한 회차는 매진으로 보이므로, 열렸던 것이 하나뿐일 때만 안다.
            likely = [slot for slot in report.slots if slot.state.opening] or report.slots
            chosen = str(likely[0].key) if len(likely) == 1 else ""
        dialog = BookedDialog(report.slots, chosen, self)
        accepted, keep, booked = dialog.exec(), dialog.keep.isChecked(), dialog.booked
        dialog.deleteLater()
        if accepted and booked is not None:
            self._record_booking(report.task, booked, keep)

    def _record_booking(self, task: WatchTask, booked: WatchSlot, keep: bool) -> None:
        higher = task.preference.priorities[: booked.rank]
        wants = task.preference.model_copy(update={"priorities": higher})
        left = task.model_copy(update={"preference": wants})
        if keep and not left.is_over(self._context.now()):
            self._context.save_watch(left, start=True)
            self._context.notice.emit("info", f"{booked.rank}순위까지만 계속 감시합니다.")
            return
        reason = f"{slot_name(booked)} 회차를 예약했습니다."
        self._context.bridge.finish_watch(task.id, reason)
        if keep:
            text = "더 높은 순위의 시각이 모두 지나 감시를 끝냈습니다."
            self._context.notice.emit("info", text)
