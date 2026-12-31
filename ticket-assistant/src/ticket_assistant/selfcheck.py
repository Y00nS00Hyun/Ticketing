"""실행 파일이 제대로 만들어졌는지 스스로 점검한다.

창은 띄우지 않는다. 자료는 임시 폴더에 만들고, 예약 사이트 대신 이 PC 안의 모의 서버를 연다.
"""

from __future__ import annotations

import datetime as dt
import logging
import sys
import tempfile
import threading
import time
import traceback
from collections.abc import Callable
from pathlib import Path

import cv2
import numpy as np
from PySide6.QtCore import QCoreApplication
from PySide6.QtGui import QImageReader
from PySide6.QtWidgets import QApplication

from mock_server.catalog import create_server
from mock_server.scenario import Scenario
from ticket_assistant import __version__
from ticket_assistant.app import prepare_environment
from ticket_assistant.config.paths import AppPaths
from ticket_assistant.config.settings import AppSettings
from ticket_assistant.core.session import UserCommand
from ticket_assistant.core.state_machine import State
from ticket_assistant.engine import Engine
from ticket_assistant.gui.log_feed import LogFeed
from ticket_assistant.gui.main_window import MainWindow
from ticket_assistant.gui.pages.practice import WATCH_PROVIDER, open_watch_site, suggest_watch
from ticket_assistant.gui.theme import apply_theme
from ticket_assistant.models import (
    AlertStatus,
    ChannelId,
    NotificationPreferences,
    ReservationPlan,
    ReservationType,
    SeatPreferences,
)
from ticket_assistant.repositories import EventRepository
from ticket_assistant.services.opening_rules import seed_opening_rules
from ticket_assistant.services.repository import Repository
from ticket_assistant.vision import SeatDetector, SeatRanker, load_image

WAIT_SECONDS = 40.0
PARTY = 2


class SelfCheckError(Exception):
    """점검한 결과가 기대와 다르다."""


def _expect(condition: object, problem: str) -> None:
    if not condition:
        raise SelfCheckError(problem)


def _draw_seats(path: Path) -> tuple[int, int]:
    """무대와 좌석이 있는 배치도를 그리고 (좌석 수, 남은 좌석 수)를 돌려준다."""
    image = np.full((520, 760, 3), 255, np.uint8)
    cv2.rectangle(image, (230, 30), (530, 80), (70, 50, 40), -1)
    seats = [(row, column) for row in range(8) for column in range(16)]
    sold = [(row, column) for row, column in seats if (row + column) % 5 == 0]
    for row, column in seats:
        x, y = 60 + column * 40, 140 + row * 44
        color = (200, 200, 200) if (row, column) in sold else (200, 110, 60)
        cv2.rectangle(image, (x, y), (x + 23, y + 23), color, -1)
    path.write_bytes(cv2.imencode(".png", image)[1].tobytes())
    return len(seats), len(seats) - len(sold)


class _Bench:
    """점검에 쓰는 앱 한 벌. 뒤의 점검은 앞에서 만든 것을 이어서 쓴다."""

    def __init__(self, folder: Path) -> None:
        self.paths = AppPaths(folder).ensure()
        self.settings = AppSettings(login_lead_minutes=0)
        self.engine: Engine | None = None

    def theme(self) -> None:
        self.app = QApplication(sys.argv[:1])
        self.app.setQuitOnLastWindowClosed(False)
        apply_theme(self.app)
        _expect("svg" in QImageReader.supportedImageFormats(), "SVG 그림을 읽지 못합니다.")
        cancel = QCoreApplication.translate("QPlatformTheme", "Cancel")
        _expect(cancel == "취소", f"기본 단추가 한국어가 아닙니다: {cancel}")

    def storage(self) -> None:
        self.repository = Repository(self.paths.database)
        seed_opening_rules(self.repository)
        self.repository.save_settings(self.settings)
        _expect(
            self.repository.load_settings() == self.settings, "설정이 그대로 저장되지 않습니다."
        )
        _expect(self.repository.opening_rules(), "지점별 오픈 규칙이 없습니다.")

    def seats(self) -> None:
        path = self.paths.root / "배치도.png"
        total, free = _draw_seats(path)
        found = SeatDetector().detect(load_image(path))
        counts = (len(found.seats), len(found.available))
        _expect(
            counts == (total, free), f"좌석 {total}개 중 {free}개가 남아야 하는데 {counts}입니다."
        )
        choices = SeatRanker().rank(found, SeatPreferences(), PARTY)
        _expect(choices and len(choices[0].seats) == PARTY, "나란한 자리를 추천하지 못했습니다.")

    def window(self) -> None:
        self.engine = Engine(self.paths, self.repository, self.settings, headless=True)
        self.engine.start()
        self.main = MainWindow(self.engine, self.repository, self.paths, self.settings, LogFeed())
        for name in self.main.pages:
            self.main.go_to(name)
            _expect(not self.main.grab().isNull(), f"'{name}' 화면을 그리지 못했습니다.")

    def watch(self) -> None:
        """매진된 회차를 조회하고, 풀리면 화면에 알리고 기록하는 데까지. 브라우저는 쓰지 않는다."""
        context, events = self.main.context, EventRepository(self.repository)
        tomorrow = context.now().date() + dt.timedelta(days=1)
        server = open_watch_site(tomorrow, cancel_every=1)
        try:
            context.set_practice_site(WATCH_PROVIDER, server.base_url)
            task = suggest_watch(server, tomorrow)
            task = task.model_copy(update={"channels": (ChannelId.APP,), "interval_seconds": 1})
            context.save_watch(task, start=True)

            def told() -> bool:
                return any(line.alert for line in events.history(statuses=(AlertStatus.SENT,)))

            def note() -> str:
                report = context.watch(task.id)
                return report.note if report else ""

            self._wait_until(told, "취소표 알림", note)
            left: list[bool] = []
            context.bridge.leave_site(server.base_url, lambda: left.append(True))
            self._wait_until(lambda: left, "감시 지우기", note)
        finally:
            context.set_practice_site(WATCH_PROVIDER, "")
            server.stop()

    def reservation(self) -> None:
        """기다리기, 브라우저 켜기, 페이지 열기, 화면 읽기, 기록까지 한 번에 지나간다."""
        context = self.main.context
        with create_server("escape", Scenario(opens_in=3, require_login=False)) as server:
            opening = context.now() + dt.timedelta(seconds=server.app.seconds_until_open)
            plan = ReservationPlan(
                provider="mock_escape",
                reservation_type=ReservationType.TIME_SLOT_BASED,
                product_name="자체 점검",
                opening_datetime=opening,
                reservation_url=f"{server.base_url}/",
                notification_preferences=NotificationPreferences(
                    lead_seconds=(1,), desktop=False, sound=False
                ),
            )
            context.save_plan(plan)
            context.start(plan)
            self._wait_for(plan, lambda: context.live(plan.id).slots, "회차 읽기")
            context.bridge.send(plan.id, UserCommand.SELECTION_DONE)
            self._wait_for(
                plan, lambda: context.live(plan.id).state is State.USER_CONFIRMATION, "선택 기록"
            )
            context.bridge.send(plan.id, UserCommand.MARK_COMPLETED)
            self._wait_for(plan, self.repository.history, "이력 저장")
        final = self.repository.history()[0].final_state
        _expect(final == State.COMPLETED, f"예약이 {final} 상태로 끝났습니다.")

    def _wait_for(self, plan: ReservationPlan, done: Callable[[], object], what: str) -> None:
        def going_well() -> object:
            live = self.main.context.live(plan.id)
            _expect(live.state not in (State.FAILED, State.STOPPED), f"{what}: {live.message}")
            return done()

        self._wait_until(going_well, what, lambda: self.main.context.live(plan.id).message)

    def _wait_until(
        self, done: Callable[[], object], what: str, situation: Callable[[], str]
    ) -> None:
        deadline = time.monotonic() + WAIT_SECONDS
        while not done():
            _expect(time.monotonic() < deadline, f"{what}: 제때 끝나지 않았습니다. {situation()}")
            self.app.processEvents()
            time.sleep(0.01)

    def close(self) -> None:
        if hasattr(self, "main"):
            self.main.shut_down()
        if self.engine is not None:
            _expect(self.engine.stop(), "엔진 스레드가 끝나지 않았습니다.")


def run_self_check(report: Path) -> int:
    """점검 결과를 report에 적는다. 모두 통과하면 0, 아니면 1을 돌려준다."""
    prepare_environment()
    feed = LogFeed()
    logging.getLogger("ticket_assistant").setLevel(logging.INFO)
    loggers = [logging.getLogger(name) for name in ("ticket_assistant", "asyncio")]
    for logger in loggers:
        logger.addHandler(feed)
    kind = "실행 파일" if getattr(sys, "frozen", False) else "소스"
    with (
        report.open("w", encoding="utf-8") as out,
        tempfile.TemporaryDirectory(prefix="selfcheck-", ignore_cleanup_errors=True) as folder,
    ):

        def write(line: str) -> None:
            # 중간에 비정상 종료해도 어디까지 했는지 남는다.
            print(line, file=out, flush=True)

        errors: set[str] = set()

        def note(error: BaseException | None) -> None:
            """오류를 바로 적는다. 그 오류로 점검이 멈추거나 앱이 죽어도 까닭이 남는다."""
            text = "".join(traceback.format_exception(error))
            if text not in errors:  # 같은 오류가 되풀이되면 한 번만 적는다.
                errors.add(text)
                write(text)

        # 신호를 받는 함수나 다른 스레드에서 난 오류는 부른 곳으로 올라오지 않고 이 두 곳으로만 온다.
        sys.excepthook = lambda _kind, error, _trace: note(error)
        threading.excepthook = lambda args: note(args.exc_value)

        def attempt(name: str, step: Callable[[], None]) -> bool:
            started = time.perf_counter()
            try:
                step()
            except Exception as error:
                note(error)
            passed = not errors
            errors.clear()
            result = "통과" if passed else "실패"
            write(f"{result} {time.perf_counter() - started:5.1f}초  {name}")
            return passed

        write(f"Ticket Assistant {__version__} 자체 점검 ({kind})")
        bench = _Bench(Path(folder))
        # 뒤의 점검이 앞의 결과를 쓰므로 하나라도 실패하면 거기서 멈춘다.
        passed = all(
            attempt(name, step)
            for name, step in (
                ("글꼴, 아이콘, 한국어", bench.theme),
                ("저장소", bench.storage),
                ("좌석 배치도 분석", bench.seats),
                ("모든 화면", bench.window),
                ("취소표 감시", bench.watch),
                ("브라우저와 모의 예약", bench.reservation),
            )
        )
        passed = attempt("끝내기", bench.close) and passed
        # 통과했어도 경고는 보여 준다. 예: 브라우저가 닫히지 않아 강제로 끝낸 경우
        log = [line for level, line in feed.take() if not passed or level >= logging.WARNING]
        if log:
            write("\n  ".join(["실행 로그", *log]))
        write("모두 통과했습니다." if passed else "점검에 실패했습니다.")
    for logger in loggers:
        logger.removeHandler(feed)
    return 0 if passed else 1
