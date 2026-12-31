"""설정 화면: 바꾼 내용이 바로 적용되고, 확인되지 않은 기능은 묻고 켠다."""

import threading

import pytest
from PySide6.QtWidgets import QComboBox

from tests.gui.desk import Desk, buttons, click
from tests.support import until
from ticket_assistant.config.settings import AppSettings, BrowserKind, OpenWith, ProviderSettings
from ticket_assistant.core.errors import BrowserUnavailableError
from ticket_assistant.core.policy import Capability, PolicyStatus
from ticket_assistant.core.state_machine import State
from ticket_assistant.gui.pages import settings as settings_module
from ticket_assistant.models import ReservationType

MELON = {
    "provider": "melon_ticket",
    "reservation_type": ReservationType.SEAT_BASED,
    "reservation_url": "https://ticket.melon.com/performance/index.htm",
}


@pytest.fixture
def page(desk):
    desk.window.go_to("settings")
    return desk.window.settings_page


def pick(box: QComboBox, value: str) -> None:
    """사용자가 목록에서 고른 것처럼 한다."""
    index = box.findData(value)
    assert index >= 0
    box.setCurrentIndex(index)
    box.activated.emit(index)


def test_default_browser_choice_takes_effect_at_once(desk, page, qtbot):
    """앱을 다시 켜지 않아도 다음 예약부터 평소 쓰는 브라우저로 연다."""
    pick(page.open_with, OpenWith.SYSTEM_BROWSER)
    assert desk.context.settings.open_with is OpenWith.SYSTEM_BROWSER
    assert not page.browser.isEnabled()
    assert "기본 브라우저로 엽니다" in desk.window.browser._detail.text()
    plan = desk.plan(hours=0)
    desk.context.start(plan)
    qtbot.waitUntil(lambda: desk.opened == [plan.reservation_url])


def test_browser_kind_reaches_the_engine(desk, page, qtbot):
    pick(page.browser, BrowserKind.EDGE)
    assert desk.context.settings.browser is BrowserKind.EDGE
    assert desk.window.browser._detail.text().startswith("설치된 Edge")
    qtbot.waitUntil(lambda: desk.engine.browser._options.kind is BrowserKind.EDGE)


def test_error_while_applying_is_not_lost(desk, page, qtbot, monkeypatch, caplog):
    """로그인 정보를 지우지 못했는데 지운 것처럼 보이면 안 된다."""

    async def fail() -> None:
        raise OSError("지울 수 없음")

    monkeypatch.setattr(desk.engine, "_forget_login", fail)
    page.keep_login.click()
    qtbot.waitUntil(lambda: "처리하지 못했습니다" in desk.window.notice.text)
    assert "지울 수 없음" in caplog.text


def test_choices_survive_a_restart(tmp_path, qapp):
    first = Desk(tmp_path)
    page = first.window.settings_page
    page.keep_login.click()
    pick(page.browser, BrowserKind.CHROME)
    pick(page.open_with, OpenWith.SYSTEM_BROWSER)
    page.lead.setValue(25)
    page.lead.editingFinished.emit()
    page.resume.click()
    assert first.close()

    second = Desk(tmp_path)
    try:
        page = second.window.settings_page
        assert page.open_with.currentData() == OpenWith.SYSTEM_BROWSER
        assert page.browser.currentData() == BrowserKind.CHROME
        assert page.keep_login.isChecked()
        assert page.lead.value() == 25
        assert not page.resume.isChecked()
    finally:
        assert second.close()


def test_login_is_not_kept_unless_the_user_asks(page):
    assert not page.keep_login.isChecked()


@pytest.mark.parametrize("agreed", [True, False])
def test_unverified_feature_is_enabled_only_after_confirmation(desk, page, monkeypatch, agreed):
    asked = []
    monkeypatch.setattr(
        settings_module, "confirm", lambda *args, **_: asked.append(args[2]) or agreed
    )
    card = page.providers["melon_ticket"]
    toggle = card.toggles[Capability.OBSERVE_PAGE]
    assert not toggle.isChecked()
    toggle.click()
    assert len(asked) == 1
    assert "이용약관" in asked[0]
    assert toggle.isChecked() is agreed
    adapter = desk.context.registry.get("melon_ticket")
    chosen = desk.repository.load_settings().provider("melon_ticket").capabilities
    assert adapter.policy.is_enabled(Capability.OBSERVE_PAGE, chosen) is agreed
    if agreed:
        toggle.click()
        assert len(asked) == 1, "끌 때는 묻지 않는다"
        assert not toggle.isChecked()


def test_prohibited_features_cannot_be_switched_on(desk, page):
    checked = 0
    for name, card in page.providers.items():
        policy = desk.context.registry.get(name).policy
        for capability, toggle in card.toggles.items():
            if policy.status(capability) is PolicyStatus.PROHIBITED:
                assert not toggle.isEnabled()
                assert not toggle.isChecked()
                checked += 1
    assert checked
    ticketlink = page.providers["ticketlink"]
    assert not ticketlink.toggles[Capability.OBSERVE_PAGE].isEnabled()


def test_only_working_and_permitted_features_are_offered(page):
    """자동 좌석 선택도, 아직 만들지 않은 예약 가능 여부 읽기도 켤 수 있는 것처럼 보이지 않는다."""
    offered = {Capability.OPEN_PAGE, Capability.ALERT, Capability.OBSERVE_PAGE}
    for card in page.providers.values():
        watch = card.toggles[Capability.WATCH_AVAILABILITY]
        assert set(card.toggles) == {*offered, Capability.WATCH_AVAILABILITY}
        assert not watch.isEnabled()
        assert not watch.isChecked()


def test_switched_off_provider_does_not_start(desk, page, qtbot):
    page.providers["melon_ticket"].enabled.click()
    plan = desk.plan(**MELON)
    desk.context.start(plan)
    qtbot.waitUntil(lambda: "설정에서 꺼져 있습니다" in desk.window.notice.text)
    assert desk.state(plan) is State.IDLE
    assert not desk.context.plan(plan.id).armed


def test_settings_changed_elsewhere_are_shown(desk, page):
    off = ProviderSettings(enabled=False)
    desk.context.save_settings(providers={"keyescape": off}, login_lead_minutes=0)
    assert not page.providers["keyescape"].enabled.isChecked()
    assert page.lead.text() == "열지 않음"


def test_time_correction_can_be_switched_off(desk, page, qtbot):
    desk.engine.clock.offset_seconds = 3.0
    page.correct.click()
    qtbot.waitUntil(lambda: desk.engine.clock.offset_seconds == 0.0)
    assert not desk.repository.load_settings().use_time_correction


def test_browser_installation_reports_failure_and_success(desk, page, qtbot, monkeypatch):
    problems = [BrowserUnavailableError("연결할 수 없습니다"), None]

    async def install():
        if problem := problems.pop(0):
            raise problem

    monkeypatch.setattr("ticket_assistant.engine.install_chromium", install)
    # 화면을 열 때 시작한 설치 확인이 끝나기를 기다린다.
    qtbot.waitUntil(lambda: bool(page.install_note.text()), timeout=10_000)
    page.install_button.setEnabled(True)
    click(page, "앱 전용 브라우저 설치")
    qtbot.waitUntil(lambda: "설치하지 못했습니다" in page.install_note.text())
    assert "연결할 수 없습니다" in desk.window.notice.text
    assert buttons(page)["앱 전용 브라우저 설치"].isEnabled()
    click(page, "앱 전용 브라우저 설치")
    qtbot.waitUntil(lambda: page.install_note.text() == "설치돼 있습니다.")


def test_installation_goes_on_while_another_page_is_open(desk, page, qtbot, monkeypatch):
    """다른 화면에 다녀왔다고 단추가 다시 눌리면, 내려받기가 두 번 겹친다."""
    done = threading.Event()
    checks = []

    async def install():
        await until(done.is_set)

    async def is_installed():
        checks.append(done.is_set())
        return done.is_set()

    qtbot.waitUntil(lambda: bool(page.install_note.text()), timeout=10_000)
    monkeypatch.setattr("ticket_assistant.engine.install_chromium", install)
    monkeypatch.setattr(desk.engine.browser, "is_installed", is_installed)
    page.install_button.setEnabled(True)
    click(page, "앱 전용 브라우저 설치")
    desk.window.go_to("logs")
    desk.window.go_to("settings")
    qtbot.waitUntil(lambda: bool(checks))
    qtbot.wait(100)
    assert not page.install_button.isEnabled()
    assert "내려받는 중" in page.install_note.text()
    done.set()
    qtbot.waitUntil(lambda: page.install_note.text() == "설치돼 있습니다.")


def test_damaged_choice_is_refused(desk):
    """화면에서 잘못된 값이 와도 저장된 설정이 깨지지 않는다."""
    with pytest.raises(ValueError, match="login_lead_minutes"):
        desk.context.save_settings(login_lead_minutes=-5)
    assert desk.repository.load_settings() == AppSettings()
