"""대시보드: 남은 시간, 진행 단계, 지금 할 일."""

import datetime as dt

import pytest

from tests.gui.desk import OPENED, READING, buttons, click, rows
from ticket_assistant.core.events import (
    BrowserStatusChanged,
    GuidanceChanged,
    QueueProgress,
    TabInfo,
)
from ticket_assistant.core.session import UserCommand
from ticket_assistant.core.state_machine import State
from ticket_assistant.gui.bridge import SessionFlags
from ticket_assistant.gui.pages.dashboard import BigNumber
from ticket_assistant.models import ReservationType


def test_first_run_offers_practice(desk):
    page = desk.window.dashboard
    assert not page.board.isVisible()
    assert set(buttons(page)) == {"예약 추가", "연습해 보기"}
    click(page, "연습해 보기")
    assert desk.window.practice.isVisible()


@pytest.mark.parametrize(
    ("seconds", "shown"),
    [
        (3 * 86400 + 3661, "오픈까지 3일 01:01:01"),
        (59.2, "오픈까지 00:01:00"),
        (0.4, "오픈까지 00:00:01"),
        (0, "오픈 후 지난 시간 00:00:00"),
        (-75.9, "오픈 후 지난 시간 00:01:15"),
    ],
)
def test_remaining_time(seconds, shown, qapp):
    number = BigNumber()
    number.show_remaining(seconds)
    assert number.text == shown


def test_conditions_are_visible_next_to_the_countdown(desk):
    desk.plan(
        reservation_date=dt.date(2027, 1, 27),
        alternative_dates=[dt.date(2027, 2, 3), dt.date(2027, 1, 28)],
        preferred_time_slots=[dt.time(19), dt.time(17, 30)],
        alternative_time_slots=[dt.time(20, 30)],
        party_size=4,
        price_limit=30000,
    )
    assert desk.window.dashboard.board._conditions.text().split("\n") == [
        "이용일 1월 27일 (수)",
        "대체 날짜 2월 3일 (수), 1월 28일 (목)",
        "희망 19:00, 17:30",
        "대체 20:30",
        "인원 4명, 1인 30,000원까지",
    ]


def test_queue_position_replaces_the_countdown(desk):
    plan = desk.plan()
    board = desk.window.dashboard.board
    desk.move(plan, State.INITIALIZING)
    desk.move(plan, State.QUEUE_WAITING, READING)
    desk.tell(QueueProgress(plan.id, 1234, 3000), READING)
    assert board.number.text == "내 앞에서 기다리는 사람 수 1,234"
    assert board._queue_bar.isVisible()
    assert board._queue_bar.value() == 1766
    desk.move(plan, State.SEAT_MAP_READY, READING)
    assert not board._queue_bar.isVisible()
    assert "1,234" not in board.number.text


def primary(desk):
    return next(
        name
        for name, b in buttons(desk.window.dashboard.board).items()
        if b.property("kind") == "primary"
    )


def test_buttons_follow_what_the_user_should_do_next(desk):
    plan = desk.plan()
    board = desk.window.dashboard.board
    assert primary(desk) == "대기 시작"
    login = SessionFlags(app_browser=True)
    desk.move(plan, State.INITIALIZING, login)
    desk.move(plan, State.WAITING_FOR_OPEN, login)
    assert set(buttons(board)) == {"이 예약 중단"}
    desk.move(plan, State.LOGIN_REQUIRED, login)
    assert primary(desk) == "로그인 완료"
    assert "브라우저 보기" in buttons(board)
    # 화면을 읽으면 다음 일은 브라우저에 있고, 읽지 않으면 단계를 앱에 기록해야 한다.
    desk.move(plan, State.USER_SELECTION, READING)
    assert primary(desk) == "브라우저 보기"
    assert "화면 읽기 멈추기" in buttons(board)
    desk.move(plan, State.USER_SELECTION, OPENED)
    assert primary(desk) == "선택 완료"
    desk.move(plan, State.USER_CONFIRMATION, OPENED)
    assert primary(desk) == "예약 완료로 기록"
    desk.move(plan, State.COMPLETED, OPENED)
    assert primary(desk) == "다시 시작"


def test_system_browser_has_no_window_to_bring_forward(desk):
    plan = desk.plan()
    outside = SessionFlags(opened=True)
    desk.move(plan, State.INITIALIZING, outside)
    desk.move(plan, State.USER_SELECTION, outside)
    shown = buttons(desk.window.dashboard.board)
    assert "브라우저 보기" not in shown
    assert "화면 읽기 다시 시작" not in shown
    assert "페이지 다시 열기" in shown


@pytest.mark.parametrize(
    ("showing", "answer", "sent"),
    [(True, False, False), (True, True, True), (False, None, True)],
    ids=["declined", "accepted", "nothing to lose"],
)
def test_reopening_asks_when_a_page_would_be_lost(desk, monkeypatch, showing, answer, sent):
    """실제 사이트는 화면을 읽지 않아 결제 중인지 알 수 없다. 떠 있으면 언제나 묻는다."""
    plan = desk.plan()
    desk.move(plan, State.INITIALIZING)
    desk.move(plan, State.USER_SELECTION, OPENED)
    page = TabInfo(plan.id, "결제", "https://example.com/pay", popup=False, active=True)
    desk.tell(BrowserStatusChanged(True, "", (page,) if showing else ()))
    asked, commands = [], []
    monkeypatch.setattr(
        "ticket_assistant.gui.pages.dashboard.confirm",
        lambda *args, **_: asked.append(args[2]) or answer,
    )
    monkeypatch.setattr(desk.context.bridge, "send", lambda *args: commands.append(args))
    click(desk.window.dashboard.board, "페이지 다시 열기")
    assert len(asked) == showing
    assert commands == ([(plan.id, UserCommand.REOPEN_PAGE)] if sent else [])


def test_missing_tab_is_explained(desk, qtbot):
    plan = desk.plan()
    desk.move(plan, State.INITIALIZING)
    desk.move(plan, State.USER_SELECTION, READING)
    click(desk.window.dashboard.board, "브라우저 보기")
    qtbot.waitUntil(lambda: "페이지 다시 열기" in desk.window.notice.text)


def test_stages_already_passed_stay_marked(desk):
    plan = desk.plan(provider="mock_ticket", reservation_type=ReservationType.SEAT_BASED)
    track = desk.window.dashboard.board._track
    for state in (State.INITIALIZING, State.LOGIN_REQUIRED, State.WAITING_FOR_OPEN):
        desk.move(plan, state)
    assert track.accessibleName() == "진행 단계 오픈 대기"
    assert 0 in track._passed
    desk.move(plan, State.USER_SELECTION)
    assert track.accessibleName() == "진행 단계 좌석 선택"
    desk.move(plan, State.STOPPED)
    # 멈춘 뒤에도 어디까지 갔는지 보인다.
    assert track.accessibleName() == "진행 단계 좌석 선택"


@pytest.mark.parametrize(
    ("kind", "step"),
    [
        (ReservationType.SEAT_BASED, "좌석 선택"),
        (ReservationType.TIME_SLOT_BASED, "시간 선택"),
        (ReservationType.CAPACITY_BASED, "시간 선택"),
        (ReservationType.DATE_BASED, "날짜 선택"),
    ],
)
def test_every_reservation_type_can_be_followed_to_the_end(desk, kind, step):
    plan = desk.plan(reservation_type=kind)
    board = desk.window.dashboard.board
    for state in (State.INITIALIZING, State.WAITING_FOR_OPEN, State.USER_SELECTION):
        desk.move(plan, state)
    assert board._track.accessibleName() == f"진행 단계 {step}"
    desk.move(plan, State.USER_CONFIRMATION)
    desk.move(plan, State.COMPLETED)
    assert board._track.accessibleName() == "진행 단계 완료"


def test_guidance_is_shown_in_large_text(desk):
    plan = desk.plan()
    desk.move(plan, State.INITIALIZING)
    desk.tell(GuidanceChanged(plan.id, State.QUEUE_WAITING, "새로고침하지 말고 기다려 주세요."))
    assert desk.window.dashboard.board._message.text() == "새로고침하지 말고 기다려 주세요."


def test_choosing_another_plan_changes_the_board(desk):
    desk.plan(hours=1, product_name="먼저 열리는 예약")
    later = desk.plan(hours=30, product_name="나중에 열리는 예약")
    page = desk.window.dashboard
    assert [row[1] for row in rows(page.upcoming)] == ["먼저 열리는 예약", "나중에 열리는 예약"]
    assert page.board._title.text() == "먼저 열리는 예약"
    page.upcoming.choose(later.id)
    assert page.board._title.text() == "나중에 열리는 예약"
    assert "1일" in rows(page.upcoming)[1][0]
