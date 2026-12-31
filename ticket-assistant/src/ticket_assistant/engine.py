"""브라우저와 예약 세션을 돌리는 별도 스레드.

GUI 스레드는 이 클래스의 함수로만 엔진에 일을 맡긴다.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import threading
import webbrowser
from collections.abc import Callable, Coroutine
from concurrent.futures import Future
from dataclasses import replace
from pathlib import Path
from typing import Any

from ticket_assistant.adapters.registry import ProviderRegistry, default_registry
from ticket_assistant.browser.manager import BrowserManager, BrowserOptions, install_chromium
from ticket_assistant.config.paths import AppPaths
from ticket_assistant.config.settings import AppSettings
from ticket_assistant.core.errors import BrowserUnavailableError
from ticket_assistant.core.events import EventBus
from ticket_assistant.core.orchestrator import Orchestrator
from ticket_assistant.services.availability_watcher import AvailabilityWatcher
from ticket_assistant.services.clock import (
    ClockWatch,
    SystemClock,
    TimeSyncService,
    TimeSyncStatus,
)
from ticket_assistant.services.power import keep_awake
from ticket_assistant.services.repository import Repository

logger = logging.getLogger(__name__)

AWAKE_AROUND = dt.timedelta(hours=12)
"""진행 중인 예약의 오픈 시각 앞뒤로 이만큼은 PC가 저절로 절전에 들어가지 않게 한다."""
AWAKE_CHECK_SECONDS = 10.0


class Engine:
    def __init__(
        self,
        paths: AppPaths,
        repository: Repository,
        settings: AppSettings,
        *,
        registry: ProviderRegistry | None = None,
        headless: bool = False,
        time_sync: TimeSyncService | None = None,
        open_external: Callable[[str], bool] = webbrowser.open,
        downloads: Path | None = None,
        session_overrides: dict | None = None,
        watch_overrides: dict | None = None,
    ) -> None:
        self.bus = EventBus()
        self.clock = SystemClock()
        self.registry = registry or default_registry()
        self._paths = paths
        self._repository = repository
        self._settings = settings
        self._headless = headless
        self._time_sync = time_sync or TimeSyncService()
        self._open_external = open_external
        self._downloads = downloads or paths.root / "downloads"
        self._overrides = session_overrides
        self._watch_overrides = watch_overrides or {}
        self._loop: asyncio.AbstractEventLoop | None = None
        self._ready: Future[None] = Future()
        self._thread = threading.Thread(target=self._run, name="engine", daemon=True)
        self.browser: BrowserManager
        self.orchestrator: Orchestrator
        self.watcher: AvailabilityWatcher

    def _browser_options(self, settings: AppSettings) -> BrowserOptions:
        keep = settings.keep_login and not self._headless
        return BrowserOptions(
            kind=settings.browser,
            headless=self._headless,
            profile_dir=self._paths.browser_profile if keep else None,
            downloads_dir=self._downloads,
        )

    def start(self) -> None:
        """스레드를 띄우고 준비될 때까지 기다린다. 준비하다 난 오류는 여기서 낸다."""
        self._thread.start()
        self._ready.result()

    def _run(self) -> None:
        try:
            asyncio.run(self._main())
        except Exception as error:
            if self._ready.done():
                raise
            self._ready.set_exception(error)

    async def _main(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._stop = asyncio.Event()
        self.browser = BrowserManager(self._browser_options(self._settings), self.bus)
        self.browser.on_lost(lambda: self.submit(self._forget_login()))
        self.orchestrator = Orchestrator(
            self.registry,
            self._repository,
            self.browser,
            self.clock,
            self.bus,
            self._settings,
            self._open_external,
            self._overrides,
        )
        self.watcher = AvailabilityWatcher(
            self.registry,
            self._repository,
            self.clock,
            self.bus,
            self._settings,
            self._open_external,
            **self._watch_overrides,
        )
        self.watcher.launch()
        self._ready.set_result(None)
        await self._forget_login()
        staying_awake = asyncio.ensure_future(self._stay_awake())
        await self._stop.wait()
        staying_awake.cancel()
        await self.watcher.shutdown()
        await self.orchestrator.shutdown()
        await self._forget_login()

    async def _stay_awake(self) -> None:
        """기다리는 예약을 PC가 자느라 놓치지 않게 한다. 며칠 뒤에 열리는 예약이면 그냥 자게 둔다."""
        while True:
            now = self.clock.now()
            keep_awake(any(abs(o - now) < AWAKE_AROUND for o in self.orchestrator.openings))
            await asyncio.sleep(AWAKE_CHECK_SECONDS)

    async def _forget_login(self) -> None:
        """로그인을 남기지 않는 설정이면 전에 남긴 것도 지운다. 브라우저가 닫혀 있을 때만 지워진다."""
        if not self._settings.keep_login:
            await self.browser.forget_login(self._paths.browser_profile)

    def submit[T](self, coroutine: Coroutine[Any, Any, T]) -> Future[T]:
        assert self._loop is not None  # noqa: S101
        return asyncio.run_coroutine_threadsafe(coroutine, self._loop)

    def call[T](self, function: Callable[..., T], *args: Any) -> Future[T]:
        """엔진 스레드에서 일반 함수를 실행한다."""

        async def run() -> T:
            return function(*args)

        return self.submit(run())

    def apply_settings(self, settings: AppSettings) -> Future[None]:
        self._settings = settings

        async def apply() -> None:
            self.browser.configure(self._browser_options(settings))
            self.orchestrator.update_settings(settings)
            self.watcher.update_settings(settings)
            if not settings.use_time_correction:
                self.clock.offset_seconds = 0.0
            await self._forget_login()

        return self.submit(apply())

    def emergency_stop(self) -> tuple[int, int]:
        """예약과 감시를 모두 멈춘다. 멈춘 (예약, 감시)의 수를 돌려준다. 엔진 스레드에서 부른다."""
        plans = self.orchestrator.emergency_stop()
        return plans, self.watcher.pause_all("긴급 중단을 눌렀습니다.")

    async def check_time(self) -> TimeSyncStatus:
        """표준 시각과의 차이를 재서 반영한다. 이번에 재지 못했으면 전에 잰 값을 둔다."""
        watch = ClockWatch()
        status = await self._time_sync.measure()
        while watch.moved():
            status = await self._time_sync.measure()
        if status.offset_seconds is None:
            return replace(status, kept=self.clock.offset_seconds != 0)
        if self._settings.use_time_correction:
            self.clock.offset_seconds = status.offset_seconds
        return status

    async def restart_browser(self) -> None:
        """설정을 바꾼 뒤 브라우저를 새로 연다. 진행 중인 예약이 있으면 하지 않는다."""
        await self.close_browser()
        await self.browser.ensure_started()

    async def close_browser(self) -> None:
        if self.orchestrator.active_plan_ids:
            raise BrowserUnavailableError("진행 중인 예약이 있습니다. 먼저 예약을 중단해 주세요.")
        await self.browser.stop()
        await self._forget_login()

    async def install_browser(self) -> None:
        """앱 전용 브라우저를 내려받는다. 몇 분 걸릴 수 있다."""
        installed, message = await asyncio.to_thread(install_chromium)
        if not installed:
            logger.error("브라우저 설치 실패: %s", message)
            raise BrowserUnavailableError(f"브라우저를 설치하지 못했습니다. {message}")

    def stop(self, timeout: float = 15.0) -> bool:
        """세션과 브라우저를 정리하고 스레드를 끝낸다."""
        if self._loop is None or self._loop.is_closed():
            return True
        self._loop.call_soon_threadsafe(self._stop.set)
        self._thread.join(timeout)
        if self._thread.is_alive():
            logger.error("엔진 스레드가 제때 끝나지 않았습니다.")
            return False
        return True
