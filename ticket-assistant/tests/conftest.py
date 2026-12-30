from __future__ import annotations

import tempfile
from collections.abc import Generator

import pytest


@pytest.fixture(scope="session", autouse=True)
def temporary_folder(tmp_path_factory) -> Generator[None]:
    """브라우저가 만드는 임시 폴더를 pytest의 폴더 안에 모아 함께 지워지게 한다."""
    folder = str(tmp_path_factory.mktemp("temp"))
    with pytest.MonkeyPatch.context() as patch:
        for name in ("TMPDIR", "TEMP", "TMP"):
            patch.setenv(name, folder)
        patch.setattr(tempfile, "tempdir", None)
        yield
