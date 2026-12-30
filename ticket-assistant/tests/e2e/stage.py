"""실제 Chromium, 실제 오케스트레이터, 로컬 모의 서버를 묶은 시험 무대."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest
from playwright.async_api import Page

from mock_server.autopilot import Autopilot
from mock_server.catalog import create_server
from mock_server.scenario import Scenario
from mock_server.web import MockServer
from tests.processes import discard
from tests.support import Recorder, make_plan, until
from ticket_assistant.adapters.registry import default_registry
from ticket_assistant.browser.manager import BrowserManager, BrowserOptions
from ticket_assistant.config.settings import AppSettings
from ticket_assistant.core.events import AlertKind, AlertRaised, EventBus, SessionFinished
from ticket_assistant.core.orchestrator import Orchestrator
from ticket_assistant.core.session import UserCommand
from ticket_assistant.core.state_machine import State
from ticket_assistant.models import HistoryEntry, ReservationPlan, ReservationType
from ticket_assistant.services.clock import SystemClock
from ticket_assistant.services.repository import Repository

PROVIDERS = {
    "concert": ("mock_ticket", ReservationType.SEAT_BASED),
    "escape": ("mock_escape", ReservationType.TIME_SLOT_BASED),
    "booking": ("mock_booking", ReservationType.CAPACITY_BASED),
}
FAST = {
    "login_lead": dt.timedelta(0),
    "observe_interval": 0.05,
    "unknown_grace": 1.0,
    "retry_delay": 0.1,
}


class Stage:
    def __init__(self, folder: Path, **overrides) -> None:
        self.bus = EventBus()
        self.seen = Recorder(self.bus)
        self.repository = Repository(folder / "test.db")
        self.browser = BrowserManager(BrowserOptions(headless=True), self.bus)
        self.settings = AppSettings()
        self.clock = SystemClock()
        self.orchestrator = Orchestrator(
            default_registry(),
            self.repository,
            self.browser,
            self.clock,
            self.bus,
            self.settings,
            session_overrides=FAST | overrides,
        )
        self._servers: list[MockServer] = []

    def serve(self, name: str, **scenario) -> MockServer:
        server = create_server(name, Scenario(**scenario)).start()
        self._servers.append(server)
        return server

    def start(self, server: MockServer, **changes) -> ReservationPlan:
        """모의 서버가 열리는 시각에 맞춰 예약을 시작한다."""
        name = next(n for n in PROVIDERS if type(server.app).__name__.lower().startswith(n))
        provider, kind = PROVIDERS[name]
        opening = self.clock.now() + dt.timedelta(
            seconds=max(0.0, server.app.seconds_until_open)  # type: ignore[attr-defined]
        )
        plan = make_plan(
            **{
                "provider": provider,
                "reservation_type": kind,
                "product_name": server.app.title,
                "reservation_url": server.base_url + "/",
                "opening_datetime": opening,
            }
            | changes
        )
        self.orchestrator.start(plan)
        return plan

    def skip_to_opening(self, plan: ReservationPlan, server: MockServer, left: float) -> None:
        """오픈이 left초 남은 때로 앱과 서버의 시계를 함께 옮긴다."""
        skipped = (plan.opening_datetime - self.clock.now()).total_seconds() - left
        self.clock.offset_seconds += skipped
        server.app.started_at -= skipped

    # 관찰 -------------------------------------------------------------------

    def state(self, plan: ReservationPlan) -> State:
        session = self.orchestrator.session(plan.id)
        if session is not None:
            return session.state
        entry = self.entry(plan)
        return State(entry.final_state) if entry else State.IDLE

    def entry(self, plan: ReservationPlan) -> HistoryEntry | None:
        finished = [e for e in self.seen.of(SessionFinished) if e.plan_id == plan.id]
        return finished[-1].entry if finished else None

    def path(self, plan: ReservationPlan) -> list[str]:
        """지나온 상태를 순서대로."""
        entry = self.entry(plan)
        assert entry is not None
        return [step.to_state for step in entry.steps]

    def alerts(self, plan: ReservationPlan, kind: AlertKind | None = None) -> list[str]:
        return [
            alert.title.split(" · ")[0]
            for alert in self.seen.of(AlertRaised)
            if alert.plan_id == plan.id and kind in (None, alert.kind)
        ]

    async def reach(self, plan: ReservationPlan, state: State, timeout: float = 15.0) -> None:
        try:
            await until(lambda: self.state(plan) is state, timeout)
        except TimeoutError:
            entry = self.entry(plan)
            detail = entry.reason if entry else ""
            pytest.fail(f"{state} 상태가 되지 않았습니다. 현재 {self.state(plan)} {detail}")

    async def finish(self, plan: ReservationPlan, timeout: float = 30.0) -> HistoryEntry:
        await until(lambda: self.entry(plan) is not None, timeout)
        entry = self.entry(plan)
        assert entry is not None
        return entry

    async def page(self, plan: ReservationPlan) -> Page:
        """예약이 지금 쓰는 화면. 예약 페이지를 다 열 때까지 기다린다."""

        def ready() -> bool:
            session = self.orchestrator.session(plan.id)
            return session is not None and session.opened

        await until(ready, 15)
        page = self.browser.tabs(plan.id).active
        assert page is not None
        return page

    async def pilot(self, plan: ReservationPlan) -> Autopilot:
        return Autopilot(await self.page(plan))

    def answer(self, server: MockServer) -> str:
        """사람이 그림을 보고 읽었을 보안문자. 서버에 저장된 정답을 그대로 쓴다."""
        return next(s.auth_answer for s in server.app.sessions.values() if s.auth_answer)

    def send(self, plan: ReservationPlan, command: UserCommand) -> None:
        self.orchestrator.send(plan.id, command)

    async def close(self) -> None:
        await discard(self.browser)
        await self.orchestrator.shutdown()
        for server in self._servers:
            server.stop()
