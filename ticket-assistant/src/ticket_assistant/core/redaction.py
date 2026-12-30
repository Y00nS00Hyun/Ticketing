"""로그와 화면에 비밀값이 나가지 않도록 가린다."""

from __future__ import annotations

import logging
import re
from urllib.parse import urlsplit, urlunsplit

MASK = "***"

# 비밀값 앞에 붙는 이름들
_SENSITIVE = (
    r"pass(?:word|wd)?|pwd|secret|token|session(?:_?id)?|sid|jwt|api[_-]?key|csrf|xsrf|"
    r"auth|credential|비밀번호|비번|암호"
)
_HEADER = re.compile(
    r"(?im)\b(set-cookie|cookie|authorization|proxy-authorization)\s*[:=]\s*[^\r\n]+"
)
_KEY_VALUE = re.compile(
    rf"(?i)(?P<key>[\"']?[\w-]*(?:{_SENSITIVE})[\w-]*[\"']?)(?P<sep>\s*[:=]\s*)"
    r"(?P<value>\"[^\"]*\"|'[^']*'|[^\s,;&)}\]]+)"
)
_URL = re.compile(r"https?://[^\s\"'<>)\]}]+")
_BEARER = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}")
_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]*")
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
# 휴대전화(+82 표기 포함), 그리고 줄표나 빈칸으로 나눠 적은 지역 번호와 인터넷 전화
_PHONE = re.compile(
    r"(?<!\d)(?:(?:\+82[- ]?0?|0)1[016789][- ]?\d{3,4}[- ]?\d{4}"
    r"|(?:\+82[- ]?0?|0)(?:2|[3-6]\d|70|50\d)[- ]\d{3,4}[- ]\d{4})(?!\d)"
)
_CARD = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")


def _luhn(digits: str) -> bool:
    total = 0
    for index, char in enumerate(reversed(digits)):
        value = int(char)
        if index % 2:
            value = value * 2 - 9 if value > 4 else value * 2
        total += value
    return total % 10 == 0


def _is_card(text: str) -> bool:
    digits = re.sub(r"\D", "", text)
    return 13 <= len(digits) <= 19 and _luhn(digits)


def contains_card_number(text: str) -> bool:
    return any(_is_card(match.group()) for match in _CARD.finditer(text))


def redact_url(url: str) -> str:
    """주소의 경로까지만 남긴다. 쿼리와 조각에는 세션 값이 들어갈 수 있다."""
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        port = f":{parts.port}" if parts.port else ""
        account = f"{MASK}@" if parts.username or parts.password else ""
    except ValueError:
        return MASK
    query = MASK if parts.query else ""
    return urlunsplit((parts.scheme, f"{account}{host}{port}", parts.path, query, ""))


def redact(text: str) -> str:
    text = _HEADER.sub(lambda m: f"{m.group(1)}: {MASK}", text)
    text = _URL.sub(lambda m: redact_url(m.group()), text)
    text = _BEARER.sub(lambda m: f"{m.group(1)} {MASK}", text)
    text = _JWT.sub(MASK, text)
    text = _KEY_VALUE.sub(lambda m: f"{m.group('key')}{m.group('sep')}{MASK}", text)
    text = _CARD.sub(lambda m: MASK if _is_card(m.group()) else m.group(), text)
    text = _EMAIL.sub(MASK, text)
    return _PHONE.sub(MASK, text)


class RedactingFormatter(logging.Formatter):
    """예외 추적까지 포함한 최종 문자열을 가린다."""

    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))
