"""예약을 추가하거나 고치는 창."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from typing import Any

from pydantic import ValidationError
from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDateTimeEdit,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QInputDialog,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QSpinBox,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from ticket_assistant.gui.context import AppContext
from ticket_assistant.gui.text import (
    clock_text,
    moment_text,
    short_day,
    to_date,
    to_qdate,
    to_qtime,
    to_time,
)
from ticket_assistant.gui.widgets import (
    Card,
    button,
    guard_wheel,
    label,
    row,
    scrollable,
    set_role,
)
from ticket_assistant.models import (
    KST,
    NotificationPreferences,
    OpeningRule,
    ReservationPlan,
    ReservationPreset,
    ReservationType,
)
from ticket_assistant.services.scheduler import format_lead

LEADS = (3600, 1800, 600, 300, 180, 60, 30, 10)
_FIELD_NAMES = {
    "product_name": "상품 이름을 입력해 주세요.",
    "reservation_url": "예약 주소를 확인해 주세요.",
    "memo": "메모를 1,000자 이하로 줄여 주세요.",
}


class OrderedList(QWidget):
    """순서가 있는 시간·날짜 목록. 위에 있을수록 먼저 고려한다."""

    changed = Signal()

    def __init__(
        self,
        name: str,
        source: QDateTimeEdit,
        read: Callable[[], Any],
        show: Callable[[Any], str],
    ) -> None:
        super().__init__()
        self._read, self._show = read, show
        self.view = QListWidget()
        self.view.setAccessibleName(name)
        self.view.setFixedHeight(104)
        self.view.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.view.model().rowsMoved.connect(self.changed)
        self.add_button = button("추가", self.add)
        # 날짜·시각 입력칸은 자신의 returnPressed를 내지 않는다.
        source.lineEdit().returnPressed.connect(self.add)
        buttons = QVBoxLayout()
        buttons.setSpacing(4)
        buttons.addWidget(button("위로", lambda: self._move(-1), "quiet"))
        buttons.addWidget(button("아래로", lambda: self._move(1), "quiet"))
        buttons.addWidget(button("빼기", self._remove, "quiet"))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        layout.addWidget(label(name))
        top = QHBoxLayout()
        top.addWidget(source, 1)
        top.addWidget(self.add_button)
        layout.addLayout(top)
        bottom = QHBoxLayout()
        bottom.addWidget(self.view, 1)
        bottom.addLayout(buttons)
        layout.addLayout(bottom)

    @property
    def values(self) -> list:
        return [self.view.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.view.count())]

    def set_values(self, values: list) -> None:
        self.view.clear()
        for value in values:
            self._append(value)
        self.changed.emit()

    def _append(self, value: Any) -> None:
        item = QListWidgetItem(self._show(value))
        item.setData(Qt.ItemDataRole.UserRole, value)
        self.view.addItem(item)

    def add(self) -> None:
        value = self._read()
        if value not in self.values:
            self._append(value)
            self.changed.emit()

    def _remove(self) -> None:
        if (index := self.view.currentRow()) >= 0:
            self.view.takeItem(index)
            self.changed.emit()

    def _move(self, step: int) -> None:
        index = self.view.currentRow()
        if index >= 0 and 0 <= index + step < self.view.count():
            self.view.insertItem(index + step, self.view.takeItem(index))
            self.view.setCurrentRow(index + step)
            self.changed.emit()


def _time_list(name: str) -> OrderedList:
    source = QTimeEdit()
    source.setDisplayFormat("HH:mm")
    source.setTime(to_qtime(dt.time(19, 0)))
    source.setAccessibleName(f"{name} 입력")
    return OrderedList(name, source, lambda: to_time(source.time()), clock_text)


def _date_edit(day: dt.date) -> QDateEdit:
    edit = QDateEdit(to_qdate(day))
    edit.setCalendarPopup(True)
    edit.setDisplayFormat("yyyy년 M월 d일 (ddd)")
    return edit


class PlanEditor(QDialog):
    def __init__(
        self, context: AppContext, plan: ReservationPlan | None, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._context = context
        self._plan = plan
        self.saved: ReservationPlan | None = None
        self.start_requested = False
        self.setWindowTitle("예약 고치기" if plan else "예약 추가")
        self.resize(920, 720)
        today = context.now().date()

        # 조건 프리셋
        self.presets = QComboBox()
        self.presets.setMinimumWidth(200)
        self.presets.setAccessibleName("조건 프리셋")
        self._preset_apply = button("불러오기", self._apply_preset)
        self._preset_delete = button("삭제", self._delete_preset, "quiet")
        preset_row = row(
            label("조건 프리셋"),
            self.presets,
            self._preset_apply,
            self._preset_delete,
            None,
            button("지금 조건을 프리셋으로 저장", self._save_preset, "quiet"),
        )

        # 무엇을
        self.provider = QComboBox()
        for adapter in context.registry:
            if adapter.is_local and (plan is None or plan.provider != adapter.id):
                continue
            self.provider.addItem(adapter.display_name, adapter.id)
        self.kind = QComboBox()
        self.branch = QComboBox()
        self.branch.setEditable(True)
        self.branch.lineEdit().setPlaceholderText("지점이나 공연장 (선택)")
        self.product = QLineEdit()
        self.product.setMaxLength(200)
        self.product.setPlaceholderText("공연, 테마, 가게 이름")
        self.url = QLineEdit()
        self.url.setPlaceholderText("예약 페이지 주소 (https://…)")
        self._url_note = label("", "muted", wrap=True)
        self._official = button("공식 사이트 열기", self._open_official, "quiet")
        what = Card("무엇을")
        form = self._form(what)
        form.addRow("예약처", self.provider)
        form.addRow("예약 유형", self.kind)
        form.addRow("지점", self.branch)
        form.addRow("상품", self.product)
        form.addRow("예약 주소", self.url)
        form.addRow("", self._url_note)
        form.addRow("", self._holder(row(self._official, None)))

        # 언제 열리나
        self.has_day = QCheckBox("이용 날짜 정하기")
        self.day = _date_edit(today + dt.timedelta(days=7))
        self.has_day.setMinimumHeight(self.day.sizeHint().height())
        self.opening_day = _date_edit(today + dt.timedelta(days=1))
        self.opening_time = QTimeEdit(to_qtime(dt.time(20, 0)))
        self.opening_time.setDisplayFormat("HH:mm:ss")
        self._rule_button = button("지점 규칙으로 계산", self._use_rule)
        self._rule_note = label("", "muted", wrap=True)
        when = Card("언제")
        form = self._form(when)
        form.addRow(self.has_day, self.day)
        form.addRow("예약 오픈 날짜", self.opening_day)
        form.addRow("예약 오픈 시각", self.opening_time)
        form.addRow("", self._rule_button)
        form.addRow("", self._rule_note)

        # 조건
        self.preferred = _time_list("희망 시간")
        self.alternative = _time_list("대체 시간")
        extra_day = _date_edit(today + dt.timedelta(days=8))
        extra_day.setAccessibleName("대체 날짜 입력")
        self.other_days = OrderedList(
            "대체 날짜", extra_day, lambda: to_date(extra_day.date()), short_day
        )
        self.party = QSpinBox()
        self.party.setRange(1, 100)
        self.party.setSuffix("명")
        self.price = QSpinBox()
        self.price.setRange(0, 10_000_000)
        self.price.setSingleStep(1000)
        self.price.setGroupSeparatorShown(True)
        self.price.setSuffix("원")
        self.price.setSpecialValueText("제한 없음")
        conditions = Card("원하는 조건")
        lists = QHBoxLayout()
        lists.setSpacing(16)
        for widget in (self.preferred, self.alternative, self.other_days):
            lists.addWidget(widget, 1)
        conditions.body.addLayout(lists)
        conditions.body.addLayout(
            row(label("인원"), self.party, 16, label("1인 가격 한도"), self.price, None)
        )

        # 알림과 메모
        self.leads = {lead: QCheckBox(f"{format_lead(lead)} 전") for lead in LEADS}
        self.desktop = QCheckBox("데스크톱 알림")
        self.sound = QCheckBox("소리")
        self.memo = QPlainTextEdit()
        self.memo.setFixedHeight(64)
        self.memo.setPlaceholderText("비밀번호나 카드 번호는 적지 마세요.")
        alerts = Card("알림과 메모")
        alerts.body.addLayout(row(*self.leads.values(), None, spacing=14))
        alerts.body.addLayout(row(self.desktop, self.sound, None, spacing=14))
        alerts.body.addWidget(self.memo)

        self._error = label("", "danger", wrap=True)
        self._error.hide()
        content = QWidget()
        inner = QVBoxLayout(content)
        inner.setContentsMargins(20, 16, 20, 8)
        inner.setSpacing(12)
        inner.addLayout(preset_row)
        upper = QHBoxLayout()
        upper.setSpacing(12)
        upper.addWidget(what, 3)
        upper.addWidget(when, 2)
        inner.addLayout(upper)
        inner.addWidget(conditions)
        inner.addWidget(alerts)
        inner.addStretch(1)
        footer = QVBoxLayout()
        footer.setContentsMargins(20, 4, 20, 16)
        footer.addWidget(self._error)
        footer.addLayout(
            row(
                None,
                button("취소", self.reject),
                button("저장", self._save),
                button("저장하고 대기 시작", lambda: self._save(start=True), "primary"),
            )
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(scrollable(content), 1)
        layout.addLayout(footer)

        self.provider.currentIndexChanged.connect(self._provider_changed)
        self.branch.currentTextChanged.connect(self._show_rule)
        self.url.textChanged.connect(self._show_url_note)
        self.has_day.toggled.connect(self.day.setEnabled)
        self.has_day.toggled.connect(self._show_rule)
        self.day.dateChanged.connect(self._show_rule)
        self._fill(plan)
        self._load_presets()
        guard_wheel(self)

    @staticmethod
    def _form(card: Card) -> QFormLayout:
        form = QFormLayout()
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(8)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        card.body.addLayout(form)
        card.body.addStretch(1)
        return form

    @staticmethod
    def _holder(layout: QHBoxLayout) -> QWidget:
        widget = QWidget()
        widget.setLayout(layout)
        return widget

    # 값 채우기 ----------------------------------------------------------------

    def _fill(self, plan: ReservationPlan | None) -> None:
        if plan is not None:
            self.provider.setCurrentIndex(self.provider.findData(plan.provider))
        self._provider_changed()
        self.has_day.setChecked(plan is not None and plan.reservation_date is not None)
        self.day.setEnabled(self.has_day.isChecked())
        if plan is None:
            self._fill_alerts(NotificationPreferences())
            self.party.setValue(self._context.settings.party_size)
            return
        self._fill_conditions(plan)
        self.branch.setCurrentText(plan.branch)
        if plan.reservation_date:
            self.day.setDate(to_qdate(plan.reservation_date))
        self.other_days.set_values(plan.alternative_dates)
        opening = plan.opening_datetime.astimezone(KST)
        self.opening_day.setDate(to_qdate(opening.date()))
        self.opening_time.setTime(to_qtime(opening.time()))
        self.memo.setPlainText(plan.memo)

    def _fill_conditions(self, source: ReservationPlan | ReservationPreset) -> None:
        self.kind.setCurrentIndex(self.kind.findData(source.reservation_type))
        self.product.setText(source.product_name)
        self.url.setText(source.reservation_url)
        self.preferred.set_values(source.preferred_time_slots)
        self.alternative.set_values(source.alternative_time_slots)
        self.party.setValue(source.party_size)
        self.price.setValue(source.price_limit or 0)
        self._fill_alerts(source.notification_preferences)

    def _fill_alerts(self, preferences: NotificationPreferences) -> None:
        for lead, box in self.leads.items():
            box.setChecked(lead in preferences.lead_seconds)
        self.desktop.setChecked(preferences.desktop)
        self.sound.setChecked(preferences.sound)

    @property
    def _adapter(self):
        return self._context.registry.get(self.provider.currentData())

    def _provider_changed(self) -> None:
        adapter = self._adapter
        current = self.kind.currentData()
        self.kind.clear()
        for kind in adapter.reservation_types:
            self.kind.addItem(kind.label, kind)
        if (index := self.kind.findData(current)) >= 0:
            self.kind.setCurrentIndex(index)
        self._rules: dict[str, OpeningRule] = {
            rule.branch: rule for rule in self._context.repository.opening_rules(adapter.id)
        }
        text = self.branch.currentText()
        self.branch.clear()
        self.branch.addItems(list(self._rules))
        self.branch.setCurrentText(text)
        self._official.setVisible(bool(adapter.official_url))
        self._show_url_note()
        self._show_rule()

    def _open_official(self) -> None:
        QDesktopServices.openUrl(QUrl(self._adapter.official_url))

    def _show_url_note(self) -> None:
        url, adapter = self.url.text().strip(), self._adapter
        if url and not adapter.accepts_url(url):
            hosts = ", ".join(adapter.hosts) or "이 PC의 주소"
            self._url_note.setText(
                f"{adapter.display_name}의 공식 주소가 아닙니다. 허용 주소: {hosts}"
            )
            set_role(self._url_note, "danger")
            return
        self._url_note.setText("오픈 시각에 이 주소를 한 번 엽니다.")
        set_role(self._url_note, "muted")

    # 지점 규칙 ----------------------------------------------------------------

    def _rule(self) -> OpeningRule | None:
        return self._rules.get(self.branch.currentText().strip())

    def _show_rule(self) -> None:
        rule = self._rule()
        self._rule_button.setVisible(bool(self._rules))
        opening = None
        if not self._rules:
            note = ""
        elif rule is None:
            note = "지점을 고르면 저장해 둔 오픈 규칙을 쓸 수 있습니다."
        elif rule.days_before is None:
            note = (
                f"{rule.branch}은 {clock_text(rule.open_time)}에 열립니다. 며칠 전에 여는지는 "
                "'예약 일정 > 지점별 오픈 규칙'에서 채워 주세요."
            )
        elif not self.has_day.isChecked():
            note = f"이용일 {rule.days_before}일 전 {clock_text(rule.open_time)}에 열립니다. 이용 날짜를 정해 주세요."
        else:
            opening = rule.opening_for(to_date(self.day.date()))
            note = f"이용일 {rule.days_before}일 전 규칙: {moment_text(opening)}"
        self._rule_note.setText(note)
        self._rule_button.setEnabled(rule is not None)

    def _use_rule(self) -> None:
        rule = self._rule()
        if rule is None:
            return
        self.opening_time.setTime(to_qtime(rule.open_time))
        if self.has_day.isChecked() and (opening := rule.opening_for(to_date(self.day.date()))):
            self.opening_day.setDate(to_qdate(opening.date()))

    # 프리셋 -------------------------------------------------------------------

    def _load_presets(self) -> None:
        self.presets.clear()
        for preset in self._context.repository.presets():
            self.presets.addItem(preset.name, preset)
        empty = self.presets.count() == 0
        if empty:
            self.presets.addItem("저장한 프리셋 없음")
        for widget in (self.presets, self._preset_apply, self._preset_delete):
            widget.setEnabled(not empty)

    def _apply_preset(self) -> None:
        preset = self.presets.currentData()
        if not isinstance(preset, ReservationPreset):
            return
        if (index := self.provider.findData(preset.provider)) >= 0:
            self.provider.setCurrentIndex(index)
        self._fill_conditions(preset)
        self.branch.setCurrentText(preset.branch)

    def _save_preset(self) -> None:
        plan = self._build()
        if plan is None:
            return
        name, accepted = QInputDialog.getText(
            self, "프리셋으로 저장", "프리셋 이름 (같은 이름이 있으면 바꿉니다)", text=plan.title
        )
        if accepted and name.strip():
            preset = ReservationPreset.from_plan(name.strip()[:60], plan)
            self._context.repository.save_preset(preset)
            self._load_presets()
            self.presets.setCurrentText(preset.name)

    def _delete_preset(self) -> None:
        preset = self.presets.currentData()
        if isinstance(preset, ReservationPreset):
            self._context.repository.delete_preset(preset.id)
            self._load_presets()

    # 저장 --------------------------------------------------------------------

    def _build(self) -> ReservationPlan | None:
        """입력한 내용을 검사해 예약으로 만든다. 문제가 있으면 알리고 None."""
        url = self.url.text().strip()
        if url and not self._adapter.accepts_url(url):
            self._show_error(self._url_note.text())
            return None
        opening = dt.datetime.combine(
            to_date(self.opening_day.date()), to_time(self.opening_time.time()), tzinfo=KST
        )
        values = {
            "provider": self.provider.currentData(),
            "reservation_type": ReservationType(self.kind.currentData()),
            "branch": self.branch.currentText(),
            "product_name": self.product.text(),
            "reservation_date": to_date(self.day.date()) if self.has_day.isChecked() else None,
            "alternative_dates": self.other_days.values,
            "opening_datetime": opening,
            "preferred_time_slots": self.preferred.values,
            "alternative_time_slots": self.alternative.values,
            "party_size": self.party.value(),
            "price_limit": self.price.value() or None,
            "reservation_url": url,
            "notification_preferences": {
                "lead_seconds": tuple(lead for lead, box in self.leads.items() if box.isChecked()),
                "desktop": self.desktop.isChecked(),
                "sound": self.sound.isChecked(),
            },
            "memo": self.memo.toPlainText(),
        }
        if self._plan is not None:
            values = self._plan.model_dump(exclude={"armed"}) | values
        else:
            values["seat_preferences"] = self._context.settings.seat_preferences
        try:
            plan = ReservationPlan(**values)
        except ValidationError as error:
            self._show_error("\n".join(dict.fromkeys(map(self._explain, error.errors()))))
            return None
        self._error.hide()
        return plan

    @staticmethod
    def _explain(problem: dict) -> str:
        message = problem["msg"]
        if problem["type"] == "value_error":
            return message.removeprefix("Value error, ")
        field = problem["loc"][0] if problem["loc"] else ""
        return _FIELD_NAMES.get(str(field), f"{field}: {message}")

    def _show_error(self, message: str) -> None:
        self._error.setText(message)
        self._error.show()

    def _save(self, start: bool = False) -> None:
        plan = self._build()
        if plan is None:
            return
        self.saved = plan
        self.start_requested = start
        self.accept()
