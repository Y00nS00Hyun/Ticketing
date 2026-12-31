"""브라우저 없이 세션의 순서와 오류 처리를 확인한다."""

import asyncio
import datetime as dt

import pytest

from tests.support import NOON, FakeBrowser, FakeClock, Recorder, make_plan, until
from ticket_assistant.adapters import default_registry
from ticket_assistant.browser.manager import NavigationResult
from ticket_assistant.core.errors import (
    BrowserUnavailableError,
    NavigationFailedError,
    NavigationInterruptedError,
)
from ticket_assistant.core.events import (
    AlertKind,
    AlertRaised,
    EventBus,
    GuidanceChanged,
    StateChanged,
)
from ticket_assistant.core.session import (
    ReservationSession,
    SessionConfig,
    UserCommand,
    available_commands,
)
from ticket_assistant.core.state_machine import State

MELON = {
    "provider": "melon_ticket",
    "reservation_url": "https://ticket.melon.com/performance/index.htm",
}


def make_session(browser=None, *, starts_before=30.0, config=None, external=None, **changes):
    plan = make_plan(**(MELON | changes))
    bus = EventBus()
    recorder = Recorder(bus)
    clock = FakeClock(NOON - dt.timedelta(seconds=starts_before))
    browser = browser or FakeBrowser()
    session = ReservationSession(
        plan,
        default_registry().get(plan.provider),
        browser,
        clock,
        bus,
        config or SessionConfig(observe=False),
        external or (lambda url: True),
    )
    return session, browser, clock, recorder


def states(recorder):
    return [event.transition.target for event in recorder.of(StateChanged)]


async def finish(session, *commands):
    task = asyncio.create_task(session.run())
    for state, command in commands:
        await until(lambda state=state: session.state is state)
        session.send(command)
    return await asyncio.wait_for(task, 5)


async def test_manual_reservation_from_waiting_to_completed():
    session, browser, _, recorder = make_session()
    entry = await finish(
        session,
        (State.USER_SELECTION, UserCommand.SELECTION_DONE),
        (State.USER_CONFIRMATION, UserCommand.MARK_COMPLETED),
    )
    assert states(recorder) == [
        State.INITIALIZING,
        State.WAITING_FOR_OPEN,
        State.LOGIN_REQUIRED,
        State.WAITING_FOR_OPEN,
        State.USER_SELECTION,
        State.USER_CONFIRMATION,
        State.COMPLETED,
    ]
    assert entry.final_state == "COMPLETED"
    assert len(entry.steps) == 7
    # 로그인 화면 한 번, 예약 페이지 한 번만 연다.
    assert browser.opened == ["https://ticket.melon.com/", MELON["reservation_url"]]


async def test_page_opens_at_the_opening_time_not_before():
    session, browser, clock, _ = make_session(starts_before=900)
    opened_at = {}
    original = browser.open

    async def spy(plan_id, url, **options):
        opened_at[url] = clock.now()
        return await original(plan_id, url, **options)

    browser.open = spy
    await finish(session, (State.USER_SELECTION, UserCommand.MARK_COMPLETED))
    assert opened_at["https://ticket.melon.com/"] == NOON - dt.timedelta(minutes=10)
    assert opened_at[MELON["reservation_url"]] == NOON


async def test_browser_is_ready_one_minute_before_the_opening():
    session, browser, clock, _ = make_session(
        starts_before=600, config=SessionConfig(observe=False, login_lead=dt.timedelta(0))
    )
    ready_at = []

    async def prepare(plan_id):
        ready_at.append(clock.now())
        assert browser.opened == []

    browser.prepare = prepare
    await finish(session, (State.USER_SELECTION, UserCommand.MARK_FAILED))
    assert ready_at == [NOON - dt.timedelta(seconds=60)]


async def test_browser_that_cannot_start_is_reported_before_the_opening():
    browser = FakeBrowser()
    browser.launch_error = BrowserUnavailableError("브라우저를 실행하지 못했습니다.")
    session, _, clock, recorder = make_session(
        browser, starts_before=600, config=SessionConfig(observe=False, login_lead=dt.timedelta(0))
    )
    entry = await finish(session)
    assert entry.final_state == "FAILED"
    assert clock.now() < NOON - dt.timedelta(seconds=58)
    assert recorder.of(AlertRaised)[-1].kind is AlertKind.PROBLEM


async def test_alerts_before_and_at_opening():
    session, _, _, recorder = make_session(starts_before=120)
    await finish(session, (State.USER_SELECTION, UserCommand.MARK_COMPLETED))
    kinds = [alert.kind for alert in recorder.of(AlertRaised)]
    assert kinds == [
        AlertKind.ACTION,  # 로그인
        AlertKind.BEFORE_OPEN,  # 60초 전
        AlertKind.BEFORE_OPEN,  # 10초 전
        AlertKind.OPENED,
    ]


async def test_confirming_login_returns_to_waiting():
    session, _, _, recorder = make_session(starts_before=300)
    task = asyncio.create_task(session.run())
    await until(lambda: session.state is State.LOGIN_REQUIRED)
    session.send(UserCommand.CONFIRM_LOGIN)
    await until(lambda: session.state is State.USER_SELECTION)
    session.stop("시험 끝")
    await task
    reasons = [e.transition.reason for e in recorder.of(StateChanged)]
    assert "로그인을 마쳤습니다." in reasons


@pytest.mark.parametrize("status", [403, 429, 451])
async def test_access_restriction_stops_without_retry(status):
    browser = FakeBrowser(200, status)
    session, _, _, recorder = make_session(browser)
    entry = await finish(session)
    assert entry.final_state == "FAILED"
    assert f"HTTP {status}" in entry.reason
    assert browser.opened.count(MELON["reservation_url"]) == 1
    assert recorder.of(AlertRaised)[-1].kind is AlertKind.PROBLEM


async def test_network_errors_retry_with_growing_delay_then_recover():
    failure = NavigationFailedError("끊김")
    browser = FakeBrowser(200, failure, 503)
    session, _, clock, _ = make_session(browser)
    await finish(session, (State.USER_SELECTION, UserCommand.MARK_COMPLETED))
    assert browser.opened.count(MELON["reservation_url"]) == 3
    assert clock.now() == NOON + dt.timedelta(seconds=2 + 4)


async def test_gives_up_after_three_attempts():
    failure = NavigationFailedError("끊김")
    browser = FakeBrowser(200, failure, failure, failure, failure)
    session, _, _, _ = make_session(browser)
    entry = await finish(session)
    assert entry.final_state == "FAILED"
    assert "3번 시도" in entry.reason
    assert browser.opened.count(MELON["reservation_url"]) == 3


async def test_server_requested_delay_is_respected_within_a_limit():
    browser = FakeBrowser(200, NavigationResult(503, retry_after=20), NavigationResult(503, 600))
    session, _, clock, _ = make_session(browser)
    await finish(session, (State.USER_SELECTION, UserCommand.MARK_COMPLETED))
    assert clock.now() == NOON + dt.timedelta(seconds=20 + 30)


async def test_slow_answer_is_waited_for_instead_of_asking_again():
    """기다리던 요청을 끊고 다시 보내면, 늘 그만큼 걸리는 서버의 페이지는 끝내 열리지 않는다."""
    browser = FakeBrowser()
    browser.answer_times[MELON["reservation_url"]] = 90
    session, _, _, recorder = make_session(browser)
    entry = await finish(session, (State.USER_SELECTION, UserCommand.MARK_COMPLETED))
    assert entry.final_state == "COMPLETED"
    assert browser.opened.count(MELON["reservation_url"]) == 1
    assert any("응답을 기다리는" in event.message for event in recorder.of(GuidanceChanged))


async def test_slow_login_page_does_not_delay_the_opening():
    browser = FakeBrowser()
    answer = browser.open

    async def open_slowly(plan_id, url, **options):
        if url != MELON["reservation_url"]:
            await asyncio.sleep(10)
        return await answer(plan_id, url, **options)

    browser.open = open_slowly
    session, _, _, _ = make_session(browser, starts_before=0.3)
    entry = await finish(session, (State.USER_SELECTION, UserCommand.MARK_COMPLETED))
    assert entry.final_state == "COMPLETED"
    assert browser.opened == [MELON["reservation_url"]]


async def test_pressing_reopen_again_while_it_opens_changes_nothing():
    """답이 늦어 답답할 때 또 눌러도, 방금 열린 화면을 다시 열어 대기 순서를 잃지 않는다."""
    browser = FakeBrowser()
    session, _, _, _ = make_session(browser, starts_before=0)
    running = asyncio.create_task(session.run())
    await until(lambda: session.state is State.USER_SELECTION)
    answered, answer = asyncio.Event(), browser.open

    async def open_slowly(*args, **options):
        await answered.wait()
        return await answer(*args, **options)

    browser.open = open_slowly
    for _ in range(2):
        for _ in range(2):
            session.send(UserCommand.REOPEN_PAGE)
        await asyncio.sleep(0.05)
        assert not session.opened, "여는 동안에는 그 단추가 보이지 않아야 한다"
    answered.set()
    await until(lambda: session.opened)
    await asyncio.sleep(0.05)
    assert browser.opened == [MELON["reservation_url"]] * 2
    session.stop("시험 끝")
    await running


async def test_page_is_not_opened_over_one_the_user_got_into():
    """앱이 다시 열기를 기다리는 사이에 사용자가 들어갔으면, 또 열어 대기열에서 밀어내지 않는다."""
    browser = FakeBrowser(200, 503)
    browser.tab_taken.set()
    session, _, _, _ = make_session(browser)
    await finish(session, (State.USER_SELECTION, UserCommand.MARK_COMPLETED))
    assert browser.opened.count(MELON["reservation_url"]) == 1


async def test_reload_during_the_opening_opens_again_soon():
    browser = FakeBrowser(200, NavigationInterruptedError("끊김"))
    session, _, clock, _ = make_session(browser)
    await finish(session, (State.USER_SELECTION, UserCommand.MARK_COMPLETED))
    assert browser.opened.count(MELON["reservation_url"]) == 2
    assert clock.now() == NOON + dt.timedelta(seconds=1)


async def test_constant_reloading_hands_the_tab_over_instead_of_failing():
    browser = FakeBrowser(200, *[NavigationInterruptedError("끊김")] * 3)
    session, _, _, recorder = make_session(browser)
    running = asyncio.create_task(session.run())
    await until(lambda: session.opened)
    assert browser.opened.count(MELON["reservation_url"]) == 3
    assert session.state is State.WAITING_FOR_OPEN, "열리지 않았는데 열었다고 적었다"
    assert "아직 열리지 않았습니다" in recorder.of(AlertRaised)[-1].title
    assert "'페이지 다시 열기'" in recorder.of(GuidanceChanged)[-1].message
    session.send(UserCommand.REOPEN_PAGE)
    await until(lambda: session.state is State.USER_SELECTION)
    session.stop("시험 끝")
    await running


async def test_wrong_host_is_refused_before_opening_anything():
    session, browser, _, _ = make_session(reservation_url="https://ticket.melon.com.evil.com/")
    entry = await finish(session)
    assert entry.final_state == "FAILED"
    assert "공식 주소가 아닙니다" in entry.reason
    assert browser.opened == []


async def test_missing_browser_is_reported_at_the_start():
    browser = FakeBrowser()
    browser.installed = False
    session, _, clock, _ = make_session(browser, starts_before=3600)
    entry = await finish(session)
    assert "설치돼 있지 않습니다" in entry.reason
    assert clock.slept == 0


async def test_stop_takes_effect_immediately_while_waiting():
    session, _, _, _ = make_session(starts_before=10**7)
    task = asyncio.create_task(session.run())
    await until(lambda: session.state is State.WAITING_FOR_OPEN)
    session.stop("긴급 중단했습니다.")
    assert session.state is State.STOPPED
    entry = await asyncio.wait_for(task, 1)
    assert (entry.final_state, entry.reason) == ("STOPPED", "긴급 중단했습니다.")


async def test_stop_interrupts_a_hanging_page_load():
    browser = FakeBrowser()
    never = asyncio.Event()

    async def hang(plan_id, url, **_):
        browser.opened.append(url)
        await never.wait()

    browser.open = hang
    session, _, _, _ = make_session(browser, starts_before=0)
    task = asyncio.create_task(session.run())
    await until(lambda: bool(browser.opened))
    session.stop("중단")
    assert (await asyncio.wait_for(task, 1)).final_state == "STOPPED"


async def test_stop_before_the_first_step_still_leaves_a_record():
    session, browser, _, _ = make_session()
    task = asyncio.create_task(session.run())
    session.stop("바로 중단")
    entry = await asyncio.wait_for(task, 1)
    assert entry.final_state == "STOPPED"
    assert browser.opened == []


async def test_commands_after_the_end_are_ignored():
    session, _, _, _ = make_session()
    await finish(session, (State.USER_SELECTION, UserCommand.MARK_FAILED))
    session.send(UserCommand.MARK_COMPLETED)
    session.stop("늦은 중단")
    assert session.state is State.FAILED


async def test_user_can_go_back_and_reopen():
    session, browser, _, _ = make_session()
    await finish(
        session,
        (State.USER_SELECTION, UserCommand.SELECTION_DONE),
        (State.USER_CONFIRMATION, UserCommand.BACK_TO_SELECTION),
        (State.USER_SELECTION, UserCommand.REOPEN_PAGE),
        (State.USER_SELECTION, UserCommand.MARK_COMPLETED),
    )
    assert browser.opened.count(MELON["reservation_url"]) == 2


async def test_losing_the_browser_tells_the_user_what_to_do():
    session, browser, _, recorder = make_session()
    task = asyncio.create_task(session.run())
    await until(lambda: session.state is State.USER_SELECTION)
    browser.lose()
    assert session.state is State.USER_SELECTION
    assert "페이지 다시 열기" in recorder.of(AlertRaised)[-1].message
    session.stop("끝")
    await task
    assert browser.lost_callbacks == []


async def test_system_browser_mode_never_touches_the_app_browser():
    opened = []
    session, browser, _, _ = make_session(
        config=SessionConfig(observe=True, use_system_browser=True),
        external=lambda url: opened.append(url) or True,
    )
    assert not session.observing
    await finish(session, (State.USER_SELECTION, UserCommand.MARK_COMPLETED))
    assert browser.opened == []
    assert opened == ["https://ticket.melon.com/", MELON["reservation_url"]]


async def test_unexpected_error_is_contained():
    browser = FakeBrowser(200, ZeroDivisionError("내부 오류"))
    session, _, _, _ = make_session(browser)
    entry = await finish(session)
    assert entry.final_state == "FAILED"
    assert "예상하지 못한 오류" in entry.reason


def test_buttons_follow_the_state():
    def commands(state, opened=True, observing=False, can_observe=True):
        return set(
            available_commands(state, opened=opened, observing=observing, can_observe=can_observe)
        )

    assert commands(State.WAITING_FOR_OPEN, opened=False) == set()
    assert commands(State.LOGIN_REQUIRED, opened=False) == {UserCommand.CONFIRM_LOGIN}
    assert UserCommand.MARK_COMPLETED in commands(State.USER_CONFIRMATION)
    assert UserCommand.TAKE_CONTROL in commands(State.USER_SELECTION, observing=True)
    assert UserCommand.RESUME_OBSERVING in commands(State.USER_SELECTION)
    assert commands(State.COMPLETED) == set()


def test_page_reading_buttons_are_hidden_when_reading_is_not_allowed():
    shown = available_commands(
        State.USER_SELECTION, opened=True, observing=False, can_observe=False
    )
    assert not {UserCommand.TAKE_CONTROL, UserCommand.RESUME_OBSERVING} & set(shown)


async def test_alerts_stay_inside_the_app_when_the_provider_alert_is_off():
    session, _, _, recorder = make_session(config=SessionConfig(observe=False, alerts=False))
    await finish(session, (State.USER_SELECTION, UserCommand.MARK_COMPLETED))
    alerts = recorder.of(AlertRaised)
    assert alerts
    assert not any(alert.desktop or alert.sound for alert in alerts)
