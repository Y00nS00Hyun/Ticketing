"""현재 시각과 PC 시계의 오차 확인."""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import secrets
import socket
import struct
import time
from collections.abc import Coroutine, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol

from ticket_assistant.models import KST

logger = logging.getLogger(__name__)

NTP_EPOCH_OFFSET = 2_208_988_800
DEFAULT_SERVERS = ("time.windows.com", "time.google.com", "kr.pool.ntp.org")


class Clock(Protocol):
    def now(self) -> dt.datetime: ...

    async def sleep(self, seconds: float) -> None: ...


async def nap(clock: Clock, seconds: float, interrupt: Coroutine[Any, Any, object]) -> bool:
    """정한 시간만큼 기다린다. interrupt가 먼저 끝나면 곧바로 깨어나 False."""
    sleeper = asyncio.ensure_future(clock.sleep(seconds))
    waiter = asyncio.ensure_future(interrupt)
    try:
        await asyncio.wait({sleeper, waiter}, return_when=asyncio.FIRST_COMPLETED)
        return not waiter.done()
    finally:
        sleeper.cancel()
        waiter.cancel()


class SystemClock:
    """PC 시계에 측정한 오차를 더한 시각. 시스템 시계 자체는 바꾸지 않는다."""

    def __init__(self) -> None:
        self.offset_seconds = 0.0

    def now(self) -> dt.datetime:
        return dt.datetime.now(KST) + dt.timedelta(seconds=self.offset_seconds)

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(max(0.0, seconds))


class ClockWatch:
    """PC 시계가 갑자기 바뀌었는지 본다. 바뀌면 전에 잰 오차가 맞지 않는다.

    사용자나 Windows가 시계를 맞출 때, 그리고 절전에서 깨어날 때 몇 초에서 몇십 초까지 바뀐다.
    perf_counter는 깨어 있는 동안에는 정확하지만, 깨어날 때 함께 어긋나서 시각으로 쓸 수는 없다.
    """

    def __init__(self) -> None:
        self._gap = time.time() - time.perf_counter()

    def moved(self) -> bool:
        """지난번에 물은 뒤로 바뀌었는지. 한 번 알린 변화는 다시 알리지 않는다."""
        gap = time.time() - time.perf_counter()
        if abs(gap - self._gap) < 0.5:
            return False
        self._gap = gap
        return True


class SyncLevel(StrEnum):
    GOOD = "good"
    WARNING = "warning"
    BAD = "bad"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class TimeSyncStatus:
    level: SyncLevel
    offset_seconds: float | None = None
    """양수면 PC 시계가 표준 시각보다 느리다."""
    kept: bool = False
    """이번에는 재지 못해 전에 잰 오차를 이어서 쓰는지"""

    @property
    def message(self) -> str:
        if self.offset_seconds is None:
            instead = "전에 잰 오차를 이어서" if self.kept else "PC 시계를 그대로"
            return f"표준 시각 서버에 연결하지 못해 {instead} 씁니다."
        gap = abs(self.offset_seconds)
        if gap < 0.05:
            return "PC 시계가 표준 시각과 맞습니다."
        side = "느립니다" if self.offset_seconds > 0 else "빠릅니다"
        return f"PC 시계가 표준 시각보다 {gap:.2f}초 {side}."


class SntpError(OSError):
    """표준 시각 서버의 응답을 쓸 수 없다."""


def _to_unix(seconds: int, fraction: int) -> float:
    return seconds - NTP_EPOCH_OFFSET + fraction / 2**32


def query_sntp(host: str, port: int = 123, timeout: float = 1.5) -> tuple[float, float]:
    """(오차, 왕복 시간)을 초로 돌려준다. RFC 4330의 계산식을 따른다."""
    # 요청 식별용 임의 값. 서버가 그대로 돌려주므로 PC 시각을 내보내지 않고 응답을 검증할 수 있다.
    nonce = secrets.token_bytes(8)
    packet = b"\x23" + bytes(39) + nonce
    family, kind, proto, _, address = socket.getaddrinfo(host, port, type=socket.SOCK_DGRAM)[0]
    with socket.socket(family, kind, proto) as sock:
        sock.settimeout(timeout)
        sent = time.time()
        started = time.perf_counter()
        sock.sendto(packet, address)
        data, _ = sock.recvfrom(512)
        elapsed = time.perf_counter() - started
    if len(data) < 48:
        raise SntpError("응답이 너무 짧습니다.")
    mode, stratum = data[0] & 0x07, data[1]
    if mode != 4 or not 1 <= stratum <= 15 or data[24:32] != nonce:
        raise SntpError("올바른 시각 응답이 아닙니다.")
    receive = _to_unix(*struct.unpack("!II", data[32:40]))
    transmit = _to_unix(*struct.unpack("!II", data[40:48]))
    received = sent + elapsed
    offset = ((receive - sent) + (transmit - received)) / 2
    return offset, max(0.0, elapsed - (transmit - receive))


class TimeSyncService:
    def __init__(
        self,
        servers: Sequence[str | tuple[str, int]] = DEFAULT_SERVERS,
        timeout: float = 1.5,
        samples: int = 3,
    ) -> None:
        self._servers = [(s, 123) if isinstance(s, str) else s for s in servers]
        self._timeout = timeout
        self._samples = samples

    async def measure(self) -> TimeSyncStatus:
        return await asyncio.to_thread(self.measure_blocking)

    def measure_blocking(self) -> TimeSyncStatus:
        for host, port in self._servers:
            results = []
            for _ in range(self._samples):
                try:
                    results.append(query_sntp(host, port, self._timeout))
                except OSError as error:
                    logger.info("시각 서버 %s 확인 실패: %s", host, error)
                    break
            if results:
                # 왕복 시간이 가장 짧은 표본이 가장 정확하다.
                offset, round_trip = min(results, key=lambda item: item[1])
                gap = abs(offset)
                level = (
                    SyncLevel.GOOD if gap < 0.5 else SyncLevel.WARNING if gap < 2 else SyncLevel.BAD
                )
                status = TimeSyncStatus(level, offset)
                logger.info("%s (%s, 왕복 %.0fms)", status.message, host, round_trip * 1000)
                return status
        return TimeSyncStatus(SyncLevel.UNKNOWN)
