"""앱의 시작과 종료. QApplication은 프로세스마다 하나뿐이라 새 프로세스에서 돌린다."""

import os
import sqlite3
import subprocess
import sys
from contextlib import closing

from PySide6.QtCore import QLockFile

from ticket_assistant.config.paths import AppPaths
from ticket_assistant.services.repository import Repository

OPENED = "창이 열렸습니다"
# 인터넷에 시각을 묻지 않고, 오류 창은 글만 내보내고, 창이 열리면 잠시 뒤 스스로 닫는다.
SCRIPT = f"""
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
    QTimer.singleShot(500, window.quit)

MainWindow.resume_waiting = resume_then_close
TimeSyncService.measure_blocking = lambda _: TimeSyncStatus(SyncLevel.GOOD, 0.0)
QMessageBox.critical = lambda parent, title, text: print(text)
sys.exit(app.run())
"""


def launch(home) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", SCRIPT],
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


def test_data_from_a_newer_version_is_not_opened(tmp_path):
    database = AppPaths(tmp_path).ensure().database
    Repository(database)
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("PRAGMA user_version = 999")
    result = launch(tmp_path)
    assert result.returncode == 1
    assert "저장된 자료를 열지 못했습니다" in result.stdout
    assert str(tmp_path) in result.stdout
