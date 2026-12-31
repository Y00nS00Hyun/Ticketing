"""취소표 감시: 화면에서 시작한 감시가 알림이 되어 돌아오고, 이력에 남는 데까지."""

import datetime as dt
import urllib.request
from contextlib import closing

import pytest

from mock_server.scenario import Fault
from mock_server.slots import SlotApp
from tests.gui.desk import TOMORROW, Desk, FakeTray, buttons, cancel, click, in_dialog, rows, wish
from tests.watching import PermittedEscapeAdapter, hope
from ticket_assistant.adapters.mock_ticket import MockEscapeSource
from ticket_assistant.adapters.registry import ProviderRegistry, default_registry
from ticket_assistant.config.settings import AppSettings
from ticket_assistant.core.events import AlertKind, AlertRaised, LocalAlert
from ticket_assistant.core.state_machine import State
from ticket_assistant.gui import theme
from ticket_assistant.gui.main_window import TOASTS_TOGETHER
from ticket_assistant.gui.pages.practice import WATCH, WATCH_PROVIDER, open_watch_site
from ticket_assistant.gui.pages.priority_editor import MOST_DAYS
from ticket_assistant.gui.pages.watch_dashboard import (
    slot_name,
    slot_text,
    status_text,
    task_name,
    warnings,
)
from ticket_assistant.gui.text import short_day
from ticket_assistant.models import (
    AlertMessage,
    AvailabilityStatus,
    ChannelId,
    MatchMode,
    SlotQuery,
    SlotState,
    WatchStatus,
    WatchTask,
)
from ticket_assistant.services.watch_report import WatchReport


def begin(desk: Desk, qtbot, task: WatchTask) -> WatchTask:
    """감시를 시작하고 첫 조회가 끝나기를 기다린다."""

    def answered() -> bool:
        report = desk.context.watch(task.id)
        return report is not None and report.last_checked is not None

    desk.context.save_watch(task, start=True)
    qtbot.waitUntil(answered)
    return task


def status(desk: Desk, task: WatchTask) -> WatchStatus | None:
    report = desk.context.watch(task.id)
    return report.task.status if report else None


def past(desk: Desk, column: int = 1) -> list[str]:
    """감시 이력에서 한 칸씩."""
    desk.window.watch_history.refresh()
    return [line[column] for line in rows(desk.window.watch_history.table)]


# 화면 ---------------------------------------------------------------------------


def test_page_offers_the_practice_while_no_site_may_be_watched(desk, site):
    window, page = desk.window, desk.window.watch
    window.go_to("watch")
    assert not page.add_button.isEnabled()
    click(page, "연습해 보기")
    assert window.practice.isVisible()
    desk.context.set_practice_site(WATCH_PROVIDER, site.base_url)
    window.go_to("watch")
    assert page.add_button.isEnabled()
    assert "연습해 보기" not in buttons(page)


def test_buttons_follow_the_task(lookout, site, qtbot):
    page = lookout.window.watch
    lookout.window.go_to("watch")
    task = begin(lookout, qtbot, wish(site, "19:00"))

    def usable() -> set[str]:
        names = ("감시 시작", "일시정지", "끝내기", "고치기", "삭제")
        return {name for name in names if buttons(page)[name].isEnabled()}

    assert usable() == {"일시정지", "끝내기", "고치기", "삭제"}
    click(page, "일시정지")
    qtbot.waitUntil(lambda: status(lookout, task) is WatchStatus.PAUSED)
    assert usable() == {"감시 시작", "끝내기", "고치기", "삭제"}
    assert "사용자가 멈췄습니다." in page._detail.text()
    click(page, "감시 시작")
    qtbot.waitUntil(lambda: status(lookout, task) is WatchStatus.ACTIVE)
    click(page, "끝내기")
    qtbot.waitUntil(lambda: status(lookout, task) is WatchStatus.FINISHED)
    assert usable() == {"감시 시작", "고치기", "삭제"}
    in_dialog(lambda box: click(box, "삭제"))
    click(page, "삭제")
    qtbot.waitUntil(lambda: lookout.context.watches == ())
    assert rows(page.table) == rows(page.slots) == []
    assert usable() == set()


def test_page_tells_what_the_user_must_notice(site):
    now = dt.datetime.now(dt.UTC)
    task = wish(site, "19:00", "20:30").model_copy(update={"status": WatchStatus.ACTIVE})
    fine = WatchReport(task, "연습")
    assert (status_text(fine, now), warnings(fine)) == ("감시 중", [])
    late = WatchReport(task, "연습", late=True)
    assert status_text(late, now) == "확인 지연"
    assert "밀리고 있습니다" in warnings(late)[0]
    soon = task.model_copy(update={"starts_at": now + dt.timedelta(minutes=1)})
    assert status_text(WatchReport(soon, "연습", late=True), now) == "시작 예정"
    assert warnings(WatchReport(task, "연습", unmatched=(0, 1))) == [
        "1순위, 2순위에 맞는 회차가 없습니다. 날짜와 시각을 확인해 주세요."
    ]


def test_slot_keeps_its_last_known_state_in_sight():
    sold_out, error = AvailabilityStatus.SOLD_OUT, AvailabilityStatus.ERROR
    assert slot_text(SlotState(status=sold_out, seen=sold_out)) == "매진"
    assert slot_text(SlotState(status=sold_out, seen=error, misses=1)) == "매진 (지금은 조회 실패)"
    assert slot_text(SlotState(seen=error, misses=1)) == "조회 실패"


@pytest.mark.parametrize(
    ("time", "keep", "after", "left"),
    [
        ("20:30", False, WatchStatus.FINISHED, 2),
        ("20:30", True, WatchStatus.ACTIVE, 1),
        ("19:00", None, WatchStatus.FINISHED, 2),
    ],
    ids=["감시 끝내기", "더 높은 순위만", "1순위를 예약"],
)
def test_booked_slot_ends_or_narrows_the_watch(lookout, site, qtbot, time, keep, after, left):
    page = lookout.window.watch
    lookout.window.go_to("watch")
    task = begin(lookout, qtbot, wish(site, "19:00", "20:30"))

    def answer(dialog):
        dialog.slot.setCurrentIndex(["19:00", "20:30"].index(time))
        assert dialog.keep.isEnabled() is (time == "20:30"), "1순위보다 높은 순위는 없다"
        if keep:
            dialog.keep.setChecked(True)
        click(dialog, "확인")

    in_dialog(answer)
    click(page, "예약 완료")

    def done() -> bool:
        now = lookout.context.watch(task.id).task
        return now.status is after and len(now.preference.priorities) == left

    qtbot.waitUntil(done)
    if after is WatchStatus.FINISHED:
        assert f"{time} 회차를 예약했습니다." in lookout.context.watch(task.id).task.reason
    else:
        assert "1순위까지만" in lookout.window.notice.text


def test_booked_slot_is_the_one_that_was_open(lookout, site, qtbot):
    """예약하고 나면 그 회차도 매진으로 보인다. 앱이 골라 둔 1순위를 예약한 것으로 적으면 안 된다."""
    page = lookout.window.watch
    lookout.window.go_to("watch")
    begin(lookout, qtbot, wish(site, "19:00", "20:30", "17:30", mode=MatchMode.ALL_AVAILABLE))
    seen = []

    def look(dialog):
        booked = dialog.booked
        seen.append(slot_name(booked)[-5:] if booked else "")
        assert buttons(dialog)["확인"].isEnabled() is (booked is not None)
        dialog.slot.setCurrentIndex(1)
        dialog.keep.setChecked(True)
        dialog.slot.setCurrentIndex(2)
        assert dialog.keep.isChecked(), "회차를 고치자 고른 것이 되돌아갔다"
        dialog.slot.setCurrentIndex(0)
        assert dialog.finish.isChecked()
        click(dialog, "취소")

    def ask() -> None:
        in_dialog(look)
        click(page, "예약 완료")

    def open_and_sell(time: str) -> None:
        cancel(site, time)
        row = ["19:00", "20:30", "17:30"].index(time)
        qtbot.waitUntil(lambda: rows(page.slots)[row][4] == "예약 가능")
        site.app.sell(SlotApp.key("lab", TOMORROW, time))
        qtbot.waitUntil(lambda: rows(page.slots)[row][4] == "매진")

    ask()
    open_and_sell("20:30")
    ask()
    open_and_sell("17:30")
    ask()
    page.slots.selectRow(0)
    ask()
    assert seen == ["", "20:30", "", "19:00"], "모르면 비워 두고, 사용자가 고른 줄은 따라야 한다"


def test_watching_the_better_slots_restarts_a_paused_watch(lookout, site, qtbot):
    page = lookout.window.watch
    lookout.window.go_to("watch")
    task = begin(lookout, qtbot, wish(site, "19:00", "20:30"))
    lookout.context.bridge.pause_watch(task.id)
    qtbot.waitUntil(lambda: status(lookout, task) is WatchStatus.PAUSED)

    def answer(dialog):
        dialog.slot.setCurrentIndex(1)
        dialog.keep.setChecked(True)
        click(dialog, "확인")

    in_dialog(answer)
    click(page, "예약 완료")
    qtbot.waitUntil(lambda: status(lookout, task) is WatchStatus.ACTIVE)


def test_watch_ends_if_nothing_better_is_left(lookout, site, qtbot):
    """1순위의 시각이 이미 지났으면, 2순위를 예약한 뒤에 계속 볼 것이 없다."""
    task = wish(site, "00:00", "20:30")
    past_day, wanted = task.preference.priorities
    past_day = past_day.model_copy(update={"dates": (TOMORROW - dt.timedelta(days=1),)})
    wants = task.preference.model_copy(update={"priorities": (past_day, wanted)})
    task = begin(lookout, qtbot, task.model_copy(update={"preference": wants}))
    [slot] = lookout.context.watch(task.id).slots
    lookout.window.watch._record_booking(task, slot, keep=True)
    qtbot.waitUntil(lambda: status(lookout, task) is WatchStatus.FINISHED)
    assert "모두 지나 감시를 끝냈습니다" in lookout.window.notice.text


def test_watches_of_the_same_room_can_be_told_apart(lookout, site, qtbot):
    page, day = lookout.window.watch, TOMORROW + dt.timedelta(days=1)
    first = begin(lookout, qtbot, wish(site, "19:00", "20:30"))
    item = first.preference.priorities[0].model_copy(update={"dates": (day,)})
    wants = first.preference.model_copy(update={"priorities": (item,)})
    second = begin(lookout, qtbot, wish(site, "19:00").model_copy(update={"preference": wants}))
    names = [task_name(task) for task in (first, second)]
    assert [line[0] for line in rows(page.table)] == names
    assert names[0].endswith(short_day(TOMORROW))
    assert names[1].endswith(short_day(day))
    asked = []
    in_dialog(lambda box: (asked.append(box.text()), click(box, "취소")))
    page.select(second.id)
    lookout.window.go_to("watch")
    click(page, "삭제")
    assert names[1] in asked[0]


# 알림 ---------------------------------------------------------------------------


def test_cancellation_is_told_everywhere_and_opens_the_page(lookout, site, qtbot):
    window = lookout.window
    window.tray = tray = FakeTray()
    window.go_to("watch")
    begin(lookout, qtbot, wish(site, "19:00", "20:30"))
    assert [line[4] for line in rows(window.watch.slots)] == ["매진", "매진"]
    assert lookout.sounds.played == []

    cancel(site, "20:30")
    qtbot.waitUntil(lambda: len(tray.shown) == 1 and len(lookout.sounds.played) == 1)
    assert lookout.sounds.played == [AlertKind.AVAILABLE]
    title = tray.shown[0][0]
    assert "20:30 (2순위)" in title
    assert title in window.watch_notices.offer.text
    assert title in window.dashboard.alerts.item(0).text()
    click(window.watch_notices, "예약 페이지 열기")
    qtbot.waitUntil(lambda: len(lookout.opened) == 1)
    assert lookout.opened[0].startswith(site.base_url)
    assert str(TOMORROW) in lookout.opened[0]
    window._toast_action()
    qtbot.waitUntil(lambda: len(lookout.opened) == 2)
    assert lookout.opened[0] == lookout.opened[1]

    qtbot.waitUntil(lambda: past(lookout).count("알림 보냄") == len(ChannelId))
    assert sorted(set(past(lookout))) == ["감시 시작", "알림 보냄", "취소표"]
    qtbot.waitUntil(lambda: rows(window.watch.slots)[1][4] == "예약 가능")


def test_channels_that_cannot_work_are_told_and_recorded(lookout, site, qtbot):
    """작업 표시줄의 아이콘도 스피커도 없는 PC."""
    lookout.window.tray = None
    lookout.sounds.device = False
    begin(lookout, qtbot, wish(site, "19:00"))
    assert "알림음이 나지 않습니다" in lookout.window.notice.text, "기다리기 전에 알아야 한다"
    cancel(site, "19:00")
    qtbot.waitUntil(lambda: past(lookout).count("알림 보내지 못함") == 2)
    lookout.window.watch_history.filter.setCurrentText("오류와 중단")
    told = " ".join(past(lookout, 3))
    assert "작업 표시줄에 아이콘이 없어" in told
    assert "소리를 낼 장치가 없습니다." in told
    assert "취소표가 나왔습니다" in lookout.window.watch_notices.offer.text
    assert lookout.sounds.played == []


def test_toast_never_opens_another_page(lookout, site, qtbot):
    """Qt는 어느 알림을 눌렀는지 알려 주지 않는다. 함께 뜬 알림이 있으면 앱 창을 열어 고르게 한다."""
    window = lookout.window
    window.tray = FakeTray()
    window.go_to("logs")
    task = begin(lookout, qtbot, wish(site, "19:00"))

    def toast(place: str, task_id: str = task.id) -> None:
        message = AlertMessage("1", "제목", "내용", WATCH_PROVIDER, task_id=task_id, url=place)
        lookout.tell(LocalAlert(ChannelId.DESKTOP, message))

    def opened_by_a_click() -> list[str]:
        lookout.opened.clear()
        window.hide()
        window._toast_action()
        qtbot.waitUntil(lambda: bool(lookout.opened) or window.isVisible())
        return list(lookout.opened)

    def later() -> None:
        shown, place = window._last_toast
        window._last_toast = shown - TOASTS_TOGETHER, place

    first, second = (f"{site.base_url}/?product=lab&date={day}" for day in (1, 2))
    toast(first)
    toast(first)
    assert opened_by_a_click() == [first]
    toast(second)
    assert opened_by_a_click() == [], "앞의 알림을 눌렀을 수도 있는데 다른 날짜가 열렸다"
    later()
    toast(second)
    assert opened_by_a_click() == [second]
    lookout.tell(AlertRaised("", AlertKind.ACTION, "좌석을 골라 주세요", ""))
    assert opened_by_a_click() == []
    later()
    toast("", task_id="")
    window._toast_action()
    assert window.watch.isVisible(), "문제를 알리는 알림은 감시 화면을 연다"
    later()
    toast(first, task_id="지운 감시")
    assert opened_by_a_click() == [], "이미 지운 감시의 주소가 열렸다"


def test_best_of_several_openings_stays_in_sight(lookout, site, qtbot):
    window, notices = lookout.window, lookout.window.watch_notices
    near, far = TOMORROW, TOMORROW + dt.timedelta(days=1)
    both = wish(site, "20:30", mode=MatchMode.ALL_AVAILABLE)
    first = both.preference.priorities[0]
    later = first.model_copy(update={"dates": (far,)})
    wants = both.preference.model_copy(update={"priorities": (first, later)})
    begin(lookout, qtbot, both.model_copy(update={"preference": wants}))
    cancel(site, "20:30")
    qtbot.waitUntil(lambda: "(1순위)" in notices.offer.text)
    cancel(site, "20:30", far)
    qtbot.waitUntil(lambda: "그 밖에 알림이 1건 더" in notices.offer.text)
    assert "(1순위)" in notices.offer.text, "낮은 순위의 알림이 높은 순위를 덮었다"
    window.notice.show_message("info", "받은 파일을 저장했습니다")
    click(notices, "예약 페이지 열기")
    qtbot.waitUntil(lambda: len(lookout.opened) == 1)
    assert str(near) in lookout.opened[0]

    site.app.sell(SlotApp.key("lab", near, "20:30"))
    qtbot.waitUntil(lambda: "(2순위)" in notices.offer.text)
    assert "그 밖에" not in notices.offer.text
    click(notices, "닫기")
    qtbot.wait(1200)
    assert not notices.offer.isVisible(), "닫은 알림이 다시 떴다"


def test_alert_goes_away_with_its_watch(lookout, site, qtbot):
    notices = lookout.window.watch_notices
    task = begin(lookout, qtbot, wish(site, "19:00"))
    cancel(site, "19:00")
    qtbot.waitUntil(notices.offer.isVisible)
    lookout.context.bridge.finish_watch(task.id, "예약했습니다.")
    qtbot.waitUntil(lambda: not notices.offer.isVisible())


def test_problem_goes_away_when_it_is_solved(lookout, site, qtbot):
    trouble = lookout.window.watch_notices.trouble
    begin(lookout, qtbot, wish(site, "19:00"))
    site.app.faults.add(Fault("error503", "/api/slots", 3))
    qtbot.waitUntil(trouble.isVisible, timeout=20_000)
    assert "3번 잇따라 실패했습니다" in trouble.text
    qtbot.waitUntil(lambda: not trouble.isVisible(), timeout=20_000)


def test_problem_the_reports_do_not_show_stays_until_closed(lookout, site, qtbot):
    """풀렸는지 알 수 없는 문제까지 저절로 치우면, 사용자가 보기 전에 사라진다."""
    notices = lookout.window.watch_notices
    begin(lookout, qtbot, wish(site, "19:00"))
    message = AlertMessage("1", "감시에 문제가 있습니다", "까닭", WATCH_PROVIDER)
    lookout.tell(LocalAlert(ChannelId.APP, message))
    for _ in range(2):
        qtbot.waitSignal(lookout.context.watches_changed).wait()
    assert notices.trouble.isVisible()
    click(notices, "닫기")
    assert not notices.trouble.isVisible()


def test_alert_can_be_used_while_editing(lookout, site, qtbot):
    """편집 창이 떠 있는 동안 본 창의 단추는 눌리지 않는다."""
    begin(lookout, qtbot, wish(site, "19:00"))

    def answer(editor):
        qtbot.waitUntil(editor.order.add_button.isEnabled)
        click(editor, "추가")
        cancel(site, "19:00")
        qtbot.waitUntil(lambda: "예약 페이지 열기" in buttons(editor))
        click(editor, "예약 페이지 열기")
        qtbot.waitUntil(lambda: len(lookout.opened) == 1)
        assert len(editor.order.values) == 1, "적던 것이 사라졌다"
        click(editor, "취소")

    in_dialog(answer)
    lookout.context.edit_watch.emit(None)
    assert lookout.window.watch_notices.offer.isVisible()
    assert len(lookout.opened) == 1


@pytest.mark.parametrize("early", [True, False], ids=["감시하기 전", "다른 화면을 보는 사이"])
def test_open_slot_is_brought_into_view(lookout, site, qtbot, early):
    """회차가 많아 표 아래쪽에 있어도, 열린 회차가 보여야 한다."""
    page, last = lookout.window.watch, TOMORROW + dt.timedelta(days=2)
    days = tuple(TOMORROW + dt.timedelta(days=n) for n in range(3))
    task = wish(site, "17:30-20:30")
    [item] = task.preference.priorities
    wants = task.preference.model_copy(
        update={"priorities": (item.model_copy(update={"dates": days}),)}
    )

    def seen() -> bool:
        place = page.slots.visualItemRect(page.slots.item(8, 0))
        return page.slots.viewport().rect().contains(place)

    if early:
        cancel(site, "20:30", last)
    lookout.window.go_to("watch")
    begin(lookout, qtbot, task.model_copy(update={"preference": wants}))
    qtbot.waitUntil(lambda: len(rows(page.slots)) == 9)
    if not early:
        assert not seen(), "모든 줄이 보여 시험이 되지 않는다"
        lookout.window.go_to("logs")
        cancel(site, "20:30", last)
    qtbot.waitUntil(lambda: rows(page.slots)[8][4] == "예약 가능")
    lookout.window.go_to("watch")
    qtbot.waitUntil(seen)


def test_chosen_slot_is_forgotten_with_another_watch(lookout, site, qtbot):
    page = lookout.window.watch
    lookout.window.go_to("watch")
    first = begin(lookout, qtbot, wish(site, "19:00", "20:30"))
    second = begin(lookout, qtbot, wish(site, "20:30", "19:00"))
    page.select(first.id)
    page.slots.selectRow(0)
    page.select(second.id)
    chosen = rows(page.slots)[page.slots.currentRow()]
    assert (chosen[0], chosen[3]) == ("1순위", "20:30"), "다른 감시에서 고른 19:00이 남았다"


def test_open_slot_is_ready_to_be_booked(lookout, site, qtbot):
    """1순위를 골라 둔 채 2순위가 열리면 엉뚱한 회차의 예약 페이지를 열게 된다."""
    page = lookout.window.watch
    lookout.window.go_to("watch")
    begin(lookout, qtbot, wish(site, "19:00", "20:30", "17:30", mode=MatchMode.ALL_AVAILABLE))

    def picked() -> str:
        return rows(page.slots)[page.slots.currentRow()][3]

    assert picked() == "19:00"
    cancel(site, "20:30")
    qtbot.waitUntil(lambda: picked() == "20:30")
    site.app.sell(SlotApp.key("lab", TOMORROW, "20:30"))
    qtbot.waitUntil(lambda: rows(page.slots)[1][4] == "매진")
    assert picked() == "20:30", "알린 회차에서 다른 회차로 옮겨 갔다"
    page.slots.selectRow(2)
    cancel(site, "19:00")
    qtbot.waitUntil(lambda: rows(page.slots)[0][4] == "예약 가능")
    assert picked() == "17:30", "사용자가 고른 회차가 저절로 바뀌었다"
    colors = [page.slots.item(r, 4).foreground().color().name() for r in range(3)]
    assert colors == [theme.PRIMARY.lower(), theme.INK.lower(), theme.INK.lower()]


def test_problem_alert_leads_to_the_watch_page(lookout, qtbot):
    message = AlertMessage("1", "취소표 감시를 멈췄습니다", "예약처가 막았습니다.", WATCH_PROVIDER)
    for channel in (ChannelId.APP, ChannelId.SOUND):
        lookout.tell(LocalAlert(channel, message))
    assert lookout.sounds.played == [AlertKind.PROBLEM]
    click(lookout.window.watch_notices, "감시 보기")
    assert lookout.window.watch.isVisible()


# 이력 ---------------------------------------------------------------------------


def test_history_can_be_narrowed_and_cleared(lookout, site, qtbot):
    window, page = lookout.window, lookout.window.watch_history
    window.go_to("watch_history")
    begin(lookout, qtbot, wish(site, "19:00", channels=(ChannelId.APP,)))
    cancel(site, "19:00")
    qtbot.waitUntil(lambda: "알림 보냄" in past(lookout))
    for name, kinds in {
        "취소표와 상태 변경": ["취소표"],
        "알림": ["알림 보냄"],
        "오류와 중단": [],
        "감시 시작과 끝": ["감시 시작"],
        "모두": ["알림 보냄", "취소표", "감시 시작"],
    }.items():
        page.filter.setCurrentText(name)
        assert past(lookout) == kinds, name
    in_dialog(lambda box: click(box, "지우기"))
    click(page, "이력 모두 지우기")
    qtbot.waitUntil(lambda: "알림 기록 1건은 남겼습니다" in window.notice.text)
    assert past(lookout) == ["알림 보냄"], "열려 있는 회차를 이미 알렸다는 기록은 남아야 한다"


# 창 전체 --------------------------------------------------------------------------


def test_emergency_stop_counts_watches_too(lookout, site, qtbot):
    task = begin(lookout, qtbot, wish(site, "19:00"))
    plan = lookout.plan()
    lookout.context.start(plan)
    qtbot.waitUntil(lambda: lookout.state(plan) is State.WAITING_FOR_OPEN)
    lookout.window.emergency_stop()
    qtbot.waitUntil(lambda: status(lookout, task) is WatchStatus.PAUSED)
    qtbot.waitUntil(lambda: "예약 1건과 감시 1건을 멈췄습니다." in lookout.window.notice.text)
    lookout.context.start_watch(task)
    qtbot.waitUntil(lambda: status(lookout, task) is WatchStatus.ACTIVE)
    lookout.window.emergency_stop()
    qtbot.waitUntil(lambda: lookout.window.notice.text == "감시 1건을 멈췄습니다.")


def test_closing_with_only_a_watch_asks_first(lookout, site, qtbot):
    window = lookout.window
    window.tray = FakeTray()
    begin(lookout, qtbot, wish(site, "19:00"))
    seen = []

    def stay(box):
        seen.append((box.text(), box.informativeText()))
        click(box, "트레이에서 계속 기다리기")

    in_dialog(stay)
    window.close()
    [(asked, details)] = seen
    assert asked == "진행 중인 취소표 감시가 1건 있습니다."
    assert details == "연습 사이트의 감시는 종료하면 지워집니다."
    assert not window.isVisible()
    assert len(lookout.context.active_watches) == 1


@pytest.fixture
def registry() -> ProviderRegistry:
    """조회를 허락한 실제 예약처가 하나 있다."""
    return ProviderRegistry([*default_registry(), PermittedEscapeAdapter()])


@pytest.mark.parametrize("resume", [True, False], ids=["이어 가기", "이어 가지 않기"])
def test_watch_after_a_restart(tmp_path, registry, site, qtbot, resume):
    settings = AppSettings(resume_armed_plans=resume)
    real = WatchTask(preference=hope("19:00", site=site.base_url, day=TOMORROW), interval_seconds=1)
    practice = real.preference.model_copy(
        update={"provider": WATCH_PROVIDER, "site_url": "http://127.0.0.1:9"}
    )
    with closing(Desk(tmp_path, settings, registry=registry)) as first:
        begin(first, qtbot, real)
        first.context.save_watch(WatchTask(preference=practice))
        qtbot.waitUntil(lambda: len(first.context.watches) == 2)
        first.window.tray = FakeTray()
        seen = []
        in_dialog(lambda box: (seen.append(box.informativeText()), click(box, "취소")))
        first.window.close()
        assert ("다음에 앱을 열면 이어서 감시합니다." in seen[0]) is resume
    with closing(Desk(tmp_path, registry=registry)) as second:
        second.window.resume_waiting()
        qtbot.waitUntil(lambda: status(second, real) is not None)
        assert len(second.context.watches) == 1, "사이트가 사라진 연습이 남아 있다"
        if resume:
            assert status(second, real) is WatchStatus.ACTIVE
            qtbot.waitUntil(lambda: "취소표 감시 1건을 이어 갑니다." in second.window.notice.text)
        else:
            assert status(second, real) is WatchStatus.PAUSED
            assert "이어 가지 않게" in second.context.watch(real.id).task.reason


# 연습 ---------------------------------------------------------------------------


def practise(desk: Desk) -> str:
    """취소표 감시 연습을 1초 간격으로 시작하고 그 사이트의 주소를 돌려준다."""
    page = desk.window.practice
    desk.window.go_to("practice")
    page.kind.setCurrentIndex(page.kind.findData(WATCH))
    page.cancels.setMinimum(1)
    page.cancels.setValue(1)
    in_dialog(lambda editor: click(editor, "저장하고 감시 시작"))
    click(page, "연습 시작")
    return page._servers[WATCH].base_url


def is_up(address: str) -> bool:
    try:
        with urllib.request.urlopen(f"{address}/api/products", timeout=0.5):
            return True
    except OSError:
        return False


def test_practice_goes_from_the_editor_to_an_alert(desk, qtbot):
    address = practise(desk)
    assert desk.window.watch.isVisible()
    qtbot.waitUntil(lambda: len(desk.context.active_watches) == 1)
    assert desk.window.watch.chosen.task.id == desk.context.active_watches[0].id
    notices = desk.window.watch_notices
    qtbot.waitUntil(lambda: "취소표가 나왔습니다" in notices.offer.text, timeout=15_000)
    assert is_up(address)

    desk.window.go_to("practice")
    click(desk.window.practice, "연습 사이트 닫기")
    qtbot.waitUntil(lambda: desk.context.watches == ())
    qtbot.waitUntil(lambda: not is_up(address))
    qtbot.waitUntil(lambda: not notices.offer.isVisible())
    assert not desk.window.watch.add_button.isEnabled()
    assert "오류" not in past(desk), "연습을 닫으면 가짜 오류가 남는다"


def test_practice_site_answers_for_every_day_of_a_wish():
    """며칠 치만 답하면, 여러 날을 넣은 연습은 확인하지 못한다는 알림으로 끝난다."""
    server = open_watch_site(TOMORROW, 60)
    try:
        for days in (0, MOST_DAYS - 1):
            day = TOMORROW + dt.timedelta(days=days)
            query = SlotQuery(server.base_url, "lab", day)
            assert MockEscapeSource(server.base_url).read(query).slots
    finally:
        server.stop()


def test_leaving_the_app_closes_the_practice_site(desk, qtbot):
    address = practise(desk)
    qtbot.waitUntil(lambda: len(desk.context.active_watches) == 1)
    desk.window.quit()
    assert not is_up(address)
