# 구조

코드를 고치는 사람을 위한 문서다. 앱이 어떤 조각으로 나뉘고, 예약 한 건이 그 사이를 어떻게 지나가는지 적었다.
지켜야 할 규칙은 [CLAUDE.md](../CLAUDE.md), 사이트별 허용 범위와 근거는 [PROVIDER_POLICY.md](PROVIDER_POLICY.md)에 있다.

## 1. 스레드

앱은 두 스레드로 움직인다. 화면은 GUI 스레드가, 예약과 브라우저는 엔진 스레드가 맡는다.

| 스레드 | 맡은 일 | 코드 |
|---|---|---|
| GUI (Qt) | 화면, 데스크톱 알림, 소리 | `gui/` |
| 엔진 (asyncio) | 예약 진행, 브라우저, 시각 확인 | `engine.py`, `core/`, `browser/` |
| 좌석 분석 (작업 스레드 1개) | 배치도 인식과 추천 | `gui/analysis.py`가 `vision/`을 부른다 |

두 스레드는 `gui/bridge.py`의 `EngineBridge`를 통해서만 이야기한다.

- **화면 → 엔진**: `EngineBridge`의 함수가 `Engine.call()`이나 `Engine.submit()`으로 일을 넘기고 바로 돌아온다. 결과가 나오면 GUI 스레드에서 콜백을 부른다.
- **엔진 → 화면**: 엔진이 `EventBus`에 사건을 발행하면 `EngineBridge`가 받아 `happened(사건, SessionFlags)` 신호로 바꾼다. 세션의 상태값은 사건이 난 순간에 복사해서 넘긴다.

양쪽이 함께 쓰는 객체는 셋이다. `Repository`는 부를 때마다 SQLite 연결을 새로 열고, `SystemClock`과 `ProviderRegistry`는 화면에서 읽기만 한다.

앱을 조립하는 곳은 `app.py`의 `run()`이다. 자료 폴더, 로그, 중복 실행 방지, 저장소, 엔진, 창의 순서로 만든다.

## 2. 폴더

`src/ticket_assistant/` 아래의 구성이다.

| 폴더 | 맡은 일 | 불러 쓰는 것 |
|---|---|---|
| `models` | 예약, 프리셋, 오픈 규칙, 이력, 좌석 선호, 감시 작업과 회차 상태 (Pydantic) | `core.redaction` |
| `config` | 설정값, 파일 위치, 로그 설정 | `models`, `core.redaction` |
| `core` (바탕) | 상태 머신, 정책 판정, 사건, 오류, 비밀값 가리기, 날짜와 시각을 적는 방법 | `models` |
| `core` (흐름) | `session.py`는 예약 한 건, `orchestrator.py`는 여러 건을 관리 | 바탕, `adapters`, `browser`, `services`, `config` |
| `adapters` | 예약처별 주소, 화면 해석 방법, 허용 범위 | `core.policy`, `models` |
| `browser` | 브라우저 실행, 탭 추적, 화면 읽기 | `adapters.base`, `config`, `core` 바탕 |
| `services` | 시각, 오픈 타이머, 저장소, 알림음, 회차 비교, 지점별 오픈 규칙 | `models`, `config`, `core.events` |
| `repositories` | 취소표 감시의 작업, 회차 상태, 이력, 알림 기록 | `models`, `services.repository` |
| `vision` | 배치도에서 좌석 찾기와 추천 | `models` |
| `gui` | 창과 화면 10개 | `browser`를 뺀 나머지 |

`mock_server/`는 앱과 별개인 연습·시험용 예약 사이트다. 표준 라이브러리만 쓰고, 자동 사용자(`autopilot.py`)만 앱의 코드를 불러 쓴다.

특정 사이트의 주소나 화면 구조는 `adapters`에만 있다. `core`, `browser`, `vision`, `config`, `models`에 사이트 이름이 들어가면 `tests/unit/test_safety_rules.py`가 실패한다.

## 3. 예약 한 건의 흐름

사용자가 '대기 시작'을 누르면 `Orchestrator.start()`가 예약처와 정책을 확인하고 `ReservationSession`을 하나 만든다. 괄호 안은 기본값이다.

1. **주소 확인**: 예약 주소가 그 예약처의 공식 도메인인지 본다. 아니면 시작하지 않는다.
2. **오픈 대기**: `OpeningTimer`가 최대 1초마다 현재 시각을 다시 읽는다. 절전에서 깨어나거나 시계가 바뀌어도 어긋나지 않는다. 정해 둔 시각(10분·3분·1분·10초 전)에 알린다.
3. **로그인**: 로그인이 필요한 예약처면 오픈 전(10분 전)에 로그인 화면을 열고 '로그인 완료'를 기다린다. 누르지 않아도 오픈 시각이 되면 넘어간다.
4. **브라우저 준비**: 오픈 직전(60초 전)에 브라우저를 켜고 빈 탭을 마련한다.
5. **페이지 열기**: 오픈 시각에 예약 페이지를 한 번 연다. 네트워크 오류와 5xx 응답만 간격을 늘려 다시 시도한다(모두 3번, 2초·4초 뒤, `Retry-After`가 더 길면 그만큼, 최대 30초). 403·429·451은 다시 시도하지 않고 멈춘다.
6. **따라가기**: 화면 읽기가 켜져 있으면 0.4초마다 화면을 읽어 단계를 옮긴다. 꺼져 있으면 사용자가 앱의 버튼으로 단계를 기록한다.
7. **마무리**: 결과와 단계별 시각을 이력에 남기고 `SessionFinished`를 발행한다.

설정에서 '평소 쓰는 기본 브라우저'를 고르면 주소를 운영체제에 넘기기만 한다. 이때는 4번을 건너뛰고, 화면을 읽지 못하므로 단계는 버튼으로만 기록한다.

'긴급 중단'은 모든 세션을 곧바로 `STOPPED`로 바꾼다. 브라우저 창은 사용자가 쓰고 있을 수 있어 닫지 않는다. 앱을 끝내서 멈춘 예약은 켜진 상태로 저장해 두고 다음 실행 때 이어서 기다린다. 오픈 시각이 5분 넘게 지났으면 이어 가지 않는다.

## 4. 상태

상태는 `core/state_machine.py`의 `StateMachine`으로만 바꾼다. 허용된 전이는 `TRANSITIONS` 표에 있다.

```text
IDLE
 → INITIALIZING
 → WAITING_FOR_OPEN          오픈 전에는 LOGIN_REQUIRED와 오갈 수 있다
 → LOGIN_REQUIRED, QUEUE_WAITING, AUTH_REQUIRED, SEAT_MAP_READY, USER_SELECTION
                             오픈 뒤에는 이 다섯 상태를 자유롭게 오간다
 → USER_CONFIRMATION         USER_SELECTION에서만 들어온다. 다시 고르러 돌아갈 수 있다
 → COMPLETED                 USER_CONFIRMATION에서만 들어온다
```

- `FAILED`와 `STOPPED`는 진행 중인 모든 상태에서 갈 수 있다. 끝난 세션은 `IDLE`로만 돌아간다.
- `transition()`은 표에 없는 전이를 거부한다.
- `advance()`는 화면을 읽는 사이에 지나간 단계를 채운다. 채운 단계는 이력에 '(추정)'으로 남는다.

## 5. 예약처별 허용 범위

`ProviderAdapter`마다 `ProviderPolicy`가 있고, 기능마다 세 판정 가운데 하나를 선언한다.

| 판정 | 처음 상태 | 사용자가 바꿀 수 있나 |
|---|---|---|
| `ALLOWED` | 켜짐 | 끌 수 있다 |
| `UNVERIFIED` | 꺼짐 | 약관을 확인했다고 답해야 켜진다 |
| `PROHIBITED` | 꺼짐 | 켤 수 없다 |

선언하지 않은 기능은 `PROHIBITED`로 본다. 자동 조작(`LOCAL_AUTOMATION`)은 `is_local`인 Adapter만 선언할 수 있고, 다른 Adapter가 선언하면 앱이 시작할 때 오류가 난다.

취소표 감시(`WATCH_AVAILABILITY`)는 `ALLOWED`일 때만 켜진다. `UNVERIFIED`이면 사용자가 동의해도 켤 수 없다. `is_local`이 아닌 Adapter가 `ALLOWED`로 선언하려면 근거 주소와 확인한 날짜가 있어야 하고, 없으면 앱이 시작할 때 오류가 난다.

Adapter가 하는 일은 `classify()` 하나다. `PageObserver`가 읽은 `PageSnapshot`을 받아 로그인, 대기열, 좌석 배치도 같은 `PageKind`로 바꾼다. 누르거나 입력하는 함수는 없다.

### 새 예약처 추가하기

1. `adapters/`에 `GenericAdapter`를 상속한 클래스를 만든다. `keyescape.py`가 가장 짧은 예다. `id`, `display_name`, `reservation_types`, `official_url`, `hosts`, `needs_login`을 정한다.
2. `policy`를 선언한다. 허용된다는 근거가 없으면 `reading(PolicyStatus.UNVERIFIED, ...)`로 둔다.
3. 확인한 날짜, 주소, 인용문을 [PROVIDER_POLICY.md](PROVIDER_POLICY.md)에 적는다.
4. `adapters/registry.py`의 `default_registry()`에 넣는다.
5. `tests/unit/test_adapters.py`에 화면 분류를, `tests/e2e/test_real_providers.py`에 가짜 응답으로 여는 과정을 시험한다.

글자로 짐작하지 못한 화면은 `UNKNOWN`으로 두면 된다. 단계를 사용자가 버튼으로 넘긴다. 화면 구조를 정확히 아는 예약처만 `strict_layout`을 켠다. 켜면 모르는 화면이 8초 이어질 때 구조가 바뀐 것으로 보고 멈춘다.

## 6. 브라우저

`browser/manager.py`가 Playwright로 브라우저를 켜고 끈다. 앱 전용 Chromium이나 설치된 Chrome·Edge를 쓴다.

- **확인창**: 모든 탭에 아무 일도 하지 않는 `dialog` 리스너를 둔다. 리스너가 없으면 Playwright가 사이트의 확인창을 자동으로 취소한다.
- **팝업**: 예약 탭에서 열린 팝업을 추적해 마지막에 열린 창을 현재 화면으로 본다.
- **켜고 끄기**: 한 번에 하나씩, 시작한 일은 끝까지 한다(`_one_at_a_time`). 켜는 중에 예약을 중단해도 주인 없는 브라우저가 남지 않는다.
- **로그인 유지**: 기본은 꺼져 있다. 켜면 `browser-profile/`에 쿠키가 남는다. 창 없는 모드에서는 쿠키가 암호화되지 않아 함께 쓸 수 없게 막았다.
- **갑자기 닫혔을 때**: 브라우저나 그것을 다루는 드라이버(`node.exe`)가 끝나면 진행 중인 예약에 알린다. 사용자가 '페이지 다시 열기'를 누르면 새로 켠다.
- **멈췄을 때**: 브라우저를 닫기 시작하고 5초 안에 끝나지 않으면 드라이버에게 강제로 끝내게 하고 3초만 더 기다린다. PC가 아주 바쁘면 강제로 끝낸 프로세스도 한참 뒤에 사라지는데, 그때까지의 뒷정리(임시 폴더 지우기)는 드라이버가 혼자 마치고 끝난다.

`browser/observer.py`의 스크립트는 요소의 표시 여부, 활성 여부, 글자, 지정한 속성만 읽는다. 입력란의 값과 쿠키는 읽지 않는다.

## 7. 좌석 배치도

`vision/seat_detector.py`는 "색이 고르고 크기가 비슷한 작은 조각이 일정한 간격으로 놓인 것"을 좌석으로 본다. 배경색을 가정하지 않는다.

1. 밝기와 색이 거의 변하지 않는 면을 찾는다. 기준값 세 가지로 되풀이한다.
2. 좌석다운 크기와 모양인 조각에서 가장 흔한 크기만 남기고, 간격이 제각각인 조각(글자, 범례)을 버린다.
3. 찾은 좌석과 같은 색을 다시 찾아, 번호가 적혀 조각난 좌석을 되찾는다. 좌석이 너무 작으면 그림을 2~3배로 키워 다시 찾는다.
4. 비슷한 색끼리 묶는다. 회색 계열이거나 배경과 비슷하면 '예매 불가', 나머지는 '예매 가능'으로 본다. 화면에서 색마다 고칠 수 있다.
5. 좌석 바깥의 크고 네모난 면을 무대로 본다. 없으면 위쪽에 있다고 본다.
6. 좌석의 위치만으로 구역, 줄, 순번, 끊기지 않고 이어진 묶음을 정한다.

`vision/seat_ranker.py`는 무대와의 거리, 중앙, 통로 옆, 선호 등급(색), 선호 구역에 0~1점을 매기고 가중 평균을 낸다. 인원수만큼 이어진 자리를 점수가 높은 순서로, 서로 겹치지 않게 추천한다.

정확도는 직접 그린 합성 이미지로만 쟀다. 실제 예매 사이트의 배치도로 시험한 적은 없다.

## 8. 저장과 개인정보

자료는 `%LOCALAPPDATA%\TicketAssistant`에 둔다. 환경 변수 `TICKET_ASSISTANT_HOME`으로 바꿀 수 있다.

| 이름 | 내용 |
|---|---|
| `reservations.db` | 예약, 프리셋, 오픈 규칙, 이력, 설정, 취소표 감시 (SQLite) |
| `reservations.v1.db` | 자료의 구조를 바꾸기 전에 남긴 사본. 30일이 지나거나 이력을 지우면 함께 지운다 |
| `logs/` | 실행 로그. 1MB씩, 지난 파일은 5개까지 |
| `sounds/` | 알림음. 처음 울릴 때 만든다 |
| `browser-profile/` | 로그인 유지를 켰을 때만 생긴다 |
| `app.lock` | 중복 실행 방지 |

브라우저 자체는 Playwright의 공용 폴더(`%LOCALAPPDATA%\ms-playwright`)에 있다.

표마다 정렬과 검색에 쓰는 열을 몇 개 두고, 전체 내용은 Pydantic 모델의 JSON을 `payload` 열에 넣는다. 구조를 바꿀 때는 `services/repository.py`의 `_STEPS`에 바꾸는 문장을 한 단계로 더한다. 앱을 켤 때 사본을 남긴 다음 지금의 버전에서 한 단계씩 올린다. 더 새로운 버전이 만든 파일은 열지 않는다.

감시 자료는 `repositories/`의 두 저장소가 쓴다. 응답 하나로 바뀌는 것을 한꺼번에 저장해야 하므로, 쓰는 함수는 `Repository.connect()`로 연 연결을 받는다.

비밀번호, 쿠키, 카드 번호를 담는 열은 없다. 예약 주소에 계정 정보가 있거나 메모에 카드 번호가 있으면 저장하지 않는다. 파일과 화면의 로그는 모두 `core/redaction.py`를 거쳐 주소의 비밀값, 토큰, 이메일, 전화번호, 카드 번호를 가린다.

## 9. 시각

`services/clock.py`가 표준 시각 서버(SNTP)와의 차이를 재서 `SystemClock.offset_seconds`에 넣는다. 카운트다운과 여는 시각에는 이 값이 더해진다. PC의 시계 설정은 바꾸지 않는다. 앱을 켤 때와 30분마다 확인하고, 연결하지 못하면 PC 시계를 그대로 쓴다.

## 10. 모의 서버

`mock_server/`에는 공연(`concert`), 방탈출(`escape`), 식당·시설(`booking`) 사이트가 있다. `127.0.0.1`에서만 열린다.

- `Scenario`로 오픈 시각, 로그인, 팝업, 대기열, 보안문자, 배치도 방식(버튼·SVG·캔버스), 화면 개편, 경쟁자를 정한다.
- `FaultPlan`으로 5xx, 403, 429, 연결 끊김, 지연을 일으킨다.
- `Ledger`가 선점, 만료, 중복, 취소, 회차 변경을 처리한다. 모든 변경을 하나의 잠금 안에서 하므로 동시에 요청해도 정원을 넘지 않는다.

앱의 '연습하기' 화면과 시험이 같은 서버를 쓴다.

## 11. 실제 사이트를 조작하지 않게 막는 장치

처음부터 끝까지 자동으로 예약하는 코드는 `mock_server/autopilot.py` 하나뿐이고, 시험에서만 쓴다. 다음 장치가 겹쳐서 막는다.

1. **코드 위치**: `src/ticket_assistant/`에는 누르거나 입력하는 코드가 없다.
2. **주소 검사**: 자동 사용자는 동작할 때마다 현재 주소가 이 PC(루프백)인지 확인한다.
3. **서버 확인**: 그 주소의 서버가 이 프로젝트의 모의 서버인지 응답으로 확인한다.
4. **시험**: `tests/unit/test_safety_rules.py`가 앱 코드 전체에서 조작 함수, 요청 변조, 탐지 회피 도구를 찾는다.
5. **배포**: 실행 파일과 wheel에는 `autopilot.py`를 넣지 않는다.

## 12. 시험과 실행 파일

### 시험 돌리기

`scripts/run_tests.py`가 시험을 묶음으로 나눠 pytest 여러 개를 동시에 돌린다. `e2e`와 `gui`는 파일마다, 나머지는 폴더마다 한 묶음이다. 폴더를 직접 읽으므로 새 시험 파일을 따로 등록하지 않아도 된다. 화면의 응답 시간을 재는 `gui/test_responsiveness.py`는 마지막에 혼자 돈다.

### 실행 파일 만들기

`scripts/build.py`가 PyInstaller로 `dist/Ticket Assistant` 폴더를 만든다. 순서는 다음과 같다.

1. PATH에 Windows 폴더만 남기고 PyInstaller를 부른다. 그대로 두면 이 PC에 깔린 Git이나 Java의 DLL이 섞여 들어온다.
2. 만든 파일의 목록을 읽어 확인한다. `autopilot.py`나 앱이 쓰지 않는 패키지가 들어 있으면 멈춘다.
3. 함께 배포하는 라이브러리의 라이선스 전문을 `licenses` 폴더에 모은다. 자세한 내용은 [LICENSES.md](LICENSES.md)에 있다.
4. 만든 exe를 `--self-check`로 돌려 결과를 보여 준다.

자체 점검(`selfcheck.py`)은 창을 띄우지 않고, 임시 폴더와 이 PC 안의 모의 서버만 쓴다. 글꼴과 아이콘, 저장소, 좌석 분석, 모든 화면, 브라우저로 하는 모의 예약 한 건, 종료의 순서로 지나간다. 실패하면 거기서 멈추고 원인과 로그를 보고서에 적는다. 소스에서도 돌릴 수 있다.

```powershell
uv run ticket-assistant --self-check 결과.txt
```
