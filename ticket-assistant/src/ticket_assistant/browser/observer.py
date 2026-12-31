"""현재 화면을 읽어 Adapter가 해석할 수 있는 형태로 바꾼다. 읽기만 한다."""

from __future__ import annotations

import asyncio
import logging

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page

from ticket_assistant.adapters.base import (
    ElementState,
    PageAssessment,
    PageKind,
    PageSnapshot,
    ProviderAdapter,
)
from ticket_assistant.browser.manager import SessionTabs

logger = logging.getLogger(__name__)

# 페이지를 바꾸지 않고 요소의 표시 여부, 활성 여부, 글자만 읽는다.
_READ_PAGE = """
({ probes, wantsText }) => {
  const visible = (el) => {
    const box = el.getBoundingClientRect();
    const style = getComputedStyle(el);
    return box.width > 0 && box.height > 0 &&
      style.visibility !== 'hidden' && style.display !== 'none';
  };
  const text = (el) => (el.innerText ?? el.textContent ?? '').trim().slice(0, 300);
  const elements = {};
  for (const probe of probes) {
    for (let index = 0; index < probe.selectors.length; index += 1) {
      const found = Array.from(document.querySelectorAll(probe.selectors[index]));
      if (found.length === 0) continue;
      const el = found.find(visible) ?? found[0];
      const names = Object.entries(probe.fields);
      elements[probe.name] = {
        index,
        visible: visible(el),
        enabled: !(el.disabled || el.getAttribute('aria-disabled') === 'true'),
        text: text(el),
        items: names.length === 0 ? [] : found.slice(0, 500).map((node) =>
          Object.fromEntries(names.map(([key, attribute]) =>
            [key, attribute ? (node.getAttribute(attribute) ?? '') : text(node)]))),
      };
      break;
    }
  }
  return {
    url: location.href,
    title: document.title,
    ready: document.readyState !== 'loading',
    status: performance.getEntriesByType('navigation')[0]?.responseStatus || null,
    elements,
    text: wantsText ? (document.body?.innerText ?? '').slice(0, 4000) : '',
  };
}
"""


async def read_snapshot(
    page: Page, adapter: ProviderAdapter, timeout: float = 5.0
) -> PageSnapshot | None:
    """화면이 바뀌는 중이거나 확인창이 떠 있어 읽을 수 없으면 None. 빈 탭과 연결 실패 화면도 그렇다."""
    argument = {
        "probes": [
            {"name": p.name, "selectors": list(p.selectors), "fields": dict(p.fields)}
            for p in adapter.probes
        ],
        "wantsText": adapter.wants_text,
    }
    try:
        raw = await asyncio.wait_for(page.evaluate(_READ_PAGE, argument), timeout)
    except TimeoutError:
        return None
    except PlaywrightError as error:
        logger.debug("화면을 읽지 못했습니다: %s", error)
        return None
    if not raw["ready"] or raw["url"].startswith(("about:", "chrome-error:")):
        return None
    elements = {
        name: ElementState(
            visible=item["visible"],
            enabled=item["enabled"],
            text=item["text"],
            selector_index=item["index"],
            items=tuple(item["items"]),
        )
        for name, item in raw["elements"].items()
    }
    return PageSnapshot(raw["url"], raw["title"], raw["status"], elements, raw["text"])


class PageObserver:
    """예약이 쓰는 탭 가운데 현재 화면을 해석한다."""

    def __init__(self, adapter: ProviderAdapter, tabs: SessionTabs) -> None:
        self._adapter = adapter
        self._tabs = tabs

    async def assess(self) -> PageAssessment | None:
        page = self._tabs.active
        if page is None:
            return PageAssessment(PageKind.CLOSED)
        snapshot = await read_snapshot(page, self._adapter)
        if snapshot is None:
            return None
        return self._adapter.classify(snapshot)
