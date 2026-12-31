"""조회에 쓰는 HTTP 요청. 이 PC 안의 서버에만 접속한다."""

import datetime as dt
import socket
import threading
import time
from contextlib import closing
from types import SimpleNamespace

import pytest

from mock_server.catalog import create_server
from mock_server.scenario import Fault, Scenario
from ticket_assistant.core import http_client
from ticket_assistant.core.errors import PolicyViolationError
from ticket_assistant.core.http_client import USER_AGENT, HttpError, HttpResponse, get

HEAD = b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n"


@pytest.fixture
def escape():
    with create_server("escape", Scenario()) as server:
        yield server


@pytest.fixture
def raw_server():
    """정해 둔 바이트를 나눠 보내는 서버. (서버를 여는 함수)"""
    listeners, requests = [], []

    def start(*parts: bytes, pause: float = 0.0) -> tuple[str, list[bytes]]:
        listener = socket.create_server(("127.0.0.1", 0))
        listeners.append(listener)

        def serve() -> None:
            try:
                connection, _ = listener.accept()
            except OSError:
                return
            with connection:
                requests.append(connection.recv(65536))
                try:
                    for part in parts:
                        connection.sendall(part)
                        time.sleep(pause)
                except OSError:
                    return

        threading.Thread(target=serve, daemon=True).start()
        return f"http://127.0.0.1:{listener.getsockname()[1]}/", requests

    yield start
    for listener in listeners:
        listener.close()


def test_answer_is_read_and_the_app_names_itself(raw_server):
    url, requests = raw_server(HEAD + b"Set-Cookie: a=1\r\nContent-Length: 2\r\n\r\nok")
    answer = get(url + "x?a=1&b=2")
    assert (answer.status, answer.body) == (200, b"ok")
    assert requests[0].startswith(b"GET /x?a=1&b=2 HTTP/1.1\r\n")
    assert f"User-Agent: {USER_AGENT}\r\n".encode() in requests[0]
    assert b"cookie" not in requests[0].lower()


def test_redirect_is_reported_and_not_followed(escape):
    escape.app.faults.add(Fault("moved302", "/api/products"))
    answer = get(f"{escape.base_url}/api/products")
    assert (answer.status, answer.headers["location"]) == (302, "/login")
    assert escape.hits("/login") == 0


@pytest.mark.parametrize("url", ["http://example.com/", "http://192.168.0.10/", "ftp://127.0.0.1/"])
def test_unencrypted_addresses_outside_this_pc_are_refused(url):
    with pytest.raises(PolicyViolationError, match="https"):
        get(url)


def test_closed_port_and_broken_answers_are_failures(escape, raw_server):
    with closing(socket.create_server(("127.0.0.1", 0))) as listener:
        port = listener.getsockname()[1]
    with pytest.raises(HttpError, match="연결하지 못했습니다"):
        get(f"http://127.0.0.1:{port}/")
    escape.app.faults.add(Fault("reset", "/"))
    with pytest.raises(HttpError, match="끊겼습니다"):
        get(f"{escape.base_url}/")
    url, _ = raw_server(b"not http at all\r\n\r\n")
    with pytest.raises(HttpError, match="끊겼습니다"):
        get(url)
    url, _ = raw_server(HEAD + b"Content-Length: 100\r\n\r\nshort")
    with pytest.raises(HttpError, match="끊겼습니다"):
        get(url)


def test_silent_server_does_not_hold_the_app(raw_server):
    url, _ = raw_server(b"", pause=5)
    started = time.monotonic()
    with pytest.raises(HttpError, match="제때"):
        get(url, timeout=0.3)
    assert time.monotonic() - started < 3


@pytest.mark.parametrize("head", [HEAD, HEAD + b"\r\n"], ids=["머리말", "내용"])
def test_server_that_drips_forever_is_cut_off(raw_server, head):
    """조금씩 계속 보내면 읽을 때마다 거는 제한에는 걸리지 않는다."""
    url, _ = raw_server(head, *[b"X-A: b\r\n"] * 100, pause=0.1)
    started = time.monotonic()
    with pytest.raises(HttpError, match="제때"):
        get(url, timeout=1, total=1)
    assert time.monotonic() - started < 5


def test_answer_from_before_the_pc_slept_is_refused(escape, monkeypatch):
    """절전에서 깨어나면 제한 시간을 재는 타이머보다 응답을 먼저 읽을 수 있다."""
    moments = iter((0.0, 3600.0))
    monkeypatch.setattr(http_client, "time", SimpleNamespace(monotonic=lambda: next(moments)))
    with pytest.raises(HttpError, match="제때"):
        get(escape.base_url + "/api/products")


def test_huge_answer_is_refused(raw_server):
    url, _ = raw_server(HEAD + b"\r\n" + b"x" * 5000)
    with pytest.raises(HttpError, match="너무 깁니다"):
        get(url, limit=4999)


@pytest.mark.parametrize(
    ("headers", "seconds"),
    [
        ({"retry-after": "120"}, 120),
        ({"retry-after": " 0 "}, 0),
        ({"retry-after": "9" * 400}, dt.timedelta(days=30).total_seconds()),
        (
            {
                "retry-after": "Wed, 20 Jan 2027 03:10:00 GMT",
                "date": "Wed, 20 Jan 2027 03:00:00 GMT",
            },
            600,
        ),
        (
            {
                "retry-after": "Wed, 20 Jan 2027 02:00:00 GMT",
                "date": "Wed, 20 Jan 2027 03:00:00 GMT",
            },
            0,
        ),
        ({"retry-after": "Wed, 20 Jan 2027 03:10:00 GMT"}, None),
        ({"retry-after": "soon"}, None),
        ({"retry-after": "-5"}, None),
        ({}, None),
    ],
)
def test_requested_waiting_time(headers, seconds):
    assert HttpResponse(429, headers).retry_after == seconds
