"""시험에 띄운 브라우저와 드라이버의 프로세스를 다룬다(Windows)."""

from __future__ import annotations

import contextlib
import ctypes
import os
import signal
from collections.abc import Generator
from pathlib import Path

from ticket_assistant.browser.manager import BrowserManager

SLOW_EXIT = 90.0
"""끝난 Chromium 프로세스가 사라지기를 기다리는 시간(초)."""

# Windows API의 값
_SET_PRIORITY, _SUSPEND, _QUERY, _WAIT = 0x0200, 0x0800, 0x1000, 0x00100000
_HIGH_PRIORITY = 0x80
_STILL_RUNNING = 0x102


@contextlib.contextmanager
def _opened(pid: int, access: int) -> Generator[ctypes.c_void_p]:
    kernel = ctypes.windll.kernel32
    kernel.OpenProcess.restype = ctypes.c_void_p
    handle = ctypes.c_void_p(kernel.OpenProcess(access, False, pid))
    try:
        yield handle
    finally:
        if handle.value:
            kernel.CloseHandle(handle)


def is_running(pid: int) -> bool:
    with _opened(pid, _WAIT) as handle:
        if not handle.value:
            return False
        return ctypes.windll.kernel32.WaitForSingleObject(handle, 0) == _STILL_RUNNING


@contextlib.contextmanager
def frozen(pid: int) -> Generator[None]:
    """그동안 프로세스를 멈춰 세워 아무 응답도 하지 않게 한다."""
    ntdll = ctypes.windll.ntdll
    with _opened(pid, _SUSPEND) as handle:
        assert ntdll.NtSuspendProcess(handle) == 0
        try:
            yield
        finally:
            ntdll.NtResumeProcess(handle)


def _program_of(pid: int) -> Path:
    buffer, size = ctypes.create_unicode_buffer(1024), ctypes.c_ulong(1024)
    with _opened(pid, _QUERY) as handle:
        ctypes.windll.kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size))
    return Path(buffer.value)


def kill(pid: int) -> None:
    """시험에 띄운 브라우저의 프로세스를 끝낸다. 이미 끝났으면 아무 일도 하지 않는다.

    Chromium에는 우선순위가 낮은 스레드가 있다. 다른 프로그램이 CPU를 다 쓰고 있으면 이 스레드가
    차례를 받지 못해, 끝낸 프로세스도 수십 초 동안 사라지지 않는다. 그래서 우선순위부터 올린다.
    """
    # 그 사이 끝난 프로세스의 번호를 사용자의 프로그램이 물려받았을 수도 있다.
    if "ms-playwright" in _program_of(pid).parts:
        with _opened(pid, _SET_PRIORITY) as handle:
            ctypes.windll.kernel32.SetPriorityClass(handle, _HIGH_PRIORITY)
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGTERM)


async def browser_pids(manager: BrowserManager) -> list[int]:
    """브라우저를 이루는 프로세스의 번호. 본체가 맨 앞에 온다."""
    session = await manager.context.browser.new_browser_cdp_session()
    found = (await session.send("SystemInfo.getProcessInfo"))["processInfo"]
    return [p["id"] for p in sorted(found, key=lambda p: p["type"] != "browser")]


async def kill_browser(manager: BrowserManager) -> None:
    """작업 관리자에서 강제로 끝낸 것과 같은 상황을 만든다."""
    kill((await browser_pids(manager))[0])


async def discard(manager: BrowserManager) -> None:
    """시험을 마친 브라우저와 드라이버를 바로 없앤다.

    드라이버는 브라우저를 taskkill로 끝내고 기다리는데, PC가 바쁘면 이 명령이 수십 초씩 걸린다.
    드라이버가 지우지 못한 임시 폴더는 시험이 모두 끝날 때 함께 지워진다.
    """
    if manager.running:
        for pid in await browser_pids(manager):
            kill(pid)
    if manager._driver is not None:
        manager._driver.kill()
        await manager._driver_watch
    await manager.close()
