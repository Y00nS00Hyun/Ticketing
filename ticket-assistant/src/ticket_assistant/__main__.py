"""실행 진입점."""

from __future__ import annotations

import argparse
import multiprocessing
import sys
import traceback
from pathlib import Path


def main() -> int:
    multiprocessing.freeze_support()
    parser = argparse.ArgumentParser(prog="ticket-assistant", description="예약 보조 앱")
    parser.add_argument(
        "--self-check",
        metavar="파일",
        type=Path,
        help="창을 띄우지 않고 주요 기능을 점검한 뒤 결과를 파일에 적고 끝낸다",
    )
    args = parser.parse_args()
    if args.self_check is not None:
        try:
            from ticket_assistant.selfcheck import run_self_check
        except Exception:
            # 실행 파일에 빠진 모듈은 여기서 드러난다. 그냥 두면 오류 창을 띄우고 사람을 기다린다.
            args.self_check.write_text(traceback.format_exc(), encoding="utf-8")
            return 1
        return run_self_check(args.self_check)
    from ticket_assistant.app import run

    return run()


if __name__ == "__main__":
    sys.exit(main())
