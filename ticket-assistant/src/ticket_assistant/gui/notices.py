"""화면 위쪽의 알림 줄."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from functools import partial

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QVBoxLayout, QWidget

from ticket_assistant.gui import theme
from ticket_assistant.gui.context import AppContext
from ticket_assistant.gui.text import alert_line
from ticket_assistant.gui.widgets import button, label
from ticket_assistant.models import AlertMessage, WatchStatus

_COLORS = {
    "info": (theme.PRIMARY_DARK, theme.PRIMARY_SOFT),
    "attention": (theme.ATTENTION, theme.ATTENTION_SOFT),
    "danger": (theme.DANGER, theme.DANGER_SOFT),
}


class NoticeBar(QFrame):
    """한 줄 안내."""

    closed = Signal()
    """사용자가 닫았다."""

    def __init__(self) -> None:
        super().__init__()
        self._text = label("", wrap=True)
        self.plan_id = ""
        """어느 예약의 알림인지. 그 예약이 다음 단계로 가면 지난 알림을 치운다."""
        self._link = button("", self._follow, "quiet")
        self._go: Callable[[], object] | None = None
        layout = QHBoxLayout(self)
        layout.setContentsMargins(24, 7, 12, 7)
        layout.addWidget(self._text, 1)
        layout.addWidget(self._link)
        layout.addWidget(button("닫기", self._close, "quiet"))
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
        color, background = _COLORS[kind]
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

    def _close(self) -> None:
        self.hide()
        self.closed.emit()


@dataclass(slots=True)
class _Offer:
    """예약할 수 있다고 알린 회차."""

    message: AlertMessage
    is_open: bool = True

    @property
    def rank(self) -> int:
        return min((slot.rank for slot in self.message.slots), default=0)

    def is_replaced_by(self, message: AlertMessage) -> bool:
        """같은 회차가 다시 열렸는지."""
        old = self.message
        times = {slot.time for slot in message.slots}
        same_page = (old.task_id, old.url) == (message.task_id, message.url)
        return same_page and all(slot.time in times for slot in old.slots)


class WatchNotices(QWidget):
    """취소표 감시의 알림 줄. 다른 안내가 덮지 않게 따로 둔다.

    위에는 예약할 수 있는 회차가, 아래에는 감시의 문제가 나온다. 여러 회차가 열려 있으면 순위가 가장
    높은 것을 보여 준다. 감시가 없어지거나 문제가 풀리면 저절로 사라진다.
    """

    def __init__(
        self, context: AppContext, show_watches: Callable[[], object] | None = None
    ) -> None:
        """show_watches는 '감시 보기'를 누르면 할 일. 주지 않으면 단추를 달지 않는다."""
        super().__init__()
        self._context = context
        self._watch_link = ("감시 보기", show_watches) if show_watches else None
        self._offers: list[_Offer] = []
        self._problem: AlertMessage | None = None
        self._confirmed = False
        """그 문제가 감시 상태에도 나타났는지. 나타난 적이 없으면 풀렸는지도 알 수 없다."""
        self.offer, self.trouble = NoticeBar(), NoticeBar()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.offer)
        layout.addWidget(self.trouble)
        self.offer.closed.connect(self._drop_offers)
        self.trouble.closed.connect(self._drop_problem)
        context.watches_changed.connect(self._tidy)

    def tell(self, message: AlertMessage) -> None:
        text = f"{message.title} — {alert_line(message)}"
        if message.is_problem:
            self._problem, self._confirmed = message, False
            self.trouble.show_message("danger", text, link=self._watch_link)
            return
        self._offers = [o for o in self._offers if o.is_open and not o.is_replaced_by(message)]
        self._offers.append(_Offer(message))
        self._show_best()

    def _show_best(self) -> None:
        if not self._offers:
            self.offer.hide()
            return
        best = min(self._offers, key=lambda offer: offer.rank).message
        text = f"{best.title} — {alert_line(best)}"
        if others := len(self._offers) - 1:
            text += f" 그 밖에 알림이 {others}건 더 있습니다."
        if self.offer.isHidden() or self.offer.text != text:
            open_page = partial(self._context.bridge.open_booking, best.provider, best.url)
            self.offer.show_message("attention", text, link=("예약 페이지 열기", open_page))

    def _tidy(self) -> None:
        """감시 상태를 새로 읽었다. 이 상태는 앞서 온 알림보다 나중의 것이다."""
        watched = [offer for offer in self._offers if self._is_watched(offer.message)]
        for offer in watched:
            offer.is_open = self._is_open(offer.message)
        # 모두 다시 매진됐어도 마지막 알림은 남긴다. 자리를 비운 사용자도 알 수 있어야 한다.
        self._offers = [offer for offer in watched if offer.is_open] or watched[-1:]
        self._show_best()
        if self._problem is not None:
            remains = self._remains(self._problem)
            if self._confirmed and not remains:
                self.trouble.hide()
                self._drop_problem()
            self._confirmed = remains

    def _drop_offers(self) -> None:
        self._offers = []

    def _drop_problem(self) -> None:
        self._problem = None

    def _is_watched(self, message: AlertMessage) -> bool:
        report = self._context.watch(message.task_id)
        return report is not None and report.task.status is not WatchStatus.FINISHED

    def _is_open(self, message: AlertMessage) -> bool:
        report, now = self._context.watch(message.task_id), self._context.now()
        times = {slot.time for slot in message.slots}
        return report is not None and any(
            slot.url == message.url
            and slot.key.time in times
            and slot.state.is_open
            and slot.key.starts_at > now
            for slot in report.slots
        )

    def _remains(self, problem: AlertMessage) -> bool:
        """감시가 아직 그 까닭으로 멈춰 있거나, 여전히 확인하지 못하고 있는지."""
        now = self._context.now()
        for report in self._context.watches:
            task = report.task
            if task.preference.provider != problem.provider:
                continue
            if task.is_running(now) and report.note:
                return True
            if task.reason and problem.body.endswith(task.reason):
                return True
        return False
