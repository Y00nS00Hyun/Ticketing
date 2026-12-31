"""저장해 둔 HTML과 모의 서버 화면을 실제 브라우저로 열어 읽는다."""

import asyncio
import time
from pathlib import Path

import pytest
from playwright.async_api import Error as PlaywrightError

from mock_server.catalog import create_server
from mock_server.scenario import Scenario
from tests.support import until
from ticket_assistant.adapters import default_registry
from ticket_assistant.adapters.base import PageAssessment, PageKind, Probe
from ticket_assistant.adapters.generic import GenericAdapter
from ticket_assistant.browser.observer import PageObserver, read_snapshot

FIXTURES = Path(__file__).parents[1] / "fixtures" / "html"
GENERIC = default_registry().get("generic")


async def open_file(browser, name):
    page = await browser.prepare("a")
    await page.goto((FIXTURES / name).as_uri())
    return page


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("login.html", PageKind.LOGIN),
        ("queue.html", PageKind.QUEUE),
        ("captcha.html", PageKind.AUTH),
        ("sold_out.html", PageKind.SOLD_OUT),
        ("checkout.html", PageKind.CHECKOUT),
        ("completed.html", PageKind.COMPLETED),
        ("blocked.html", PageKind.BLOCKED),
        ("event.html", PageKind.UNKNOWN),
    ],
)
async def test_general_sites_are_read_from_visible_text(browser, name, kind):
    page = await open_file(browser, name)
    result = GENERIC.classify(await read_snapshot(page, GENERIC))
    assert result.kind is kind
    if kind is PageKind.QUEUE:
        assert result.queue_position == 12_345


async def test_pages_of_the_browser_itself_are_not_read(browser, unused_tcp_port):
    """빈 탭이나 연결 실패 화면을 보고 사이트의 구조가 바뀌었다고 하면 안 된다."""
    page = await browser.prepare("a")
    assert await read_snapshot(page, GENERIC) is None
    with pytest.raises(PlaywrightError):
        await page.goto(f"http://127.0.0.1:{unused_tcp_port}/")
    await until(lambda: page.url.startswith("chrome-error:"))
    assert await read_snapshot(page, GENERIC) is None


class ControlsAdapter(GenericAdapter):
    id = "controls"
    probes = (
        *(
            Probe(name, (f"#{name}",))
            for name in ("enabled", "disabled", "aria", "hidden", "invisible", "zero", "missing")
        ),
        Probe("twin", (".twin",)),
        Probe("fallback", (".old-name", ".slot")),
        Probe("slots", (".slot",), {"time": "data-time", "label": ""}),
    )


async def test_control_states(browser):
    page = await open_file(browser, "controls.html")
    seen = await read_snapshot(page, ControlsAdapter())
    states = {n: (e.visible, e.enabled) for n, e in seen.elements.items()}
    assert states["enabled"] == (True, True)
    assert states["disabled"] == (True, False)
    assert states["aria"] == (True, False)
    assert not any(seen.visible(name) for name in ("hidden", "invisible", "zero"))
    assert "missing" not in states
    # 같은 선택자에 여러 개가 있으면 보이는 것을 읽는다.
    assert seen.text_of("twin") == "두 번째는 보임"
    assert seen.used_fallback
    assert seen.items("slots") == (
        {"time": "10:00", "label": "10:00 가능"},
        {"time": "11:30", "label": "11:30 매진"},
    )


async def test_changes_on_the_page_are_noticed(browser):
    page = await open_file(browser, "controls.html")
    adapter = ControlsAdapter()
    assert not (await read_snapshot(page, adapter)).enabled("disabled")
    await page.evaluate("document.getElementById('disabled').disabled = false")
    assert (await read_snapshot(page, adapter)).enabled("disabled")


async def test_reading_leaves_no_trace_on_the_page(browser):
    page = await open_file(browser, "controls.html")
    await page.evaluate(
        """() => {
            window.changes = 0;
            new MutationObserver((list) => { window.changes += list.length; }).observe(
                document, { subtree: true, childList: true, attributes: true, characterData: true });
            for (const name of ['click', 'focus', 'input', 'scroll', 'mousedown', 'keydown'])
                document.addEventListener(name, () => { window.changes += 1; }, true);
        }"""
    )
    requests = []
    page.on("request", lambda request: requests.append(request.url))
    before = await page.content()
    for _ in range(5):
        await read_snapshot(page, ControlsAdapter())
    assert await page.evaluate("window.changes") == 0
    assert await page.content() == before
    assert requests == []


async def test_missing_page_and_unreadable_page(browser):
    observer = PageObserver(GENERIC, browser.tabs("a"))
    assert await observer.assess() == PageAssessment(PageKind.CLOSED)
    page = await open_file(browser, "event.html")
    # 화면이 멈춰 있으면 기다리지 않고 '아직 모름'으로 둔다.
    busy = page.evaluate("() => { const end = Date.now() + 700; while (Date.now() < end); }")
    task = asyncio.ensure_future(busy)
    await asyncio.sleep(0.1)
    assert await read_snapshot(page, GENERIC, timeout=0.2) is None
    await task


@pytest.mark.parametrize("layout", ["v1", "v2", "broken"])
async def test_mock_pages_in_each_layout(browser, layout):
    adapter = default_registry().get("mock_ticket")
    with create_server("concert", Scenario(require_login=False, layout=layout)) as server:
        await browser.open("a", server.base_url + "/booking")
        observer = PageObserver(adapter, browser.tabs("a"))
        result = await observer.assess()
    if layout == "broken":
        assert result.kind is PageKind.UNKNOWN
    else:
        assert result.kind is PageKind.SEAT_MAP
        assert result.used_fallback is (layout == "v2")


async def test_reading_a_full_page_is_quick(browser):
    adapter = default_registry().get("mock_ticket")
    with create_server("concert", Scenario(require_login=False)) as server:
        await browser.open("a", server.base_url + "/booking")
        observer = PageObserver(adapter, browser.tabs("a"))
        await observer.assess()
        started = time.perf_counter()
        for _ in range(10):
            await observer.assess()
        assert (time.perf_counter() - started) / 10 < 0.1
