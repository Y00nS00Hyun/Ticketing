"""무거운 일이 도는 동안에도 화면이 멈추지 않는지 잰다.

시간을 재는 시험이므로 다른 시험과 동시에 돌리지 않는다. 잰 값은 -s 옵션으로 볼 수 있다.
"""

import logging
import time

import numpy as np
import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QWidget

from tests.gui.test_practice import begin
from ticket_assistant.core.events import QueueProgress
from ticket_assistant.core.state_machine import State

LIMIT = 0.25
"""화면이 이보다 오래 멈추면 사용자가 버벅임을 느낀다(초)."""
STOP_LIMIT = 0.5


class Pulse(QTimer):
    """GUI 스레드에서 5ms마다 뛰면서 가장 길게 멈춘 시간을 잰다.

    부모가 있어야 한다. 없으면 실패한 시험이 남긴 것을 엔진 스레드의 GC가 지워 프로세스가 죽는다.
    """

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.worst = 0.0
        self.beats = 0
        self._last = time.perf_counter()
        self.setTimerType(Qt.TimerType.PreciseTimer)
        self.timeout.connect(self._beat)
        self.start(5)

    def _beat(self) -> None:
        now = time.perf_counter()
        self.worst = max(self.worst, now - self._last)
        self._last = now
        self.beats += 1


def big_map(rows: int = 60, columns: int = 100) -> np.ndarray:
    """좌석 6,000석짜리 배치도."""
    image = np.full((rows * 26 + 160, columns * 24 + 80, 3), 255, np.uint8)
    image[20:70, 900:1500] = (60, 49, 51)
    palette = ((208, 79, 122), (107, 157, 31), (224, 127, 47), (218, 212, 213))
    for row in range(rows):
        for column in range(columns):
            x, y = 40 + column * 24, 120 + row * 26
            image[y : y + 17, x : x + 17] = palette[(row // 20 + (row * column) % 7 // 6 * 3) % 4]
    return image


@pytest.fixture
def pulse(desk, qtbot):
    # 창을 만들고 처음 그리는 시간은 빼고 잰다.
    qtbot.wait(300)
    return Pulse(desk.window)


def report(capsys, name: str, pulse: Pulse) -> None:
    with capsys.disabled():
        print(f"\n  {name}: 가장 길게 멈춘 시간 {pulse.worst * 1000:.0f}ms ({pulse.beats}번 확인)")


@pytest.mark.e2e
def test_window_keeps_moving_while_the_browser_starts(desk, pulse, qtbot, capsys):
    plan, _ = begin(desk, "concert")
    qtbot.waitUntil(lambda: desk.context.live(plan.id).flags.opened, timeout=30_000)
    qtbot.wait(500)
    report(capsys, "브라우저를 켜고 페이지를 여는 동안", pulse)
    assert pulse.beats > 300
    assert pulse.worst < LIMIT


def test_window_keeps_moving_while_a_large_map_is_analysed(desk, qtbot, capsys):
    page = desk.window.seat_map
    desk.window.go_to("seat_map")
    qtbot.wait(300)
    pulse = Pulse(desk.window)
    started = time.perf_counter()
    with qtbot.waitSignal(page.analyzer.finished, timeout=30_000):
        page.load(big_map())
    took = time.perf_counter() - started
    qtbot.wait(300)
    assert len(page.result.seat_map.seats) == 6000
    report(capsys, f"6,000석 배치도를 {took:.1f}초 동안 분석하면서", pulse)
    assert pulse.worst < LIMIT


def test_window_keeps_moving_under_a_flood_of_events(desk, pulse, qtbot, capsys):
    plan = desk.plan()
    desk.move(plan, State.INITIALIZING)
    desk.window.go_to("logs")
    logger = logging.getLogger("ticket_assistant.test")

    def flood() -> None:
        for number in range(3000):
            desk.engine.bus.publish(QueueProgress(plan.id, 3000 - number))
            logger.info("기록 %d", number)

    flooding = desk.engine.call(flood)
    qtbot.waitUntil(lambda: flooding.done() and "기록 2999" in desk.window.logs.view.toPlainText())
    qtbot.wait(200)
    report(capsys, "사건과 로그가 3,000건씩 쏟아지는 동안", pulse)
    assert pulse.worst < LIMIT


def test_emergency_stop_is_immediate_even_when_busy(desk, qtbot, capsys):
    """배치도를 분석하느라 바빠도 긴급 중단은 바로 듣는다."""
    plans = [desk.plan(hours=hours) for hours in (1, 2, 3)]
    for plan in plans:
        desk.context.start(plan)
    qtbot.waitUntil(lambda: all(desk.state(p) is State.WAITING_FOR_OPEN for p in plans))
    desk.window.seat_map.load(big_map())
    qtbot.wait(50)
    started = time.perf_counter()
    desk.window.stop_button.click()
    qtbot.waitUntil(lambda: all(desk.state(p) is State.STOPPED for p in plans))
    took = time.perf_counter() - started
    with capsys.disabled():
        print(f"\n  긴급 중단을 누르고 3건이 모두 멈추기까지 {took * 1000:.0f}ms")
    assert took < STOP_LIMIT
