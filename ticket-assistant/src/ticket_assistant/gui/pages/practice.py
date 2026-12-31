"""연습하기: 이 PC 안의 모의 예약 사이트로 전체 과정을 직접 따라 해 본다."""

from __future__ import annotations

import datetime as dt
import importlib.util
from typing import Any
from uuid import uuid4

from PySide6.QtWidgets import QCheckBox, QComboBox, QGridLayout, QSpinBox

from ticket_assistant.gui.context import AppContext
from ticket_assistant.gui.widgets import Card, Page, button, label, row
from ticket_assistant.models import (
    NotificationPreferences,
    ReservationPlan,
    ReservationType,
)

KINDS = {
    "concert": ("공연 (좌석 고르기)", "mock_ticket", ReservationType.SEAT_BASED),
    "escape": ("방탈출 (회차 고르기)", "mock_escape", ReservationType.TIME_SLOT_BASED),
    "booking": ("식당 (인원과 시간 고르기)", "mock_booking", ReservationType.CAPACITY_BASED),
}
_SEAT_MAPS = (("버튼", "dom"), ("벡터 그림", "svg"), ("그림 한 장", "canvas"))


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
        self.seconds = QSpinBox()
        self.seconds.setRange(5, 600)
        self.seconds.setValue(30)
        self.seconds.setSuffix("초 뒤")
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
        self._seat_map_label = label("배치도 방식")
        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(10)
        grid.setColumnStretch(2, 1)
        for r, (name, widget) in enumerate(
            (
                (label("무엇을 연습할까요"), self.kind),
                (label("예약이 열리는 때"), self.seconds),
                (label("인원"), self.party),
                (label("앞에 있는 대기 인원"), self.queue),
                (self._seat_map_label, self.seat_map),
            )
        ):
            grid.addWidget(name, r, 0)
            grid.addWidget(widget, r, 1)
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
        guide = Card("이렇게 진행됩니다")
        for index, text in enumerate(
            (
                "브라우저가 켜지고 로그인 화면이 열립니다. 아무 이름으로 로그인한 뒤, "
                "앱에서 '로그인 완료'를 누릅니다.",
                "대시보드에서 남은 시간을 보여 주고, 열리기 직전에 알림을 냅니다.",
                "시각이 되면 앱이 예약 페이지를 한 번 엽니다. "
                "예매 버튼, 보안문자, 좌석이나 시간, 결제는 브라우저에서 직접 누릅니다.",
                "앱은 화면을 읽어 지금 단계와 할 일을 대시보드에 보여 줍니다.",
            ),
            1,
        ):
            guide.body.addWidget(label(f"{index}. {text}", wrap=True))
        self.layout_.addWidget(guide)
        self.layout_.addStretch(1)
        self.kind.currentIndexChanged.connect(self._update)
        self._update()

    def _update(self) -> None:
        seats = self.kind.currentData() == "concert"
        self._seat_map_label.setVisible(seats)
        self.seat_map.setVisible(seats)
        self.stop_button.setEnabled(bool(self._servers))
        ready = practice_available()
        self.start_button.setEnabled(ready)
        if not ready:
            self._address.setText("이 설치본에는 연습용 사이트가 들어 있지 않습니다.")

    def start(self) -> ReservationPlan:
        # 연습할 때만 필요하므로 여기서 불러온다.
        from mock_server.catalog import create_server
        from mock_server.scenario import Scenario

        name = self.kind.currentData()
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

    def _close(self, name: str) -> None:
        if plan_id := self._plans.pop(name, ""):
            self._context.bridge.stop(plan_id)
            self._context.delete_plan(plan_id)
        if server := self._servers.pop(name, None):
            server.stop()

    def close_servers(self) -> None:
        for name in tuple(self._servers):
            self._close(name)
        self._address.setText("")
        self._update()
