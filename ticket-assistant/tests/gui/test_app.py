"""앱의 시작과 종료. QApplication은 프로세스마다 하나뿐이라 새 프로세스에서 돌린다."""

import os
import sqlite3
import subprocess
import sys
from contextlib import closing

import pytest
from PySide6.QtCore import QLockFile

from tests.support import make_plan
from ticket_assistant.config.paths import AppPaths
from ticket_assistant.services.repository import Repository

OPENED = "창이 열렸습니다"
# 인터넷에 시각을 묻지 않고, 오류 창은 글만 내보내고, 창이 열리면 잠시 뒤 스스로 닫는다.
SCRIPT = f"""
import os
import sys
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QMessageBox
from ticket_assistant import app
from ticket_assistant.gui.main_window import MainWindow
from ticket_assistant.services.clock import SyncLevel, TimeSyncService, TimeSyncStatus

resume_waiting = MainWindow.resume_waiting

def resume_then_close(window):
    resume_waiting(window)
    print("{OPENED}")
    print("임시 폴더:", os.environ["TEMP"])
    QTimer.singleShot(500, window.quit)

MainWindow.resume_waiting = resume_then_close
TimeSyncService.measure_blocking = lambda _: TimeSyncStatus(SyncLevel.GOOD, 0.0)
QMessageBox.critical = lambda parent, title, text: print(text)
"""
BROKEN_ENGINE = "import ticket_assistant.engine as engine; engine.Orchestrator = None"
BROKEN_THREAD = """
import threading
MainWindow.check_time = lambda _: threading.Thread(target=lambda: 1 / 0).start()
"""


def launch(home, fault: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", f"{SCRIPT}\n{fault}\nsys.exit(app.run())"],
        env=os.environ | {"TICKET_ASSISTANT_HOME": str(home), "PYTHONIOENCODING": "utf-8"},
        capture_output=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )


def test_app_opens_its_window_and_closes_cleanly(tmp_path):
    result = launch(tmp_path)
    assert result.returncode == 0, result.stderr
    assert OPENED in result.stdout
    assert Repository(AppPaths(tmp_path).database).opening_rules()
    log = AppPaths(tmp_path).logs / "ticket-assistant.log"
    assert "Traceback" not in log.read_text(encoding="utf-8")
    assert not (tmp_path / "app.lock").exists()


def test_second_copy_is_refused(tmp_path):
    lock = QLockFile(str(tmp_path / "app.lock"))
    assert lock.tryLock(0)
    try:
        result = launch(tmp_path)
    finally:
        lock.unlock()
    assert result.returncode == 1
    assert "이미 실행 중입니다" in result.stdout
    assert OPENED not in result.stdout


@pytest.mark.parametrize(
    "damage",
    [
        "PRAGMA user_version = 999",
        "UPDATE plans SET payload = '{}'",
        "INSERT INTO history VALUES ('1', '1', '2026-12-30', 'STOPPED', '{}')",
    ],
    ids=["newer version", "plan", "history"],
)
def test_data_that_cannot_be_read_is_explained(tmp_path, damage):
    database = AppPaths(tmp_path).ensure().database
    Repository(database).save_plan(make_plan())
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute(damage)
    result = launch(tmp_path)
    assert result.returncode == 1
    assert "저장된 자료를 열지 못했습니다" in result.stdout
    assert str(tmp_path) in result.stdout


def test_login_left_behind_by_a_crash_is_erased(tmp_path):
    folder = AppPaths(tmp_path).temporary
    cookies = folder / "playwright_chromiumdev_profile-1" / "Default" / "Network" / "Cookies"
    cookies.parent.mkdir(parents=True)
    cookies.write_bytes(b"cookie")
    result = launch(tmp_path)
    assert result.returncode == 0
    assert list(folder.iterdir()) == []
    # 브라우저는 앞으로도 이 폴더에 임시 프로필을 만든다.
    assert f"임시 폴더: {folder}" in result.stdout


def test_app_that_cannot_start_says_so(tmp_path):
    """전에는 창도 안내도 없이 끝없이 기다렸다."""
    result = launch(tmp_path, BROKEN_ENGINE)
    assert result.returncode == 1
    assert "앱을 시작하지 못했습니다" in result.stdout
    assert OPENED not in result.stdout


def test_errors_in_other_threads_are_logged(tmp_path):
    assert launch(tmp_path, BROKEN_THREAD).returncode == 0
    log = (AppPaths(tmp_path).logs / "ticket-assistant.log").read_text(encoding="utf-8")
    assert "처리하지 못한 오류" in log
    assert "ZeroDivisionError" in log
