"""앱이 파일을 두는 곳."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class AppPaths:
    root: Path

    @classmethod
    def default(cls) -> AppPaths:
        override = os.environ.get("TICKET_ASSISTANT_HOME")
        if override:
            return cls(Path(override))
        if sys.platform == "win32":
            base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
        else:
            base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
        return cls(base / "TicketAssistant")

    @property
    def database(self) -> Path:
        return self.root / "reservations.db"

    @property
    def logs(self) -> Path:
        return self.root / "logs"

    @property
    def browser_profile(self) -> Path:
        return self.root / "browser-profile"

    @property
    def temporary(self) -> Path:
        return self.root / "temp"

    @property
    def sounds(self) -> Path:
        return self.root / "sounds"

    def ensure(self) -> AppPaths:
        self.root.mkdir(parents=True, exist_ok=True)
        self.logs.mkdir(exist_ok=True)
        return self


def shared_browsers_path() -> Path:
    """Playwright가 브라우저를 설치하는 사용자 공용 폴더."""
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
        return base / "ms-playwright"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "ms-playwright"
    return Path.home() / ".cache" / "ms-playwright"
