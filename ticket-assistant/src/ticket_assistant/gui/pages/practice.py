"""연습하기: 이 PC 안의 모의 예약 사이트로 예약과 취소표 감시를 직접 따라 해 본다."""

from __future__ import annotations

import datetime as dt
import importlib.util
from typing import Any
from uuid import uuid4

from PySide6.QtWidgets import QCheckBox, QComboBox, QGridLayout, QSpinBox, QWidget

from ticket_assistant.gui.context import AppContext
from ticket_assistant.gui.widgets import Card, Page, button, label, row
from ticket_assistant.models import (
    NotificationPreferences,
    ReservationPlan,
    ReservationPreference,
    ReservationType,
    SlotPriority,
    WatchProduct,
    WatchTask,
)

KINDS = {
    "concert": ("공연 (좌석 고르기)", "mock_ticket", ReservationType.SEAT_BASED),
    "escape": ("방탈출 (회차 고르기)", "mock_escape", ReservationType.TIME_SLOT_BASED),
    "booking": ("식당 (인원과 시간 고르기)", "mock_booking", ReservationType.CAPACITY_BASED),
}
WATCH = "watch"
WATCH_PROVIDER = "mock_escape"
WATCH_INTERVAL = 3
"""연습에서는 오래 기다리지 않게 자주 묻는다(초). 이 PC 안의 사이트라서 괜찮다."""
WATCH_DAYS = 31
"""한 항목에 넣을 수 있는 날을 모두 받는다. 받지 않는 날을 넣으면 조회가 실패했다고 알린다."""
_SEAT_MAPS = (("버튼", "dom"), ("벡터 그림", "svg"), ("그림 한 장", "canvas"))


_BOOKING_STEPS = (
    "브라우저가 켜지고 로그인 화면이 열립니다. 아무 이름으로 로그인한 뒤, "
    "앱에서 '로그인 완료'를 누릅니다.",
    "대시보드에서 남은 시간을 보여 주고, 열리기 직전에 알림을 냅니다.",
    "시각이 되면 앱이 예약 페이지를 한 번 엽니다. "
    "예매 버튼, 보안문자, 좌석이나 시간, 결제는 브라우저에서 직접 누릅니다.",
    "앱은 화면을 읽어 지금 단계와 할 일을 대시보드에 보여 줍니다.",
)
_WATCH_STEPS = (
    "내일 저녁 회차가 모두 매진된 방탈출 사이트가 열리고, 바라는 회차를 순위대로 적는 창이 뜹니다.",
    "'저장하고 감시 시작'을 누르면 앱이 몇 초마다 회차를 조회합니다. 브라우저는 켜지 않습니다.",
    "정한 간격마다 취소표가 늦은 회차부터 하나씩 나옵니다. 우선순위에 따라 알림이 옵니다.",
    "알림을 누르면 평소 쓰는 브라우저에서 그 날짜의 예약 페이지가 열립니다.",
)


def _guide(steps: tuple[str, ...]) -> Card:
    card = Card("이렇게 진행됩니다")
    for index, text in enumerate(steps, 1):
        card.body.addWidget(label(f"{index}. {text}", wrap=True))
    return card


def open_watch_site(day: dt.date, cancel_every: float) -> Any:
    """저녁 회차가 모두 매진된 사이트를 연다. 회차를 보기 시작하면 그 간격(초)마다 하나씩 풀린다."""
    # 연습할 때만 필요하므로 여기서 불러온다.
    from mock_server.catalog import create_server
    from mock_server.scenario import Scenario

    # 로그인을 거치면 사이트가 주소에 있던 테마와 날짜를 잊어 다른 회차가 보인다.
    scenario = Scenario(
        require_login=False,
        first_date=day,
        days=WATCH_DAYS,
        sold_out_from=dt.time(17, 30),
        cancel_every=cancel_every,
    )
    return create_server("escape", scenario).start()


def suggest_watch(server: Any, day: dt.date) -> WatchTask:
    """open_watch_site()로 연 사이트에서 저녁 회차를 바라는 감시 작업."""
    room = server.app.products[0]
    product = WatchProduct(id=room.id, branch=room.place, name=room.name)
    wishes = tuple(
        SlotPriority(product=product, dates=(day,), start=time)
        for time in (dt.time(19, 0), dt.time(20, 30), dt.time(17, 30))
    )
    return WatchTask(
        preference=ReservationPreference(
            provider=WATCH_PROVIDER, site_url=server.base_url, priorities=wishes
        ),
        interval_seconds=WATCH_INTERVAL,
    )


def practice_available() -> bool:
    return importlib.util.find_spec("mock_server") is not None


class PracticePage(Page):
    def __init__(self, context: AppContext) -> None:
        super().__init__(
            "연습하기",
            "이 PC 안에서만 열리는 모의 예약 사이트입니다. 실제 예약과 결제는 일어나지 않습니다.",
        )
        self._context = context
        self._servers: dict[str, Any] = {}
        self._plans: dict[str, str] = {}

        self.kind = QComboBox()
        for name, (title, *_) in KINDS.items():
            self.kind.addItem(title, name)
        self.kind.addItem("취소표 감시 (매진된 회차 기다리기)", WATCH)
        self.seconds = QSpinBox()
        self.seconds.setRange(5, 600)
        self.seconds.setValue(30)
        self.seconds.setSuffix("초 뒤")
        self.cancels = QSpinBox()
        self.cancels.setRange(5, 600)
        self.cancels.setValue(20)
        self.cancels.setSuffix("초마다")
        self.party = QSpinBox()
        self.party.setRange(1, 4)
        self.party.setValue(2)
        self.party.setSuffix("명")
        self.queue = QSpinBox()
        self.queue.setRange(0, 5000)
        self.queue.setSingleStep(100)
        self.queue.setValue(300)
        self.queue.setSuffix("명")
        self.captcha = QCheckBox("보안문자 화면 넣기 (직접 입력)")
        self.captcha.setChecked(True)
        self.rivals = QCheckBox("다른 사람도 함께 예매하기 (자리가 점점 줄어듦)")
        self.rivals.setChecked(True)
        self.seat_map = QComboBox()
        for title, value in _SEAT_MAPS:
            self.seat_map.addItem(title, value)
        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(10)
        grid.setColumnStretch(2, 1)
        self._shown_for: list[tuple[QWidget, set[str]]] = []
        """(부품, 그 부품을 보여 줄 연습)"""
        booking = set(KINDS)
        for r, (name, widget, kinds) in enumerate(
            (
                ("무엇을 연습할까요", self.kind, {*booking, WATCH}),
                ("예약이 열리는 때", self.seconds, booking),
                ("취소표가 나오는 간격", self.cancels, {WATCH}),
                ("인원", self.party, booking),
                ("앞에 있는 대기 인원", self.queue, booking),
                ("배치도 방식", self.seat_map, {"concert"}),
            )
        ):
            title = label(name)
            grid.addWidget(title, r, 0)
            grid.addWidget(widget, r, 1)
            self._shown_for += [(title, kinds), (widget, kinds)]
        self.start_button = button("연습 시작", self.start, "primary")
        self.stop_button = button("연습 사이트 닫기", self.close_servers)
        self._address = label("", "muted", wrap=True)
        card = Card("연습 조건")
        card.body.addLayout(grid)
        card.body.addWidget(self.captcha)
        card.body.addWidget(self.rivals)
        card.body.addSpacing(4)
        card.body.addLayout(row(self.start_button, self.stop_button, self._address))
        self.layout_.addWidget(card)
        for steps, kinds in ((_BOOKING_STEPS, booking), (_WATCH_STEPS, {WATCH})):
            guide = _guide(steps)
            self.layout_.addWidget(guide)
            self._shown_for.append((guide, kinds))
        self._shown_for += [(self.captcha, booking), (self.rivals, booking)]
        self.layout_.addStretch(1)
        self.kind.currentIndexChanged.connect(self._update)
        self._update()

    def _update(self) -> None:
        for widget, kinds in self._shown_for:
            widget.setVisible(self.kind.currentData() in kinds)
        self.stop_button.setEnabled(bool(self._servers))
        ready = practice_available()
        self.start_button.setEnabled(ready)
        if not ready:
            self._address.setText("이 설치본에는 연습용 사이트가 들어 있지 않습니다.")

    def start(self) -> ReservationPlan | None:
        """연습을 시작한다. 예약을 연습하면 그 예약을 돌려준다."""
        name = self.kind.currentData()
        if name == WATCH:
            self._start_watching()
            return None
        # 연습할 때만 필요하므로 여기서 불러온다.
        from mock_server.catalog import create_server
        from mock_server.scenario import Scenario

        title, provider, kind = KINDS[name]
        self._close(name)
        opens_in = float(self.seconds.value())
        scenario = Scenario(
            opens_in=opens_in,
            queue_ahead=self.queue.value(),
            queue_rate=max(20.0, self.queue.value() / 15),
            captcha=self.captcha.isChecked(),
            rivals_per_second=1.5 if self.rivals.isChecked() else 0.0,
            seat_map=self.seat_map.currentData(),
        )
        server = create_server(name, scenario).start()
        self._servers[name] = server
        evening = [dt.time(19, 0), dt.time(17, 30)]
        plan = ReservationPlan(
            id=f"practice-{uuid4().hex}",
            provider=provider,
            reservation_type=kind,
            product_name=f"연습 · {title.split(' ')[0]}",
            opening_datetime=self._context.now() + dt.timedelta(seconds=opens_in),
            preferred_time_slots=[] if name == "concert" else evening[:1],
            alternative_time_slots=[] if name == "concert" else evening[1:],
            party_size=self.party.value(),
            reservation_url=f"{server.base_url}/",
            notification_preferences=NotificationPreferences(lead_seconds=(10,)),
            seat_preferences=self._context.settings.seat_preferences,
        )
        self._plans[name] = plan.id
        self._context.save_plan(plan)
        self._context.start(plan)
        self._address.setText(f"{server.app.title}: {server.base_url}")
        self._update()
        self._context.chosen.emit(plan.id)
        self._context.go_to.emit("dashboard")
        return plan

    def _start_watching(self) -> None:
        """저녁 회차가 모두 매진된 사이트를 열고, 감시할 회차를 고르는 창을 띄운다."""
        self._close(WATCH)
        tomorrow = self._context.now().date() + dt.timedelta(days=1)
        server = open_watch_site(tomorrow, float(self.cancels.value()))
        self._servers[WATCH] = server
        self._context.set_practice_site(WATCH_PROVIDER, server.base_url)
        self._address.setText(f"{server.app.title}: {server.base_url}")
        self._update()
        self._context.edit_watch.emit(suggest_watch(server, tomorrow))

    def _close(self, name: str, *, leaving: bool = False) -> None:
        if plan_id := self._plans.pop(name, ""):
            self._context.bridge.stop(plan_id)
            self._context.delete_plan(plan_id)
        server = self._servers.pop(name, None)
        if server is None:
            return
        if name == WATCH:
            self._context.set_practice_site(WATCH_PROVIDER, "")
            # 사이트가 먼저 사라지면 감시가 없는 주소에 묻고 실패했다고 알린다.
            self._context.bridge.leave_site(server.base_url, server.stop)
        if name != WATCH or leaving:
            server.stop()

    def close_servers(self, *, leaving: bool = False) -> None:
        """leaving은 앱을 끝내는 중이라 엔진의 답을 기다릴 수 없다는 뜻이다."""
        for name in tuple(self._servers):
            self._close(name, leaving=leaving)
        self._address.setText("")
        self._update()
