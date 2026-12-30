"""브라우저 상태."""

from __future__ import annotations

from ticket_assistant.config.settings import OpenWith
from ticket_assistant.core.events import BrowserStatusChanged, Event
from ticket_assistant.gui import theme
from ticket_assistant.gui.context import AppContext
from ticket_assistant.gui.widgets import Badge, Card, Page, Table, button, label, row


class BrowserPage(Page):
    def __init__(self, context: AppContext) -> None:
        super().__init__(
            "브라우저 상태",
            "앱이 관리하는 브라우저와 예약 탭입니다. 창은 언제든 직접 조작할 수 있습니다.",
        )
        self._context = context
        self.status = BrowserStatusChanged(False, "실행하지 않음")
        self._badge = Badge()
        self._detail = label("", "muted", wrap=True)
        self.start_button = button("브라우저 켜기", self._restart, "primary")
        self.restart_button = button("다시 시작", self._restart)
        self.close_button = button("브라우저 닫기", context.bridge.close_browser)
        self.show_button = button("고른 탭 앞으로", self._show)
        self._install = label(
            "앱 전용 브라우저가 설치돼 있지 않습니다. 설정 화면에서 설치해 주세요.",
            "attention",
            wrap=True,
        )
        self._install.hide()
        state_card = Card()
        state_card.body.addLayout(
            row(self._badge, None, self.start_button, self.restart_button, self.close_button)
        )
        state_card.body.addWidget(self._detail)
        state_card.body.addWidget(self._install)
        self.layout_.addWidget(state_card)
        self.tabs = Table(
            "열린 탭",
            ("예약", "제목", "주소", "종류", "지금 화면"),
            stretch=2,
            empty="브라우저를 켜면 열린 탭이 여기에 나옵니다.",
        )
        self.tabs.itemSelectionChanged.connect(self._update_buttons)
        tabs_card = Card("열린 탭", self.show_button)
        tabs_card.body.addWidget(self.tabs, 1)
        tabs_card.body.addWidget(
            label("주소에서 로그인 정보로 보이는 부분은 가려서 보여 줍니다.", "muted")
        )
        self.layout_.addWidget(tabs_card, 1)
        context.bridge.happened.connect(self._on_event)
        context.settings_changed.connect(self.refresh)
        context.status_changed.connect(lambda _: self._update_buttons())
        self.refresh()

    def _on_event(self, event: Event, _) -> None:
        if isinstance(event, BrowserStatusChanged):
            self.status = event
            self.refresh()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._context.bridge.check_installed(self._show_installed)

    def _show_installed(self, installed: bool) -> None:
        self._install.setVisible(not installed)

    def refresh(self) -> None:
        settings, running = self._context.settings, self.status.running
        if running:
            self._badge.show_text("실행 중", theme.PRIMARY_DARK, theme.PRIMARY_SOFT)
        else:
            self._badge.show_text("꺼져 있음", theme.MUTED, "#E8ECEA")
        details = [settings.browser.label]
        if settings.open_with is OpenWith.SYSTEM_BROWSER:
            details = ["예약 페이지는 평소 쓰는 기본 브라우저로 엽니다. 이때 화면은 읽지 않습니다."]
        elif settings.keep_login:
            details.append("로그인 상태를 앱 전용 프로필에 남깁니다")
        else:
            details.append("닫으면 로그인 정보가 사라집니다")
        self._detail.setText(" · ".join(details))
        rows = [
            (
                self._owner(tab.plan_id),
                tab.title,
                tab.url,
                "팝업" if tab.popup else "탭",
                "예" if tab.active else "",
            )
            for tab in self.status.tabs
        ]
        self.tabs.fill(rows, [tab.plan_id for tab in self.status.tabs])
        self._update_buttons()

    def _owner(self, plan_id: str) -> str:
        if not plan_id:
            return "직접 연 탭"
        plan = self._context.plan(plan_id)
        return plan.title if plan else "지난 예약"

    def _update_buttons(self) -> None:
        running, busy = self.status.running, bool(self._context.active_plans)
        self.start_button.setVisible(not running)
        self.restart_button.setVisible(running)
        self.close_button.setVisible(running)
        for widget in (self.restart_button, self.close_button):
            widget.setEnabled(not busy)
            widget.setToolTip("진행 중인 예약이 있으면 닫을 수 없습니다." if busy else "")
        self.show_button.setEnabled(bool(self.tabs.chosen_key()))

    def _restart(self) -> None:
        self._context.bridge.restart_browser()

    def _show(self) -> None:
        if key := self.tabs.chosen_key():
            self._context.bridge.show_browser(key, lambda _: None)
