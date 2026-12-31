"""취소표 감시를 추가하거나 고치는 창. 바라는 회차를 순위대로 늘어놓는다."""

from __future__ import annotations

import datetime as dt
from functools import partial

from pydantic import ValidationError
from PySide6.QtCore import QDateTime
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QDialog,
    QGridLayout,
    QMessageBox,
    QSpinBox,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from ticket_assistant.gui.context import AppContext
from ticket_assistant.gui.text import (
    days_text,
    span_text,
    to_date,
    to_qdate,
    to_qtime,
    to_time,
)
from ticket_assistant.gui.widgets import (
    Card,
    OrderedList,
    button,
    date_edit,
    guard_wheel,
    label,
    open_at,
    row,
    scrollable,
    set_kind,
    set_role,
)
from ticket_assistant.models import (
    KST,
    LONGEST_INTERVAL,
    ChannelId,
    MatchMode,
    ReservationPreference,
    SlotPriority,
    WatchProduct,
    WatchTask,
)

USUAL_INTERVAL = 60
MOST_DAYS = 31


def describe(item: SlotPriority) -> str:
    """지점과 테마는 길어서 잘릴 수 있고 서로 같을 때가 많다. 날짜와 시각을 앞에 적는다."""
    when = f"{days_text(item.dates)} {span_text(item.start, item.end)}"
    return f"{when}   {item.product.title}"


def _problem(error: ValidationError) -> str:
    first = error.errors()[0]
    if first["type"] == "too_long":
        return f"한 감시에는 {first['ctx']['max_length']}개까지만 넣을 수 있습니다."
    return first["msg"].removeprefix("Value error, ")


def _time_edit(name: str, time: dt.time) -> QTimeEdit:
    edit = QTimeEdit(to_qtime(time))
    edit.setDisplayFormat("HH:mm")
    edit.setAccessibleName(name)
    return edit


class SlotPicker(QWidget):
    """목록에 넣을 항목 하나: 지점·테마, 날짜, 시각. 한 항목에 드는 회차는 순위가 같다."""

    def __init__(self, today: dt.date) -> None:
        super().__init__()
        self._today = today
        self.touched = False
        """사용자가 칸을 고치고 아직 목록에 넣지 않았는지."""
        self.product = QComboBox()
        self.product.setMinimumWidth(260)
        self.product.setAccessibleName("지점과 테마")
        self.first = date_edit(today + dt.timedelta(days=1))
        self.first.setMinimumDate(to_qdate(today))
        self.first.setAccessibleName("날짜")
        self.several = QCheckBox("여러 날")
        self.last = date_edit(today + dt.timedelta(days=7))
        self.last.setAccessibleName("마지막 날")
        self.weekdays = [QCheckBox(name) for name in "월화수목금토일"]
        self.start = _time_edit("시각", dt.time(19, 0))
        self.ranged = QCheckBox("시간 범위")
        self.end = _time_edit("범위의 끝", dt.time(21, 0))
        self.reload_button = button("다시 읽기", kind="quiet")
        self._days = QWidget()
        self._days.setLayout(row(label("이 요일만", "muted"), *self.weekdays, None, spacing=10))
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(8)
        grid.setColumnStretch(1, 1)
        for index, (name, line) in enumerate(
            (
                ("지점·테마", row(self.product, self.reload_button, None)),
                ("날짜", row(self.first, self.several, self.last, None)),
                ("시각", row(self.start, self.ranged, self.end, None)),
            )
        ):
            grid.addWidget(label(name), index * 2, 0)
            grid.addLayout(line, index * 2, 1)
        grid.addWidget(self._days, 3, 1)
        self.first.dateChanged.connect(self.last.setMinimumDate)
        for box, *shown in ((self.several, self.last, self._days), (self.ranged, self.end)):
            for widget in shown:
                box.toggled.connect(widget.setVisible)
                widget.hide()
        self.last.setMinimumDate(self.first.date())
        for box in self.weekdays:
            box.setChecked(True)
        for changed in (
            self.product.activated,
            self.first.dateChanged,
            self.last.dateChanged,
            self.start.timeChanged,
            self.end.timeChanged,
            *(box.toggled for box in (self.several, self.ranged, *self.weekdays)),
        ):
            changed.connect(self._touch)

    def _touch(self, *_: object) -> None:
        self.touched = True

    # 지점과 테마 ----------------------------------------------------------------

    def set_products(self, products: tuple[WatchProduct, ...]) -> None:
        chosen = self.product.currentData()
        self.product.clear()
        for product in products:
            self.product.addItem(product.title, product)
        if chosen is not None:
            self._choose_product(chosen)

    def _choose_product(self, product: WatchProduct) -> None:
        ids = [self.product.itemData(i).id for i in range(self.product.count())]
        if product.id not in ids:  # 아직 읽지 못했거나 예약처에서 없어졌다.
            self.product.addItem(product.title, product)
            ids.append(product.id)
        self.product.setCurrentIndex(ids.index(product.id))

    # 항목 --------------------------------------------------------------------

    def _dates(self) -> tuple[dt.date, ...]:
        first = to_date(self.first.date())
        if not self.several.isChecked():
            return (first,)
        chosen = [box.isChecked() for box in self.weekdays]
        count = (to_date(self.last.date()) - first).days + 1
        days = [first + dt.timedelta(days=n) for n in range(count)]
        found = tuple(day for day in days if chosen[day.weekday()])
        if not found:
            raise ValueError("고른 기간에 그 요일이 없습니다.")
        if len(found) > MOST_DAYS:
            raise ValueError(f"한 항목에는 {MOST_DAYS}일까지만 넣을 수 있습니다.")
        return found

    def item(self) -> SlotPriority:
        """칸에 적은 항목. 넣을 수 없으면 까닭을 담은 ValueError."""
        product = self.product.currentData()
        if product is None:
            raise ValueError("지점과 테마를 먼저 골라 주세요.")
        end = to_time(self.end.time()) if self.ranged.isChecked() else None
        try:
            return SlotPriority(
                product=product, dates=self._dates(), start=to_time(self.start.time()), end=end
            )
        except ValidationError as error:
            raise ValueError(_problem(error)) from error

    def show_item(self, item: SlotPriority) -> None:
        self._choose_product(item.product)
        first, last = item.dates[0], item.dates[-1]
        self.first.setMinimumDate(to_qdate(min(first, self._today)))
        self.first.setDate(to_qdate(first))
        self.several.setChecked(first != last)
        self.last.setDate(to_qdate(last))
        # 기간이 짧아 들지 못한 요일까지 끄면, 기간을 늘려도 그 요일이 빠진다.
        span = [first + dt.timedelta(days=n) for n in range((last - first).days + 1)]
        left_out = {day.weekday() for day in span if day not in item.dates}
        for weekday, box in enumerate(self.weekdays):
            box.setChecked(weekday not in left_out)
        self.start.setTime(to_qtime(item.start))
        self.ranged.setChecked(item.end is not None)
        if item.end is not None:
            self.end.setTime(to_qtime(item.end))
        self.touched = False


class MomentPicker(QWidget):
    """정하지 않아도 되는 날짜와 시각."""

    def __init__(self, text: str, moment: dt.datetime | None, usual: dt.datetime) -> None:
        super().__init__()
        self.wanted = QCheckBox(text)
        shown = (moment or usual).astimezone(KST)
        self.edit = QDateTimeEdit(QDateTime(to_qdate(shown.date()), to_qtime(shown.time())))
        self.edit.setCalendarPopup(True)
        self.edit.setDisplayFormat("yyyy년 M월 d일 (ddd) HH:mm")
        self.edit.setAccessibleName(text)
        self.setLayout(row(self.wanted, self.edit, None))
        self.wanted.setMinimumHeight(self.edit.sizeHint().height())
        self.wanted.toggled.connect(self.edit.setVisible)
        self.edit.setVisible(moment is not None)
        self.wanted.setChecked(moment is not None)

    @property
    def moment(self) -> dt.datetime | None:
        if not self.wanted.isChecked():
            return None
        return dt.datetime.combine(to_date(self.edit.date()), to_time(self.edit.time()), tzinfo=KST)


class WatchEditor(QDialog):
    def __init__(
        self, context: AppContext, task: WatchTask | None, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._context = context
        self._task = task
        self._closed = False
        self.saved: WatchTask | None = None
        self.start_requested = False
        known = task is not None and context.watch(task.id) is not None
        self.setWindowTitle("취소표 감시 고치기" if known else "취소표 감시 추가")
        open_at(self, 860, 720)
        now = context.now()

        self._sites = context.watch_sites()
        if task is not None:
            self._sites = {task.preference.provider: task.preference.site_url}
        self.site = QComboBox()
        for provider in self._sites:
            self.site.addItem(context.registry.name_of(provider), provider)
        self.site.setEnabled(len(self._sites) > 1)
        self.mode = QComboBox()
        for mode in MatchMode:
            self.mode.addItem(mode.label, mode)
        self._hint = label("", "muted", wrap=True)
        self.interval = QSpinBox()
        self.interval.setSuffix("초마다")
        self.interval.setSingleStep(10)
        next_hour = now.replace(minute=0, second=0, microsecond=0) + dt.timedelta(hours=1)
        self.starts = MomentPicker("시작 시각 정하기", task.starts_at if task else None, next_hour)
        self.ends = MomentPicker(
            "끝내는 시각 정하기", task.ends_at if task else None, next_hour + dt.timedelta(days=1)
        )
        self.channels = {channel: QCheckBox(channel.label) for channel in ChannelId}
        for channel, box in self.channels.items():
            box.setChecked(task is None or channel in task.channels)
        self.channels[ChannelId.APP].setEnabled(False)

        how = Card("어디를 어떻게")
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(8)
        grid.setColumnStretch(1, 1)
        for index, (name, line) in enumerate(
            (
                ("예약처", row(self.site, None)),
                ("알리는 방식", row(self.mode, self._hint)),
                ("조회 간격", row(self.interval, None)),
                ("감시 기간", row(self.starts, None)),
                ("", row(self.ends, None)),
                ("알림", row(*self.channels.values(), None, spacing=14)),
            )
        ):
            grid.addWidget(label(name), index, 0)
            grid.addLayout(line, index, 1)
        how.body.addLayout(grid)

        self.picker = SlotPicker(now.date())
        self.picker.reload_button.clicked.connect(lambda _: self._load_products())
        self._note = label("", "muted", wrap=True)
        self.order = OrderedList("우선순위", self.picker, self._read_item, describe, ranked=True)
        self.order.view.itemSelectionChanged.connect(self._show_chosen)
        wishes = Card("우선순위")
        wishes.body.addWidget(self._note)
        wishes.body.addWidget(self.order, 1)
        wishes.body.addWidget(
            label(
                "위에 있을수록 순위가 높습니다. 끌어서 순서를 바꿀 수 있습니다. "
                "한 항목에 드는 회차는 순위가 모두 같습니다.",
                "muted",
                wrap=True,
            )
        )

        self._error = label("", "danger", wrap=True)
        self._error.hide()
        content = QWidget()
        inner = QVBoxLayout(content)
        inner.setContentsMargins(20, 16, 20, 8)
        inner.setSpacing(12)
        inner.addWidget(how)
        inner.addWidget(wishes, 1)
        footer = QVBoxLayout()
        footer.setContentsMargins(20, 4, 20, 16)
        footer.addWidget(self._error)
        footer.addLayout(
            row(
                None,
                button("취소", self.reject),
                button("저장", self._save),
                button("저장하고 감시 시작", lambda: self._save(start=True), "primary"),
            )
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(scrollable(content), 1)
        layout.addLayout(footer)

        self.mode.currentIndexChanged.connect(self._show_hint)
        self.site.currentIndexChanged.connect(self._change_site)
        self._fill(task)
        guard_wheel(self)

    def _fill(self, task: WatchTask | None) -> None:
        self._change_site()
        if task is None:
            self.mode.setCurrentIndex(self.mode.findData(MatchMode.BEST_AVAILABLE))
        else:
            self.mode.setCurrentIndex(self.mode.findData(task.preference.mode))
            self.interval.setValue(task.interval_seconds)
            self.order.set_values(task.preference.priorities)
        self._show_hint()

    def _show_hint(self) -> None:
        self._hint.setText(MatchMode(self.mode.currentData()).hint)

    # 예약처 -------------------------------------------------------------------

    def _change_site(self) -> None:
        provider = self.site.currentData()
        # 다른 예약처의 지점과 테마는 쓸 수 없다.
        self.order.set_values(())
        self.picker.product.clear()
        source = self._context.registry.get(provider).availability_source(self._sites[provider])
        shortest = round(source.min_interval.total_seconds()) if source else USUAL_INTERVAL
        self.interval.setRange(shortest, LONGEST_INTERVAL)
        self.interval.setValue(max(shortest, USUAL_INTERVAL))
        self._load_products()

    def _load_products(self) -> None:
        provider = self.site.currentData()
        self._say("지점과 테마를 읽는 중입니다.")
        self.picker.reload_button.hide()
        self.order.add_button.setEnabled(False)
        self._context.bridge.watch_products(
            provider, self._sites[provider], partial(self._show_products, provider)
        )

    def _show_products(
        self, provider: str, products: tuple[WatchProduct, ...], problem: str
    ) -> None:
        if self._closed or provider != self.site.currentData():
            return
        self.picker.reload_button.setVisible(bool(problem))
        self.order.add_button.setEnabled(not problem)
        if problem:
            self._say(f"지점과 테마를 읽지 못했습니다. {problem}", "danger")
        else:
            self.picker.set_products(products)
            self._say("바라는 지점·테마, 날짜, 시각을 고르고 '추가'를 눌러 주세요.")

    def _say(self, text: str, role: str = "muted") -> None:
        self._note.setText(text)
        set_role(self._note, role)

    # 우선순위 ------------------------------------------------------------------

    def _read_item(self) -> SlotPriority | None:
        try:
            item = self.picker.item()
        except ValueError as error:
            self._show_error(str(error))
            return None
        if item in self.order.values:
            self._show_error("이미 목록에 있습니다.")
            return None
        self._error.hide()
        self.picker.touched = False
        return item

    def _show_chosen(self) -> None:
        if (index := self.order.chosen) >= 0:
            self.picker.show_item(self.order.values[index])

    # 저장 --------------------------------------------------------------------

    def _build(self) -> WatchTask | None:
        """적은 내용을 감시 작업으로 만든다. 문제가 있으면 알리고 None."""
        priorities = tuple(self.order.values)
        if not priorities:
            self._show_error("바라는 회차를 하나 이상 '추가'해 주세요.")
            return None
        provider = self.site.currentData()
        try:
            preference = ReservationPreference(
                provider=provider,
                site_url=self._sites[provider],
                mode=MatchMode(self.mode.currentData()),
                priorities=priorities,
            )
            return WatchTask(
                **({"id": self._task.id} if self._task else {}),
                preference=preference,
                interval_seconds=self.interval.value(),
                starts_at=self.starts.moment,
                ends_at=self.ends.moment,
                channels=tuple(c for c, box in self.channels.items() if box.isChecked()),
            )
        except ValidationError as error:
            self._show_error(_problem(error))
            return None

    def _show_error(self, message: str) -> None:
        self._error.setText(message)
        self._error.show()

    def _settle(self) -> bool:
        """적어 두고 목록에 넣지 않은 회차를 어떻게 할지 묻는다. 저장을 그만두면 False.

        말없이 버리면, 사용자는 고친 줄 알고 엉뚱한 회차를 감시하게 된다.
        """
        wishes = self.order.values
        if not self.picker.touched or not wishes:
            return True
        try:
            typed = self.picker.item()
            about = describe(typed)
        except ValueError as error:
            typed, about = None, str(error)
        if typed in wishes:
            return True
        box = QMessageBox(self)
        box.setWindowTitle("목록에 넣지 않은 회차")
        box.setText("칸에 적은 회차가 우선순위 목록에 없습니다.")
        box.setInformativeText(about)
        role = QMessageBox.ButtonRole
        replace = add = None
        if typed is not None:
            if self.order.chosen >= 0:
                replace = box.addButton("고른 항목 바꾸기", role.AcceptRole)
            add = box.addButton("추가", role.AcceptRole)
        box.addButton("넣지 않고 저장", role.DestructiveRole)
        cancel = box.addButton("취소", role.RejectRole)
        usual = replace or add or cancel
        set_kind(usual, "primary")
        box.setDefaultButton(usual)
        box.exec()
        pressed = box.clickedButton()
        if pressed in (None, cancel):
            return False
        if pressed is replace:
            self.order.replace()
        elif pressed is add:
            self.order.add()
        return True

    def _save(self, start: bool = False) -> None:
        if not self._settle():
            return
        task = self._build()
        if task is None:
            return
        if start and (reason := task.over_reason(self._context.now())):
            self._show_error(reason)
            return
        self.saved = task
        self.start_requested = start
        self.accept()

    def done(self, result: int) -> None:
        self._closed = True  # 아직 오지 않은 지점과 테마는 받을 곳이 없다.
        super().done(result)
