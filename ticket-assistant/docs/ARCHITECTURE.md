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

두 스레드는 `gui/bridge.py`의 `EngineBridge`를 통해서만 이야기한다. 화면에서는 `AppContext.bridge`로 부른다. 로그만 `LogFeed`를 거쳐 따로 넘어간다.

- **화면 → 엔진**: `EngineBridge`의 함수가 엔진에 일을 넘기고 바로 돌아온다. 일반 함수는 `Engine.call()`에, 코루틴은 `Engine.submit()`에 넘긴다. 이때 받은 `Future`는 `_watch(future, on_result, on_error)`에 맡긴다. 그래야 결과가 GUI 스레드의 콜백으로 오고, 오류가 `failed` 신호로 나와 사용자에게 보인다. 맡기지 않으면 오류가 로그에도 남지 않는다. `TicketAssistantError`는 그 글을 그대로 보여 주고, 다른 오류는 로그에 적은 뒤 정해진 안내만 보여 준다.
- **엔진 → 화면**: 엔진이 `EventBus`에 사건을 발행하면 `EngineBridge`가 받아 `happened(사건, SessionFlags)` 신호로 바꾼다. 세션의 상태값은 사건이 난 순간에 복사해서 넘긴다. 브라우저 상태나 끝난 예약처럼 진행 중인 세션이 없는 사건이면 `SessionFlags` 자리에 `None`이 온다.

양쪽이 함께 쓰는 객체는 다음과 같다.

- `Repository`는 부를 때마다 SQLite 연결을 새로 연다.
- `SystemClock`과 `ProviderRegistry`는 화면에서 읽기만 한다.
- `LogFeed`(`gui/log_feed.py`)는 로그를 모아 두고, '실행 로그' 화면이 0.25초마다 가져간다. `emit()`은 로그를 남긴 스레드에서 불리므로 여기서 위젯을 건드리면 안 된다.

앱을 조립하는 곳은 `app.py`의 `run()`이다. 자료 폴더, 로그, 중복 실행 방지, 저장소, 엔진, 창의 순서로 만든다. 저장소부터 창까지 만들다 실패하면 창 대신 이유를 알리고 끝낸다. Qt 슬롯이나 다른 스레드에서 아무도 처리하지 않은 오류는 로그에 남긴다.

## 2. 폴더

`src/ticket_assistant/` 아래의 구성이다.

| 폴더 | 맡은 일 | 불러 쓰는 것 |
|---|---|---|
| `models` | 예약, 프리셋, 오픈 규칙, 이력, 좌석 선호, 감시 작업과 회차 상태 (Pydantic) | `core.redaction` |
| `config` | 설정값, 파일 위치, 로그 설정 | `models`, `core.redaction` |
| `core` (바탕) | 상태 머신, 정책 판정, 사건, 오류, 비밀값 가리기, HTTP 요청, 날짜와 시각을 적는 방법 | `models` |
| `core` (흐름) | `session.py`는 예약 한 건, `orchestrator.py`는 여러 건을 관리 | 바탕, `models`, `adapters`, `browser`, `services`, `config` |
| `adapters` | 예약처별 주소, 화면 해석 방법, 허용 범위, 회차 조회 | `core` 바탕, `models` |
| `browser` | 브라우저 실행, 탭 추적, 화면 읽기 | `adapters.base`, `config`, `core` 바탕 |
| `services` | 시각, 오픈 타이머, 저장소, 알림음, 회차 비교, 지점별 오픈 규칙, 취소표 감시 | `models`, `config`, `core` 바탕, `adapters`, `repositories` |
| `repositories` | 취소표 감시의 작업, 회차 상태, 이력, 알림 기록 | `models`, `services.repository` |
| `vision` | 배치도에서 좌석 찾기와 추천 | `models` |
| `gui` | 창과 화면 10개 | `browser`를 뺀 나머지, `mock_server`(연습하기) |

`mock_server/`는 연습·시험용 예약 사이트다. 표준 라이브러리만 쓰고, 자동 사용자(`autopilot.py`)만 앱의 코드를 불러 쓴다. 앱에서는 '연습하기' 화면과 자체 점검만 이 서버를 켠다.

특정 사이트의 이름, 주소, 화면 구조는 `adapters`에만 있다. 다른 폴더에 등록된 예약처의 이름이나 도메인이 들어가면 `tests/unit/test_safety_rules.py`가 실패한다.

## 3. 예약 한 건의 흐름

사용자가 '대기 시작'을 누르면 `Orchestrator.start()`가 예약처와 정책을 확인하고 `ReservationSession`을 하나 만든다. 괄호 안은 기본값이다.

1. **주소 확인**: 예약 주소가 그 예약처의 공식 도메인인지 본다. 아니면 기다리지 않고 `FAILED`로 끝낸다. 앱 전용 Chromium을 쓰는데 설치돼 있지 않을 때도 여기서 끝난다.
2. **오픈 대기**: `OpeningTimer`가 최대 1초마다 현재 시각을 다시 읽는다. 절전에서 깨어나거나 시계가 바뀌어도 어긋나지 않는다. 정해 둔 시각(10분·3분·1분·10초 전)에 알린다.
3. **로그인**: 로그인이 필요한 예약처면 오픈 전(10분 전)에 로그인 화면을 열고 '로그인 완료'를 기다린다. 누르지 않아도 오픈 시각이 되면 넘어간다.
4. **브라우저 준비**: 오픈 직전(60초 전)에 브라우저와 탭을 마련한다. 로그인할 때 연 것이 있으면 그대로 쓴다.
5. **페이지 열기**: 오픈 시각에 예약 페이지를 한 번 연다. 네트워크 오류와 5xx 응답만 간격을 늘려 다시 시도한다(모두 3번, 2초·4초 뒤, `Retry-After`가 더 길면 그만큼, 최대 30초). 403·429·451은 다시 시도하지 않고 멈춘다.
6. **따라가기**: 화면 읽기가 켜져 있으면 0.4초마다 화면을 읽어 단계를 옮긴다. 꺼져 있으면 사용자가 앱의 버튼으로 단계를 기록한다.
7. **마무리**: 결과와 단계별 시각을 이력에 남기고 `SessionFinished`를 발행한다.

설정에서 '평소 쓰는 기본 브라우저'를 고르면 주소를 운영체제에 넘기기만 한다. 이때는 4번을 건너뛰고, 화면을 읽지 못하므로 단계는 버튼으로만 기록한다.

'긴급 중단'은 모든 세션을 곧바로 `STOPPED`로 바꾼다. 브라우저 창은 사용자가 쓰고 있을 수 있어 닫지 않는다.

앱을 끝내면 앱이 관리하는 브라우저도 닫힌다. 결제하던 창이 사라지지 않도록, 열린 페이지가 있으면 먼저 묻는다. 이렇게 멈춘 예약은 켜진 상태로 저장해 두고 다음 실행 때 이어서 기다린다(`MainWindow.resume_waiting()`). 오픈 시각이 5분 넘게 지났거나 설정에서 '앱을 다시 열면 기다리던 예약 이어서 기다리기'를 껐으면 이어 가지 않는다. 연습 예약은 모의 서버가 함께 사라지므로 앱을 켤 때 지운다.

## 4. 상태

상태는 `core/state_machine.py`의 `StateMachine`으로만 바꾼다. 허용된 전이는 `TRANSITIONS` 표에 있다.

```text
IDLE
 → INITIALIZING
 → WAITING_FOR_OPEN          오픈 전에는 LOGIN_REQUIRED와 오갈 수 있다
 → LOGIN_REQUIRED, QUEUE_WAITING, AUTH_REQUIRED, SEAT_MAP_READY, USER_SELECTION
                             오픈 뒤에는 이 다섯 상태를 자유롭게 오간다
 → USER_CONFIRMATION         USER_SELECTION에서만 들어온다. 위의 다섯 상태로 돌아갈 수 있다
 → COMPLETED                 USER_CONFIRMATION에서만 들어온다
```

- `FAILED`와 `STOPPED`는 진행 중인 모든 상태에서 갈 수 있다. 끝난 세션은 `IDLE`로만 돌아간다.
- `transition()`은 표에 없는 전이를 거부한다.
- `advance()`는 화면을 읽는 사이에 지나간 단계를 채운다. 채운 단계는 이력에 '(추정)'으로 남는다.

상태를 더할 때는 `State`와 `TRANSITIONS`만으로 부족하다. 다음 곳도 함께 고친다.

| 고칠 곳 | 빠뜨리면 |
|---|---|
| `core/state_machine.py`의 `_LABELS`, `gui/widgets.py`의 `BADGE_COLORS` | 대시보드가 그 예약을 그리다 멈춘다. 이유는 로그에만 남는다 |
| `core/session.py`의 `_OPENED_STATES` | 예약 페이지를 연 뒤에 단계를 기록하는 버튼이 나오지 않는다 |
| `gui/pages/dashboard.py`의 `_STEP_OF` | 진행 단계 줄에 표시되지 않는다 |
| `adapters/base.py`의 `PageKind`, `ReservationSession._apply()` | 화면을 읽어도 그 상태로 가지 않는다 |
| `tests/unit/test_state_machine.py`의 `REQUIRED` | 시험이 실패한다 |

## 5. 예약처별 허용 범위

`ProviderAdapter`마다 `ProviderPolicy`가 있고, 기능마다 세 판정 가운데 하나를 선언한다.

| 판정 | 처음 상태 | 사용자가 바꿀 수 있나 |
|---|---|---|
| `ALLOWED` | 켜짐 | 끌 수 있다 |
| `UNVERIFIED` | 꺼짐 | 약관을 확인했다고 답해야 켜진다 |
| `PROHIBITED` | 꺼짐 | 켤 수 없다 |

선언하지 않은 기능은 `PROHIBITED`로 본다. 자동 조작(`LOCAL_AUTOMATION`)은 `is_local`인 Adapter만 선언할 수 있고, 다른 Adapter가 선언하면 앱이 시작할 때 오류가 난다.

취소표 감시(`WATCH_AVAILABILITY`)는 `ALLOWED`일 때만 켜진다. `UNVERIFIED`이면 사용자가 동의해도 켤 수 없다. `is_local`이 아닌 Adapter가 `ALLOWED`로 선언하려면 근거 주소와 확인한 날짜가 있어야 하고, 없으면 앱이 시작할 때 오류가 난다.

Adapter가 정하는 것은 다음과 같다. 누르거나 입력하는 함수는 없다.

| 정하는 것 | 이름 |
|---|---|
| 예약 주소가 공식 도메인인지 | `hosts`, `accepts_url()` |
| 오픈 전에 로그인 화면을 열지 | `needs_login`. 정하지 않으면 연다 |
| 오픈 전에 열 로그인 주소 | `login_url()`. 보통 `official_url`이고, 비어 있으면 예약 주소다 |
| 화면에서 읽을 것 | `probes`(요소), `wants_text`(화면의 글 전체) |
| 읽은 결과의 뜻 | `classify()`. `PageSnapshot`을 받아 `PageAssessment`를 돌려준다. 로그인, 대기열, 좌석 배치도 같은 종류(`PageKind`)와 대기 순번, 회차가 들어 있다 |
| 모르는 화면이 이어지면 멈출지 | `strict_layout`. 정하지 않으면 멈추지 않는다 |
| 취소표 감시가 회차를 읽는 방법 | `availability_source()`. 정하지 않으면 감시할 수 없다 |
| 지점마다 오픈 시각이 다를 때 그 처음 값 | `opening_rules`. 앱을 처음 켤 때 한 번 저장하고, 그 뒤로는 사용자가 고친다 |

`PageSnapshot`에는 주소, 제목, HTTP 상태가 늘 들어 있다. 나머지는 `probes`나 `wants_text`로 읽겠다고 한 것만 들어 있다. 적지 않은 요소를 `classify()`에서 물으면 언제나 없는 것으로 나온다.

`opening_rules`를 저장했다는 표시(`opening-rules-seeded`)는 모든 예약처가 함께 쓴다. 그래서 앱을 한 번이라도 켠 PC에는 나중에 더한 예약처의 값이 저장되지 않는다.

### 새 예약처 추가하기

1. `adapters/`에 `GenericAdapter`를 상속한 클래스를 만든다. `melon_ticket.py`가 짧은 예다. `id`, `display_name`, `reservation_types`, `official_url`, `hosts`를 정한다. 로그인 없이 예약하는 곳이면 `needs_login = False`도, 지점마다 오픈 시각이 다르면 `opening_rules`도 둔다. 두 가지는 `keyescape.py`에 예가 있다. `OpeningRule`의 `provider`에는 `id`를 똑같이 적는다.
2. `policy`를 선언한다. 부모의 선언을 통째로 대신하므로 `*open_and_alert()`도 함께 넣는다. 빠뜨리면 예약 페이지를 열지 못한다. 화면을 읽어도 된다는 근거가 없으면 `*reading(PolicyStatus.UNVERIFIED, ...)`로 둔다. `ALLOWED`로 선언하면 `tests/unit/test_policy.py`가 실패한다. 실제 예약처는 처음에 페이지 열기와 알림만 켜 둔다는 시험이므로, 근거가 있으면 시험도 함께 고친다.
3. 확인한 날짜, 주소, 인용문을 [PROVIDER_POLICY.md](PROVIDER_POLICY.md)에 적는다.
4. `adapters/registry.py`의 `default_registry()`에 넣는다.
5. `tests/unit/test_adapters.py`에 화면 분류 시험을 더한다. `tests/e2e/test_real_providers.py`의 `SITES`에 주소를 넣으면 가짜 응답으로 여는 과정이 시험된다. 예약처 목록을 적어 둔 `tests/gui/test_plan_editor.py`와 오픈 규칙 개수를 적어 둔 `tests/gui/test_schedule.py`도 맞춘다.

글자로 짐작하지 못한 화면은 `UNKNOWN`으로 두면 된다. 단계를 사용자가 버튼으로 넘긴다. 화면 구조를 정확히 아는 예약처만 `strict_layout`을 켠다. 켜면 모르는 화면이 8초 이어질 때 구조가 바뀐 것으로 보고 멈춘다.

## 6. 브라우저

`browser/manager.py`가 Playwright로 브라우저를 켜고 끈다. 앱 전용 Chromium이나 설치된 Chrome·Edge를 쓴다.

- **확인창**: 모든 탭에 아무 일도 하지 않는 `dialog` 리스너를 둔다. 리스너가 없으면 Playwright가 사이트의 확인창을 자동으로 취소한다.
- **팝업**: 예약 탭에서 열린 팝업을 추적해 마지막에 열린 창을 현재 화면으로 본다.
- **받은 파일**: Playwright는 사용자가 받은 파일을 브라우저를 닫을 때 지운다. 그래서 `_keep_download()`가 사용자의 다운로드 폴더에 저장하고 `FileDownloaded`로 알린다. 폴더는 `app.py`의 `downloads_folder()`가 정한다.
- **켜고 끄기**: 한 번에 하나씩, 시작한 일은 끝까지 한다(`_one_at_a_time`). 켜는 중에 예약을 중단해도 주인 없는 브라우저가 남지 않는다.
- **로그인 유지**: 기본은 꺼져 있다. 이때는 시크릿 창처럼 쿠키를 메모리에만 둔다. 브라우저가 강제로 끝나 임시 프로필이 남아도 그 안에 로그인 정보는 없다. 켜면 `browser-profile/`에 쿠키가 남고, 끄면 그 폴더를 지운다. 브라우저가 떠 있는 동안은 지울 수 없어서, 앱을 켜고 끌 때와 앱의 버튼으로 브라우저를 닫을 때도 다시 확인한다. 사용자가 창을 직접 닫았으면 늦어도 앱을 끌 때 지운다. 창 없는 모드에서는 쿠키가 암호화되지 않아 함께 쓸 수 없게 막았다.
- **갑자기 닫혔을 때**: 브라우저나 그것을 다루는 드라이버(`node.exe`)가 끝나면 진행 중인 예약에 알린다. 예약 페이지를 열기 전이면 앱이 늦어도 오픈 시각에는 저절로 다시 켠다. 연 뒤에는 사용자가 '페이지 다시 열기'를 눌러야 켠다.
- **멈췄을 때**: 브라우저를 닫기 시작하고 5초 안에 끝나지 않으면 드라이버에게 강제로 끝내게 하고 3초만 더 기다린다. PC가 아주 바쁘면 강제로 끝낸 프로세스도 한참 뒤에 사라지므로, 나머지는 드라이버에 맡기고 넘어간다.
- **켜지는 중에 앱을 끝낼 때**: 9초까지 기다려도 닫지 못하면 드라이버의 입력을 끊는다. 드라이버는 켜던 브라우저를 정리하고 스스로 끝난다.

### 화면에서 읽는 것

화면 읽기가 켜져 있으면 `browser/observer.py`의 스크립트가 예약 탭에서 다음을 읽는다. 입력란의 값과 쿠키는 읽지 않는다.

- 페이지의 주소, 제목, HTTP 상태
- Adapter가 `probes`로 고른 요소의 표시 여부, 활성 여부, 글자, 지정한 속성
- `wants_text`를 켠 Adapter라면 화면의 글 전체(앞에서부터 4,000자)

실제 예약처는 모두 `GenericAdapter`를 상속해 `wants_text`가 켜져 있다. 결제 화면이라면 이름이나 연락처가 섞여 들어올 수 있으므로, `PageSnapshot`은 단계를 판정하는 데만 쓰고 저장하거나 로그에 남기지 않는다.

이와 별개로 `manager.py`는 '브라우저 상태' 화면에 보여 주려고 앱 브라우저의 모든 탭에서 제목과 주소를 읽는다. 사용자가 직접 연 탭도 들어가고, 화면 읽기를 꺼도 읽는다. 주소의 쿼리는 가린다.

## 7. 좌석 배치도

`vision/seat_detector.py`는 "색이 고르고 크기가 비슷한 작은 조각이 일정한 간격으로 놓인 것"을 좌석으로 본다. 배경색을 가정하지 않는다.

1. 밝기와 색이 거의 변하지 않는 면을 찾는다. 기준값 세 가지로 되풀이한다.
2. 좌석다운 크기와 모양인 조각에서 가장 흔한 크기만 남기고, 간격이 제각각인 조각(글자, 범례)을 버린다.
3. 찾은 좌석과 같은 색을 다시 찾아, 번호가 적혀 조각난 좌석을 되찾는다. 좌석이 너무 작으면 그림을 2~3배로 키워 다시 찾는다.
4. 비슷한 색끼리 묶는다. 회색 계열이거나 배경과 비슷하면 '예매 불가', 나머지는 '예매 가능'으로 본다. 화면에서 색마다 고칠 수 있다.
5. 좌석 바깥의 크고 네모난 면을 무대로 본다. 없으면 위쪽에 있다고 본다.
6. 좌석의 위치만으로 구역, 줄, 순번, 끊기지 않고 이어진 묶음을 정한다.

`vision/seat_ranker.py`는 무대와의 거리, 중앙, 통로 옆, 선호 등급(색), 선호 구역에 0~1점을 매기고 가중 평균을 낸다. 인원수만큼 이어진 자리를 점수가 높은 순서로, 서로 겹치지 않게 추천한다. '나란히 붙은 자리만 추천'을 끄면 떨어져 있어도 가까운 자리를 점수를 깎아 함께 넣는다.

정확도는 직접 그린 합성 이미지(`tests/vision`)와 Chromium이 그린 모의 서버의 배치도(`tests/e2e/test_seat_map_images.py`)로만 쟀다. 실제 예매 사이트의 배치도로 시험한 적은 없다.

## 8. 저장과 개인정보

자료는 `%LOCALAPPDATA%\TicketAssistant`에 둔다. 환경 변수 `TICKET_ASSISTANT_HOME`으로 바꿀 수 있다.

| 이름 | 내용 |
|---|---|
| `reservations.db` | 예약, 프리셋, 오픈 규칙, 이력, 설정, 취소표 감시 (SQLite) |
| `reservations.v1.db` | 자료의 구조를 바꾸기 전에 남긴 사본. 30일이 지나거나 이력을 지우면 함께 지운다 |
| `logs/` | 실행 로그. 1MB씩, 지난 파일은 5개까지 |
| `sounds/` | 알림음. 처음 울릴 때 만든다 |
| `browser-profile/` | 로그인 쿠키. 로그인 유지를 켠 동안만 있다 |
| `app.lock` | 중복 실행 방지 |

브라우저 자체는 Playwright의 공용 폴더(`%LOCALAPPDATA%\ms-playwright`)에 있다.

표마다 정렬과 검색에 쓰는 열을 몇 개 두고, 전체 내용은 Pydantic 모델의 JSON을 `payload` 열에 넣는다. 더 새로운 버전이 만든 파일은 열지 않는다.

감시 자료는 `repositories/`의 두 저장소가 쓴다. 응답 하나로 바뀌는 것을 한꺼번에 저장해야 하므로, 쓰는 함수는 `Repository.connect()`로 연 연결을 받는다.

- **표의 열을 바꿀 때**: `services/repository.py`의 `_STEPS` 끝에 바꾸는 SQL을 한 단계로 더한다. 앞의 단계는 고치지 않는다. 버전 번호(`SCHEMA_VERSION`)는 단계의 수다. 앱을 켤 때 사본을 남긴 다음 지금의 버전에서 한 단계씩 올린다.
- **모델의 필드를 바꿀 때**: 저장된 JSON도 읽을 때마다 지금의 모델로 검사한다.
  - 새 필드에는 기본값을 둔다. 기본값이 없으면 예전 자료를 읽지 못한다.
  - 이름을 바꾸거나 검사를 엄격하게 할 때는 열이 그대로여도 `payload`를 고치는 단계를 `_STEPS`에 더한다. 앱은 버전 번호로만 옛 자료를 알아본다.
  - 필드 이름은 코드에 글자로도 적혀 있다. `PlanEditor._build()`의 `values`, `model_copy(update=...)`에 넘기는 이름, `model_dump(exclude=...)`, `Repository.set_armed()`의 `$.armed`를 함께 고친다. 모델은 모르는 이름을 오류 없이 버리므로, 빠뜨리면 새로 입력한 값이 조용히 사라진다. 프리셋에도 있는 필드면 `ReservationPreset`도 같이 바꾼다.
  - 예약, 이력, 설정을 읽지 못하면 앱이 켜지지 않는다. 프리셋이나 오픈 규칙을 읽지 못하면 그것을 쓰는 창만 열리지 않고, 이유는 로그에 남는다. 감시 작업을 읽지 못하면 그 작업만 빼고 감시 이력에 남긴다.

비밀번호, 쿠키, 카드 번호를 담는 열은 없다. 예약 주소에 계정 정보가 있거나 메모에 카드 번호가 있으면 저장하지 않는다. 파일과 화면의 로그는 모두 `core/redaction.py`를 거쳐 주소의 비밀값, 토큰, 이메일, 전화번호, 카드 번호를 가린다. 지역 번호와 070 번호는 줄표나 빈칸으로 나눠 적은 것만 알아본다.

## 9. 시각

앱을 켤 때와 30분마다 `services/clock.py`가 표준 시각 서버(SNTP)와의 차이를 재고, `Engine.check_time()`이 그 값을 `SystemClock.offset_seconds`에 넣는다. 카운트다운과 여는 시각에는 이 값이 더해진다.

서버에 연결하지 못했거나 설정에서 '표준 시각과의 차이를 카운트다운에 반영하기'를 껐으면 0을 넣어 PC 시계를 그대로 쓴다. PC의 시계 설정은 어느 경우에도 바꾸지 않는다.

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
4. **시험**: `tests/unit/test_safety_rules.py`가 앱 코드에서 조작 함수, 요청 변조 함수, 탐지 회피 도구를 찾는다. `gui/`에는 `fill()`, `type()`처럼 이름이 같은 Qt 함수가 있어, 앞의 두 가지 대신 `playwright`라는 글자가 없는지를 본다.
5. **배포**: 실행 파일과 wheel에는 `autopilot.py`를 넣지 않는다.

## 12. 시험과 실행 파일

### 시험 돌리기

`scripts/run_tests.py`가 시험을 묶음으로 나눠 pytest 여러 개를 동시에 돌린다. `e2e`와 `gui`는 파일마다, 나머지는 폴더마다 한 묶음이다. `tests/` 아래의 시험 파일을 모두 찾으므로 새 파일을 따로 등록하지 않아도 된다. 화면의 응답 시간을 재는 `gui/test_responsiveness.py`는 마지막에 혼자 돈다.

### 실행 파일 만들기

`scripts/build.py`가 PyInstaller로 `dist/Ticket Assistant` 폴더를 만든다. 순서는 다음과 같다.

1. PATH에 Windows 폴더만 남기고 PyInstaller를 부른다. 그대로 두면 이 PC에 깔린 Git이나 Java의 DLL이 섞여 들어온다.
2. 만든 파일의 목록을 읽어 확인한다. `autopilot.py`나 앱이 쓰지 않는 패키지가 들어 있으면 멈춘다.
3. 함께 배포하는 라이브러리의 라이선스 전문을 `licenses` 폴더에 모으고, 앱과 함께 가야 하는 안내(`NOTICE.txt`)를 넣는다. 자세한 내용은 [LICENSES.md](LICENSES.md)에 있다.
4. 만든 exe를 `--self-check`로 돌려 결과를 보여 준다.

자체 점검(`selfcheck.py`)은 창을 띄우지 않고, 임시 폴더와 이 PC 안의 모의 서버만 쓴다. 글꼴과 아이콘, 저장소, 좌석 분석, 모든 화면, 브라우저로 하는 모의 예약 한 건, 종료의 순서로 지나간다. 실패하면 거기서 멈추고 원인과 로그를 보고서에 적는다. 소스에서도 돌릴 수 있다.

```powershell
uv run ticket-assistant --self-check 결과.txt
```
