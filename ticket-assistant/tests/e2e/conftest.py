from __future__ import annotations

from collections.abc import AsyncGenerator
from pathlib import Path

import pytest
import pytest_asyncio

from tests.e2e.stage import Stage
from tests.processes import discard
from ticket_assistant.browser.manager import BrowserManager, BrowserOptions
from ticket_assistant.core.events import EventBus


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    folder = Path(__file__).parent
    for item in items:
        if folder in item.path.parents:
            item.add_marker(pytest.mark.e2e)


@pytest_asyncio.fixture
async def stage(tmp_path) -> AsyncGenerator[Stage]:
    result = Stage(tmp_path)
    yield result
    await result.close()


@pytest_asyncio.fixture
async def browser() -> AsyncGenerator[BrowserManager]:
    """예약 없이 브라우저 관리만 시험할 때 쓴다."""
    manager = BrowserManager(BrowserOptions(headless=True), EventBus())
    yield manager
    await discard(manager)
