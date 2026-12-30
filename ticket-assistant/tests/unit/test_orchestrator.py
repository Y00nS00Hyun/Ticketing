"""예약 여러 건의 시작, 중단, 기록을 브라우저 없이 확인한다."""

import asyncio
import datetime as dt

import pytest

from tests.support import NOON, FakeBrowser, FakeClock, Recorder, make_plan, until
from ticket_assistant.adapters import default_registry
from ticket_assistant.config.settings import AppSettings, ProviderSettings
from ticket_assistant.core.errors import PolicyViolationError
from ticket_assistant.core.events import AlertRaised, EventBus, SessionFinished
from ticket_assistant.core.orchestrator import Orchestrator
from ticket_assistant.core.policy import Capability
from ticket_assistant.core.session import UserCommand
from ticket_assistant.core.state_machine import State
from ticket_assistant.services.repository import Repository

GENERIC = {"provider": "generic", "reservation_url": "https://example.com/book"}


class WaitingClock(FakeClock):
    """오픈 시각이 오지 않는 시계. 예약이 계속 기다린다."""

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(3600)


@pytest.fixture
def office(tmp_path):
    return Office(tmp_path)


class Office:
    def __init__(self, folder, settings=None, clock=None):
        self.bus = EventBus()
        self.seen = Recorder(self.bus)
        self.repository = Repository(folder / "test.db")
        self.browser = FakeBrowser()
        self.orchestrator = Orchestrator(
            default_registry(),
            self.repository,
            self.browser,
            clock or WaitingClock(NOON - dt.timedelta(hours=1)),
            self.bus,
            settings or AppSettings(),
        )

    @property
    def finished(self):
        return self.seen.of(SessionFinished)


async def test_restarting_right_after_a_stop_keeps_the_new_session(office):
    plan = make_plan(**GENERIC)
    office.repository.save_plan(plan)
    office.orchestrator.start(plan)
    await until(lambda: office.orchestrator.session(plan.id).state is State.WAITING_FOR_OPEN)
    first = office.orchestrator.session(plan.id)
    office.orchestrator.stop(plan.id)
    office.orchestrator.start(plan)
    second = office.orchestrator.session(plan.id)
    assert second is not first
    await until(lambda: len(office.finished) == 1)
    assert office.finished[0].replaced
    assert office.orchestrator.session(plan.id) is second
    assert office.repository.plan(plan.id).armed, "새로 기다리는 예약이 꺼진 것으로 저장됐다"
    office.orchestrator.stop(plan.id)
    await until(lambda: len(office.finished) == 2)
    assert not office.finished[1].replaced
    assert not office.repository.plan(plan.id).armed
    assert [e.final_state for e in office.repository.history()] == ["STOPPED", "STOPPED"]


async def test_starting_twice_does_not_open_a_second_session(office):
    plan = make_plan(**GENERIC)
    office.orchestrator.start(plan)
    session = office.orchestrator.session(plan.id)
    office.orchestrator.start(plan)
    assert office.orchestrator.session(plan.id) is session
    await office.orchestrator.shutdown()


async def test_emergency_stop_ends_every_plan_at_once(office):
    plans = [make_plan(**GENERIC, product_name=f"예약 {n}") for n in range(5)]
    for plan in plans:
        office.orchestrator.start(plan)
    await until(
        lambda: all(
            office.orchestrator.session(p.id).state is State.WAITING_FOR_OPEN for p in plans
        )
    )
    assert office.orchestrator.emergency_stop() == 5
    assert {office.orchestrator.session(p.id).state for p in plans} == {State.STOPPED}
    await until(lambda: len(office.finished) == 5)
    assert office.orchestrator.emergency_stop() == 0


async def test_changes_made_on_the_screen_are_not_undone(office):
    """시작 요청이 엔진에 닿기 전이나 기다리는 동안 화면에서 고친 내용을 되돌리지 않는다."""
    plan = make_plan(**GENERIC)
    office.repository.save_plan(plan.model_copy(update={"party_size": 4}))
    office.orchestrator.start(plan)
    office.repository.save_plan(
        office.repository.plan(plan.id).model_copy(update={"memo": "새 메모"})
    )
    office.orchestrator.stop(plan.id)
    await until(lambda: bool(office.finished))
    stored = office.repository.plan(plan.id)
    assert (stored.party_size, stored.memo, stored.armed) == (4, "새 메모", False)


async def test_deleted_plan_does_not_come_back(office):
    plan = make_plan(**GENERIC)
    office.repository.save_plan(plan)
    office.repository.delete_plan(plan.id)
    office.orchestrator.start(plan)
    office.orchestrator.stop(plan.id)
    await until(lambda: bool(office.finished))
    assert office.repository.plans() == []


async def test_closing_the_app_keeps_waiting_plans_for_the_next_run(office):
    plan = make_plan(**GENERIC)
    office.repository.save_plan(plan)
    office.orchestrator.start(plan)
    await until(lambda: office.orchestrator.session(plan.id).state is State.WAITING_FOR_OPEN)
    await office.orchestrator.shutdown()
    assert office.repository.plan(plan.id).armed
    assert office.finished[0].entry.reason == "앱을 종료했습니다."
    assert office.browser.closed


@pytest.mark.parametrize(
    "chosen",
    [
        ProviderSettings(enabled=False),
        ProviderSettings(capabilities={Capability.OPEN_PAGE.value: False}),
    ],
    ids=["예약처 끔", "페이지 열기 끔"],
)
async def test_switched_off_provider_is_refused(tmp_path, chosen):
    office = Office(tmp_path, AppSettings(providers={"generic": chosen}))
    with pytest.raises(PolicyViolationError, match="꺼져 있습니다"):
        office.orchestrator.start(make_plan(**GENERIC))
    assert office.orchestrator.active_plan_ids == ()
    assert office.repository.plans() == []


async def test_provider_alert_switch_reaches_the_session(tmp_path):
    silent = ProviderSettings(capabilities={Capability.ALERT.value: False})
    office = Office(
        tmp_path,
        AppSettings(providers={"generic": silent}),
        FakeClock(NOON - dt.timedelta(minutes=5)),
    )
    plan = make_plan(**GENERIC)
    office.orchestrator.start(plan)
    await until(lambda: office.orchestrator.session(plan.id).state is State.USER_SELECTION)
    office.orchestrator.send(plan.id, UserCommand.MARK_FAILED)
    await until(lambda: bool(office.finished))
    alerts = office.seen.of(AlertRaised)
    assert alerts
    assert not any(alert.desktop or alert.sound for alert in alerts)
