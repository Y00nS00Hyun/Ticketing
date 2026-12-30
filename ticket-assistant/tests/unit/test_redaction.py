import io
import logging

import pytest

from ticket_assistant.core.redaction import RedactingFormatter, redact, redact_url

# 실제 값이 아닌 시험용 글자
SAMPLE = "x1y2z3" * 2


@pytest.mark.parametrize(
    "line",
    [
        f"password={SAMPLE}",
        f'{{"password": "{SAMPLE}"}}',
        f"비밀번호: {SAMPLE}",
        f"access_token={SAMPLE}&next=/",
        f"Cookie: sid={SAMPLE}; theme=dark",
        f"Set-Cookie: JSESSIONID={SAMPLE}; HttpOnly",
        f"Authorization: Bearer {SAMPLE}",
        f"session_id = '{SAMPLE}'",
        f"GET https://example.com/pay?key={SAMPLE}",
        f"https://user:{SAMPLE}@example.com/path",
        "카드 4111-1111-1111-1111",
        "메일 someone@example.com 로 보냄",
        "전화 010-1234-5678",
        "전화 01012345678",
        "전화 +82 10-1234-5678",
        "전화 02-123-5678",
        "전화 031 1234 5678",
        "전화 070-1234-5678",
    ],
)
def test_secrets_never_survive(line):
    hidden = redact(line)
    for value in (SAMPLE, "4111", "someone@example.com", "1234", "5678"):
        assert value not in hidden
    assert "***" in hidden


def test_ordinary_messages_stay_readable():
    line = "2027-01-20 12:00:00 오픈 대기 -> 대기열: 대기 순서 137,723번, 좌석 18,700석"
    assert redact(line) == line


def test_url_keeps_the_path_only():
    assert redact_url("https://a.com:8443/x/y?s=1#frag") == "https://a.com:8443/x/y?***"
    assert redact_url("https://a.com/x") == "https://a.com/x"


def test_log_handler_hides_secrets_inside_tracebacks():
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(RedactingFormatter("%(message)s"))
    logger = logging.getLogger("redaction-test")
    logger.addHandler(handler)
    logger.propagate = False
    try:
        raise RuntimeError(f"token={SAMPLE}")
    except RuntimeError:
        logger.exception("실패: %s", f"password={SAMPLE}")
    assert SAMPLE not in stream.getvalue()
    assert "RuntimeError" in stream.getvalue()
