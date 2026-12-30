"""모의 서버를 직접 띄운다: python -m mock_server --app concert --opens-in 30"""

from __future__ import annotations

import argparse
import threading

from mock_server.catalog import APPS, DEFAULT_PORTS, create_server
from mock_server.scenario import Scenario


def main() -> None:
    parser = argparse.ArgumentParser(description="예약 연습용 로컬 모의 서버")
    parser.add_argument("--app", choices=[*APPS, "all"], default="all")
    parser.add_argument("--opens-in", type=float, default=30.0, help="오픈까지 남은 초")
    parser.add_argument("--queue", type=int, default=0, help="앞에 있는 대기 인원")
    parser.add_argument("--captcha", action="store_true", help="보안문자 화면을 켠다")
    parser.add_argument("--seat-map", choices=["dom", "svg", "canvas"], default="dom")
    parser.add_argument("--layout", choices=["v1", "v2", "broken"], default="v1")
    parser.add_argument("--rivals", type=float, default=0.0, help="1초에 팔리는 좌석 수")
    parser.add_argument("--latency", type=float, default=0.0, help="응답 지연(초)")
    args = parser.parse_args()
    scenario = Scenario(
        opens_in=args.opens_in,
        queue_ahead=args.queue,
        captcha=args.captcha,
        seat_map=args.seat_map,
        layout=args.layout,
        rivals_per_second=args.rivals,
        latency=args.latency,
    )
    names = list(APPS) if args.app == "all" else [args.app]
    servers = [create_server(name, scenario, DEFAULT_PORTS[name]).start() for name in names]
    for server in servers:
        print(f"{server.app.title}: {server.base_url}/", flush=True)
    print("끝내려면 Ctrl+C를 누르세요.", flush=True)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        for server in servers:
            server.stop()


if __name__ == "__main__":
    main()
