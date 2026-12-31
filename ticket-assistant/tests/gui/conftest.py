from __future__ import annotations

import datetime as dt
from collections.abc import Generator
from pathlib import Path

import pytest

from mock_server.catalog import create_server
from mock_server.scenario import Scenario
from mock_server.web import MockServer
from tests.gui.desk import TOMORROW, Desk
from ticket_assistant.app import prepare_environment
from ticket_assistant.gui.pages.practice import WATCH_PROVIDER
from ticket_assistant.gui.theme import apply_theme


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    folder = Path(__file__).parent
    for item in items:
        if folder in item.path.parents:
            item.add_marker(pytest.mark.gui)


@pytest.fixture(scope="session", autouse=True)
def theme(qapp) -> None:
    prepare_environment()
    apply_theme(qapp)


@pytest.fixture
def desk(tmp_path, qapp) -> Generator[Desk]:
    result = Desk(tmp_path)
    yield result
    assert result.close(), "엔진 스레드가 끝나지 않았다"


@pytest.fixture
def site() -> Generator[MockServer]:
    """내일 저녁(17:30부터) 회차가 모두 매진된 방탈출 사이트."""
    scenario = Scenario(require_login=False, first_date=TOMORROW, sold_out_from=dt.time(17, 30))
    with create_server("escape", scenario) as server:
        yield server


@pytest.fixture
def lookout(site, desk) -> Desk:
    """그 사이트의 취소표를 감시할 수 있는 책상."""
    desk.context.set_practice_site(WATCH_PROVIDER, site.base_url)
    return desk
