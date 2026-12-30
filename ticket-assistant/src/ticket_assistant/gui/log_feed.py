"""로그를 화면에 넘기는 통로. 비밀값은 파일 로그와 똑같이 가린다."""

from __future__ import annotations

import logging
from collections import deque

from ticket_assistant.core.redaction import RedactingFormatter

MAX_LINES = 3000


class LogFeed(logging.Handler):
    """어느 스레드에서 남긴 로그든 모아 두고, 화면이 주기적으로 가져간다."""

    def __init__(self) -> None:
        super().__init__(logging.INFO)
        self.setFormatter(RedactingFormatter("%(asctime)s  %(message)s", "%H:%M:%S"))
        self._waiting: deque[tuple[int, str]] = deque(maxlen=MAX_LINES)

    def emit(self, record: logging.LogRecord) -> None:
        self._waiting.append((record.levelno, self.format(record)))

    def take(self) -> list[tuple[int, str]]:
        lines = []
        while self._waiting:
            lines.append(self._waiting.popleft())
        return lines
