"""실제 창, 실제 엔진, 임시 저장소를 묶은 시험용 책상."""

from __future__ import annotations

import datetime as dt
import logging
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton, QWidget

from tests.support import make_plan
from ticket_assistant.config.paths import AppPaths
from ticket_assistant.config.settings import AppSettings
from ticket_assistant.core.events import AlertKind, Event, StateChanged
from ticket_assistant.core.state_machine import State, Transition
from ticket_assistant.engine import Engine
from ticket_assistant.gui.bridge import SessionFlags
from ticket_assistant.gui.log_feed import LogFeed
from ticket_assistant.gui.main_window import MainWindow
from ticket_assistant.models import ReservationPlan, ReservationType
from ticket_assistant.services.clock import SyncLevel, TimeSyncStatus
from ticket_assistant.services.opening_rules import seed_opening_rules
from ticket_assistant.services.repository import Repository

GENERIC = {
    "provider": "generic",
    "reservation_type": ReservationType.TIME_SLOT_BASED,
    "reservation_url": "https://example.com/book",
}
OPENED = SessionFlags(opened=True, observing=False, can_observe=True, app_browser=True)
READING = SessionFlags(opened=True, observing=True, can_observe=True, app_browser=True)


class SteadyTime:
    """인터넷에 묻지 않고 시계가 맞다고 답한다."""

    async def measure(self) -> TimeSyncStatus:
        return TimeSyncStatus(SyncLevel.GOOD, 0.0)


class SilentSounds:
    def __init__(self) -> None:
        self.played: list[AlertKind] = []
        self.device = True

    def has_output(self) -> bool:
        return self.device

    def play(self, kind: AlertKind) -> bool:
        self.played.append(kind)
        return True


class Desk:
    def __init__(self, folder: Path, settings: AppSettings | None = None, **overrides) -> None:
        self.paths = AppPaths(folder).ensure()
        self.repository = Repository(self.paths.database)
        seed_opening_rules(self.repository)
        if settings is not None:
            self.repository.save_settings(settings)
        self.opened: list[str] = []
        """기본 브라우저로 연 주소"""
        self.engine = Engine(
            self.paths,
            self.repository,
            self.repository.load_settings(),
            headless=True,
            time_sync=SteadyTime(),
            open_external=lambda url: self.opened.append(url) or True,
            session_overrides={"observe_interval": 0.05} | overrides,
        )
        self.engine.start()
        self.feed = LogFeed()
        self._logger = logging.getLogger("ticket_assistant")
        self._logger.setLevel(logging.INFO)
        self._logger.addHandler(self.feed)
        self.sounds = SilentSounds()
        self.window = MainWindow(
            self.engine,
            self.repository,
            self.paths,
            self.repository.load_settings(),
            self.feed,
            self.sounds,
        )
        self.window.show()
        self.context = self.window.context

    def plan(self, hours: float = 5, **changes) -> ReservationPlan:
        """지금부터 몇 시간 뒤에 열리는 예약을 저장한다."""
        opening = (self.context.now() + dt.timedelta(hours=hours)).replace(microsecond=0)
        plan = make_plan(**(GENERIC | {"opening_datetime": opening} | changes))
        self.context.save_plan(plan)
        return plan

    def state(self, plan: ReservationPlan) -> State:
        return self.context.live(plan.id).state

    def tell(self, event: Event, flags: SessionFlags | None = None) -> None:
        """엔진이 보낸 것처럼 사건을 화면에 전한다."""
        self.context.bridge.happened.emit(event, flags)
        QApplication.processEvents()

    def move(self, plan: ReservationPlan, target: State, flags: SessionFlags = OPENED) -> None:
        step = Transition(self.state(plan), target, "시험", self.context.now())
        self.tell(StateChanged(plan.id, step), flags)

    def close(self) -> bool:
        self.window.quit()
        self._logger.removeHandler(self.feed)
        return self.engine.stop()


def buttons(root: QWidget) -> dict[str, QPushButton]:
    """보이는 단추를 이름으로 찾는다."""
    # 새로 만든 단추는 다음 이벤트 처리 때 보이기 시작한다.
    QApplication.processEvents()
    return {
        b.text() or b.accessibleName(): b for b in root.findChildren(QPushButton) if b.isVisible()
    }


def click(root: QWidget, name: str) -> None:
    found = buttons(root)
    assert name in found, f"'{name}' 단추가 없습니다. 보이는 단추: {sorted(found)}"
    assert found[name].isEnabled(), f"'{name}' 단추를 누를 수 없습니다."
    QTest.mouseClick(found[name], Qt.MouseButton.LeftButton)


def rows(table) -> list[list[str]]:
    # 바뀐 내용도 다음 이벤트 처리 때 표에 나타난다.
    QApplication.processEvents()
    return [
        [table.item(r, c).text() for c in range(table.columnCount())]
        for r in range(table.rowCount())
    ]
