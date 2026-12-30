"""표준 라이브러리만 쓰는 작은 HTTP 서버. 루프백 주소에서만 연다."""

from __future__ import annotations

import json
import secrets
import socket
import struct
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from mock_server.clock import RealClock, ServerClock
from mock_server.scenario import FaultPlan, Scenario

_FAULT_RESPONSES = {
    "error500": (500, ""),
    "error503": (503, ""),
    "blocked403": (403, ""),
    "limited429": (429, ""),
    "blocked451": (451, ""),
    "moved302": (302, ""),
    "login_page": (200, '<main data-testid="page-login"><h1>로그인</h1></main>'),
    "garbled": (200, "<h1>점검 중입니다</h1>"),
}
IDENTITY_PATH = "/__mock__/identity"
IDENTITY_NAME = "ticket-assistant-mock"
SESSION_COOKIE = "mock_session"


@dataclass(slots=True)
class Request:
    method: str
    path: str
    query: dict[str, str]
    form: dict[str, str]
    session: Session


@dataclass(slots=True)
class Response:
    body: str = ""
    status: int = 200
    content_type: str = "text/html; charset=utf-8"
    headers: dict[str, str] = field(default_factory=dict)


@dataclass(slots=True)
class Session:
    """브라우저 하나의 접속 정보."""

    id: str
    user: str | None = None
    seen_at: float = 0.0
    expired: bool = False
    ticket: int | None = None
    passed_queue: bool = False
    passed_auth: bool = False
    auth_answer: str = ""


def redirect(location: str) -> Response:
    return Response(status=303, headers={"Location": location})


def as_json(data: Any, status: int = 200) -> Response:
    return Response(json.dumps(data, ensure_ascii=False), status, "application/json; charset=utf-8")


Handler = Callable[[Request], Response]


class MockApp:
    """경로별 처리 함수를 모아 둔 앱. 공연·방탈출·인원 예약이 이를 상속한다."""

    title = "모의 서버"

    def __init__(self, scenario: Scenario, clock: ServerClock | None = None) -> None:
        self.scenario = scenario
        self.clock = clock or RealClock()
        self.faults = FaultPlan()
        self.started_at = self.clock.now()
        self.lock = threading.RLock()
        self.sessions: dict[str, Session] = {}
        self.routes: dict[tuple[str, str], Handler] = {}

    @property
    def seconds_until_open(self) -> float:
        return self.started_at + self.scenario.opens_in - self.clock.now()

    @property
    def is_open(self) -> bool:
        return self.seconds_until_open <= 0

    def session_for(self, session_id: str | None) -> tuple[Session, bool]:
        """(세션, 새로 만들었는지). 오래 쓰지 않은 로그인은 풀린다."""
        now = self.clock.now()
        with self.lock:
            session = self.sessions.get(session_id or "")
            created = session is None
            if session is None:
                session = Session(secrets.token_urlsafe(16), seen_at=now)
                self.sessions[session.id] = session
            elif session.user and now - session.seen_at > self.scenario.session_ttl:
                session.user = None
                session.expired = True
            session.seen_at = now
            return session, created

    def expire_logins(self) -> None:
        """모든 로그인을 즉시 만료시킨다."""
        with self.lock:
            for session in self.sessions.values():
                if session.user:
                    session.user = None
                    session.expired = True

    def handle(self, request: Request) -> Response:
        handler = self.routes.get((request.method, request.path))
        if handler is None:
            return Response("<h1>없는 페이지입니다</h1>", 404)
        return handler(request)


@dataclass(frozen=True, slots=True)
class AccessRecord:
    method: str
    path: str
    status: int


class _HttpServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128
    # Windows에서는 이 값이 켜져 있으면 이미 쓰는 포트에도 겹쳐서 열린다.
    allow_reuse_address = False

    def handle_error(self, request, client_address) -> None:
        """브라우저가 먼저 연결을 끊은 경우이므로 추적을 출력하지 않는다."""


class MockServer:
    def __init__(self, app: MockApp, port: int = 0) -> None:
        self.app = app
        self.access_log: list[AccessRecord] = []
        self._http = _HttpServer(("127.0.0.1", port), self._handler_class())
        self._thread = threading.Thread(
            target=self._http.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self._http.server_port}"

    @property
    def cookie_name(self) -> str:
        """브라우저는 포트가 달라도 쿠키를 함께 쓰므로 서버마다 이름을 다르게 한다."""
        return f"{SESSION_COOKIE}_{self._http.server_port}"

    def start(self) -> MockServer:
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._thread.is_alive():
            self._http.shutdown()
            self._thread.join(5)
        self._http.server_close()

    def __enter__(self) -> MockServer:
        return self.start()

    def __exit__(self, *_: object) -> None:
        self.stop()

    def hits(self, path: str) -> int:
        return sum(record.path == path for record in self.access_log)

    def _handler_class(self) -> type[BaseHTTPRequestHandler]:
        server = self
        app = self.app

        class RequestHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_: object) -> None:
                """접속 기록은 access_log에 남긴다."""

            def do_GET(self) -> None:
                self._respond("GET")

            def do_POST(self) -> None:
                self._respond("POST")

            def _respond(self, method: str) -> None:
                parts = urlsplit(self.path)
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length).decode("utf-8", "replace") if length else ""
                if parts.path == "/favicon.ico":
                    return self._send(Response(status=204))
                if parts.path == IDENTITY_PATH:
                    return self._send(as_json({"name": IDENTITY_NAME, "app": app.title}))
                fault = app.faults.take(parts.path)
                if fault is not None and fault.kind == "reset":
                    server.access_log.append(AccessRecord(method, parts.path, 0))
                    return self._reset()
                delay = app.scenario.latency + (fault.seconds if fault else 0.0)
                if delay:
                    time.sleep(delay)
                if fault is not None and fault.kind != "delay":
                    status, body = _FAULT_RESPONSES[fault.kind]
                    body = body or f"<title>HTTP {status}</title><h1>HTTP {status}</h1>"
                    response = Response(body, status)
                    if status == 302:
                        response.headers["Location"] = "/login"
                    if fault.retry_after:
                        response.headers["Retry-After"] = fault.retry_after
                    server.access_log.append(AccessRecord(method, parts.path, status))
                    return self._send(response)
                cookies = SimpleCookie(self.headers.get("Cookie", ""))
                cookie = cookies.get(server.cookie_name)
                session, created = app.session_for(cookie.value if cookie else None)
                request = Request(
                    method,
                    parts.path,
                    dict(parse_qsl(parts.query)),
                    dict(parse_qsl(body, keep_blank_values=True)),
                    session,
                )
                try:
                    response = app.handle(request)
                except Exception as error:
                    response = Response(f"<h1>모의 서버 오류</h1><pre>{error!r}</pre>", 500)
                if created:
                    response.headers["Set-Cookie"] = (
                        f"{server.cookie_name}={session.id}; Path=/; HttpOnly; SameSite=Lax"
                    )
                server.access_log.append(AccessRecord(method, parts.path, response.status))
                return self._send(response)

            def _send(self, response: Response) -> None:
                payload = response.body.encode("utf-8")
                self.send_response(response.status, HTTPStatus(response.status).phrase)
                self.send_header("Content-Type", response.content_type)
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Cache-Control", "no-store")
                for name, value in response.headers.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(payload)

            def _reset(self) -> None:
                """응답 없이 연결을 끊는다(RST)."""
                linger = struct.pack("hh", 1, 0)
                self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, linger)
                self.close_connection = True
                self.connection.close()

        return RequestHandler
