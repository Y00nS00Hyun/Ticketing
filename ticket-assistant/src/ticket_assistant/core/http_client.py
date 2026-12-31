"""프로그램끼리 주고받는 HTTP 요청. 표준 라이브러리만 쓴다.

브라우저가 아니므로 쿠키를 보내지 않고, 다른 주소로 이동하라는 응답을 따라가지 않는다.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import email.utils
import http.client
import json
import socket
import ssl
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from ticket_assistant import __version__
from ticket_assistant.core.errors import PolicyViolationError, TicketAssistantError
from ticket_assistant.core.policy import is_loopback_url

USER_AGENT = f"TicketAssistant/{__version__}"
LONGEST_RETRY_AFTER = dt.timedelta(days=30).total_seconds()


class HttpError(TicketAssistantError):
    """연결하지 못했거나 응답을 끝까지 받지 못했다."""


@dataclass(frozen=True, slots=True)
class HttpResponse:
    status: int
    headers: Mapping[str, str] = field(default_factory=dict)
    """이름은 모두 소문자다."""
    body: bytes = b""

    def json(self) -> Any:
        """내용이 JSON이 아니면 ValueError."""
        return json.loads(self.body)

    @property
    def retry_after(self) -> float | None:
        """기다리라고 한 시간(초). 날짜로 답하면 서버가 함께 보낸 시각과의 차이를 쓴다."""
        text = self.headers.get("retry-after", "").strip()
        if text.isascii() and text.isdigit():
            seconds = float(text)
        else:
            try:
                until, now = (
                    email.utils.parsedate_to_datetime(value)
                    for value in (text, self.headers.get("date", ""))
                )
                seconds = (until - now).total_seconds()
            except (TypeError, ValueError):
                return None
        return min(max(seconds, 0.0), LONGEST_RETRY_AFTER)


def get(
    url: str, *, timeout: float = 5.0, total: float = 10.0, limit: int = 1_000_000
) -> HttpResponse:
    """주소 하나를 읽는다. 응답이 올 때까지 돌아오지 않으므로 작업 스레드에서 부른다.

    timeout은 한 번 읽을 때마다 걸리므로, 조금씩 흘려보내는 서버는 total로 끊는다.
    """
    parts = urlsplit(url)
    if parts.scheme != "https" and not is_loopback_url(url):
        raise PolicyViolationError("https가 아닌 주소에는 접속하지 않습니다.")
    connection = _connect(parts.scheme, parts.hostname or "", parts.port, timeout)
    late, began = threading.Event(), time.monotonic()
    opened: list[socket.socket] = []  # 응답을 읽기 시작하면 connection은 소켓을 놓는다.

    def give_up() -> None:
        late.set()
        for sock in opened:
            # 읽고 있는 스레드가 암호화 객체를 쓰는 중이므로 그 아래의 소켓만 끊는다.
            with contextlib.suppress(OSError):
                socket.socket.shutdown(sock, socket.SHUT_RDWR)

    alarm = threading.Timer(total, give_up)
    alarm.daemon = True
    alarm.start()
    try:
        connection.connect()
        opened.append(connection.sock)
        if late.is_set():
            raise TimeoutError
        path = parts.path or "/"
        connection.request(
            "GET",
            f"{path}?{parts.query}" if parts.query else path,
            headers={"User-Agent": USER_AGENT, "Connection": "close"},
        )
        with connection.getresponse() as response:
            body = response.read(limit + 1)
    except TimeoutError:
        raise HttpError("응답이 제때 오지 않았습니다.") from None
    except (OSError, http.client.HTTPException) as error:
        raise HttpError(_reason(error, late.is_set())) from error
    finally:
        alarm.cancel()
        connection.close()
    if late.is_set() or time.monotonic() - began > total:
        # 절전에 들어가기 전에 온 응답을, 깨어난 뒤에 방금 온 것으로 읽으면 안 된다.
        raise HttpError("응답이 제때 오지 않았습니다.")
    if len(body) > limit:
        raise HttpError("응답이 너무 깁니다.")
    if response.length:
        # 길이를 정해 두고 읽으면, 중간에 끊겨도 오류 없이 받은 데까지만 돌려준다.
        raise HttpError("연결이 끊겼습니다.")
    headers = {name.lower(): value for name, value in response.getheaders()}
    return HttpResponse(response.status, headers, body)


def _connect(
    scheme: str, host: str, port: int | None, timeout: float
) -> http.client.HTTPConnection:
    if scheme == "https":
        context = ssl.create_default_context()
        return http.client.HTTPSConnection(host, port, timeout=timeout, context=context)
    return http.client.HTTPConnection(host, port, timeout=timeout)


def _reason(error: Exception, late: bool) -> str:
    if late:
        return "응답이 제때 오지 않았습니다."
    if isinstance(error, ssl.SSLError):
        return "서버의 인증서를 확인하지 못했습니다."
    if isinstance(error, http.client.HTTPException | ConnectionResetError):
        return "연결이 끊겼습니다."
    return "연결하지 못했습니다."
