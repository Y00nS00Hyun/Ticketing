"""서버 시각. 시험에서는 손으로 앞당길 수 있다."""

from __future__ import annotations

import time
from typing import Protocol


class ServerClock(Protocol):
    def now(self) -> float: ...


class RealClock:
    def now(self) -> float:
        return time.monotonic()


class ManualClock:
    def __init__(self, start: float = 1000.0) -> None:
        self._now = start

    def now(self) -> float:
        return self._now

    def advance(self, seconds: float) -> None:
        self._now += seconds
