"""모의 서버가 재현할 상황."""

from __future__ import annotations

import datetime as dt
import threading
from dataclasses import dataclass, field
from typing import Literal

SeatMapKind = Literal["dom", "svg", "canvas"]
Layout = Literal["v1", "v2", "broken"]
"""v2는 시험용 속성이 사라진 개편 화면, broken은 알아볼 수 있는 표시가 모두 사라진 화면."""
FaultKind = Literal[
    "error500",
    "error503",
    "blocked403",
    "limited429",
    "blocked451",
    "moved302",
    "login_page",
    "garbled",
    "reset",
    "delay",
]
"""login_page와 garbled는 정상 응답처럼 200으로 답하지만 내용이 로그인 화면이거나 점검 안내다."""


@dataclass(slots=True)
class Scenario:
    opens_in: float = 0.0
    """서버를 켠 뒤 몇 초 후에 예약이 열리는지."""
    require_login: bool = True
    popup: bool = True
    queue_ahead: int = 0
    queue_rate: float = 40.0
    """대기열에서 1초에 입장하는 인원."""
    captcha: bool = False
    seat_map: SeatMapKind = "dom"
    layout: Layout = "v1"
    session_ttl: float = 1800.0
    hold_ttl: float = 300.0
    latency: float = 0.0
    rivals_per_second: float = 0.0
    """1초에 다른 사용자가 예약하는 좌석이나 회차 수."""
    confirm_dialog: bool = False
    """좌석을 확정할 때 사이트가 확인창을 띄우는지."""
    first_date: dt.date | None = None
    """회차를 고르는 사이트가 예약을 받는 첫 날짜."""
    days: int = 3
    """첫 날짜부터 며칠을 받는지."""
    sold_out_from: dt.time | None = None
    """이 시각부터의 회차를 다른 사용자들이 이미 예약해 두었다."""
    cancel_every: float = 0.0
    """매진된 회차가 몇 초마다 하나씩 풀리는지. 회차를 처음 보여 준 때부터 세고, 테마와 날짜마다
    늦은 회차부터 풀린다."""
    seed: int = 7


@dataclass(slots=True)
class Fault:
    """조건에 맞는 요청을 times번만큼 실패시킨다."""

    kind: FaultKind
    path: str = "/"
    times: int = 1
    seconds: float = 0.0
    retry_after: str = ""
    """응답에 붙일 Retry-After 값."""


@dataclass
class FaultPlan:
    _faults: list[Fault] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def add(self, fault: Fault) -> None:
        with self._lock:
            self._faults.append(fault)

    def clear(self) -> None:
        with self._lock:
            self._faults.clear()

    def take(self, path: str) -> Fault | None:
        with self._lock:
            for fault in self._faults:
                if fault.times > 0 and path.startswith(fault.path):
                    fault.times -= 1
                    return fault
        return None
