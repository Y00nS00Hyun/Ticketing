"""예약 일정: 목록, 캘린더, 지점 규칙."""

import datetime as dt

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from tests.gui.desk import buttons, click, rows
from ticket_assistant.core.state_machine import State
from ticket_assistant.gui.pages import schedule
from ticket_assistant.gui.pages.rules_dialog import RulesDialog
from ticket_assistant.gui.text import to_date, to_qdate
from ticket_assistant.models import KST


@pytest.fixture
def page(desk):
    desk.window.go_to("schedule")
    return desk.window.schedule


def test_plans_and_calendar_show_the_same_openings(desk, page):
    first, second = desk.plan(hours=30), desk.plan(hours=80)
    assert [row[0] for row in rows(page.table)] == [
        schedule.moment_text(first.opening_datetime),
        schedule.moment_text(second.opening_datetime),
    ]
    days = {p.opening_datetime.astimezone(KST).date() for p in (first, second)}
    assert set(page.calendar.openings) == days


def test_only_the_chosen_day(desk, page):
    plan = desk.plan(hours=30)
    desk.plan(hours=80)
    page.calendar.setSelectedDate(to_qdate(plan.opening_datetime.astimezone(KST).date()))
    page.only_day.setChecked(True)
    assert len(rows(page.table)) == 1
    page.calendar.setSelectedDate(page.calendar.selectedDate().addDays(-10))
    assert rows(page.table) == []
    assert "고른 날짜" in page.table.empty_text


def test_month_buttons_and_today(desk, page):
    today = desk.context.now().date()
    assert page._month.text() == f"{today.year}년 {today.month}월"
    click(page, "다음 달")
    following = today.replace(day=28) + dt.timedelta(days=5)
    assert page._month.text() == f"{following.year}년 {following.month}월"
    click(page, "오늘")
    assert to_date(page.calendar.selectedDate()) == today
    assert page._month.text() == f"{today.year}년 {today.month}월"


def test_start_and_stop_from_the_list(desk, page, qtbot):
    plan = desk.plan()
    page.table.choose(plan.id)
    click(page, "대기 시작")
    qtbot.waitUntil(lambda: desk.state(plan) is State.WAITING_FOR_OPEN)
    assert rows(page.table)[0][-1] == "오픈 대기"
    assert page.table.chosen_key() == plan.id
    # 진행 중에는 고치거나 지울 수 없다.
    shown = buttons(page)
    assert not any(shown[name].isEnabled() for name in ("대기 시작", "고치기", "삭제"))
    click(page, "중단")
    qtbot.waitUntil(lambda: desk.state(plan) is State.STOPPED)
    assert buttons(page)["대기 시작"].isEnabled()


def test_dashboard_shows_the_plan_started_from_the_list(desk, page):
    earlier, plan = desk.plan(hours=1), desk.plan(hours=2)
    desk.window.dashboard.select(earlier.id)
    page.table.choose(plan.id)
    click(page, "대기 시작")
    assert desk.window.dashboard.current().id == plan.id


def test_details_of_the_chosen_plan(desk, page):
    plan = desk.plan(memo="난이도 확인하기", party_size=3)
    assert "예약을 고르면" in page._detail.text()
    page.table.choose(plan.id)
    assert "인원 3명" in page._detail.text()
    assert "난이도 확인하기" in page._detail.text()


def test_copy_is_a_separate_plan(desk, page):
    plan = desk.plan(armed=True, product_name="원본")
    page.table.choose(plan.id)
    click(page, "복제")
    assert len(desk.context.plans) == 2
    fresh = desk.context.plan(page.table.chosen_key())
    assert fresh.id != plan.id
    assert fresh.product_name == "원본"
    assert not fresh.armed


@pytest.mark.parametrize("agreed", [True, False])
def test_delete_asks_first(desk, page, monkeypatch, agreed):
    plan = desk.plan()
    monkeypatch.setattr(schedule, "confirm", lambda *_, **__: agreed)
    page.table.choose(plan.id)
    click(page, "삭제")
    assert (desk.context.plan(plan.id) is None) is agreed


def test_opening_rules_can_be_completed_by_the_user(desk, qtbot):
    dialog = RulesDialog(desk.context)
    qtbot.addWidget(dialog)
    dialog.show()
    rule = next(r for r in dialog._rules if r.branch == "강남점")
    dialog.table.choose(rule.id)
    assert dialog.days.text() == "모름"
    dialog.days.setValue(7)
    click(dialog, "저장")
    saved = next(r for r in desk.repository.opening_rules() if r.branch == "강남점")
    assert (saved.days_before, saved.open_time) == (7, dt.time(18))
    assert saved.source == rule.source
    assert saved.checked_on == desk.context.now().date()
    assert len(desk.repository.opening_rules()) == 13
    click(dialog, "삭제")
    assert len(desk.repository.opening_rules()) == 12


def test_enter_does_not_delete_the_chosen_rule(desk, qtbot):
    dialog = RulesDialog(desk.context)
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.table.choose(dialog._rules[0].id)
    QTest.keyClick(dialog.branch, Qt.Key.Key_Return)
    assert len(desk.repository.opening_rules()) == 13


def test_new_rule_starts_with_unknown_days(desk, qtbot):
    dialog = RulesDialog(desk.context)
    qtbot.addWidget(dialog)
    dialog.show()
    assert not buttons(dialog)["저장"].isEnabled()
    dialog.branch.setText("새 지점")
    click(dialog, "저장")
    saved = next(r for r in desk.repository.opening_rules() if r.branch == "새 지점")
    assert saved.days_before is None
