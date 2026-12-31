"""모의 방탈출 사이트의 조회 주소와, 그것을 읽는 코드."""

import datetime as dt

import pytest

from mock_server.catalog import create_server
from mock_server.clock import ManualClock
from mock_server.scenario import Fault, Scenario
from mock_server.slots import BASE_DATE, SlotApp
from ticket_assistant.adapters import default_registry
from ticket_assistant.core.errors import AccessRestrictedError, AvailabilityReadError
from ticket_assistant.core.http_client import get
from ticket_assistant.models import AvailabilityStatus, SlotQuery

TOMORROW = dt.date(2027, 3, 2)
OPEN, SOLD_OUT, NOT_OPEN = "AVAILABLE", "SOLD_OUT", "NOT_OPEN"


@pytest.fixture
def serve():
    servers = []

    def start(clock=None, **scenario):
        server = create_server("escape", Scenario(**scenario), clock=clock).start()
        servers.append(server)
        return server, default_registry().get("mock_escape").availability_source(server.base_url)

    yield start
    for server in servers:
        server.stop()


def ask(server, product="lab", day=BASE_DATE) -> SlotQuery:
    return SlotQuery(server.base_url, product, day)


def times(source, query, status) -> list[str]:
    return [f"{slot.time:%H:%M}" for slot in source.read(query).slots if slot.status == status]


def test_products_and_slots_can_be_read_without_login(serve):
    server, source = serve(require_login=True, captcha=True, queue_ahead=100)
    assert [(p.id, p.title) for p in source.products()] == [
        ("lab", "연습 1호점 · 사라진 연구원"),
        ("train", "연습 2호점 · 자정의 열차"),
    ]
    assert times(source, ask(server, "train"), OPEN)[0] == "11:00"
    [first, *_] = source.read(ask(server)).slots
    assert (first.remaining, first.price) == (1, 24_000)


def test_sold_out_evening_opens_one_by_one(serve):
    clock = ManualClock()
    server, source = serve(clock, sold_out_from=dt.time(17, 30), cancel_every=10)
    query = ask(server, day=BASE_DATE + dt.timedelta(days=1))
    source.products()
    clock.advance(100)  # 감시할 조건을 고르는 동안에는 풀리지 않는다
    assert times(source, query, SOLD_OUT) == ["17:30", "19:00", "20:30"]
    clock.advance(9)
    assert len(times(source, query, SOLD_OUT)) == 3
    clock.advance(1)
    assert times(source, query, SOLD_OUT) == ["17:30", "19:00"]
    assert times(source, ask(server, "train"), SOLD_OUT) == ["17:40"], "다른 테마에서도 풀린다"
    clock.advance(100)
    assert times(source, query, SOLD_OUT) == []


def test_nothing_is_bookable_before_the_opening(serve):
    clock = ManualClock()
    server, source = serve(clock, opens_in=60)
    assert len(times(source, ask(server), NOT_OPEN)) == 8
    clock.advance(60)
    assert len(times(source, ask(server), OPEN)) == 8


def test_first_date_can_be_moved(serve):
    server, source = serve(first_date=TOMORROW, require_login=False)
    assert len(source.read(ask(server, day=TOMORROW)).slots) == 8
    with pytest.raises(AvailabilityReadError, match="404"):
        source.read(ask(server))
    page = get(f"{server.base_url}/?date={BASE_DATE}").body.decode()
    assert f"사라진 연구원 · {TOMORROW}" in page, "없는 날짜를 고르면 첫 날짜를 보여 준다"


@pytest.mark.parametrize("product", ["nothing", "../../my", "lab/2027-01-27"])
def test_unknown_theme_is_a_failure(serve, product):
    server, source = serve()
    with pytest.raises(AvailabilityReadError, match="404"):
        source.read(ask(server, product))


@pytest.mark.parametrize("kind", ["error500", "error503", "reset", "garbled"])
def test_temporary_trouble_can_be_asked_again(serve, kind):
    server, source = serve()
    server.app.faults.add(Fault(kind, "/api/slots/lab"))
    with pytest.raises(AvailabilityReadError):
        source.read(ask(server))
    assert times(source, ask(server), OPEN)


@pytest.mark.parametrize(
    "kind", ["blocked403", "limited429", "blocked451", "moved302", "login_page"]
)
def test_refusal_is_told_apart_from_trouble(serve, kind):
    server, source = serve()
    server.app.faults.add(Fault(kind, "/api/slots/lab", retry_after="90"))
    with pytest.raises(AccessRestrictedError) as caught:
        source.read(ask(server))
    assert caught.value.retry_after == (None if kind == "login_page" else 90)


def test_busy_server_says_how_long_to_wait(serve):
    server, source = serve()
    server.app.faults.add(Fault("error503", "/api/", retry_after="45"))
    with pytest.raises(AvailabilityReadError) as caught:
        source.products()
    assert caught.value.retry_after == 45


def test_status_never_seen_before_is_left_unknown(serve):
    server, source = serve()
    server.app._status = lambda resource: ("WAITLIST", "대기 접수")
    assert {slot.status for slot in source.read(ask(server)).slots} == {AvailabilityStatus.UNKNOWN}


def test_booking_page_shows_the_same_theme_and_date(serve):
    server, source = serve(require_login=False)
    query = ask(server, "train", BASE_DATE + dt.timedelta(days=2))
    page = get(source.booking_url(query)).body.decode()
    assert f"자정의 열차 · {query.date}" in page


def test_one_lookup_can_be_counted_and_broken_alone(serve):
    server, source = serve()
    server.app.faults.add(Fault("error500", f"/api/slots/lab/{BASE_DATE}"))
    source.read(ask(server, "train"))
    with pytest.raises(AvailabilityReadError):
        source.read(ask(server))
    assert server.hits(f"/api/slots/lab/{BASE_DATE}") == 1


def test_sold_slot_can_be_released_by_hand(serve):
    server, source = serve()
    key = SlotApp.key("lab", BASE_DATE, "19:00")
    server.app.sell(key)
    assert times(source, ask(server), SOLD_OUT) == ["19:00"]
    assert server.app.ledger.cancel_someone(key)
    assert times(source, ask(server), SOLD_OUT) == []


def test_source_exists_only_for_the_local_site():
    adapter = default_registry().get("mock_escape")
    assert adapter.availability_source("https://example.com/") is None
