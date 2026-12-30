"""예약 과정의 상태와 허용된 전이."""

from __future__ import annotations

import datetime as dt
import logging
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

from ticket_assistant.core.errors import InvalidTransitionError

logger = logging.getLogger(__name__)


class State(StrEnum):
    IDLE = "IDLE"
    INITIALIZING = "INITIALIZING"
    LOGIN_REQUIRED = "LOGIN_REQUIRED"
    WAITING_FOR_OPEN = "WAITING_FOR_OPEN"
    QUEUE_WAITING = "QUEUE_WAITING"
    AUTH_REQUIRED = "AUTH_REQUIRED"
    SEAT_MAP_READY = "SEAT_MAP_READY"
    USER_SELECTION = "USER_SELECTION"
    USER_CONFIRMATION = "USER_CONFIRMATION"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    STOPPED = "STOPPED"

    @property
    def label(self) -> str:
        return _LABELS[self]

    @property
    def terminal(self) -> bool:
        return self in (State.COMPLETED, State.FAILED, State.STOPPED)


_LABELS = {
    State.IDLE: "대기 전",
    State.INITIALIZING: "준비 중",
    State.LOGIN_REQUIRED: "로그인 필요",
    State.WAITING_FOR_OPEN: "오픈 대기",
    State.QUEUE_WAITING: "대기열",
    State.AUTH_REQUIRED: "보안 인증 필요",
    State.SEAT_MAP_READY: "좌석 배치도 표시됨",
    State.USER_SELECTION: "좌석·시간 선택",
    State.USER_CONFIRMATION: "결제·최종 확인",
    State.COMPLETED: "예약 완료",
    State.FAILED: "실패",
    State.STOPPED: "중단됨",
}

_ENDINGS = frozenset({State.FAILED, State.STOPPED})
# 오픈 뒤에는 사용자가 뒤로 가기나 새로고침으로 이 단계들 사이를 오갈 수 있다.
_BROWSING = frozenset(
    {
        State.LOGIN_REQUIRED,
        State.QUEUE_WAITING,
        State.AUTH_REQUIRED,
        State.SEAT_MAP_READY,
        State.USER_SELECTION,
    }
)

# COMPLETED에는 사용자의 최종 확인 단계를 거쳐야만 도달할 수 있다.
TRANSITIONS: dict[State, frozenset[State]] = {
    State.IDLE: frozenset({State.INITIALIZING}),
    State.INITIALIZING: frozenset({State.WAITING_FOR_OPEN}) | _ENDINGS,
    State.WAITING_FOR_OPEN: _BROWSING | _ENDINGS,
    State.LOGIN_REQUIRED: (_BROWSING - {State.LOGIN_REQUIRED})
    | {State.WAITING_FOR_OPEN}
    | _ENDINGS,
    State.QUEUE_WAITING: (_BROWSING - {State.QUEUE_WAITING}) | _ENDINGS,
    State.AUTH_REQUIRED: (_BROWSING - {State.AUTH_REQUIRED}) | _ENDINGS,
    State.SEAT_MAP_READY: (_BROWSING - {State.SEAT_MAP_READY}) | _ENDINGS,
    State.USER_SELECTION: (_BROWSING - {State.USER_SELECTION})
    | {State.USER_CONFIRMATION}
    | _ENDINGS,
    State.USER_CONFIRMATION: _BROWSING | {State.COMPLETED} | _ENDINGS,
    State.COMPLETED: frozenset({State.IDLE}),
    State.FAILED: frozenset({State.IDLE}),
    State.STOPPED: frozenset({State.IDLE}),
}


@dataclass(frozen=True, slots=True)
class Transition:
    source: State
    target: State
    reason: str
    at: dt.datetime
    inferred: bool = False
    """화면을 확인하는 사이에 지나간 단계를 이어 붙인 기록이면 True."""


class StateMachine:
    def __init__(
        self,
        now: Callable[[], dt.datetime],
        on_transition: Callable[[Transition], None] | None = None,
        name: str = "",
    ) -> None:
        self._now = now
        self._on_transition = on_transition
        self._name = name
        self._state = State.IDLE
        self._history: list[Transition] = []

    @property
    def state(self) -> State:
        return self._state

    @property
    def history(self) -> tuple[Transition, ...]:
        return tuple(self._history)

    def can(self, target: State) -> bool:
        return target in TRANSITIONS[self._state]

    def transition(self, target: State, reason: str = "", *, inferred: bool = False) -> Transition:
        if not self.can(target):
            message = f"{self._state} 상태에서 {target} 상태로 바꿀 수 없습니다."
            logger.warning("[%s] 잘못된 전이를 막았습니다: %s", self._name, message)
            raise InvalidTransitionError(message)
        record = Transition(self._state, target, reason, self._now(), inferred)
        self._state = target
        self._history.append(record)
        logger.info(
            "[%s] %s -> %s%s%s",
            self._name,
            record.source,
            record.target,
            " (추정)" if inferred else "",
            f": {reason}" if reason else "",
        )
        if self._on_transition:
            self._on_transition(record)
        return record

    def can_advance(self, target: State) -> bool:
        return self.can(target) or self._bridge(target) is not None

    def advance(self, target: State, reason: str = "") -> bool:
        """화면에서 관찰했거나 사용자가 알려 준 상태로 옮긴다. 이미 그 상태면 False.

        확인 주기 사이에 선택·최종 확인 단계가 지나갔으면 그 단계를 '추정'으로 기록해 잇는다.
        """
        if target is self._state:
            return False
        for step in self._bridge(target) or ():
            self.transition(step, "화면 확인 사이에 지나간 단계", inferred=True)
        self.transition(target, reason)
        return True

    def _bridge(self, target: State) -> tuple[State, ...] | None:
        """바로 갈 수 없는 최종 확인·완료 단계로 이어 주는 중간 단계. 이을 수 없으면 None."""
        if self.can(target):
            return ()
        if self._state not in _BROWSING | {State.WAITING_FOR_OPEN}:
            return None
        selection = () if self._state is State.USER_SELECTION else (State.USER_SELECTION,)
        if target is State.USER_CONFIRMATION:
            return selection
        if target is State.COMPLETED:
            return (*selection, State.USER_CONFIRMATION)
        return None

    def reset(self) -> None:
        """끝난 세션을 다시 시작할 수 있게 한다."""
        self.transition(State.IDLE, "다시 시작 준비")
