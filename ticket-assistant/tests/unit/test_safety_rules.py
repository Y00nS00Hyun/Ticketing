"""코드 자체가 안전 규칙을 지키는지 검사한다."""

import ast
import re
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from ticket_assistant.adapters.registry import default_registry
from ticket_assistant.browser.manager import BrowserOptions
from ticket_assistant.services.repository import Repository

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "src" / "ticket_assistant"
APP_FILES = sorted(APP.rglob("*.py"))
SITE_WORDS = {"melon", "ticketlink", "keyescape", "naver"}

# 페이지를 대신 조작하는 Playwright 함수들
INPUT_CALLS = {
    "click",
    "dblclick",
    "tap",
    "fill",
    "type",
    "press",
    "press_sequentially",
    "check",
    "uncheck",
    "set_checked",
    "select_option",
    "set_input_files",
    "drag_to",
    "drag_and_drop",
    "dispatch_event",
    "insert_text",
}
# 요청을 만들거나 바꾸고 브라우저 정체를 숨길 때 쓰는 함수들
TAMPERING_CALLS = {
    "route",
    "route_from_har",
    "add_init_script",
    "add_script_tag",
    "expose_function",
    "expose_binding",
    "set_extra_http_headers",
    "add_cookies",
    "new_cdp_session",
    "storage_state",
}


def calls(path: Path):
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            yield node.func.attr, node.lineno


def uses_playwright(path: Path) -> bool:
    return "playwright" in path.read_text(encoding="utf-8")


def test_the_scan_really_covers_the_app():
    names = {path.name for path in APP_FILES}
    assert {"manager.py", "observer.py", "session.py", "orchestrator.py"} <= names
    assert {"repository.py", "watch_repository.py", "event_repository.py"} <= names
    # 검사 방식이 유효한지, 실제로 누르는 코드가 있는 파일로 확인한다.
    autopilot = {name for name, _ in calls(ROOT / "mock_server" / "autopilot.py")}
    assert {"click", "fill"} <= autopilot


@pytest.mark.parametrize("path", APP_FILES, ids=lambda p: p.relative_to(APP).as_posix())
def test_app_never_operates_or_tampers_with_pages(path):
    if "gui" in path.relative_to(APP).parts:
        assert not uses_playwright(path), "GUI는 브라우저 객체를 직접 다루지 않는다"
        return
    found = [(name, line) for name, line in calls(path) if name in INPUT_CALLS | TAMPERING_CALLS]
    assert found == []


@pytest.mark.parametrize("path", APP_FILES, ids=lambda p: p.relative_to(APP).as_posix())
def test_app_does_not_depend_on_the_autopilot(path):
    assert "autopilot" not in path.read_text(encoding="utf-8")


def test_only_adapters_know_specific_sites():
    """예약처를 새로 더하면 그 이름과 주소도 저절로 검사한다."""
    sites = [adapter for adapter in default_registry() if adapter.hosts]
    names = {name for site in sites for name in (site.id, site.display_name, *site.hosts)}
    assert {"멜론티켓", "keyescape.com"} <= names
    for path in APP_FILES:
        if path.relative_to(APP).parts[0] != "adapters":
            text = path.read_text(encoding="utf-8").lower()
            assert not [word for word in names | SITE_WORDS if word in text], path


def test_no_stealth_or_captcha_solving_tools():
    banned = re.compile(
        r"stealth|undetected|2captcha|anticaptcha|tesseract|easyocr|webdriver", re.I
    )
    for path in [*APP_FILES, *(ROOT / "mock_server").rglob("*.py"), ROOT / "pyproject.toml"]:
        assert not banned.search(path.read_text(encoding="utf-8")), path


def test_observer_script_only_reads():
    text = (APP / "browser" / "observer.py").read_text(encoding="utf-8")
    script = text.split('_READ_PAGE = """')[1].split('"""')[0]
    for word in (
        "click(",
        "submit(",
        "fetch(",
        "XMLHttpRequest",
        "cookie",
        "localStorage",
        ".value",
    ):
        assert word not in script


def test_headless_browser_cannot_store_logins(tmp_path):
    with pytest.raises(ValueError, match="로그인 정보"):
        BrowserOptions(headless=True, profile_dir=tmp_path)


def test_database_has_no_place_for_credentials(tmp_path):
    path = tmp_path / "x.db"
    Repository(path)
    with closing(sqlite3.connect(path)) as db:
        schema = " ".join(text for (text,) in db.execute("SELECT sql FROM sqlite_master") if text)
    assert "watch_tasks" in schema
    for word in ("password", "cookie", "token", "card", "account", "secret", "webhook"):
        assert word not in schema.lower()
