"""예약을 추가하고 고치는 창: 입력 검사, 순서 목록, 프리셋, 지점 규칙."""

import datetime as dt

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QInputDialog, QTimeEdit

from tests.gui.desk import buttons, click
from ticket_assistant.gui.pages.plan_editor import OrderedList, PlanEditor
from ticket_assistant.gui.text import to_qdate, to_qtime
from ticket_assistant.models import KST, ReservationPreset, ReservationType, SeatPreferences

KEYESCAPE = "https://www.keyescape.com/reservation.php"


@pytest.fixture
def open_editor(desk, qtbot):
    def make(plan=None) -> PlanEditor:
        editor = PlanEditor(desk.context, plan)
        qtbot.addWidget(editor)
        editor.show()
        return editor

    return make


def pick(box, value) -> None:
    index = box.findData(value)
    assert index >= 0
    box.setCurrentIndex(index)


def add_times(ordered: OrderedList, *times: dt.time) -> None:
    source = ordered.findChild(QTimeEdit)
    for time in times:
        source.setTime(to_qtime(time))
        click(ordered, "추가")


def error_of(editor: PlanEditor) -> str:
    return editor._error.text() if editor._error.isVisible() else ""


def providers_in(editor: PlanEditor) -> set[str]:
    return {editor.provider.itemData(i) for i in range(editor.provider.count())}


def test_practice_sites_are_not_offered_for_new_plans(desk, open_editor):
    real = {"melon_ticket", "ticketlink", "keyescape", "naver_booking", "generic"}
    assert providers_in(open_editor()) == real
    practice = desk.plan(
        provider="mock_ticket",
        reservation_type=ReservationType.SEAT_BASED,
        reservation_url="http://127.0.0.1:9/",
    )
    assert providers_in(open_editor(practice)) == real | {"mock_ticket"}


def test_missing_fields_are_explained_and_nothing_is_saved(open_editor):
    editor = open_editor()
    click(editor, "저장")
    assert error_of(editor).split("\n") == [
        "상품 이름을 입력해 주세요.",
        "예약 주소는 http:// 또는 https://로 시작해야 합니다.",
    ]
    assert editor.saved is None
    assert editor.isVisible()


def test_unofficial_address_is_refused(open_editor):
    editor = open_editor()
    pick(editor.provider, "melon_ticket")
    editor.product.setText("겨울 콘서트")
    editor.url.setText("https://melon.com.example.net/ticket")
    assert "공식 주소가 아닙니다" in editor._url_note.text()
    assert "melon.com" in editor._url_note.text()
    click(editor, "저장하고 대기 시작")
    assert "공식 주소가 아닙니다" in error_of(editor)
    assert editor.saved is None
    editor.url.setText("https://ticket.melon.com/performance/index.htm?prodId=1")
    click(editor, "저장하고 대기 시작")
    assert editor.saved is not None


def test_everything_entered_is_saved(open_editor):
    editor = open_editor()
    pick(editor.provider, "keyescape")
    editor.branch.setCurrentText("강남점")
    editor.product.setText("  새벽의 저택 ")
    editor.url.setText(KEYESCAPE)
    editor.has_day.setChecked(True)
    editor.day.setDate(to_qdate(dt.date(2027, 2, 6)))
    editor.other_days.set_values([dt.date(2027, 2, 7)])
    editor.opening_day.setDate(to_qdate(dt.date(2027, 1, 30)))
    editor.opening_time.setTime(to_qtime(dt.time(18, 0, 30)))
    add_times(editor.preferred, dt.time(19), dt.time(17, 30))
    add_times(editor.alternative, dt.time(21))
    editor.party.setValue(3)
    editor.price.setValue(28_000)
    for lead, box in editor.leads.items():
        box.setChecked(lead in (600, 30))
    editor.sound.setChecked(False)
    editor.memo.setPlainText("힌트는 세 번까지")
    click(editor, "저장하고 대기 시작")

    plan = editor.saved
    assert editor.start_requested
    assert not editor.isVisible()
    assert (plan.provider, plan.branch, plan.product_name) == (
        "keyescape",
        "강남점",
        "새벽의 저택",
    )
    assert plan.reservation_type is ReservationType.TIME_SLOT_BASED
    assert plan.reservation_date == dt.date(2027, 2, 6)
    assert plan.alternative_dates == [dt.date(2027, 2, 7)]
    assert plan.opening_datetime == dt.datetime(2027, 1, 30, 18, 0, 30, tzinfo=KST)
    assert plan.preferred_time_slots == [dt.time(19), dt.time(17, 30)]
    assert plan.alternative_time_slots == [dt.time(21)]
    assert (plan.party_size, plan.price_limit) == (3, 28_000)
    alerts = plan.notification_preferences
    assert (alerts.lead_seconds, alerts.desktop, alerts.sound) == ((600, 30), True, False)
    assert plan.memo == "힌트는 세 번까지"


def test_editing_keeps_what_the_window_does_not_show(desk, open_editor):
    plan = desk.plan(
        armed=True,
        seat_preferences=SeatPreferences(weight_aisle=77),
        opening_datetime=dt.datetime(2027, 3, 1, 9, 59, 58, tzinfo=dt.UTC),
    )
    editor = open_editor(plan)
    editor.product.setText("새 이름")
    click(editor, "저장")
    expected = plan.model_copy(update={"product_name": "새 이름", "armed": False})
    assert editor.saved == expected
    assert not editor.start_requested


def test_new_plan_starts_from_the_default_conditions(desk, open_editor):
    desk.context.save_settings(
        party_size=4, seat_preferences=SeatPreferences(weight_center=5, weight_stage=95)
    )
    editor = open_editor()
    pick(editor.provider, "ticketlink")
    editor.product.setText("야구")
    editor.url.setText("https://www.ticketlink.co.kr/sports/1")
    click(editor, "저장")
    assert editor.saved.party_size == 4
    assert editor.saved.seat_preferences.weight_stage == 95


def test_times_are_ordered_by_the_user_without_duplicates(open_editor):
    times = open_editor().preferred
    add_times(times, dt.time(19), dt.time(17), dt.time(19), dt.time(21))
    assert times.values == [dt.time(19), dt.time(17), dt.time(21)]
    times.view.setCurrentRow(2)
    click(times, "위로")
    assert times.values == [dt.time(19), dt.time(21), dt.time(17)]
    click(times, "위로")
    click(times, "위로")
    assert times.values == [dt.time(21), dt.time(19), dt.time(17)]
    click(times, "빼기")
    assert times.values == [dt.time(19), dt.time(17)]


def test_enter_adds_a_time_and_presses_no_other_button(desk, open_editor):
    """글을 쓰다 Enter를 눌러도 프리셋이 불려 와 입력한 조건을 덮어쓰지 않는다."""
    desk.repository.save_preset(ReservationPreset.from_plan("평일", desk.plan(party_size=9)))
    editor = open_editor()
    editor.party.setValue(3)
    for field in (editor.product, editor.url, editor.branch.lineEdit(), editor.party):
        QTest.keyClick(field, Qt.Key.Key_Return)
    assert editor.party.value() == 3
    assert editor.isVisible()
    source = editor.preferred.findChild(QTimeEdit)
    source.setTime(to_qtime(dt.time(18, 40)))
    QTest.keyClick(source, Qt.Key.Key_Return)
    assert editor.preferred.values == [dt.time(18, 40)]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (
            lambda e: (add_times(e.preferred, dt.time(19)), add_times(e.alternative, dt.time(19))),
            "같은 시간이 희망과 대체에 모두 있습니다: 19:00",
        ),
        (
            lambda e: e.memo.setPlainText("결제는 4111 1111 1111 1111"),
            "메모에 카드 번호로 보이는 숫자가 있습니다",
        ),
        (
            lambda e: e.url.setText("https://me:pw@example.com/"),
            "예약 주소에 아이디나 비밀번호를 넣을 수 없습니다",
        ),
    ],
    ids=["same-time-twice", "card-number", "account-in-address"],
)
def test_unsafe_or_contradicting_input_is_refused(open_editor, change, message):
    editor = open_editor()
    pick(editor.provider, "generic")
    editor.product.setText("시험")
    editor.url.setText("https://example.com/")
    change(editor)
    click(editor, "저장")
    assert message in error_of(editor)
    assert editor.saved is None


def test_presets_carry_conditions_to_another_plan(desk, open_editor, monkeypatch):
    first = open_editor()
    pick(first.provider, "keyescape")
    first.branch.setCurrentText("홍대점")
    first.product.setText("새벽의 저택")
    first.url.setText(KEYESCAPE)
    first.party.setValue(5)
    add_times(first.preferred, dt.time(20, 15))
    monkeypatch.setattr(QInputDialog, "getText", lambda *_, **__: ("금요일 저녁", True))
    click(first, "지금 조건을 프리셋으로 저장")

    second = open_editor()
    assert second.presets.currentText() == "금요일 저녁"
    click(second, "불러오기")
    assert second.provider.currentData() == "keyescape"
    assert second.branch.currentText() == "홍대점"
    assert second.product.text() == "새벽의 저택"
    assert second.party.value() == 5
    assert second.preferred.values == [dt.time(20, 15)]

    # 옆의 목록들에도 '빼기'가 있으므로 프리셋 줄의 '삭제'만 누른다.
    click(second, "삭제")
    assert desk.repository.presets() == []
    assert not second.presets.isEnabled()


def test_opening_is_calculated_from_the_branch_rule(desk, open_editor):
    rule = next(r for r in desk.repository.opening_rules("keyescape") if r.branch == "강남점")
    desk.repository.save_opening_rule(rule.model_copy(update={"days_before": 7}))
    editor = open_editor()
    pick(editor.provider, "keyescape")
    editor.branch.setCurrentText("강남점")
    assert "이용 날짜를 정해 주세요" in editor._rule_note.text()
    editor.has_day.setChecked(True)
    editor.day.setDate(to_qdate(dt.date(2027, 2, 6)))
    assert "1월 30일 (토) 18:00" in editor._rule_note.text()
    click(editor, "지점 규칙으로 계산")
    editor.product.setText("새벽의 저택")
    editor.url.setText(KEYESCAPE)
    click(editor, "저장")
    assert editor.saved.opening_datetime == dt.datetime(2027, 1, 30, 18, tzinfo=KST)


def test_rule_with_unknown_days_only_sets_the_time(open_editor):
    """며칠 전에 여는지 모르는 지점은 날짜를 지어내지 않는다."""
    editor = open_editor()
    pick(editor.provider, "keyescape")
    editor.branch.setCurrentText("강남점")
    editor.has_day.setChecked(True)
    before = editor.opening_day.date()
    assert "며칠 전에 여는지는" in editor._rule_note.text()
    click(editor, "지점 규칙으로 계산")
    assert editor.opening_day.date() == before
    assert editor.opening_time.time() == to_qtime(dt.time(18))


def test_rule_button_is_only_for_providers_with_rules(open_editor):
    editor = open_editor()
    pick(editor.provider, "keyescape")
    assert "지점 규칙으로 계산" in buttons(editor)
    pick(editor.provider, "melon_ticket")
    assert "지점 규칙으로 계산" not in buttons(editor)


def test_changing_provider_limits_the_reservation_types(open_editor):
    editor = open_editor()
    pick(editor.provider, "generic")
    assert editor.kind.count() == len(ReservationType)
    pick(editor.kind, ReservationType.TIME_SLOT_BASED)
    pick(editor.provider, "keyescape")
    assert editor.kind.currentData() == ReservationType.TIME_SLOT_BASED
    pick(editor.provider, "melon_ticket")
    assert [editor.kind.itemData(i) for i in range(editor.kind.count())] == [
        ReservationType.SEAT_BASED
    ]
