"""메인 창: 화면 전환, 알림 줄, 긴급 중단, 이어서 기다리기, 닫기."""

import datetime as dt
import time
from contextlib import closing
from pathlib import Path

import pytest
from PySide6.QtCore import QPoint, QPointF, Qt, QTimer
from PySide6.QtGui import QKeySequence, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QDialog, QPushButton

from tests.gui.desk import GENERIC, OPENED, Desk, buttons, click, rows
from tests.support import make_plan
from ticket_assistant.config.settings import AppSettings
from ticket_assistant.core.events import (
    AlertKind,
    AlertRaised,
    BrowserStatusChanged,
    FileDownloaded,
    TabInfo,
)
from ticket_assistant.core.state_machine import State
from ticket_assistant.gui.main_window import STOP_SHORTCUT, TIME_CHECK_MS
from ticket_assistant.gui.widgets import confirm
from ticket_assistant.models import NotificationPreferences
from ticket_assistant.services.clock import SyncLevel, TimeSyncStatus


def test_every_page_opens_from_the_list(desk):
    for index, (title, page) in enumerate(desk.window.pages.values()):
        desk.window.nav.setCurrentRow(index)
        assert desk.window.nav.item(index).text() == title
        assert page.isVisible()


def test_nothing_is_cut_off_in_the_smallest_window(tmp_path, qapp):
    """1920x1080 화면을 150%로 쓰면 창이 이만큼 작아진다. 이름과 폴더 경로가 길어도 넓어지지 않는다."""
    folder = tmp_path / "아주 긴 이름을 가진 폴더 안에 다시 들어 있는 또 다른 자료 폴더"
    with closing(Desk(folder)) as desk:
        desk.plan(product_name="아주 긴 이름의 겨울 오케스트라 갈라 콘서트 둘째 날 저녁 공연")
        desk.window.resize(desk.window.minimumSize())
        for name, (_, page) in desk.window.pages.items():
            desk.window.go_to(name)
            qapp.processEvents()
            window_part = page.content.parentWidget()
            assert page.content.minimumSizeHint().width() <= window_part.width(), name
            for widget in page.findChildren(QPushButton):
                if widget.isVisible():
                    assert widget.width() >= widget.sizeHint().width(), (name, widget.text())
                    assert widget.height() >= widget.sizeHint().height(), (name, widget.text())


def test_scrolling_past_a_field_does_not_change_it(desk, qapp):
    """설정 화면을 휠로 내리다가 지나가는 칸의 값이 바뀌면 안 된다."""
    desk.window.go_to("settings")
    box = desk.window.settings_page.browser
    box.clearFocus()
    before = box.currentIndex()

    def turn_wheel():
        middle = QPointF(box.rect().center())
        event = QWheelEvent(
            middle,
            QPointF(box.mapToGlobal(box.rect().center())),
            QPoint(),
            QPoint(0, -120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        QApplication.sendEvent(box, event)

    turn_wheel()
    assert box.currentIndex() == before
    desk.window.activateWindow()
    box.setFocus()
    if box.hasFocus():
        turn_wheel()
        assert box.currentIndex() != before
    assert all(
        b.focusPolicy() is Qt.FocusPolicy.StrongFocus
        for b in desk.window.settings_page.findChildren(QComboBox)
    )


def test_alert_reaches_the_notice_sound_and_list(desk):
    plan = desk.plan()
    desk.move(plan, State.INITIALIZING)
    alert = AlertRaised(plan.id, AlertKind.ACTION, "좌석을 골라 주세요", "직접 선택해 주세요.")
    desk.tell(alert, OPENED)
    assert desk.window.notice.isVisible()
    assert "좌석을 골라 주세요" in desk.window.notice.text
    assert desk.sounds.played == [AlertKind.ACTION]
    assert "직접 선택해 주세요." in desk.window.dashboard.alerts.item(0).text()


def test_quiet_alert_makes_no_sound(desk):
    plan = desk.plan()
    alert = AlertRaised(plan.id, AlertKind.OPENED, "열렸습니다", "", desktop=False, sound=False)
    desk.tell(alert)
    assert desk.window.notice.isVisible()
    assert desk.sounds.played == []


@pytest.mark.parametrize(
    ("device", "sound", "warned"), [(False, True, True), (False, False, False), (True, True, False)]
)
def test_missing_speaker_is_told_when_the_wait_starts(desk, device, sound, warned):
    desk.sounds.device = device
    plan = desk.plan(notification_preferences=NotificationPreferences(sound=sound))
    desk.move(plan, State.INITIALIZING)
    assert ("알림음이 나지 않습니다" in desk.window.notice.text) is warned


class FakeTray:
    """작업 표시줄 옆의 아이콘. offscreen에는 없어서 대신 쓴다."""

    def __init__(self) -> None:
        self.shown: list[tuple[str, str]] = []

    def showMessage(self, title, message, _icon, _milliseconds) -> None:
        self.shown.append((title, message))

    def hide(self) -> None:
        pass


def test_desktop_alert_is_shown_only_when_wanted(desk):
    desk.window.tray = tray = FakeTray()
    plan = desk.plan()
    desk.tell(AlertRaised(plan.id, AlertKind.BEFORE_OPEN, "1분 남았습니다", "준비해 주세요."))
    desk.tell(AlertRaised(plan.id, AlertKind.OPENED, "열렸습니다", "", desktop=False))
    assert tray.shown == [("1분 남았습니다", "준비해 주세요.")]


@pytest.mark.parametrize(
    ("path", "words"),
    [(Path("C:/받은 파일/예매 확인.pdf"), "저장했습니다"), (None, "저장하지 못했습니다")],
)
def test_downloads_are_told_without_a_sound(desk, path, words):
    desk.window.tray = tray = FakeTray()
    desk.tell(FileDownloaded("예매 확인.pdf", path))
    [(title, message)] = tray.shown
    assert words in title
    assert desk.window.notice.text == f"{title} — {message}"
    assert (str(path) if path else "예매 확인.pdf") in desk.window.notice.text
    assert desk.sounds.played == []


def test_old_notice_goes_away_when_the_plan_moves_on(desk):
    first, second = desk.plan(), desk.plan()
    for plan in (first, second):
        desk.move(plan, State.INITIALIZING)
    desk.tell(AlertRaised(first.id, AlertKind.ACTION, "로그인해 주세요", ""), OPENED)
    desk.move(second, State.WAITING_FOR_OPEN)
    assert desk.window.notice.isVisible(), "다른 예약이 움직였다고 알림이 사라졌다"
    desk.move(first, State.WAITING_FOR_OPEN)
    assert not desk.window.notice.isVisible()


def test_emergency_stop_stops_everything(desk, qtbot):
    plans = [desk.plan(), desk.plan(hours=8)]
    for plan in plans:
        desk.context.start(plan)
    qtbot.waitUntil(lambda: len(desk.context.active_plans) == 2)
    desk.window.stop_button.click()
    qtbot.waitUntil(lambda: all(desk.state(p) is State.STOPPED for p in plans))
    qtbot.waitUntil(lambda: "2건을 멈췄습니다" in desk.window.notice.text)
    assert desk.context.active_plans == []
    assert not any(plan.armed for plan in desk.repository.plans())


def in_dialog(action) -> None:
    """곧 뜰 창(모달)에서 할 일을 맡겨 둔다. 창을 띄우는 함수는 창이 닫혀야 돌아온다."""
    QTimer.singleShot(200, lambda: action(QApplication.activeModalWidget()))


@pytest.mark.parametrize(
    "open_window",
    [
        lambda window: None,
        lambda window: window.edit_plan(None),
        lambda window: window.schedule._open_rules(),
        lambda window: confirm(window, "삭제", "삭제할까요?", "삭제"),
    ],
    ids=["본 창", "예약 편집", "오픈 규칙", "확인 창"],
)
def test_emergency_key_works_in_every_window(desk, qtbot, open_window):
    plan = desk.plan()
    desk.context.start(plan)
    qtbot.waitUntil(lambda: desk.state(plan) is State.WAITING_FOR_OPEN)

    def press(dialog):
        QTest.keySequence(QApplication.focusWidget() or desk.window, QKeySequence(STOP_SHORTCUT))
        if dialog is not None:
            dialog.close()

    in_dialog(press)
    open_window(desk.window)
    qtbot.waitUntil(lambda: desk.state(plan) is State.STOPPED)


@pytest.mark.parametrize(
    "open_window",
    [
        lambda window: window.edit_plan(None),
        lambda window: window.schedule._open_rules(),
        lambda window: window._ask_closing(1, True),
        lambda window: confirm(window, "삭제", "삭제할까요?", "삭제"),
    ],
    ids=["예약 편집", "오픈 규칙", "닫기 확인", "확인 창"],
)
def test_closed_dialogs_do_not_pile_up(desk, qtbot, open_window):
    """앱은 며칠씩 켜 둔다. 닫은 창이 남으면 쓸수록 무거워진다."""
    in_dialog(lambda dialog: dialog.close())
    open_window(desk.window)
    qtbot.wait(50)
    assert desk.window.findChildren(QDialog) == []


def test_emergency_stop_with_nothing_running_says_so(desk, qtbot):
    desk.window.emergency_stop()
    qtbot.waitUntil(lambda: "진행 중인 예약이 없습니다" in desk.window.notice.text)


def test_waiting_plans_continue_after_a_restart(tmp_path, qtbot):
    first = Desk(tmp_path)
    waiting, late, idle = first.plan(), first.plan(hours=-2), first.plan()
    practice = first.plan(provider="mock_ticket", reservation_url="http://127.0.0.1:9/")
    for plan in (waiting, late, practice):
        first.repository.save_plan(plan.model_copy(update={"armed": True}))
    assert first.close()

    second = Desk(tmp_path)
    try:
        second.window.resume_waiting()
        qtbot.waitUntil(lambda: second.state(waiting) is State.WAITING_FOR_OPEN)
        assert "1건을 이어서" in second.window.notice.text
        assert second.state(idle) is State.IDLE
        # 오픈이 오래 지난 예약은 열지 않고, 서버가 사라진 연습 예약은 지운다.
        assert second.state(late) is State.IDLE
        assert not second.context.plan(late.id).armed
        assert second.context.plan(practice.id) is None
    finally:
        assert second.close()


def test_resuming_can_be_switched_off(tmp_path):
    desk = Desk(tmp_path, AppSettings(resume_armed_plans=False))
    try:
        plan = desk.plan(armed=True)
        desk.window.resume_waiting()
        assert desk.state(plan) is State.IDLE
        assert not desk.context.plan(plan.id).armed
    finally:
        assert desk.close()


@pytest.mark.parametrize(
    ("answer", "visible", "still_running"),
    [("cancel", True, True), ("tray", False, True), ("quit", False, False)],
)
def test_closing_while_waiting_asks_first(desk, qtbot, monkeypatch, answer, visible, still_running):
    plan = desk.plan()
    desk.context.start(plan)
    qtbot.waitUntil(lambda: desk.state(plan) is State.WAITING_FOR_OPEN)
    asked = []
    monkeypatch.setattr(desk.window, "_ask_closing", lambda *args: asked.append(args) or answer)
    desk.window.close()
    assert asked == [(1, False)]
    assert desk.window.isVisible() is visible
    assert desk.window._clock_timer.isActive() is still_running
    if answer == "quit":
        assert desk.engine.stop()
        assert desk.repository.plan(plan.id).armed, "다음에 이어서 기다릴 수 있어야 한다"


@pytest.mark.parametrize(
    ("urls", "asks"),
    [((), False), (("about:blank",), False), (("about:blank", "https://example.com/pay"), True)],
)
def test_closing_asks_when_an_open_page_would_be_lost(desk, monkeypatch, urls, asks):
    tabs = tuple(TabInfo("", "", url, popup=False, active=False) for url in urls)
    desk.tell(BrowserStatusChanged(bool(tabs), "", tabs))
    asked = []
    monkeypatch.setattr(desk.window, "_ask_closing", lambda *args: asked.append(args) or "cancel")
    desk.window.close()
    assert asked == ([(0, True)] if asks else [])
    assert desk.window.isVisible() is asks


@pytest.mark.parametrize(
    ("waiting", "browsing", "choices"),
    [
        (2, False, {"트레이에서 계속 기다리기": "tray", "종료": "quit", "취소": "cancel"}),
        (2, True, {"트레이에서 계속 기다리기": "tray", "종료": "quit", "취소": "cancel"}),
        (0, True, {"종료": "quit", "취소": "cancel"}),
    ],
)
def test_closing_question_says_what_will_be_lost(desk, waiting, browsing, choices):
    desk.window.tray = FakeTray()
    desk.window.hide()  # 트레이 메뉴에서 '종료'를 골랐을 때도 묻는 창이 보여야 한다
    for name, answer in choices.items():
        seen = []

        def choose(box, name=name, seen=seen):
            seen.append(box.informativeText())
            assert {b.text() for b in box.buttons()} == set(choices)
            next(b for b in box.buttons() if b.text() == name).click()

        in_dialog(choose)
        assert desk.window._ask_closing(waiting, browsing) == answer
        assert ("알림이 울리지 않습니다" in seen[0]) is (waiting > 0)
        assert ("브라우저 창도 함께 닫힙니다" in seen[0]) is browsing
    assert desk.window.isVisible()


def test_closing_a_hidden_window_still_asks(desk, qtbot, monkeypatch):
    plan = desk.plan()
    desk.context.start(plan)
    qtbot.waitUntil(lambda: desk.state(plan) is State.WAITING_FOR_OPEN)
    desk.window.hide()
    asked = []
    monkeypatch.setattr(desk.window, "_ask_closing", lambda *args: asked.append(args) or "cancel")
    desk.window.close()
    assert asked == [(1, False)]


def test_time_check_is_shown(desk, qtbot):
    desk.window.check_time()
    qtbot.waitUntil(lambda: "맞습니다" in desk.window._sync.text())
    assert desk.window.settings_page.time_note.text() == desk.window._sync.text()


def test_time_is_checked_again_when_the_pc_wakes_up(desk, qtbot, monkeypatch):
    """깨어나면 PC 시계가 몇 초씩 바뀌고, 네트워크는 조금 뒤에야 이어진다."""
    answers = [TimeSyncStatus(SyncLevel.UNKNOWN), TimeSyncStatus(SyncLevel.WARNING, 1.5)]

    class Waking:
        async def measure(self):
            return answers.pop(0)

    monkeypatch.setattr(desk.engine, "_time_sync", Waking())
    monkeypatch.setattr("ticket_assistant.gui.main_window.TIME_RETRY_MS", 50)
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 15.7)
    qtbot.waitUntil(lambda: desk.engine.clock.offset_seconds == 1.5)
    assert desk.window._sync_timer.interval() == TIME_CHECK_MS


def test_refused_request_is_explained(desk, qtbot):
    plan = make_plan(**(GENERIC | {"provider": "ticketlink"}))
    desk.context.save_plan(plan)
    desk.context.start(plan)
    qtbot.waitUntil(lambda: desk.state(plan) is State.FAILED)
    assert "공식 주소가 아닙니다" in desk.context.live(plan.id).message


def test_saving_from_the_editor_can_start_at_once(desk, qtbot, monkeypatch):
    from ticket_assistant.gui.pages.plan_editor import PlanEditor

    def fill_and_accept(editor):
        editor.provider.setCurrentIndex(editor.provider.findData("generic"))
        editor.product.setText("새 예약")
        editor.url.setText("https://example.com/new")
        editor._save(start=True)
        return True

    monkeypatch.setattr(PlanEditor, "exec", fill_and_accept)
    click(desk.window.dashboard, "예약 추가")
    qtbot.waitUntil(lambda: len(desk.context.active_plans) == 1)
    assert desk.window.dashboard.isVisible()
    assert "새 예약" in [row[1] for row in rows(desk.window.dashboard.upcoming)]
    assert "이 예약 중단" in buttons(desk.window.dashboard.board)
    assert desk.repository.plans()[0].opening_datetime - desk.context.now() > dt.timedelta(0)
