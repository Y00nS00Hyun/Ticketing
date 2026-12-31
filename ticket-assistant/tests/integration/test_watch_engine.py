"""실제 엔진 스레드에서 도는 취소표 감시. 시간을 건너뛰지 않으므로 짧은 간격으로 확인한다."""

import datetime as dt
import time

import pytest

from mock_server.catalog import create_server
from mock_server.scenario import Fault, Scenario
from mock_server.slots import SlotApp
from tests.watching import hope
from ticket_assistant.config.paths import AppPaths
from ticket_assistant.config.settings import AppSettings, ProviderSettings
from ticket_assistant.core.errors import PolicyViolationError
from ticket_assistant.core.events import LocalAlert
from ticket_assistant.core.policy import Capability
from ticket_assistant.engine import Engine
from ticket_assistant.models import (
    KST,
    AlertStatus,
    ChannelId,
    WatchEventKind,
    WatchStatus,
    WatchTask,
)
from ticket_assistant.repositories import EventRepository
from ticket_assistant.services.repository import Repository

TOMORROW = dt.datetime.now(KST).date() + dt.timedelta(days=1)
PROVIDER = "mock_escape"


class Desktop:
    """엔진을 켜고, 엔진이 부탁한 알림에 화면처럼 답한다."""

    def __init__(self, folder, site) -> None:
        paths = AppPaths(folder).ensure()
        self.database = Repository(paths.database)
        self.opened: list[str] = []
        self.engine = Engine(
            paths,
            self.database,
            AppSettings(),
            headless=True,
            open_external=lambda url: self.opened.append(url) or True,
        )
        self.alerts: list[LocalAlert] = []
        self.engine.start()
        self.engine.bus.subscribe(LocalAlert, self._show)
        self.site = site
        self.watcher = self.engine.watcher

    def _show(self, event: LocalAlert) -> None:
        self.alerts.append(event)
        self.engine.call(self.watcher.alert_done, event.channel, event.message.alert_id, "")

    def ask(self, function, *args):
        return self.engine.call(function, *args).result(5)

    def watch(self, *times: str) -> WatchTask:
        wishes = hope(*times, site=self.site.base_url, day=TOMORROW)
        task = WatchTask(
            preference=wishes.model_copy(update={"provider": PROVIDER}), interval_seconds=1
        )
        self.ask(self.watcher.save, task)
        self.ask(self.watcher.start, task.id)
        return task

    def report(self):
        [report] = self.ask(self.watcher.reports)
        return report

    def until(self, condition, limit: float = 10.0) -> None:
        deadline = time.monotonic() + limit
        while not condition():
            assert time.monotonic() < deadline, "제때 일어나지 않았다"
            time.sleep(0.02)


@pytest.fixture
def site():
    scenario = Scenario(first_date=TOMORROW, sold_out_from=dt.time(17, 30))
    with create_server("escape", scenario) as server:
        yield server


@pytest.fixture
def desktop(tmp_path, site):
    result = Desktop(tmp_path, site)
    yield result
    assert result.engine.stop(timeout=5)


def test_cancelled_slot_reaches_the_screen(desktop, site):
    task = desktop.watch("19:00", "20:30")
    desktop.until(lambda: desktop.report().last_checked)
    assert desktop.alerts == []
    assert site.app.ledger.cancel_someone(SlotApp.key("lab", TOMORROW, "19:00"))
    desktop.until(lambda: len(desktop.alerts) == len(ChannelId))
    message = desktop.alerts[0].message
    assert "19:00" in message.title
    assert message.task_id == task.id

    def sent() -> list[AlertStatus]:
        lines = EventRepository(desktop.database).history()
        return [line.alert[0].status for line in lines if line.alert]

    desktop.until(lambda: sent() == [AlertStatus.SENT] * len(ChannelId))
    desktop.engine.submit(desktop.watcher.open_booking(PROVIDER, message.url)).result(5)
    assert desktop.opened == [message.url]


def test_products_are_read_from_the_site(desktop, site):
    found = desktop.engine.submit(desktop.watcher.products(PROVIDER, site.base_url)).result(5)
    assert [product.title for product in found] == [
        "연습 1호점 · 사라진 연구원",
        "연습 2호점 · 자정의 열차",
    ]


def test_switching_the_feature_off_stops_the_watch(desktop):
    desktop.watch("19:00")
    off = ProviderSettings(capabilities={Capability.WATCH_AVAILABILITY.value: False})
    desktop.engine.apply_settings(AppSettings(providers={PROVIDER: off}))
    desktop.until(lambda: desktop.report().task.status is WatchStatus.PAUSED)
    assert "꺼져 있습니다" in desktop.report().note
    with pytest.raises(PolicyViolationError, match="꺼져 있습니다"):
        desktop.ask(desktop.watcher.start, desktop.report().task.id)


def test_emergency_stop_pauses_every_watch(desktop):
    for wish in ("19:00", "20:30"):
        desktop.watch(wish)
    assert desktop.ask(desktop.engine.emergency_stop) == (0, 2)
    statuses = {report.task.status for report in desktop.ask(desktop.watcher.reports)}
    assert statuses == {WatchStatus.PAUSED}
    assert desktop.ask(desktop.engine.emergency_stop) == (0, 0)


def test_engine_stops_at_once_while_the_site_does_not_answer(tmp_path, site):
    desktop = Desktop(tmp_path, site)
    slow = Fault("delay", "/api/slots", 1, seconds=8)
    site.app.faults.add(slow)
    desktop.watch("19:00")
    desktop.until(lambda: not slow.times)  # 서버가 답하지 않고 붙들고 있다
    began = time.perf_counter()
    assert desktop.engine.stop(timeout=5)
    assert time.perf_counter() - began < 3
    kinds = {line.event.kind for line in EventRepository(desktop.database).history()}
    assert WatchEventKind.ERROR not in kinds, "끌 때마다 가짜 오류가 남는다"


def test_leaving_the_practice_site_removes_its_watches(desktop, site):
    desktop.watch("19:00")
    desktop.watch("20:30")
    desktop.until(lambda: site.hits(f"/api/slots/lab/{TOMORROW}"))
    desktop.ask(desktop.watcher.leave, site.base_url)
    assert desktop.ask(desktop.watcher.reports) == ()
    before = site.hits(f"/api/slots/lab/{TOMORROW}")
    time.sleep(1.3)
    assert site.hits(f"/api/slots/lab/{TOMORROW}") - before <= 1, "지운 작업이 계속 묻는다"
