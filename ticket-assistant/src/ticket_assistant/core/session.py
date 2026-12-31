"""예약 한 건의 진행.

앱이 하는 일은 기다리기, 알리기, 페이지 한 번 열기, 화면 상태 읽기뿐이다.
로그인, 보안 인증, 선택, 결제는 사용자가 브라우저에서 직접 한다.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import logging
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

from ticket_assistant.adapters.base import PageAssessment, PageKind, ProviderAdapter
from ticket_assistant.adapters.generic import BLOCKED_STATUSES
from ticket_assistant.browser.manager import BrowserManager
from ticket_assistant.browser.observer import PageObserver
from ticket_assistant.core.errors import (
    AccessRestrictedError,
    BrowserUnavailableError,
    LayoutChangedError,
    NavigationFailedError,
    NavigationInterruptedError,
    PolicyViolationError,
    TicketAssistantError,
)
from ticket_assistant.core.events import (
    AlertKind,
    AlertRaised,
    EventBus,
    GuidanceChanged,
    ObservationChanged,
    QueueProgress,
    SlotsUpdated,
    StateChanged,
)
from ticket_assistant.core.state_machine import State, StateMachine, Transition
from ticket_assistant.models import HistoryEntry, HistoryStep, ReservationPlan
from ticket_assistant.services.clock import Clock, nap
from ticket_assistant.services.scheduler import OpeningTimer, format_lead

logger = logging.getLogger(__name__)

INTERRUPTED_DELAY = 1.0
"""사용자가 여는 일을 끊었을 때 다시 열기까지 기다리는 시간(초)"""


class UserCommand(StrEnum):
    CONFIRM_LOGIN = "confirm_login"
    SELECTION_DONE = "selection_done"
    BACK_TO_SELECTION = "back_to_selection"
    MARK_COMPLETED = "mark_completed"
    MARK_FAILED = "mark_failed"
    REOPEN_PAGE = "reopen_page"
    TAKE_CONTROL = "take_control"
    RESUME_OBSERVING = "resume_observing"


_OPENED_STATES = frozenset(
    {
        State.LOGIN_REQUIRED,
        State.QUEUE_WAITING,
        State.AUTH_REQUIRED,
        State.SEAT_MAP_READY,
        State.USER_SELECTION,
        State.USER_CONFIRMATION,
    }
)


def available_commands(
    state: State, *, opened: bool, observing: bool, can_observe: bool
) -> tuple[UserCommand, ...]:
    """지금 상태에서 사용자에게 보여 줄 명령."""
    if state is State.LOGIN_REQUIRED:
        return (UserCommand.CONFIRM_LOGIN, *((UserCommand.REOPEN_PAGE,) if opened else ()))
    if not opened or state not in _OPENED_STATES | {State.WAITING_FOR_OPEN}:
        return ()
    control: tuple[UserCommand, ...] = ()
    if can_observe:
        control = (UserCommand.TAKE_CONTROL if observing else UserCommand.RESUME_OBSERVING,)
    if state is State.USER_CONFIRMATION:
        steps = (UserCommand.MARK_COMPLETED, UserCommand.BACK_TO_SELECTION)
    else:
        steps = (UserCommand.SELECTION_DONE,)
    return (*steps, UserCommand.MARK_FAILED, UserCommand.REOPEN_PAGE, *control)


@dataclass(frozen=True, slots=True)
class SessionConfig:
    observe: bool
    read_slots: bool = False
    alerts: bool = True
    """꺼져 있으면 앱 화면에만 표시하고 데스크톱 알림과 소리는 내지 않는다."""
    use_system_browser: bool = False
    login_lead: dt.timedelta = dt.timedelta(minutes=10)
    warm_up: dt.timedelta = dt.timedelta(seconds=60)
    """브라우저를 켜는 데 몇 초가 걸리므로 오픈 전에 미리 켜 둔다."""
    observe_interval: float = 0.4
    unknown_grace: float = 8.0
    open_timeout: float = 120.0
    """예약 페이지의 답을 기다리는 시간(초). 몰리면 1분 넘게 걸린다. 끊고 다시 보내면 처음부터 기다린다."""
    max_attempts: int = 3
    retry_delay: float = 2.0
    max_retry_delay: float = 30.0


class ReservationSession:
    def __init__(
        self,
        plan: ReservationPlan,
        adapter: ProviderAdapter,
        browser: BrowserManager,
        clock: Clock,
        bus: EventBus,
        config: SessionConfig,
        open_external: Callable[[str], bool],
    ) -> None:
        self.plan = plan
        self._adapter = adapter
        self._browser = browser
        self._clock = clock
        self._bus = bus
        self._config = config
        self._open_external = open_external
        self._machine = StateMachine(clock.now, self._on_transition, plan.title)
        self._commands: asyncio.Queue[UserCommand] = asyncio.Queue()
        self._login_confirmed = asyncio.Event()
        self._observing = self.can_observe
        self._opened = False
        self._task: asyncio.Task | None = None
        self._stop_reason = ""
        self._unknown_since: dt.datetime | None = None

    @property
    def state(self) -> State:
        return self._machine.state

    @property
    def observing(self) -> bool:
        return self._observing

    @property
    def uses_app_browser(self) -> bool:
        return not self._config.use_system_browser

    @property
    def can_observe(self) -> bool:
        return self._config.observe and self.uses_app_browser

    @property
    def opened(self) -> bool:
        """예약 페이지를 열었는지. 다시 여는 동안에는 아니다."""
        return self._opened

    # 바깥에서 부르는 함수 --------------------------------------------------

    def send(self, command: UserCommand) -> None:
        if self.state.terminal:
            return
        logger.info("[%s] 사용자 명령: %s", self.plan.title, command)
        if command is UserCommand.CONFIRM_LOGIN and not self._opened:
            self._login_confirmed.set()
        elif command is UserCommand.TAKE_CONTROL:
            self._set_observing(False)
        elif command is UserCommand.RESUME_OBSERVING:
            self._set_observing(self.can_observe)
        elif command is UserCommand.REOPEN_PAGE:
            # 여는 동안 또 누른 것까지 따르면, 방금 열린 화면을 다시 열어 대기 순서를 잃는다.
            if self._opened:
                self._opened = False
                self._commands.put_nowait(command)
        else:
            self._commands.put_nowait(command)

    def stop(self, reason: str) -> None:
        """진행 중인 동작을 기다리지 않고 즉시 중단 상태로 바꾼다."""
        if self.state.terminal:
            return
        self._stop_reason = reason
        # 아직 시작하지 않은 세션은 run()이 시작하자마자 멈춘다.
        if self._task is not None:
            self._machine.transition(State.STOPPED, reason)
            self._task.cancel()

    async def run(self) -> HistoryEntry:
        self._task = asyncio.current_task()
        started_at = self._clock.now()
        self._machine.transition(State.INITIALIZING, "예약 준비")
        if self._stop_reason:
            self._machine.transition(State.STOPPED, self._stop_reason)
            return self._history_entry(started_at)
        remove_listener = self._browser.on_lost(self._on_browser_lost)
        try:
            await self._flow()
        except asyncio.CancelledError:
            # stop()이 부른 취소는 여기서 끝난다. 앱 종료로 취소된 경우에는 상태만 남긴다.
            if not self.state.terminal:
                self._machine.transition(State.STOPPED, "앱을 종료했습니다.")
        except TicketAssistantError as error:
            self._fail(str(error))
        except Exception:
            logger.exception("[%s] 예상하지 못한 오류", self.plan.title)
            self._fail("예상하지 못한 오류가 발생했습니다. 실행 로그를 확인해 주세요.")
        finally:
            remove_listener()
        return self._history_entry(started_at)

    # 흐름 -----------------------------------------------------------------

    async def _flow(self) -> None:
        if not self._adapter.accepts_url(self.plan.reservation_url):
            raise PolicyViolationError(
                f"예약 주소가 {self._adapter.display_name}의 공식 주소가 아닙니다."
            )
        if not self._config.use_system_browser and not await self._browser.is_installed():
            raise BrowserUnavailableError(
                "앱 전용 브라우저가 설치돼 있지 않습니다. 설정 화면에서 먼저 설치해 주세요."
            )
        opening = self.plan.opening_datetime
        timer = OpeningTimer(
            opening,
            self.plan.notification_preferences.lead_seconds,
            self._clock,
            self._alert_before_open,
        )
        self._machine.transition(State.WAITING_FOR_OPEN, "오픈 시각까지 기다립니다.")
        self._guide("오픈 시각까지 기다리는 중입니다.")
        if self._adapter.needs_login and timer.remaining() > 0 and self._config.login_lead:
            await timer.wait(opening - self._config.login_lead)
            await self._prepare_login(timer)
        await timer.wait(opening - self._config.warm_up)
        if not self._config.use_system_browser:
            await self._browser.prepare(self.plan.id)
        await timer.wait(opening)
        self._alert(AlertKind.OPENED, "예약이 시작됐습니다", "예약 페이지를 엽니다.")
        await self._open_reservation_page()
        await self._follow_user()

    async def _prepare_login(self, timer: OpeningTimer) -> None:
        self._machine.transition(State.LOGIN_REQUIRED, "오픈 전에 로그인합니다.")
        try:
            # 로그인 화면이 늦게 떠도 오픈 시각은 넘기지 않는다.
            async with asyncio.timeout(timer.remaining()):
                await self._open(self._adapter.login_url(self.plan))
        except TimeoutError:
            logger.warning("[%s] 로그인 화면이 오픈 시각까지 뜨지 않았습니다.", self.plan.title)
        except NavigationFailedError as error:
            logger.warning("[%s] 로그인 화면을 열지 못했습니다: %s", self.plan.title, error)
        message = "브라우저에서 로그인한 뒤 앱에서 '로그인 완료'를 눌러 주세요."
        self._guide(message)
        self._alert(AlertKind.ACTION, "로그인해 주세요", message)
        confirmed = not await timer.wait(
            self.plan.opening_datetime, interrupt=self._login_confirmed
        )
        reason = "로그인을 마쳤습니다." if confirmed else "로그인 확인 없이 오픈 시각이 됐습니다."
        self._machine.transition(State.WAITING_FOR_OPEN, reason)
        self._guide("오픈 시각까지 기다리는 중입니다.")

    async def _open_reservation_page(self) -> None:
        """예약 페이지를 열어 사용자에게 넘긴다. 네트워크 오류와 서버 오류만 몇 번 더 시도한다.

        사용자가 그 탭을 쓰기 시작하면 더 열지 않는다. 들어간 대기열에서 밀려날 수 있다.
        """
        for attempt in range(1, self._config.max_attempts + 1):
            delay = self._config.retry_delay * 2 ** (attempt - 1)
            interrupted = False
            self._guide("사이트의 응답을 기다리는 중입니다. 새로고침하지 말고 기다려 주세요.")
            try:
                status, retry_after = await self._open(
                    self.plan.reservation_url, timeout_ms=self._config.open_timeout * 1000
                )
            except NavigationFailedError as error:
                problem = str(error)
                if interrupted := isinstance(error, NavigationInterruptedError):
                    # 새로고침은 지금 다시 부르라는 뜻이다. 다른 곳으로 가는지만 보고 곧 다시 연다.
                    delay = min(delay, INTERRUPTED_DELAY)
            else:
                if status is None or status < 500:
                    break
                problem = f"서버 오류가 났습니다(HTTP {status})."
                delay = max(delay, retry_after or 0)
            if attempt < self._config.max_attempts:
                delay = min(delay, self._config.max_retry_delay)
                logger.warning("[%s] %s %.0f초 뒤 다시 엽니다.", self.plan.title, problem, delay)
                self._guide(f"{problem} {delay:.0f}초 뒤 다시 엽니다.")
                if await self._user_takes_over(delay):
                    logger.info("[%s] 사용자가 탭을 직접 쓰고 있어 그대로 둡니다.", self.plan.title)
                    break
        else:
            if not interrupted:
                raise NavigationFailedError(
                    f"{self._config.max_attempts}번 시도했지만 예약 페이지를 열지 못했습니다. "
                    f"{problem}"
                )
            # 거듭 새로고침하는 중이다. 실패로 끝내지 않고, 언제 다시 열지 사용자가 정하게 한다.
            self._opened = True
            self._problem(
                "예약 페이지가 아직 열리지 않았습니다",
                "새로고침을 멈추고 앱에서 '페이지 다시 열기'를 눌러 주세요.",
            )
            return
        self._opened = True
        if self._observing:
            self._guide("예약 화면을 읽고 있습니다.")
        else:
            self._enter_manual_selection()

    async def _user_takes_over(self, seconds: float) -> bool:
        """다시 열 때까지 기다린다. 그사이 사용자가 예약 탭을 쓰기 시작하면 곧바로 True."""
        if self._config.use_system_browser:
            await self._clock.sleep(seconds)
            return False
        return not await nap(self._clock, seconds, self._browser.taken(self.plan.id))

    async def _open(self, url: str, **options: float) -> tuple[int | None, float | None]:
        if self._config.use_system_browser:
            if not await asyncio.to_thread(self._open_external, url):
                raise NavigationFailedError("기본 브라우저를 열지 못했습니다.")
            return None, None
        result = await self._browser.open(self.plan.id, url, **options)
        if result.status in BLOCKED_STATUSES:
            raise AccessRestrictedError(
                f"사이트가 접근을 제한했습니다(HTTP {result.status}). 자동으로 다시 시도하지 않습니다."
            )
        return result.status, result.retry_after

    def _enter_manual_selection(self) -> None:
        self._machine.advance(State.USER_SELECTION, "예약 페이지를 열었습니다.")
        self._guide(
            "브라우저에서 직접 예약해 주세요. 진행 단계는 앱의 버튼으로 기록할 수 있습니다."
        )

    async def _follow_user(self) -> None:
        """예약이 끝날 때까지 화면 상태와 사용자 명령을 따라간다."""
        observer = PageObserver(self._adapter, self._browser.tabs(self.plan.id))
        last: PageAssessment | None = None
        while not self.state.terminal:
            if self._observing:
                current = await observer.assess()
                if current is not None:
                    self._check_layout(current)
                    if current != last:
                        self._apply(current)
                        last = current
                if self.state.terminal:
                    return
                command = await self._next_command(self._config.observe_interval)
            else:
                last = None
                command = await self._next_command(None)
            if command is not None:
                await self._handle(command)
            if command is UserCommand.REOPEN_PAGE:
                last = None

    async def _next_command(self, timeout: float | None) -> UserCommand | None:
        with contextlib.suppress(TimeoutError):
            return await asyncio.wait_for(self._commands.get(), timeout)
        return None

    async def _handle(self, command: UserCommand) -> None:
        match command:
            case UserCommand.REOPEN_PAGE:
                await self._open_reservation_page()
            case UserCommand.CONFIRM_LOGIN if self.state is State.LOGIN_REQUIRED:
                self._enter_manual_selection()
            case UserCommand.SELECTION_DONE if self._machine.can_advance(State.USER_CONFIRMATION):
                self._machine.advance(State.USER_CONFIRMATION, "사용자가 선택을 마쳤습니다.")
                self._guide("예약 내용과 금액을 확인하고 브라우저에서 직접 결제해 주세요.")
            case UserCommand.BACK_TO_SELECTION if self.state is State.USER_CONFIRMATION:
                self._machine.transition(State.USER_SELECTION, "사용자가 다시 선택합니다.")
                self._guide("브라우저에서 다시 선택해 주세요.")
            case UserCommand.MARK_COMPLETED if self._machine.can_advance(State.COMPLETED):
                self._machine.advance(State.COMPLETED, "사용자가 예약 완료로 기록했습니다.")
            case UserCommand.MARK_FAILED:
                self._machine.transition(State.FAILED, "사용자가 예약 실패로 기록했습니다.")
            case UserCommand.RESUME_OBSERVING:
                pass  # 기다리던 루프를 깨우는 신호다.
            case _:
                logger.info("[%s] 지금 쓸 수 없는 명령입니다: %s", self.plan.title, command)

    # 화면 해석 결과 반영 ----------------------------------------------------

    def _check_layout(self, assessment: PageAssessment) -> None:
        if assessment.kind is not PageKind.UNKNOWN or not self._adapter.strict_layout:
            self._unknown_since = None
            return
        now = self._clock.now()
        self._unknown_since = self._unknown_since or now
        if (now - self._unknown_since).total_seconds() >= self._config.unknown_grace:
            raise LayoutChangedError(
                "화면 구조가 바뀌어 알고 있는 요소를 찾지 못했습니다. 브라우저에서 직접 진행해 주세요."
            )

    def _apply(self, page: PageAssessment) -> None:
        if page.used_fallback:
            logger.warning("[%s] 화면 구조가 달라져 대체 방법으로 읽었습니다.", self.plan.title)
        match page.kind:
            case PageKind.LOGIN:
                if self._go(State.LOGIN_REQUIRED, "로그인 화면이 나왔습니다."):
                    self._ask("로그인해 주세요", "브라우저에서 로그인하면 이어서 진행됩니다.")
            case PageKind.NOT_OPEN:
                self._guide("아직 예약이 열리지 않았습니다. 열리면 브라우저에서 직접 눌러 주세요.")
            case PageKind.OPEN:
                self._ask("예약 버튼이 열렸습니다", "브라우저에서 예약 버튼을 눌러 주세요.")
            case PageKind.QUEUE:
                self._go(State.QUEUE_WAITING, "대기열에 들어갔습니다.")
                self._guide("대기 중입니다. 새로고침하지 말고 기다려 주세요.")
                if page.queue_position is not None:
                    self._bus.publish(
                        QueueProgress(self.plan.id, page.queue_position, page.queue_total)
                    )
            case PageKind.AUTH:
                if self._go(State.AUTH_REQUIRED, "보안 인증 화면이 나왔습니다."):
                    self._ask(
                        "보안 인증이 필요합니다", "브라우저에서 보안문자를 직접 입력해 주세요."
                    )
            case PageKind.SEAT_MAP:
                self._apply_seat_map(page)
            case PageKind.SLOT_LIST:
                self._apply_slots(page)
            case PageKind.CHECKOUT:
                if self._go(State.USER_CONFIRMATION, "결제 전 확인 화면입니다."):
                    self._ask(
                        "예약 내용을 확인해 주세요", "금액과 일정을 확인하고 직접 결제해 주세요."
                    )
            case PageKind.COMPLETED:
                self._go(State.COMPLETED, "예약 완료 화면이 나왔습니다.")
            case PageKind.EXPIRED:
                self._go(State.USER_SELECTION, "선점 시간이 지났습니다.")
                self._problem("선점 시간이 지났습니다", "브라우저에서 다시 선택해 주세요.")
            case PageKind.SOLD_OUT:
                self._problem("매진됐습니다", "선택할 수 있는 좌석이나 시간이 없습니다.")
            case PageKind.ERROR:
                self._problem(
                    "사이트 오류 화면입니다", "잠시 뒤 브라우저에서 직접 새로고침해 주세요."
                )
            case PageKind.CLOSED:
                self._problem("예약 탭이 닫혔습니다", "'페이지 다시 열기'를 누르면 다시 엽니다.")
            case PageKind.BLOCKED:
                raise AccessRestrictedError(
                    f"사이트가 접근을 제한했습니다({page.detail}). 앱의 동작을 멈췄습니다."
                )
            case PageKind.UNKNOWN:
                self._guide("화면을 판단하지 못했습니다. 단계는 앱의 버튼으로 기록할 수 있습니다.")

    def _apply_seat_map(self, page: PageAssessment) -> None:
        if page.selected_count:
            self._go(State.USER_SELECTION, "좌석을 고르고 있습니다.")
            self._guide(
                f"좌석 {page.selected_count}개를 골랐습니다. 브라우저에서 선택을 마쳐 주세요."
            )
        elif self.state is not State.USER_SELECTION and self._go(
            State.SEAT_MAP_READY, "좌석 배치도가 나왔습니다."
        ):
            self._ask("좌석을 골라 주세요", "추천 좌석을 참고해 브라우저에서 직접 선택해 주세요.")

    def _apply_slots(self, page: PageAssessment) -> None:
        entered = self._go(State.USER_SELECTION, "예약할 시간을 고를 수 있습니다.")
        if self._config.read_slots:
            self._bus.publish(SlotsUpdated(self.plan.id, page.slots))
            if page.slots and not any(slot.status.bookable for slot in page.slots):
                self._problem("매진됐습니다", "이 날짜에는 선택할 수 있는 시간이 없습니다.")
                return
        if entered:
            self._ask("시간을 골라 주세요", "브라우저에서 원하는 시간을 직접 선택해 주세요.")

    def _go(self, target: State, reason: str) -> bool:
        """화면에서 본 단계로 옮긴다. 이미 그 단계이거나 옮길 수 없으면 False."""
        if target is self.state:
            return False
        if not self._machine.can_advance(target):
            logger.info("[%s] %s에서 %s 화면은 무시합니다.", self.plan.title, self.state, target)
            return False
        return self._machine.advance(target, reason)

    # 알림 -----------------------------------------------------------------

    def _on_transition(self, transition: Transition) -> None:
        self._bus.publish(StateChanged(self.plan.id, transition))

    def _guide(self, message: str) -> None:
        self._bus.publish(GuidanceChanged(self.plan.id, self.state, message))

    def _ask(self, title: str, message: str) -> None:
        self._guide(message)
        self._alert(AlertKind.ACTION, title, message)

    def _problem(self, title: str, message: str) -> None:
        self._guide(message)
        self._alert(AlertKind.PROBLEM, title, message)

    def _alert(self, kind: AlertKind, title: str, message: str) -> None:
        preferences = self.plan.notification_preferences
        self._bus.publish(
            AlertRaised(
                self.plan.id,
                kind,
                f"{title} · {self.plan.title}",
                message,
                desktop=preferences.desktop and self._config.alerts,
                sound=preferences.sound and self._config.alerts,
            )
        )

    def _alert_before_open(self, lead: int) -> None:
        opening = self.plan.opening_datetime.astimezone(self._clock.now().tzinfo)
        self._alert(
            AlertKind.BEFORE_OPEN,
            f"오픈 {format_lead(lead)} 전",
            f"{opening:%m월 %d일 %H:%M}에 예약이 열립니다.",
        )

    def _set_observing(self, active: bool) -> None:
        if active == self._observing:
            return
        self._observing = active
        self._bus.publish(ObservationChanged(self.plan.id, active))
        # 직접 제어 중에는 명령을 기다리며 멈춰 있으므로 깨워서 화면 읽기를 다시 시작한다.
        if active:
            self._commands.put_nowait(UserCommand.RESUME_OBSERVING)
        self._guide("화면 읽기를 다시 시작합니다." if active else "직접 제어 중입니다.")

    def _on_browser_lost(self) -> None:
        if self._config.use_system_browser or self.state.terminal:
            return
        if self.state in _OPENED_STATES and self._opened:
            self._problem("브라우저가 닫혔습니다", "'페이지 다시 열기'를 누르면 다시 엽니다.")
        elif self._login_confirmed.is_set() or self.state is State.LOGIN_REQUIRED:
            self._problem(
                "브라우저가 닫혔습니다",
                "오픈 시각에 다시 엽니다. 로그인이 풀렸을 수 있으니 확인해 주세요.",
            )

    # 마무리 ---------------------------------------------------------------

    def _fail(self, reason: str) -> None:
        if self.state.terminal:
            return
        self._machine.transition(State.FAILED, reason)
        self._problem("예약 진행을 멈췄습니다", reason)

    def _history_entry(self, started_at: dt.datetime) -> HistoryEntry:
        steps = self._machine.history
        return HistoryEntry(
            plan_id=self.plan.id,
            provider=self.plan.provider,
            title=self.plan.title,
            reservation_date=self.plan.reservation_date,
            party_size=self.plan.party_size,
            final_state=self.state,
            reason=steps[-1].reason if steps else "",
            started_at=started_at,
            finished_at=self._clock.now(),
            steps=[
                HistoryStep(
                    at=step.at,
                    from_state=step.source,
                    to_state=step.target,
                    reason=f"{step.reason} (추정)" if step.inferred else step.reason,
                )
                for step in steps
            ],
        )
