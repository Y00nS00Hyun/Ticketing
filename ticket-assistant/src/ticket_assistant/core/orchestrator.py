"""여러 예약 세션을 함께 관리한다."""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import webbrowser
from collections.abc import Callable

from ticket_assistant.adapters.registry import ProviderRegistry
from ticket_assistant.browser.manager import BrowserManager
from ticket_assistant.config.settings import AppSettings, OpenWith
from ticket_assistant.core.errors import PolicyViolationError
from ticket_assistant.core.events import EventBus, SessionFinished
from ticket_assistant.core.policy import Capability
from ticket_assistant.core.session import ReservationSession, SessionConfig, UserCommand
from ticket_assistant.models import ReservationPlan
from ticket_assistant.services.clock import Clock
from ticket_assistant.services.repository import Repository

logger = logging.getLogger(__name__)


class Orchestrator:
    """모든 메서드는 엔진 스레드의 asyncio 루프에서 불러야 한다."""

    def __init__(
        self,
        registry: ProviderRegistry,
        repository: Repository,
        browser: BrowserManager,
        clock: Clock,
        bus: EventBus,
        settings: AppSettings,
        open_external: Callable[[str], bool] = webbrowser.open,
        session_overrides: dict | None = None,
    ) -> None:
        self._registry = registry
        self._repository = repository
        self._browser = browser
        self._clock = clock
        self._bus = bus
        self._settings = settings
        self._open_external = open_external
        self._overrides = session_overrides or {}
        self._sessions: dict[str, ReservationSession] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._closing = False

    @property
    def active_plan_ids(self) -> tuple[str, ...]:
        return tuple(self._sessions)

    @property
    def openings(self) -> tuple[dt.datetime, ...]:
        """진행 중인 예약들의 오픈 시각"""
        return tuple(session.plan.opening_datetime for session in self._sessions.values())

    def session(self, plan_id: str) -> ReservationSession | None:
        return self._sessions.get(plan_id)

    def update_settings(self, settings: AppSettings) -> None:
        """진행 중인 예약에는 영향을 주지 않고 다음 예약부터 적용한다."""
        self._settings = settings

    def start(self, plan: ReservationPlan) -> None:
        running = self._sessions.get(plan.id)
        if running is not None and not running.state.terminal:
            return
        adapter = self._registry.get(plan.provider)
        chosen = self._settings.provider(plan.provider)
        if not chosen.enabled:
            raise PolicyViolationError(f"{adapter.display_name}은(는) 설정에서 꺼져 있습니다.")

        def enabled(capability: Capability) -> bool:
            return adapter.policy.is_enabled(capability, chosen.capabilities)

        if not enabled(Capability.OPEN_PAGE):
            raise PolicyViolationError(
                f"{adapter.display_name}의 '{Capability.OPEN_PAGE.label}' 기능이 꺼져 있습니다."
            )
        observe = enabled(Capability.OBSERVE_PAGE)
        config = SessionConfig(
            **{
                "observe": observe,
                "read_slots": observe and enabled(Capability.READ_AVAILABILITY),
                "alerts": enabled(Capability.ALERT),
                "use_system_browser": self._settings.open_with is OpenWith.SYSTEM_BROWSER,
                "login_lead": dt.timedelta(minutes=self._settings.login_lead_minutes),
                **self._overrides,
            }
        )
        self._repository.set_armed(plan.id, True)
        session = ReservationSession(
            plan, adapter, self._browser, self._clock, self._bus, config, self._open_external
        )
        self._sessions[plan.id] = session
        self._tasks[plan.id] = asyncio.create_task(self._run(session), name=f"session-{plan.id}")

    async def _run(self, session: ReservationSession) -> None:
        plan_id = session.plan.id
        entry = await session.run()
        # 멈추자마자 다시 시작했으면 이미 새 세션이 자리를 차지하고 있다.
        replaced = self._sessions.get(plan_id) is not session
        if not replaced:
            del self._sessions[plan_id]
            del self._tasks[plan_id]
        # 앱을 닫아서 멈춘 예약은 켜진 채로 두어 다음 실행 때 이어 간다.
        if not self._closing and not replaced:
            self._repository.set_armed(plan_id, False)
        self._repository.add_history(entry)
        self._bus.publish(SessionFinished(plan_id, entry, replaced))

    def send(self, plan_id: str, command: UserCommand) -> None:
        session = self._sessions.get(plan_id)
        if session is not None:
            session.send(command)

    def stop(self, plan_id: str, reason: str = "사용자가 중단했습니다.") -> None:
        session = self._sessions.get(plan_id)
        if session is not None:
            session.stop(reason)

    def emergency_stop(self) -> int:
        """모든 예약을 즉시 멈춘다. 브라우저 창은 사용자가 쓰고 있을 수 있어 닫지 않는다."""
        count = len(self._sessions)
        logger.warning("긴급 중단: 진행 중인 예약 %d건을 멈춥니다.", count)
        for plan_id in self.active_plan_ids:
            self.stop(plan_id, "긴급 중단했습니다.")
        return count

    async def show_browser(self, plan_id: str) -> bool:
        return await self._browser.show(plan_id)

    async def shutdown(self) -> None:
        self._closing = True
        tasks = tuple(self._tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self._browser.close()
