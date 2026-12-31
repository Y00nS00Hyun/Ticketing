"""설정: 브라우저, 시각, Provider별 기능, 앱 동작."""

from __future__ import annotations

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QCheckBox, QComboBox, QGridLayout, QSpinBox

from ticket_assistant.adapters.base import ProviderAdapter
from ticket_assistant.config.settings import BrowserKind, OpenWith, ProviderSettings
from ticket_assistant.core.policy import Capability, PolicyStatus
from ticket_assistant.gui import theme
from ticket_assistant.gui.context import AppContext
from ticket_assistant.gui.widgets import (
    Badge,
    Card,
    ElidedLabel,
    Page,
    button,
    confirm,
    label,
    row,
)
from ticket_assistant.services.clock import TimeSyncStatus

_STATUS_COLORS = {
    PolicyStatus.ALLOWED: (theme.PRIMARY_DARK, theme.PRIMARY_SOFT),
    PolicyStatus.UNVERIFIED: (theme.ATTENTION, theme.ATTENTION_SOFT),
    PolicyStatus.PROHIBITED: (theme.DANGER, theme.DANGER_SOFT),
}
# 실제 예약처의 남은 자리를 읽는 Adapter는 아직 없어 READ_AVAILABILITY는 내놓지 않는다.
_SHOWN = (
    Capability.OPEN_PAGE,
    Capability.ALERT,
    Capability.OBSERVE_PAGE,
    Capability.WATCH_AVAILABILITY,
)


class ProviderCard(Card):
    """Provider 하나의 기능별 허용 여부와 근거."""

    def __init__(self, context: AppContext, adapter: ProviderAdapter) -> None:
        self.enabled = QCheckBox("사용")
        super().__init__(adapter.display_name, self.enabled)
        self._context, self._adapter = context, adapter
        self.toggles: dict[Capability, QCheckBox] = {}
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(6)
        grid.setColumnStretch(2, 1)
        for r, capability in enumerate(_SHOWN):
            declaration = adapter.policy.declarations.get(capability)
            status = adapter.policy.status(capability)
            toggle = QCheckBox(capability.label)
            toggle.setEnabled(adapter.policy.can_toggle(capability))
            badge = Badge()
            badge.show_text(status.label, *_STATUS_COLORS[status])
            basis = declaration.basis if declaration else "선언하지 않은 기능입니다."
            if declaration and declaration.source_url:
                basis += f' <a href="{declaration.source_url}">근거</a>'
            if declaration and declaration.checked_on:
                basis += f" ({declaration.checked_on} 확인)"
            note = label(basis, "muted", wrap=True)
            note.setOpenExternalLinks(True)
            grid.addWidget(toggle, r, 0)
            grid.addWidget(badge, r, 1)
            grid.addWidget(note, r, 2)
            toggle.clicked.connect(
                lambda checked, capability=capability: self._toggle(capability, checked)
            )
            self.toggles[capability] = toggle
        self.body.addLayout(grid)
        self.enabled.clicked.connect(self._enable)
        self.refresh()

    def refresh(self) -> None:
        chosen = self._context.settings.provider(self._adapter.id)
        self.enabled.setChecked(chosen.enabled)
        for capability, toggle in self.toggles.items():
            toggle.setChecked(self._adapter.policy.is_enabled(capability, chosen.capabilities))

    def _save(self, changed: ProviderSettings) -> None:
        providers = self._context.settings.providers | {self._adapter.id: changed}
        self._context.save_settings(providers=providers)

    def _enable(self, checked: bool) -> None:
        current = self._context.settings.provider(self._adapter.id)
        self._save(current.model_copy(update={"enabled": checked}))

    def _toggle(self, capability: Capability, checked: bool) -> None:
        unverified = self._adapter.policy.status(capability) is PolicyStatus.UNVERIFIED
        if (
            checked
            and unverified
            and not confirm(
                self,
                "확인되지 않은 기능",
                f"{self._adapter.display_name}에서 '{capability.label}'이(가) 허용되는지 확인되지 않았습니다.\n"
                "이용약관에서 화면을 자동으로 읽는 것이 금지돼 있지 않은지 직접 확인하셨나요?\n\n"
                "켜도 앱은 화면을 읽기만 하며, 누르거나 입력하거나 새로고침하지 않습니다.",
                "확인했고 켜겠습니다",
            )
        ):
            self.refresh()
            return
        current = self._context.settings.provider(self._adapter.id)
        capabilities = current.capabilities | {capability.value: checked}
        self._save(current.model_copy(update={"capabilities": capabilities}))


class SettingsPage(Page):
    def __init__(self, context: AppContext) -> None:
        super().__init__(
            "설정", "바꾼 내용은 바로 저장되며, 진행 중인 예약에는 다음 예약부터 적용됩니다."
        )
        self._context = context
        column = self.layout_
        column.addWidget(self._browser_card())
        column.addWidget(self._time_card())
        column.addWidget(self._app_card())
        column.addWidget(label("예약처별 기능", "section"))
        column.addWidget(
            label(
                "공개된 규칙으로 확인한 기능만 켜 두었습니다. 자동 좌석 선택과 자동 결제는 모든 실제 예약처에서 "
                "금지돼 있고, 켜는 방법도 없습니다. 취소표 감시는 되풀이해 조회해도 된다는 근거를 찾은 예약처가 "
                "아직 없어 연습 사이트에서만 쓸 수 있습니다.",
                "muted",
                wrap=True,
            )
        )
        self.providers = {
            adapter.id: ProviderCard(context, adapter)
            for adapter in context.registry
            if not adapter.is_local
        }
        for card in self.providers.values():
            column.addWidget(card)
        column.addStretch(1)
        context.settings_changed.connect(self.refresh)
        self.refresh()

    # 카드 만들기 ----------------------------------------------------------------

    def _browser_card(self) -> Card:
        self.open_with = QComboBox()
        for choice in OpenWith:
            self.open_with.addItem(choice.label, choice)
        self.browser = QComboBox()
        for kind in BrowserKind:
            self.browser.addItem(kind.label, kind)
        self.keep_login = QCheckBox("앱 전용 브라우저에 로그인 상태 남기기")
        self.lead = QSpinBox()
        self.lead.setRange(0, 120)
        self.lead.setSuffix("분 전")
        self.lead.setSpecialValueText("열지 않음")
        self.install_button = button("앱 전용 브라우저 설치", self._install)
        self.install_note = label("", "muted", wrap=True)
        self._installing = False
        self.open_with.activated.connect(
            lambda _: self._save(open_with=self.open_with.currentData())
        )
        self.browser.activated.connect(lambda _: self._save(browser=self.browser.currentData()))
        self.keep_login.clicked.connect(lambda checked: self._save(keep_login=checked))
        self.lead.editingFinished.connect(lambda: self._save(login_lead_minutes=self.lead.value()))
        card = Card("브라우저")
        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(8)
        grid.setColumnStretch(2, 1)
        for r, (name, widget) in enumerate(
            (
                ("예약 페이지를 열 곳", self.open_with),
                ("앱이 쓸 브라우저", self.browser),
                ("로그인 화면 미리 열기", self.lead),
            )
        ):
            grid.addWidget(label(name), r, 0)
            grid.addWidget(widget, r, 1)
        card.body.addLayout(grid)
        card.body.addWidget(self.keep_login)
        card.body.addWidget(
            label(
                "남기면 다음에도 로그인돼 있지만, 이 PC를 쓰는 다른 사람도 그 계정을 쓸 수 있습니다. "
                "끄면 남아 있던 로그인 정보를 지웁니다. 비밀번호는 어느 경우에도 앱이 저장하지 않습니다.",
                "muted",
                wrap=True,
            )
        )
        card.body.addLayout(row(self.install_button, self.install_note))
        return card

    def _time_card(self) -> Card:
        self.correct = QCheckBox("표준 시각과의 차이를 카운트다운에 반영하기")
        self.correct.clicked.connect(self._correct_time)
        self.time_note = label("아직 확인하지 않았습니다.", "muted", wrap=True)
        self.time_button = button("지금 확인", self.check_time)
        card = Card("시각")
        card.body.addWidget(self.correct)
        card.body.addLayout(row(self.time_button, self.time_note))
        card.body.addWidget(label("PC의 시계 설정은 바꾸지 않습니다.", "muted"))
        return card

    def _app_card(self) -> Card:
        self.resume = QCheckBox("앱을 다시 열면 기다리던 예약과 감시 이어 가기")
        self.resume.clicked.connect(lambda checked: self._save(resume_armed_plans=checked))
        card = Card("앱")
        card.body.addWidget(self.resume)
        folder = str(self._context.paths.root)
        card.body.addLayout(
            row(
                button(
                    "자료 폴더 열기",
                    lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(folder)),
                ),
                ElidedLabel(folder, "muted"),
            )
        )
        return card

    # 동작 --------------------------------------------------------------------

    def refresh(self) -> None:
        settings = self._context.settings
        self.open_with.setCurrentIndex(self.open_with.findData(settings.open_with))
        self.browser.setCurrentIndex(self.browser.findData(settings.browser))
        own = settings.open_with is OpenWith.APP_BROWSER
        for widget in (self.browser, self.keep_login):
            widget.setEnabled(own)
        self.keep_login.setChecked(settings.keep_login)
        self.lead.setValue(settings.login_lead_minutes)
        self.correct.setChecked(settings.use_time_correction)
        self.resume.setChecked(settings.resume_armed_plans)
        for card in self.providers.values():
            card.refresh()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._context.bridge.check_installed(self._show_installed)

    def _show_installed(self, installed: bool) -> None:
        if self._installing:
            return
        self.install_button.setEnabled(not installed)
        self.install_note.setText("설치돼 있습니다." if installed else "약 460MB를 내려받습니다.")

    def _save(self, **changes) -> None:
        self._context.save_settings(**changes)

    def _install(self) -> None:
        self._installing = True
        self.install_button.setEnabled(False)
        self.install_note.setText("내려받는 중입니다. 몇 분 걸릴 수 있습니다.")

        def installed(_) -> None:
            self._installing = False
            self._show_installed(True)

        def failed() -> None:
            self._installing = False
            self.install_button.setEnabled(True)
            self.install_note.setText(
                "설치하지 못했습니다. 인터넷 연결을 확인하고 다시 눌러 주세요."
            )

        self._context.bridge.install_browser(installed, failed)

    def _correct_time(self, checked: bool) -> None:
        self._save(use_time_correction=checked)
        self.check_time()

    def check_time(self) -> None:
        self.time_note.setText("확인하는 중입니다.")
        self._context.bridge.check_time(self.show_time)

    def show_time(self, status: TimeSyncStatus) -> None:
        self.time_note.setText(status.message)
