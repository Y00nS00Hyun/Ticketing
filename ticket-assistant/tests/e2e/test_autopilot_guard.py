"""자동 조작 코드는 이 프로젝트의 모의 서버에서만 움직인다."""

import http.server
import threading

import pytest

from mock_server.autopilot import Autopilot
from mock_server.catalog import create_server
from mock_server.scenario import Scenario
from ticket_assistant.core.errors import PolicyViolationError

# 모의 서버와 똑같이 생긴 화면. 누르면 기록이 남는다.
LOOKALIKE = """<!doctype html><title>x</title><main data-testid="page-event">
<button data-testid="book-button" onclick="window.pressed = true">예매하기</button>
<input data-testid="login-user"><input data-testid="login-password">
<button data-testid="pay-button" onclick="window.pressed = true">결제</button></main>"""


async def assert_refuses(page):
    pilot = Autopilot(page)
    with pytest.raises(PolicyViolationError):
        await pilot.start_booking(popup=False)
    with pytest.raises(PolicyViolationError):
        await pilot.pay()
    with pytest.raises(PolicyViolationError):
        await pilot.login()
    assert await page.evaluate("window.pressed") is None
    assert await page.locator("[data-testid=login-user]").input_value() == ""


@pytest.mark.parametrize(
    "url", ["https://ticket.example.com/", "http://127.0.0.1.example.com/", "http://10.0.0.5/"]
)
async def test_refuses_any_other_site(browser, url):
    page = await browser.prepare("a")
    await page.route("**/*", lambda r: r.fulfill(body=LOOKALIKE, content_type="text/html"))
    await page.goto(url)
    await assert_refuses(page)


async def test_refuses_local_server_that_is_not_ours(browser):
    class Other(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(LOOKALIKE.encode())

        def log_message(self, *_):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Other)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        page = await browser.prepare("a")
        await page.goto(f"http://127.0.0.1:{server.server_port}/")
        await assert_refuses(page)
    finally:
        server.shutdown()
        server.server_close()


async def test_permission_is_lost_after_leaving_the_mock_server(browser):
    page = await browser.prepare("a")
    with create_server("concert", Scenario(require_login=False, popup=False)) as server:
        await page.goto(server.base_url)
        pilot = Autopilot(page)
        await pilot.start_booking(popup=False)
        await page.route("**/*", lambda r: r.fulfill(body=LOOKALIKE, content_type="text/html"))
        await page.goto("https://ticket.example.com/")
        with pytest.raises(PolicyViolationError):
            await pilot.pay()
        assert await page.evaluate("window.pressed") is None
