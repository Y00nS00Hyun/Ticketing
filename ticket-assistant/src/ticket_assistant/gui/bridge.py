"""엔진 스레드와 GUI 스레드 사이의 유일한 통로.

엔진의 사건은 큐를 거쳐 GUI 스레드에서 신호로 나오고, GUI의 요청은 결과를 기다리지 않는다.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from concurrent.futures import CancelledError, Future
from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import QObject, Qt, Signal

from ticket_assistant.config.settings import AppSettings
from ticket_assistant.core.errors import TicketAssistantError
from ticket_assistant.core.events import Event
from ticket_assistant.core.session import UserCommand
from ticket_assistant.engine import Engine
from ticket_assistant.models import ChannelId, ReservationPlan, WatchProduct, WatchTask
from ticket_assistant.services.clock import TimeSyncStatus
from ticket_assistant.services.watch_report import WatchReport

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class SessionFlags:
    """사건이 일어난 순간의 세션 상태."""

    opened: bool = False
    observing: bool = False
    can_observe: bool = False
    app_browser: bool = False
    """앱이 관리하는 브라우저로 여는지. 아니면 앱이 창을 앞으로 가져올 수 없다."""


NO_FLAGS = SessionFlags()


class EngineBridge(QObject):
    happened = Signal(object, object)
    """(사건, SessionFlags 또는 None)"""
    failed = Signal(str)
    """요청을 처리하지 못했을 때 사용자에게 보일 글"""

    _event_arrived = Signal(object, object)
    _request_done = Signal(object, object)

    def __init__(self, engine: Engine, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._engine = engine
        queued = Qt.ConnectionType.QueuedConnection
        self._event_arrived.connect(self.happened, queued)
        self._request_done.connect(self._finish_request, queued)
        self._unsubscribe = engine.bus.subscribe(Event, self._from_engine)

    def close(self) -> None:
        self._unsubscribe()

    def _from_engine(self, event: Event) -> None:
        """엔진 스레드에서 불린다."""
        plan_id = getattr(event, "plan_id", "")
        session = self._engine.orchestrator.session(plan_id) if plan_id else None
        flags = None
        if session is not None:
            flags = SessionFlags(
                session.opened, session.observing, session.can_observe, session.uses_app_browser
            )
        self._event_arrived.emit(event, flags)

    def _watch(
        self,
        future: Future,
        on_result: Callable[[Any], None] | None = None,
        on_error: Callable[[], None] | None = None,
    ) -> None:
        future.add_done_callback(lambda f: self._request_done.emit(f, (on_result, on_error)))

    def _finish_request(self, future: Future, callbacks: tuple) -> None:
        on_result, on_error = callbacks
        try:
            result = future.result()
        except CancelledError:
            return
        except TicketAssistantError as error:
            self.failed.emit(str(error))
        except Exception:
            logger.exception("엔진 요청 처리 중 오류")
            self.failed.emit("요청을 처리하지 못했습니다. 실행 로그를 확인해 주세요.")
        else:
            if on_result is not None:
                on_result(result)
            return
        if on_error is not None:
            on_error()

    # 예약 -------------------------------------------------------------------

    def start(self, plan: ReservationPlan) -> None:
        self._watch(self._engine.call(lambda: self._engine.orchestrator.start(plan)))

    def stop(self, plan_id: str) -> None:
        self._watch(self._engine.call(lambda: self._engine.orchestrator.stop(plan_id)))

    def send(self, plan_id: str, command: UserCommand) -> None:
        self._watch(self._engine.call(lambda: self._engine.orchestrator.send(plan_id, command)))

    def emergency_stop(self, on_result: Callable[[tuple[int, int]], None]) -> None:
        """멈춘 (예약, 감시)의 수를 받는다."""
        self._watch(self._engine.call(self._engine.emergency_stop), on_result)

    # 취소표 감시 ---------------------------------------------------------------

    def resume_watches(
        self, keep: bool, on_result: Callable[[tuple[WatchTask, ...]], None]
    ) -> None:
        """이어서 감시하는 작업을 받는다."""
        self._watch(self._engine.call(self._engine.watcher.resume, keep), on_result)

    def save_watch(self, task: WatchTask, start: bool = False) -> None:
        watcher = self._engine.watcher

        def save() -> None:
            watcher.save(task)
            if start:
                watcher.start(task.id)

        self._watch(self._engine.call(save))

    def start_watch(self, task_id: str) -> None:
        self._watch(self._engine.call(self._engine.watcher.start, task_id))

    def pause_watch(self, task_id: str) -> None:
        self._watch(self._engine.call(self._engine.watcher.pause, task_id))

    def finish_watch(self, task_id: str, reason: str) -> None:
        self._watch(self._engine.call(self._engine.watcher.finish, task_id, reason))

    def delete_watch(self, task_id: str) -> None:
        self._watch(self._engine.call(self._engine.watcher.delete, task_id))

    def leave_site(self, site_url: str, on_done: Callable[[], None]) -> None:
        """그 주소의 감시를 모두 지운다. 지우지 못했어도 on_done을 부른다."""
        future = self._engine.call(self._engine.watcher.leave, site_url)
        self._watch(future, lambda _: on_done(), on_done)

    def watch_reports(self, on_result: Callable[[tuple[WatchReport, ...]], None]) -> None:
        self._watch(self._engine.call(self._engine.watcher.reports), on_result)

    def watch_products(
        self,
        provider: str,
        site_url: str,
        on_result: Callable[[tuple[WatchProduct, ...], str], None],
    ) -> None:
        """(고를 수 있는 지점과 테마, 읽지 못했으면 그 까닭)을 받는다."""

        async def ask() -> tuple[tuple[WatchProduct, ...], str]:
            try:
                return await self._engine.watcher.products(provider, site_url), ""
            except TicketAssistantError as error:
                return (), str(error)

        self._watch(
            self._engine.submit(ask()),
            lambda found: on_result(*found),
            lambda: on_result((), "실행 로그를 확인해 주세요."),
        )

    def open_booking(self, provider: str, url: str) -> None:
        self._watch(self._engine.submit(self._engine.watcher.open_booking(provider, url)))

    def alert_done(self, channel: ChannelId, alert_id: str, problem: str) -> None:
        """화면이 알림을 내보낸 결과. problem이 비어 있으면 잘 알린 것이다."""
        done = self._engine.watcher.alert_done
        self._watch(self._engine.call(done, channel, alert_id, problem))

    def clear_watch_history(self, on_result: Callable[[int], None]) -> None:
        """남겨 둔 알림 기록의 수를 받는다."""
        self._watch(self._engine.call(self._engine.watcher.clear_history), on_result)

    # 브라우저 -----------------------------------------------------------------

    def show_browser(self, plan_id: str, on_result: Callable[[bool], None]) -> None:
        self._watch(self._engine.submit(self._engine.orchestrator.show_browser(plan_id)), on_result)

    def restart_browser(self) -> None:
        self._watch(self._engine.submit(self._engine.restart_browser()))

    def close_browser(self) -> None:
        self._watch(self._engine.submit(self._engine.close_browser()))

    def check_installed(self, on_result: Callable[[bool], None]) -> None:
        self._watch(self._engine.submit(self._engine.browser.is_installed()), on_result)

    def install_browser(
        self, on_result: Callable[[None], None], on_error: Callable[[], None]
    ) -> None:
        self._watch(self._engine.submit(self._engine.install_browser()), on_result, on_error)

    # 설정과 시각 ---------------------------------------------------------------

    def apply_settings(self, settings: AppSettings) -> None:
        self._watch(self._engine.apply_settings(settings))

    def check_time(self, on_result: Callable[[TimeSyncStatus], None]) -> None:
        self._watch(self._engine.submit(self._engine.check_time()), on_result)
