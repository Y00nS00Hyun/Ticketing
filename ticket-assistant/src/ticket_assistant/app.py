"""앱을 조립하고 실행한다."""

from __future__ import annotations

import logging
import os
import shutil
import sqlite3
import sys
import threading
from pathlib import Path
from types import TracebackType

from PySide6.QtCore import QLockFile
from PySide6.QtWidgets import QApplication, QMessageBox

from ticket_assistant.config.logging_setup import configure_logging
from ticket_assistant.config.paths import AppPaths, shared_browsers_path
from ticket_assistant.engine import Engine
from ticket_assistant.gui.log_feed import LogFeed
from ticket_assistant.gui.main_window import MainWindow
from ticket_assistant.gui.theme import apply_theme
from ticket_assistant.services.opening_rules import seed_opening_rules
from ticket_assistant.services.repository import DatabaseVersionError, Repository

logger = logging.getLogger(__name__)


def prepare_environment() -> None:
    """실행 파일로 돌 때도 앱 폴더가 아니라 사용자 공용 폴더의 브라우저를 쓴다."""
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(shared_browsers_path()))


def _use_own_temporary_folder(folder: Path) -> None:
    """임시 파일을 앱의 폴더에 만들고, 지난번에 남은 것을 지운다.

    브라우저의 임시 프로필에는 로그인 정보가 들어 있다. 브라우저는 닫힐 때 이 프로필을 지우지만,
    PC가 꺼지거나 브라우저가 강제로 끝나면 남을 수 있다.
    """
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(exist_ok=True)
    os.environ.update(dict.fromkeys(("TEMP", "TMP", "TMPDIR"), str(folder)))


def _log_uncaught(
    kind: type[BaseException], error: BaseException, trace: TracebackType | None
) -> None:
    logger.critical("처리하지 못한 오류", exc_info=(kind, error, trace))


def _refuse(text: str) -> int:
    QMessageBox.critical(None, "Ticket Assistant", text)
    return 1


def run() -> int:
    prepare_environment()
    paths = AppPaths.default().ensure()
    configure_logging(paths.logs)
    feed = LogFeed()
    logging.getLogger("ticket_assistant").addHandler(feed)
    sys.excepthook = _log_uncaught
    threading.excepthook = lambda args: _log_uncaught(*args[:3])

    app = QApplication(sys.argv)
    app.setApplicationName("Ticket Assistant")
    apply_theme(app)
    lock = QLockFile(str(paths.root / "app.lock"))
    if not lock.tryLock(100):
        return _refuse("이미 실행 중입니다. 작업 표시줄이나 트레이에서 창을 열어 주세요.")
    engine = None
    try:
        _use_own_temporary_folder(paths.temporary)
        repository = Repository(paths.database)
        seed_opening_rules(repository)
        settings = repository.load_settings()
        engine = Engine(paths, repository, settings)
        engine.start()
        window = MainWindow(engine, repository, paths, settings, feed)
    except Exception as error:
        logger.exception("앱을 시작하지 못했습니다")
        if engine is not None:
            engine.stop()
        if isinstance(error, DatabaseVersionError | sqlite3.Error | ValueError):
            return _refuse(
                f"저장된 자료를 열지 못했습니다.\n{error}\n\n자료 폴더: {paths.root}\n"
                f"이 폴더의 {paths.database.name}를 다른 곳으로 옮겨 두면 빈 상태로 시작합니다."
            )
        return _refuse(f"앱을 시작하지 못했습니다.\n{error}\n\n로그 폴더: {paths.logs}")
    # 트레이로 내려도 앱이 끝나지 않게 한다. 끝내는 일은 창이 맡는다.
    app.setQuitOnLastWindowClosed(False)
    window.show()
    window.check_time()
    window.resume_waiting()
    try:
        return app.exec()
    finally:
        engine.stop()
        lock.unlock()
