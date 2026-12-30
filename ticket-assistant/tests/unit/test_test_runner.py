"""scripts/run_tests.py가 시험을 빠뜨리거나 결과를 잘못 세지 않는지 본다."""

from collections import Counter

from scripts.run_tests import TESTS, Job, Result, find_folders, plan, run

SUDDEN_END = """
import os
def test_good(): pass
def test_end(): os._exit(0)
def test_never_run(): assert False
"""


def test_every_test_file_runs_once():
    together, alone = plan(find_folders())
    files = Counter(path for job in together + alone for path in job.files)
    assert files == Counter(TESTS.rglob("test_*.py"))


def test_counts_are_read_even_if_something_follows_the_summary():
    """프로세스가 끝나면서 낸 경고는 요약 뒤에 붙는다."""
    output = ".F.\n1 failed, 12 passed, 2 warnings in 61.50s (0:01:01)\nRuntimeError: Event loop is closed"
    counts = Result(Job("made up", ()), False, 1.0, output).counts
    assert counts == {"failed": 1, "passed": 12, "warnings": 2}


def test_ending_without_a_summary_is_not_a_pass(tmp_path):
    path = tmp_path / "test_made_up.py"
    path.write_text(SUDDEN_END, encoding="utf-8")
    result = run(Job("made up", (path,)), tmp_path)
    assert not result.counts
    assert not result.passed
