"""모의 서버의 종류."""

from __future__ import annotations

from mock_server.clock import ServerClock
from mock_server.concert import ConcertApp
from mock_server.flow import ReservationApp
from mock_server.scenario import Scenario
from mock_server.slots import BookingApp, EscapeRoomApp
from mock_server.web import MockServer

APPS: dict[str, type[ReservationApp]] = {
    "concert": ConcertApp,
    "escape": EscapeRoomApp,
    "booking": BookingApp,
}
DEFAULT_PORTS = {"concert": 8101, "escape": 8102, "booking": 8103}


def create_server(
    name: str, scenario: Scenario | None = None, port: int = 0, clock: ServerClock | None = None
) -> MockServer:
    return MockServer(APPS[name](scenario or Scenario(), clock), port)
