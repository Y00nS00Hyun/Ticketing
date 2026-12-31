import ctypes
import sys
import threading

import pytest

from ticket_assistant.services.power import keep_awake

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows의 절전 설정을 본다")

CONTINUOUS, SYSTEM_REQUIRED, DISPLAY_REQUIRED = 0x80000000, 0x00000001, 0x00000002


def asked_of_windows() -> int:
    """지금 이 스레드가 Windows에 걸어 둔 요청. 묻는 순간 요청은 풀린다."""
    return ctypes.windll.kernel32.SetThreadExecutionState(CONTINUOUS) & 0xFFFFFFFF


def test_only_idle_sleep_is_held_off_and_only_while_wanted():
    keep_awake(True)
    asked = asked_of_windows()
    assert asked & SYSTEM_REQUIRED
    assert not asked & DISPLAY_REQUIRED, "화면까지 켜 둘 필요는 없다"
    keep_awake(True)
    keep_awake(False)
    assert not asked_of_windows() & SYSTEM_REQUIRED


def test_request_belongs_to_the_calling_thread():
    """엔진 스레드가 끝나면 요청도 사라진다. 앱이 꺼진 뒤까지 PC를 깨워 두지 않는다."""
    thread = threading.Thread(target=keep_awake, args=(True,))
    thread.start()
    thread.join()
    assert not asked_of_windows() & SYSTEM_REQUIRED
