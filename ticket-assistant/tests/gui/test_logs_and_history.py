"""실행 로그, 예약 이력, 브라우저 상태 화면."""

import logging

import pytest
from PySide6.QtWidgets import QApplication

from tests.gui.desk import buttons, click, rows
from ticket_assistant.core.events import BrowserStatusChanged, TabInfo
from ticket_assistant.core.state_machine import State
from ticket_assistant.gui.pages import history as history_module

logger = logging.getLogger("ticket_assistant.test")


@pytest.fixture
def logs(desk):
    desk.window.go_to("logs")
    desk.window.logs.collect()
    return desk.window.logs


def test_secrets_never_reach_the_log_page(logs):
    logger.warning("로그인 응답 token=abcd1234efgh5678 전화 010-1234-5678")
    logger.info("주소 https://example.com/pay?session=zzz999&card=4111111111111111")
    logs.collect()
    shown = logs.view.toPlainText()
    assert "로그인 응답" in shown
    assert "https://example.com/pay" in shown
    for secret in ("abcd1234efgh5678", "010-1234-5678", "zzz999", "4111111111111111"):
        assert secret not in shown


def test_lines_can_be_filtered_and_copied(logs):
    logger.info("첫째 기록")
    logger.warning("둘째 기록")
    logger.error("셋째 기록")
    logs.collect()
    logs.level.setCurrentIndex(logs.level.findData(logging.WARNING))
    lines = logs.view.toPlainText().split("\n")
    assert [line.split("  ")[1] for line in lines] == ["둘째 기록", "셋째 기록"]
    # 거른 상태에서 들어온 기록도 같은 기준으로 보인다.
    logger.info("넷째 기록")
    logger.error("다섯째 기록")
    logs.collect()
    assert "넷째" not in logs.view.toPlainText()
    logs.search.setText("셋째")
    click(logs, "보이는 내용 복사")
    assert QApplication.clipboard().text().endswith("셋째 기록")
    logs.search.clear()
    logs.level.setCurrentIndex(0)
    assert "넷째 기록" in logs.view.toPlainText()


def test_finished_plan_is_recorded_with_its_steps(desk, qtbot):
    page = desk.window.history
    desk.window.go_to("history")
    assert not page.clear_button.isEnabled()
    plan = desk.plan(product_name="끝난 예약", party_size=3)
    desk.context.start(plan)
    qtbot.waitUntil(lambda: desk.state(plan) is State.WAITING_FOR_OPEN)
    desk.context.bridge.stop(plan.id)
    qtbot.waitUntil(lambda: len(rows(page.table)) == 1)
    assert rows(page.table)[0][1:] == ["끝난 예약", State.STOPPED.label]
    steps = (State.INITIALIZING, State.WAITING_FOR_OPEN, State.STOPPED)
    assert [row[1] for row in rows(page.steps)] == [step.label for step in steps]
    assert "3명" in page._outcome.text()
    assert "사용자가 중단했습니다" in page._outcome.text()


@pytest.mark.parametrize("agreed", [True, False])
def test_clearing_history_asks_first(desk, qtbot, monkeypatch, agreed):
    monkeypatch.setattr(history_module, "confirm", lambda *_, **__: agreed)
    desk.window.go_to("history")
    plan = desk.plan()
    desk.context.start(plan)
    desk.context.bridge.stop(plan.id)
    qtbot.waitUntil(lambda: len(desk.repository.history()) == 1)
    qtbot.waitUntil(desk.window.history.clear_button.isEnabled)
    click(desk.window.history, "이력 모두 지우기")
    assert len(desk.repository.history()) == (0 if agreed else 1)


def test_browser_page_follows_the_real_browser(desk, qtbot):
    page = desk.window.browser
    desk.window.go_to("browser")
    click(page, "브라우저 켜기")
    qtbot.waitUntil(lambda: page.status.running, timeout=20_000)
    assert page._badge.text() == "실행 중"
    assert "브라우저 켜기" not in buttons(page)
    click(page, "브라우저 닫기")
    qtbot.waitUntil(lambda: not page.status.running, timeout=10_000)
    assert page._badge.text() == "꺼져 있음"


def test_open_tabs_are_listed_with_their_plan(desk):
    page = desk.window.browser
    desk.window.go_to("browser")
    plan = desk.plan(product_name="겨울 콘서트")
    tabs = (
        TabInfo(plan.id, "예매", "https://example.com/book", False, False),
        TabInfo(plan.id, "좌석 선택", "https://example.com/seat", True, True),
        TabInfo("", "새 탭", "about:blank", False, False),
    )
    desk.tell(BrowserStatusChanged(True, "", tabs))
    assert [(r[0], r[1], r[3], r[4]) for r in rows(page.tabs)] == [
        ("겨울 콘서트", "예매", "탭", ""),
        ("겨울 콘서트", "좌석 선택", "팝업", "예"),
        ("직접 연 탭", "새 탭", "탭", ""),
    ]
    assert not page.show_button.isEnabled()
    page.tabs.selectRow(1)
    assert page.show_button.isEnabled()


def test_running_plan_protects_the_browser_from_closing(desk):
    page = desk.window.browser
    desk.window.go_to("browser")
    plan = desk.plan()
    desk.tell(BrowserStatusChanged(True))
    assert page.close_button.isEnabled()
    desk.move(plan, State.INITIALIZING)
    assert not page.close_button.isEnabled()
    assert not page.restart_button.isEnabled()
    desk.move(plan, State.STOPPED)
    assert page.close_button.isEnabled()
