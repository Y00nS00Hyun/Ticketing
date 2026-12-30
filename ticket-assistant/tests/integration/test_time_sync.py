"""가짜 표준 시각 서버로 PC 시계 오차 계산을 확인한다. 외부에는 접속하지 않는다."""

import socket
import struct
import threading
import time

import pytest

from ticket_assistant.services.clock import (
    NTP_EPOCH_OFFSET,
    SntpError,
    SyncLevel,
    TimeSyncService,
    query_sntp,
)


class FakeTimeServer:
    def __init__(self, ahead=0.0, *, stratum=2, echo=True, silent=False):
        self.ahead, self.stratum, self.echo, self.silent = ahead, stratum, echo, silent
        self.requests = []
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.socket.bind(("127.0.0.1", 0))
        self.address = ("127.0.0.1", self.socket.getsockname()[1])
        self.thread = threading.Thread(target=self.serve, daemon=True)

    def serve(self):
        while True:
            try:
                data, client = self.socket.recvfrom(512)
            except OSError:
                return
            self.requests.append(data)
            if self.silent:
                continue
            now = time.time() + self.ahead + NTP_EPOCH_OFFSET
            stamp = struct.pack("!II", int(now), int(now % 1 * 2**32))
            origin = data[40:48] if self.echo else bytes(8)
            head = bytes([0x24, self.stratum]) + bytes(22)
            self.socket.sendto(head + origin + stamp + stamp, client)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.socket.close()


@pytest.mark.parametrize(
    ("ahead", "level", "word"),
    [
        (0.0, SyncLevel.GOOD, "맞습니다"),
        (1.0, SyncLevel.WARNING, "느립니다"),
        (-5.0, SyncLevel.BAD, "빠릅니다"),
    ],
)
async def test_offset_is_measured_and_explained(ahead, level, word):
    with FakeTimeServer(ahead) as server:
        status = await TimeSyncService([server.address]).measure()
    assert status.offset_seconds == pytest.approx(ahead, abs=0.05)
    assert status.level is level
    assert word in status.message


async def test_next_server_is_used_when_the_first_is_silent():
    with FakeTimeServer(silent=True) as dead, FakeTimeServer(1.0) as alive:
        status = await TimeSyncService([dead.address, alive.address], timeout=0.2).measure()
    assert status.offset_seconds == pytest.approx(1.0, abs=0.05)


async def test_no_answer_means_unknown_not_an_error():
    with FakeTimeServer(silent=True) as dead:
        status = await TimeSyncService([dead.address], timeout=0.2).measure()
    assert status.level is SyncLevel.UNKNOWN
    assert "그대로 씁니다" in status.message


@pytest.mark.parametrize("options", [{"stratum": 0}, {"echo": False}])
def test_invalid_answers_are_rejected(options):
    with FakeTimeServer(**options) as server, pytest.raises(SntpError):
        query_sntp(*server.address, timeout=0.5)


def test_request_does_not_reveal_the_pc_clock():
    with FakeTimeServer() as server:
        query_sntp(*server.address, timeout=0.5)
        query_sntp(*server.address, timeout=0.5)
    first, second = server.requests
    assert first[:40] == second[:40] == b"\x23" + bytes(39)
    assert first[40:] != second[40:]
