"""자체 점검이 조용히 지나치기 쉬운 고장을 보고서에 적는지 본다. 모두 브라우저를 켜기 전에 끝난다."""

import subprocess
import sys

import pytest

# Qt는 신호를 받는 함수에서 난 오류를 신호를 보낸 곳에 알리지 않는다.
BROKEN_PAGE = """
from ticket_assistant.gui.main_window import MainWindow
prepare = MainWindow.__init__
def prepare_badly(window, *args, **options):
    prepare(window, *args, **options)
    window.nav.currentRowChanged.connect(lambda _: 1 / 0)
MainWindow.__init__ = prepare_badly
"""
BROKEN_THREAD = """
import threading
from ticket_assistant.vision import SeatRanker
def rank_badly(*args):
    thread = threading.Thread(target=lambda: 1 / 0)
    thread.start()
    thread.join()
    return rank(*args)
rank, SeatRanker.rank = SeatRanker.rank, rank_badly
"""
SUDDEN_END = BROKEN_THREAD.replace("return rank(*args)", "__import__('os')._exit(1)")
MISSING_MODULE = "sys.modules['cv2'] = None"


def self_check(report, fault: str) -> str:
    script = f"import sys\n{fault}\nfrom ticket_assistant.__main__ import main\nsys.exit(main())"
    command = [sys.executable, "-c", script, "--self-check", str(report)]
    assert subprocess.run(command, timeout=60, check=False).returncode == 1
    return report.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("fault", "step"), [(BROKEN_PAGE, "모든 화면"), (BROKEN_THREAD, "좌석 배치도 분석")]
)
def test_errors_nobody_catches_fail_the_check(tmp_path, fault, step):
    text = self_check(tmp_path / "report.txt", fault)
    [failure] = [line for line in text.splitlines() if line.startswith("실패")]
    assert failure.endswith(step)
    assert text.count("ZeroDivisionError") == 1
    assert text.splitlines()[-1] == "점검에 실패했습니다."


def test_error_is_written_before_the_step_ends(tmp_path):
    """오류 때문에 앱이 죽거나 멈추면 그 단계의 결과는 적히지 않는다. 까닭은 남아 있어야 한다."""
    text = self_check(tmp_path / "report.txt", SUDDEN_END)
    assert "좌석 배치도 분석" not in text
    assert "ZeroDivisionError" in text


def test_missing_module_is_named(tmp_path):
    """실행 파일에 모듈이 빠졌을 때. 보고서가 없으면 빌드가 까닭을 보여 주지 못한다."""
    assert "ModuleNotFoundError: import of cv2" in self_check(
        tmp_path / "report.txt", MISSING_MODULE
    )
