"""연습하기: 창에서 시작한 예약을 모의 사이트에서 끝까지 진행하고 화면이 따라오는지 본다.

브라우저 조작은 사용자가 할 일이므로, 시험에서는 모의 서버 전용 자동 사용자가 대신한다.
"""

from __future__ import annotations

import pytest
from playwright.async_api import Page

from mock_server.autopilot import Autopilot
from tests.gui.desk import Desk, buttons, click, rows
from tests.support import until
from ticket_assistant.core.state_machine import State

pytestmark = pytest.mark.e2e


class Visitor:
    """연습 예약의 브라우저 앞에 앉은 사람."""

    def __init__(self, desk: Desk, plan_id: str, server) -> None:
        self._desk, self._plan_id, self._app = desk, plan_id, server.app

    async def _page(self) -> Page:
        orchestrator = self._desk.engine.orchestrator

        def ready() -> bool:
            session = orchestrator.session(self._plan_id)
            return session is not None and session.opened

        await until(ready, 20)
        page = self._desk.engine.browser.tabs(self._plan_id).active
        assert page is not None
        return page

    async def _reach(self, state: State) -> None:
        orchestrator = self._desk.engine.orchestrator

        def there() -> bool:
            session = orchestrator.session(self._plan_id)
            return session is not None and session.state is state

        await until(there, 15)

    def _answer(self) -> str:
        return next(s.auth_answer for s in self._app.sessions.values() if s.auth_answer)

    async def book_concert(self) -> str:
        pilot = Autopilot(await self._page())
        window = await pilot.start_booking(popup=True)
        await self._reach(State.LOGIN_REQUIRED)
        await window.login()
        await self._reach(State.AUTH_REQUIRED)
        await window.answer_challenge(self._answer())
        await self._reach(State.SEAT_MAP_READY)
        await window.pick_seats_by_image(2)
        await window.submit_selection()
        await self._reach(State.USER_CONFIRMATION)
        return await window.pay()

    async def book_slot(self, time: str) -> str:
        pilot = Autopilot(await self._page())
        await self._reach(State.LOGIN_REQUIRED)
        await pilot.login()
        await self._reach(State.USER_SELECTION)
        await pilot.pick_slot(time)
        await self._reach(State.USER_CONFIRMATION)
        return await pilot.pay()


def begin(desk: Desk, kind: str, **choices):
    page = desk.window.practice
    desk.window.go_to("practice")
    page.kind.setCurrentIndex(page.kind.findData(kind))
    page.seconds.setValue(5)
    page.queue.setValue(choices.get("queue", 0))
    page.rivals.setChecked(False)
    page.captcha.setChecked(choices.get("captcha", False))
    plan = page.start()
    return plan, page._servers[kind]


def test_concert_from_start_to_finish(desk, qtbot):
    plan, server = begin(desk, "concert", queue=60, captcha=True)
    assert desk.window.dashboard.isVisible(), "연습을 시작하면 진행 상황이 보여야 한다"

    order = desk.engine.submit(Visitor(desk, plan.id, server).book_concert())
    qtbot.waitUntil(order.done, timeout=50_000)
    assert order.result() in server.app.ledger.orders
    qtbot.waitUntil(lambda: desk.state(plan) is State.COMPLETED)

    passed = list(dict.fromkeys(desk.context.live(plan.id).passed))
    assert passed == [
        State.INITIALIZING,
        State.WAITING_FOR_OPEN,
        State.LOGIN_REQUIRED,
        State.QUEUE_WAITING,
        State.AUTH_REQUIRED,
        State.SEAT_MAP_READY,
        State.USER_SELECTION,
        State.USER_CONFIRMATION,
        State.COMPLETED,
    ]
    board = desk.window.dashboard.board
    assert board._track.accessibleName() == "진행 단계 완료"
    assert "다시 시작" in buttons(board)
    qtbot.waitUntil(lambda: len(rows(desk.window.history.table)) == 1)
    assert rows(desk.window.history.table)[0][2] == State.COMPLETED.label


@pytest.mark.parametrize(
    ("kind", "best"), [("escape", "추천: 19:00 (희망 1)"), ("booking", "추천: 19:00 (희망 1)")]
)
def test_slot_bookings_fill_the_comparison(desk, qtbot, kind, best):
    plan, server = begin(desk, kind)
    order = desk.engine.submit(Visitor(desk, plan.id, server).book_slot("19:00"))
    slots = desk.window.slots
    slots.choose(plan.id)
    qtbot.waitUntil(lambda: slots._summary.text() == best, timeout=40_000)
    assert len(rows(slots.table)) > 3
    qtbot.waitUntil(order.done, timeout=30_000)
    assert order.result() in server.app.ledger.orders
    qtbot.waitUntil(lambda: desk.state(plan) is State.COMPLETED)


def test_practice_site_can_be_closed_midway(desk, qtbot):
    earlier = desk.plan(hours=1)
    desk.window.dashboard.select(earlier.id)
    plan, _ = begin(desk, "concert")
    assert desk.window.dashboard.current().id == plan.id, "먼저 고른 예약이 그대로 보인다"
    qtbot.waitUntil(lambda: desk.context.live(plan.id).active)
    desk.window.go_to("practice")
    click(desk.window.practice, "연습 사이트 닫기")
    qtbot.waitUntil(lambda: not desk.engine.orchestrator.active_plan_ids)
    assert desk.context.plans == [earlier]
    assert not desk.window.practice.stop_button.isEnabled()


def test_starting_again_replaces_the_previous_practice(desk, qtbot):
    first, _ = begin(desk, "escape")
    second, _ = begin(desk, "escape")
    assert [plan.id for plan in desk.context.plans] == [second.id]
    qtbot.waitUntil(lambda: desk.engine.orchestrator.active_plan_ids == (second.id,))
    assert first.id != second.id


def test_missing_practice_sites_are_explained(desk, monkeypatch):
    """연습용 사이트를 빼고 배포한 설치본에서도 화면이 깨지지 않는다."""
    monkeypatch.setattr("ticket_assistant.gui.pages.practice.practice_available", lambda: False)
    page = desk.window.practice
    page._update()
    assert not page.start_button.isEnabled()
    assert "들어 있지 않습니다" in page._address.text()
