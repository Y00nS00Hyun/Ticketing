"""파일 로그 설정. 모든 출력은 비밀값을 가린 뒤 나간다."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

from ticket_assistant.core.redaction import RedactingFormatter

FORMAT = "%(asctime)s %(levelname)-7s %(name)s | %(message)s"


def configure_logging(log_dir: Path, level: int = logging.INFO) -> logging.Handler:
    log_dir.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        log_dir / "ticket-assistant.log", maxBytes=1_000_000, backupCount=5, encoding="utf-8"
    )
    handler.setFormatter(RedactingFormatter(FORMAT))
    package_logger = logging.getLogger("ticket_assistant")
    package_logger.setLevel(level)
    package_logger.addHandler(handler)
    return handler
