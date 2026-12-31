"""기다리는 동안 PC가 저절로 절전에 들어가지 않게 한다."""

from __future__ import annotations

import ctypes
import sys

_CONTINUOUS = 0x80000000
_SYSTEM_REQUIRED = 0x00000001


def keep_awake(on: bool) -> None:
    """부른 스레드가 살아 있는 동안만 이어진다. 화면은 꺼지고, 사용자가 직접 재우는 것도 막지 않는다."""
    if sys.platform == "win32":
        ctypes.windll.kernel32.SetThreadExecutionState(
            _CONTINUOUS | (_SYSTEM_REQUIRED if on else 0)
        )
