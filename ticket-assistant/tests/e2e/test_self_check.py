"""실행 파일을 만든 뒤 돌리는 자체 점검. 소스에서도 똑같이 돌아야 한다."""

import os
import subprocess
import sys


def self_check(report, **env) -> tuple[int, str]:
    command = [sys.executable, "-m", "ticket_assistant", "--self-check", str(report)]
    code = subprocess.run(command, env=os.environ | env, timeout=110, check=False).returncode
    return code, report.read_text(encoding="utf-8")


def test_everything_passes(tmp_path):
    code, text = self_check(tmp_path / "report.txt")
    assert code == 0, text
    assert text.splitlines()[-1] == "모두 통과했습니다."


def test_missing_browser_is_reported(tmp_path):
    code, text = self_check(tmp_path / "report.txt", PLAYWRIGHT_BROWSERS_PATH=str(tmp_path))
    assert code == 1
    assert "브라우저가 설치돼 있지 않습니다" in text
    assert text.splitlines()[-1] == "점검에 실패했습니다."
