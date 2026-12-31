"""우선순위를 정하는 창: 지점과 테마 읽기, 바라는 회차 늘어놓기, 저장."""

import datetime as dt

import pytest
from PySide6.QtCore import QItemSelectionModel, QModelIndex

from mock_server.scenario import Fault
from tests.gui.desk import TOMORROW, buttons, click, in_dialog, wish
from ticket_assistant.gui.pages.priority_editor import WatchEditor
from ticket_assistant.gui.text import short_day, to_qdate, to_qtime
from ticket_assistant.models import KST, ChannelId, MatchMode

LAB, TRAIN = "연습 1호점 · 사라진 연구원", "연습 2호점 · 자정의 열차"


@pytest.fixture
def open_editor(lookout, qtbot):
    opened = []

    def show(task=None, *, ready: bool = True) -> WatchEditor:
        editor = WatchEditor(lookout.context, task, lookout.window)
        opened.append(editor)
        editor.show()
        if ready:
            qtbot.waitUntil(editor.order.add_button.isEnabled)
        return editor

    yield show
    for editor in opened:
        editor.reject()
        editor.deleteLater()


def put(editor: WatchEditor, start: str, end: str = "", press: str = "추가") -> None:
    """시각을 적고 단추를 누른다."""
    picker = editor.picker
    picker.start.setTime(to_qtime(dt.time.fromisoformat(start)))
    picker.ranged.setChecked(bool(end))
    if end:
        picker.end.setTime(to_qtime(dt.time.fromisoformat(end)))
    click(editor, press)


def listed(editor: WatchEditor) -> list[str]:
    return [editor.order.view.item(i).text() for i in range(editor.order.view.count())]


def line(rank: int, time: str) -> str:
    return f"{rank}순위   {wanted(time)}"


def wanted(time: str) -> str:
    return f"{short_day(TOMORROW)} {time}   {LAB}"


def write(editor: WatchEditor, start: str) -> None:
    """시각만 고쳐 적고 아무 단추도 누르지 않는다."""
    editor.picker.start.setTime(to_qtime(dt.time.fromisoformat(start)))


def test_rooms_come_from_the_site(open_editor):
    editor = open_editor()
    rooms = editor.picker.product
    assert [rooms.itemText(i) for i in range(rooms.count())] == [LAB, TRAIN]
    assert "'추가'를 눌러" in editor._note.text()
    assert not editor.picker.reload_button.isVisible()


def test_rooms_can_be_read_again_after_a_failure(open_editor, site, qtbot):
    site.app.faults.add(Fault("error503", "/api/products"))
    editor = open_editor(ready=False)
    qtbot.waitUntil(editor.picker.reload_button.isVisible)
    assert "읽지 못했습니다" in editor._note.text()
    assert not editor.order.add_button.isEnabled(), "고를 것이 없는데 추가할 수 있다"
    click(editor, "다시 읽기")
    qtbot.waitUntil(editor.order.add_button.isEnabled)
    assert editor.picker.product.count() == 2
    assert not editor.picker.reload_button.isVisible()


def test_closing_before_the_site_answers_is_safe(lookout, site, qtbot):
    """지운 창이 답을 받으려 하면 오류가 난다."""
    site.app.faults.add(Fault("delay", "/api/products", seconds=0.6))
    in_dialog(lambda editor: editor.reject())
    lookout.context.edit_watch.emit(None)
    assert site.hits("/api/products") == 0, "창을 닫기 전에 답이 와서 시험이 되지 않는다"
    qtbot.waitUntil(lambda: site.hits("/api/products") == 1)
    qtbot.wait(150)
    assert lookout.context.watches == ()


def test_wishes_keep_the_order_given_by_the_user(open_editor):
    editor = open_editor()
    for time in ("19:00", "20:30", "17:30"):
        put(editor, time)
    assert listed(editor) == [line(1, "19:00"), line(2, "20:30"), line(3, "17:30")]
    put(editor, "19:00")
    assert editor._error.text() == "이미 목록에 있습니다."
    assert len(listed(editor)) == 3
    editor.order.view.model().moveRow(QModelIndex(), 2, QModelIndex(), 0)  # 끌어다 놓기
    assert listed(editor) == [line(1, "17:30"), line(2, "19:00"), line(3, "20:30")]
    editor.order.view.setCurrentRow(0)
    click(editor, "빼기")
    assert listed(editor) == [line(1, "19:00"), line(2, "20:30")]


def test_chosen_wish_is_shown_and_can_be_replaced(open_editor):
    editor = open_editor()
    put(editor, "19:00")
    put(editor, "17:30", "20:30")
    assert not editor.order.replace_button.isEnabled(), "고른 줄이 없는데 바꿀 수 있다"
    editor.order.view.setCurrentRow(0)
    assert not editor.picker.ranged.isChecked()
    editor.order.view.setCurrentRow(1)
    assert editor.picker.ranged.isChecked()
    put(editor, "18:00", "20:30", press="고른 항목 바꾸기")
    assert listed(editor) == [line(1, "19:00"), line(2, "18:00~20:30")]


def test_moving_a_wish_keeps_what_was_typed(open_editor):
    """줄을 옮기는 사이 옆줄이 잠깐 골라져, 고쳐 적던 시각이 그 줄의 것으로 바뀌었다."""
    editor = open_editor()
    for time in ("19:00", "20:30", "17:30"):
        put(editor, time)
    editor.order.view.setCurrentRow(2)
    write(editor, "18:00")
    click(editor, "위로")
    click(editor, "위로")
    click(editor, "아래로")
    assert listed(editor) == [line(1, "19:00"), line(2, "17:30"), line(3, "20:30")]
    click(editor, "고른 항목 바꾸기")
    assert listed(editor) == [line(1, "19:00"), line(2, "18:00"), line(3, "20:30")]


def test_only_a_chosen_wish_is_taken_out(open_editor):
    """Tab으로 목록에 들어오기만 해도 첫 줄이 '지금 줄'이 되는데, 고른 것처럼 보이지는 않는다."""
    editor = open_editor()
    put(editor, "19:00")
    put(editor, "20:30")
    editor.order.view.setCurrentRow(0, QItemSelectionModel.SelectionFlag.NoUpdate)
    click(editor, "빼기")
    assert listed(editor) == [line(1, "19:00"), line(2, "20:30")]


@pytest.mark.parametrize(
    ("answer", "saved"),
    [
        ("고른 항목 바꾸기", ["18:30", "20:30"]),
        ("추가", ["19:00", "20:30", "18:30"]),
        ("넣지 않고 저장", ["19:00", "20:30"]),
        ("취소", None),
    ],
)
def test_wish_left_in_the_fields_is_asked_about(open_editor, answer, saved):
    """칸만 고치고 저장하면, 고친 줄 알고 엉뚱한 회차를 감시하게 된다."""
    editor = open_editor()
    put(editor, "19:00")
    put(editor, "20:30")
    editor.order.view.setCurrentRow(0)
    write(editor, "18:30")
    asked = []
    in_dialog(lambda box: (asked.append(box.informativeText()), click(box, answer)))
    click(editor, "저장")
    assert asked == [wanted("18:30")]
    if saved is None:
        assert editor.saved is None
        assert editor.isVisible()
    else:
        items = editor.saved.preference.priorities
        assert [f"{item.start:%H:%M}" for item in items] == saved


def test_looking_at_a_wish_is_not_a_change(open_editor, site):
    """칸으로는 그대로 나타낼 수 없는 날짜도 있다. 보기만 했는데 고쳤다고 물으면 안 된다."""
    task = wish(site, "19:00")
    [item] = task.preference.priorities
    days = tuple(TOMORROW + dt.timedelta(days=n) for n in (0, 1, 8))
    item = item.model_copy(update={"dates": days})
    wants = task.preference.model_copy(update={"priorities": (item,)})
    task = task.model_copy(update={"preference": wants})
    editor = open_editor(task)
    editor.order.view.setCurrentRow(0)
    assert editor.picker.item() != item, "칸으로 나타낼 수 있는 날짜라 시험이 되지 않는다"
    click(editor, "저장")
    assert editor.saved == task


def test_impossible_wish_left_in_the_fields_is_explained(open_editor):
    editor = open_editor()
    put(editor, "19:00")
    write(editor, "21:30")
    editor.picker.ranged.setChecked(True)
    seen = []
    in_dialog(lambda box: (seen.extend((box.informativeText(), *buttons(box))), box.reject()))
    click(editor, "저장")
    assert "끝이 시작보다 빠릅니다" in seen[0]
    assert set(seen[1:]) == {"넣지 않고 저장", "취소"}, "넣을 수 없는 값을 넣자고 한다"
    assert editor.saved is None


def test_longer_period_gets_the_days_it_did_not_have(open_editor):
    """이틀짜리 항목을 고르면 나머지 요일이 꺼져, 기간을 늘려도 그 요일은 빠졌다."""
    editor = open_editor()
    put(editor, "19:00")
    [item] = editor.order.values
    two = item.model_copy(update={"dates": (TOMORROW, TOMORROW + dt.timedelta(days=1))})
    editor.picker.show_item(two)
    assert editor.picker.item() == two
    editor.picker.last.setDate(to_qdate(TOMORROW + dt.timedelta(days=9)))
    assert len(editor.picker.item().dates) == 10


def test_past_wish_is_shown_with_its_own_date(open_editor):
    editor = open_editor()
    put(editor, "19:00")
    [item] = editor.order.values
    old = item.model_copy(update={"dates": (TOMORROW - dt.timedelta(days=5),)})
    editor.picker.show_item(old)
    assert editor.picker.item() == old


def test_too_many_wishes_are_explained_in_korean(open_editor):
    editor = open_editor()
    put(editor, "19:00")
    [item] = editor.order.values
    many = [item.model_copy(update={"start": dt.time(9 + n // 60, n % 60)}) for n in range(51)]
    editor.order.set_values(many)
    click(editor, "저장")
    assert editor._error.text() == "한 감시에는 50개까지만 넣을 수 있습니다."


def test_several_days_follow_the_weekdays(open_editor):
    picker = open_editor().picker
    picker.several.setChecked(True)
    picker.last.setDate(to_qdate(TOMORROW + dt.timedelta(days=13)))
    for weekday, box in enumerate(picker.weekdays):
        box.setChecked(weekday >= 5)
    item = picker.item()
    assert len(item.dates) == 4
    assert {day.weekday() for day in item.dates} == {5, 6}
    picker.several.setChecked(False)
    picker.show_item(item)
    assert picker.item() == item, "목록에서 다시 고르면 다른 날짜가 된다"


@pytest.mark.parametrize(
    ("days", "weekdays", "start", "message"),
    [
        (2, (TOMORROW + dt.timedelta(days=3),), "19:00", "그 요일이 없습니다"),
        (40, tuple(TOMORROW + dt.timedelta(days=n) for n in range(7)), "19:00", "31일까지만"),
        (1, (TOMORROW,), "21:30", "끝이 시작보다 빠릅니다"),
    ],
    ids=["요일이 없는 기간", "너무 긴 기간", "거꾸로 된 범위"],
)
def test_wrong_wishes_are_explained(open_editor, days, weekdays, start, message):
    editor = open_editor()
    picker = editor.picker
    picker.several.setChecked(days > 1)
    picker.last.setDate(to_qdate(TOMORROW + dt.timedelta(days=days - 1)))
    chosen = {day.weekday() for day in weekdays}
    for weekday, box in enumerate(picker.weekdays):
        box.setChecked(weekday in chosen)
    put(editor, start, "21:00")
    assert message in editor._error.text()
    assert editor._error.isVisible()
    assert listed(editor) == []


def test_saving_tells_what_is_missing(lookout, open_editor):
    editor = open_editor()
    click(editor, "저장하고 감시 시작")
    assert "하나 이상 '추가'" in editor._error.text()
    put(editor, "19:00")
    assert not editor._error.isVisible()
    editor.ends.wanted.setChecked(True)
    yesterday = lookout.context.now() - dt.timedelta(days=1)
    editor.ends.edit.setDate(to_qdate(yesterday.date()))
    click(editor, "저장하고 감시 시작")
    assert editor.saved is None
    assert "종료 시각이 됐습니다" in editor._error.text()
    click(editor, "저장")
    assert editor.saved.ends_at.date() == yesterday.date()
    assert not editor.start_requested


def test_editing_keeps_what_the_user_did_not_touch(open_editor, site):
    noon = dt.datetime.combine(TOMORROW, dt.time(12), tzinfo=KST)
    task = wish(
        site,
        "19:00",
        "17:30-20:30",
        mode=MatchMode.ALL_AVAILABLE,
        interval_seconds=7,
        channels=(ChannelId.APP, ChannelId.SOUND),
        starts_at=noon,
        ends_at=noon + dt.timedelta(hours=5),
    )
    editor = open_editor(task)
    editor.order.view.setCurrentRow(1)  # 들여다보기만 한 것은 고친 것이 아니다.
    click(editor, "저장")
    assert editor.saved == task
