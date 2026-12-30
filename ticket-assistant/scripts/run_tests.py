"""시험을 묶음으로 나눠 동시에 돌린다.

python scripts/run_tests.py             전체
python scripts/run_tests.py unit gui    고른 폴더만
"""

from __future__ import annotations

import argparse
import io
import os
import re
import subprocess
import sys
import tempfile
import time
from collections import Counter
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
from itertools import islice
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"
# 오래 걸리는 폴더부터. 이 폴더들은 파일마다 따로 돌린다.
SPLIT = ("e2e", "gui")
# 걸린 시간을 재는 시험이라, 다른 시험과 함께 돌면 결과가 흔들린다. 마지막에 혼자 돌린다.
ALONE = ("gui/test_responsiveness.py",)
TIMEOUT = 600.0

# pytest의 요약 줄. 예: 1 failed, 12 passed in 3.21s
_SUMMARY = re.compile(r"^\d+ \w.* in [\d.]+s\b", re.MULTILINE)
_COUNT = re.compile(r"(\d+) (passed|failed|errors?|skipped|xfailed|xpassed|warnings?)")


@dataclass(frozen=True)
class Job:
    name: str
    files: tuple[Path, ...]


@dataclass(frozen=True)
class Result:
    job: Job
    passed: bool
    seconds: float
    output: str

    @property
    def counts(self) -> Counter[str]:
        """pytest가 요약에 적은 개수. 예: {"passed": 12, "failed": 1}"""
        # 프로세스가 끝나면서 낸 경고가 요약 뒤에 붙을 수 있어 마지막 줄만 보지 않는다.
        summaries = _SUMMARY.findall(self.output)
        found = _COUNT.findall(summaries[-1]) if summaries else []
        return Counter({word: int(number) for number, word in found})


def show(counts: Counter[str]) -> str:
    return ", ".join(f"{number} {word}" for word, number in counts.items())


def find_folders() -> dict[str, list[Path]]:
    """pytest가 찾는 시험 파일을 모두 모아 tests 아래 첫 폴더별로 나눈다."""
    folders: dict[str, list[Path]] = {}
    for path in sorted(TESTS.rglob("*.py")):
        if path.name.startswith("test_") or path.name.endswith("_test.py"):
            parts = path.relative_to(TESTS).parts
            folders.setdefault(parts[0] if len(parts) > 1 else TESTS.name, []).append(path)
    order = sorted(folders, key=lambda name: SPLIT.index(name) if name in SPLIT else len(SPLIT))
    return {name: folders[name] for name in order}


def plan(folders: dict[str, list[Path]]) -> tuple[list[Job], list[Job]]:
    """(함께 돌릴 묶음, 혼자 돌릴 묶음)"""
    together, alone = [], []
    for folder, found in folders.items():
        files = {path.relative_to(TESTS).as_posix(): path for path in found}
        alone += [Job(name, (files.pop(name),)) for name in ALONE if name in files]
        if folder in SPLIT:
            together += [Job(name, (path,)) for name, path in files.items()]
        elif files:
            together.append(Job(folder, tuple(files.values())))
    return together, alone


def run(job: Job, workspace: Path) -> Result:
    folder = workspace / re.sub(r"\W", "-", job.name)
    log = workspace / f"{folder.name}.txt"
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]
    command += [f"--basetemp={folder}", *map(str, job.files)]
    started = time.perf_counter()
    # 출력을 파이프로 받으면, 멈춘 시험을 끝낸 뒤에도 남은 브라우저가 파이프를 잡고 있을 수 있다.
    with log.open("wb") as output:
        process = subprocess.Popen(  # noqa: S603 - 이 파이썬으로 이 저장소의 시험만 돌린다
            command,
            cwd=ROOT,
            stdout=output,
            stderr=subprocess.STDOUT,
            env=os.environ | {"PYTHONIOENCODING": "utf-8"},
        )
        try:
            code = process.wait(TIMEOUT)
        except subprocess.TimeoutExpired:
            process.kill()
            code = process.wait()
    seconds = time.perf_counter() - started
    text = log.read_text(encoding="utf-8", errors="replace").strip()
    if seconds >= TIMEOUT:
        text += f"\n{TIMEOUT:.0f}초 안에 끝나지 않아 멈췄습니다."
    # 요약이 없으면 시험을 다 돌리지 못하고 끝난 것이다. 종료 코드가 0이어도 통과가 아니다.
    return Result(job, code == 0 and _SUMMARY.search(text) is not None, seconds, text)


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8")
    folders = find_folders()
    parser = argparse.ArgumentParser(description="시험을 묶음으로 나눠 동시에 돌린다")
    parser.add_argument("folders", nargs="*", metavar="폴더", help=", ".join(folders))
    parser.add_argument(
        "-j",
        "--jobs",
        type=int,
        default=max(1, (os.cpu_count() or 2) - 1),
        help="동시에 돌릴 묶음 수 (기본: 코어 수 - 1)",
    )
    args = parser.parse_args()
    if unknown := set(args.folders) - set(folders):
        parser.error(f"없는 폴더입니다: {', '.join(sorted(unknown))}")

    results: list[Result] = []

    def finish(result: Result) -> None:
        results.append(result)
        mark = "통과" if result.passed else "실패"
        print(
            f"{mark} {result.seconds:6.1f}초  {result.job.name}  {show(result.counts)}", flush=True
        )

    chosen = args.folders or folders
    together, alone = plan({name: files for name, files in folders.items() if name in chosen})
    started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="tests-", ignore_cleanup_errors=True) as name:
        workspace = Path(name)
        with ThreadPoolExecutor(args.jobs) as pool:
            # 끝난 것을 확인한 뒤에 다음 묶음을 맡긴다. 한꺼번에 맡기면 Ctrl+C를 눌러도 남은 묶음이 시작된다.
            waiting = iter(together)
            running = {pool.submit(run, job, workspace) for job in islice(waiting, args.jobs)}
            while running:
                done, running = wait(running, return_when=FIRST_COMPLETED)
                for work in done:
                    finish(work.result())
                running |= {pool.submit(run, job, workspace) for job in islice(waiting, len(done))}
        for job in alone:
            finish(run(job, workspace))

    failed = [result for result in results if not result.passed]
    for result in failed:
        print(f"\n===== {result.job.name}\n{result.output}")
    total = sum((result.counts for result in results), Counter())
    print(f"\n묶음 {len(results)}개 가운데 {len(failed)}개 실패. {show(total)}")
    print(f"걸린 시간 {time.perf_counter() - started:.0f}초")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
