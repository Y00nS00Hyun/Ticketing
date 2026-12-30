from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

import pytest

from tests.gui.desk import Desk
from ticket_assistant.app import prepare_environment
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
