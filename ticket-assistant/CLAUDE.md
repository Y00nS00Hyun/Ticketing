# Ticket Assistant 작업 안내

예약 일정 알림, 공식 페이지 열기, 좌석 배치도 분석을 하는 PySide6 데스크톱 앱이다.
구조는 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), 진행 상태는 [docs/PROGRESS.md](docs/PROGRESS.md)에 있다.

## 명령

uv가 PATH에 없으면 `python -m uv`로 부른다.

```powershell
uv sync                                  # 환경 설치
uv run playwright install chromium       # 앱이 쓸 브라우저 설치
uv run ticket-assistant                  # 앱 실행
uv run python -m mock_server             # 모의 서버 3종 실행
uv run python scripts/run_tests.py       # 전체 시험(묶음별 병렬 실행)
uv run pytest tests/unit -q              # 단위 시험만
uv run ruff check . ; uv run ruff format --check .
uv run python scripts/build.py           # 실행 파일 만들기와 자체 점검
```

## 넘지 않는 선

- `src/ticket_assistant/`에는 예약 페이지를 클릭하거나 입력하는 코드를 넣지 않는다. `tests/unit/test_safety_rules.py`가 검사한다.
- 자동 선택·결제는 `mock_server/autopilot.py`에만 두고, 매 동작 전에 루프백 주소와 모의 서버 응답을 확인한다.
- 보안문자 풀이, 대기열 우회, 비공개 API 호출, 탐지 회피는 만들지 않는다.
- 새 Provider의 기능은 근거가 없으면 `UNVERIFIED`로 선언한다. 근거는 [docs/PROVIDER_POLICY.md](docs/PROVIDER_POLICY.md)에 적는다.
- 시험은 실제 예약 사이트에 접속하지 않는다. 필요하면 Playwright `route`로 가짜 응답을 준다.
- 비밀번호, 쿠키, 카드 번호를 저장하거나 로그에 남기지 않는다. 로그는 `core/redaction.py`를 거친다.

## 코드 규칙

- 브라우저 객체는 엔진 스레드의 asyncio 루프에서만 만진다. GUI는 `gui/bridge.py`를 통해서만 엔진과 이야기한다.
- 공통 엔진(`core`, `browser`, `services`)은 특정 사이트의 주소나 선택자를 알지 못한다. 그런 정보는 `adapters`에만 둔다.
- 상태는 `StateMachine.transition()`으로만 바꾼다.
- 시각은 항상 시간대가 있는 `datetime`을 쓰고, 현재 시각은 주입된 `Clock`에서 얻는다.
- 이미지 파일은 `vision/image_io.py`로 읽는다. `cv2.imread`는 Windows에서 한글 경로를 열지 못한다.

## 시험

- `tests/unit`: 외부 자원 없음
- `tests/vision`: 좌석 인식 정확도
- `tests/integration`: 모의 서버 HTTP, SQLite, SNTP
- `tests/e2e`: 실제 Chromium과 로컬 모의 서버
- `tests/gui`: offscreen Qt
