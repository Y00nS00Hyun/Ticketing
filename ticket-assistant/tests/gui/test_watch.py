"""취소표 감시: 화면에서 시작한 감시가 알림이 되어 돌아오고, 이력에 남는 데까지."""

import datetime as dt
import urllib.request
from contextlib import closing

import pytest

from tests.gui.desk import TOMORROW, Desk, FakeTray, buttons, cancel, click, in_dialog, rows, wish
from tests.watching import PermittedEscapeAdapter, hope
from ticket_assistant.adapters.registry import ProviderRegistry, default_registry
from ticket_assistant.config.settings import AppSettings
from ticket_assistant.core.events import AlertKind, AlertRaised, LocalAlert
from ticket_assistant.core.state_machine import State
from ticket_assistant.gui.pages.practice import WATCH, WATCH_PROVIDER
from ticket_assistant.gui.pages.watch_dashboard import slot_text, status_text, warnings
from ticket_assistant.models import (
    AlertMessage,
    AvailabilityStatus,
    ChannelId,
    MatchMode,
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
    assert title in window.notice.text
    assert title in window.dashboard.alerts.item(0).text()
    click(window.notice, "예약 페이지 열기")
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
    assert "취소표가 나왔습니다" in lookout.window.notice.text
    assert lookout.sounds.played == []


def test_toast_opens_what_it_told(lookout, qtbot):
    """Qt는 어느 알림을 눌렀는지 알려 주지 않는다. 뒤에 뜬 문제 알림이 예약 페이지를 가리면 안 된다."""
    window = lookout.window
    window.tray = FakeTray()
    window.go_to("logs")

    def toast(url: str) -> None:
        message = AlertMessage(
            "1", "제목", "내용", WATCH_PROVIDER, task_id="작업" if url else "", url=url
        )
        lookout.tell(LocalAlert(ChannelId.DESKTOP, message))

    page = f"{lookout.context.practice_sites[WATCH_PROVIDER]}/?product=lab"
    toast(page)
    toast("")
    window._toast_action()
    qtbot.waitUntil(lambda: lookout.opened == [page])

    window._page_toasted -= 61
    toast("")
    window._toast_action()
    assert window.watch.isVisible(), "오래된 알림 대신 멈춘 감시를 보여 줘야 한다"

    toast(page)
    lookout.tell(AlertRaised("", AlertKind.ACTION, "좌석을 골라 주세요", ""))
    window._toast_action()
    qtbot.wait(100)
    assert lookout.opened == [page], "다른 알림을 눌렀는데 취소표의 예약 페이지가 열렸다"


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
    page.slots.selectRow(2)
    cancel(site, "19:00")
    qtbot.waitUntil(lambda: rows(page.slots)[0][4] == "예약 가능")
    assert picked() == "17:30", "사용자가 고른 회차가 저절로 바뀌었다"


def test_problem_alert_leads_to_the_watch_page(lookout, qtbot):
    message = AlertMessage("1", "취소표 감시를 멈췄습니다", "예약처가 막았습니다.", WATCH_PROVIDER)
    for channel in (ChannelId.APP, ChannelId.SOUND):
        lookout.tell(LocalAlert(channel, message))
    assert lookout.sounds.played == [AlertKind.PROBLEM]
    click(lookout.window.notice, "감시 보기")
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
    qtbot.waitUntil(lambda: "취소표가 나왔습니다" in desk.window.notice.text, timeout=15_000)
    assert is_up(address)

    desk.window.go_to("practice")
    click(desk.window.practice, "연습 사이트 닫기")
    qtbot.waitUntil(lambda: desk.context.watches == ())
    qtbot.waitUntil(lambda: not is_up(address))
    assert not desk.window.watch.add_button.isEnabled()
    assert "오류" not in past(desk), "연습을 닫으면 가짜 오류가 남는다"


def test_leaving_the_app_closes_the_practice_site(desk, qtbot):
    address = practise(desk)
    qtbot.waitUntil(lambda: len(desk.context.active_watches) == 1)
    desk.window.quit()
    assert not is_up(address)
