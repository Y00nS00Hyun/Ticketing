"""엔진이 바깥(GUI, 저장소)에 알리는 사건."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from ticket_assistant.core.state_machine import State, Transition
from ticket_assistant.models import AlertMessage, ChannelId, HistoryEntry, SlotAvailability

logger = logging.getLogger(__name__)


class Event:
    """모든 사건의 부모."""


@dataclass(frozen=True, slots=True)
class StateChanged(Event):
    plan_id: str
    transition: Transition


class AlertKind(StrEnum):
    BEFORE_OPEN = "before_open"
    OPENED = "opened"
    ACTION = "action"
    PROBLEM = "problem"
    AVAILABLE = "available"
    """감시하던 회차를 예약할 수 있게 됐다."""


@dataclass(frozen=True, slots=True)
class AlertRaised(Event):
    plan_id: str
    kind: AlertKind
    title: str
    message: str
    desktop: bool = True
    sound: bool = True


@dataclass(frozen=True, slots=True)
class QueueProgress(Event):
    plan_id: str
    position: int
    total: int | None = None


@dataclass(frozen=True, slots=True)
class GuidanceChanged(Event):
    """지금 사용자가 할 일."""

    plan_id: str
    state: State
    message: str


@dataclass(frozen=True, slots=True)
class SlotsUpdated(Event):
    plan_id: str
    slots: tuple[SlotAvailability, ...]


@dataclass(frozen=True, slots=True)
class ObservationChanged(Event):
    """화면 읽기가 켜져 있는지, 사용자가 직접 제어 중인지."""

    plan_id: str
    active: bool


@dataclass(frozen=True, slots=True)
class SessionFinished(Event):
    plan_id: str
    entry: HistoryEntry
    replaced: bool = False
    """멈추자마자 다시 시작해서 같은 예약의 새 세션이 이미 돌고 있으면 True."""


@dataclass(frozen=True, slots=True)
class WatchChanged(Event):
    """감시 작업이나 그 회차의 상태가 바뀌었다. 화면은 다시 읽는다."""

    task_id: str


@dataclass(frozen=True, slots=True)
class LocalAlert(Event):
    """이 PC에서 보여 주거나 소리 낼 알림. 화면은 해낸 결과를 돌려준다."""

    channel: ChannelId
    message: AlertMessage


@dataclass(frozen=True, slots=True)
class TabInfo:
    plan_id: str
    title: str
    url: str
    popup: bool
    active: bool


@dataclass(frozen=True, slots=True)
class BrowserStatusChanged(Event):
    running: bool
    message: str = ""
    tabs: tuple[TabInfo, ...] = field(default_factory=tuple)


@dataclass(frozen=True, slots=True)
class FileDownloaded(Event):
    """사용자가 앱이 연 브라우저에서 파일을 받았다."""

    name: str
    path: Path | None
    """저장한 곳. 저장하지 못했으면 None."""


class EventBus:
    """같은 스레드에서 바로 전달하는 단순한 발행·구독."""

    def __init__(self) -> None:
        self._subscribers: list[tuple[type[Event], Callable[[Any], None]]] = []

    def subscribe[E: Event](
        self, event_type: type[E], callback: Callable[[E], None]
    ) -> Callable[[], None]:
        entry = (event_type, callback)
        self._subscribers.append(entry)

        def unsubscribe() -> None:
            if entry in self._subscribers:
                self._subscribers.remove(entry)

        return unsubscribe

    def publish(self, event: Event) -> None:
        for event_type, callback in tuple(self._subscribers):
            if isinstance(event, event_type):
                try:
                    callback(event)
                except Exception:
                    # 화면이나 기록의 오류가 진행 중인 예약을 멈추면 안 된다.
                    logger.exception("사건 처리 중 오류: %s", type(event).__name__)
