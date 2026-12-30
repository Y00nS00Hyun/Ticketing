"""모의 서버를 HTTP로 직접 불러 지시서의 시나리오를 확인한다."""

import http.client
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlencode

import pytest

from mock_server.catalog import create_server
from mock_server.clock import ManualClock
from mock_server.scenario import Fault, Scenario
from mock_server.slots import SlotApp


class Client:
    """쿠키를 기억하는 작은 브라우저 흉내."""

    def __init__(self, server):
        self.server = server
        self.cookie = ""

    def request(self, method, path, form=None, follow=True):
        connection = http.client.HTTPConnection(
            "127.0.0.1", int(self.server.base_url[-5:]), timeout=5
        )
        headers = {"Cookie": self.cookie} if self.cookie else {}
        body = urlencode(form) if form is not None else None
        connection.request(method, path, body, headers)
        response = connection.getresponse()
        text = response.read().decode("utf-8")
        if cookie := response.getheader("Set-Cookie"):
            self.cookie = cookie.split(";")[0]
        connection.close()
        if follow and response.status == 303:
            return self.request("GET", response.getheader("Location"))
        return response.status, path, text

    def get(self, path, **options):
        return self.request("GET", path, **options)

    def post(self, path, follow=True, **form):
        return self.request("POST", path, form, follow)

    def login(self, name="me"):
        self.get("/")
        return self.post("/login", user=name, password="", next="/")

    def session(self):
        return self.server.app.sessions[self.cookie.split("=")[1]]


@pytest.fixture
def serve():
    servers = []

    def start(name, clock=None, **scenario):
        server = create_server(name, Scenario(**scenario), clock=clock).start()
        servers.append(server)
        return server

    yield start
    for server in servers:
        server.stop()


def marker(text):
    return re.search(r'<main data-testid="([\w-]+)"', text).group(1)


def field(text, name):
    return re.search(rf'name="{name}" value="([^"]*)"', text).group(1)


def test_server_listens_on_this_pc_only(serve):
    server = serve("concert")
    assert server._http.server_address[0] == "127.0.0.1"


def test_reservation_is_closed_until_the_opening_time(serve):
    clock = ManualClock()
    client = Client(serve("concert", clock, opens_in=60))
    client.login()
    assert marker(client.get("/seats")[2]) == "page-event"
    assert json.loads(client.get("/api/open")[2]) == {"open": False, "seconds": 60.0}
    clock.advance(60)
    assert json.loads(client.get("/api/open")[2])["open"] is True
    assert marker(client.get("/seats")[2]) == "page-seats"


def test_full_concert_booking(serve):
    client = Client(serve("concert"))
    client.login()
    _, _, text = client.post("/hold", seats="B-1-6,B-1-7")
    assert marker(text) == "page-checkout"
    assert "330,000원" in text
    _, _, text = client.post("/pay", hold=field(text, "hold"))
    assert marker(text) == "page-completed"
    assert "B구역 1열 6번" in text


def test_queue_must_be_waited_out(serve):
    clock = ManualClock()
    client = Client(serve("concert", clock, queue_ahead=100, queue_rate=10))
    client.login()
    assert marker(client.get("/booking")[2]) == "page-queue"
    clock.advance(5)
    assert json.loads(client.get("/api/queue")[2]) == {"position": 50}
    # 대기 중에 좌석 화면 주소로 바로 가도 대기열로 돌아온다.
    assert marker(client.get("/seats")[2]) == "page-queue"
    clock.advance(5)
    client.get("/api/queue")
    assert marker(client.get("/seats")[2]) == "page-seats"


def test_challenge_blocks_until_answered_correctly(serve):
    client = Client(serve("concert", captcha=True))
    client.login()
    assert marker(client.get("/booking")[2]) == "page-auth"
    assert "글자가 다릅니다" in client.post("/auth", answer="wrong")[2]
    assert marker(client.get("/seats")[2]) == "page-auth"
    client.get("/auth")
    client.post("/auth", answer=client.session().auth_answer.lower())
    assert marker(client.get("/seats")[2]) == "page-seats"


def test_login_expires(serve):
    clock = ManualClock()
    client = Client(serve("concert", clock, session_ttl=60))
    client.login()
    assert marker(client.get("/seats")[2]) == "page-seats"
    clock.advance(61)
    text = client.get("/seats")[2]
    assert marker(text) == "page-login"
    assert "만료" in text


def test_hold_expires_during_payment(serve):
    clock = ManualClock()
    client = Client(serve("concert", clock, hold_ttl=30))
    client.login()
    text = client.post("/hold", seats="A-1-1")[2]
    clock.advance(31)
    assert marker(client.post("/pay", hold=field(text, "hold"))[2]) == "page-expired"


def test_many_users_racing_for_one_seat(serve):
    server = serve("concert")
    clients = [Client(server) for _ in range(20)]
    for number, client in enumerate(clients):
        client.login(f"user{number}")
    with ThreadPoolExecutor(20) as pool:
        results = list(pool.map(lambda c: c.post("/hold", seats="B-1-6")[2], clients))
    markers = [marker(text) for text in results]
    assert markers.count("page-checkout") == 1
    assert markers.count("page-seats") == 19
    assert sum('data-code="TAKEN"' in text for text in results) == 19


def test_escape_room_booking_change_and_cancel(serve):
    client = Client(serve("escape"))
    client.login()
    choice = {"product": "lab", "date": "2027-01-27", "party": "4"}
    text = client.post("/hold", time="14:30", **choice)[2]
    assert "24,000원" in text
    client.post("/pay", hold=field(text, "hold"))

    # 같은 날 같은 테마를 한 번 더 예약할 수 없다.
    assert 'data-code="DUPLICATE"' in client.post("/hold", time="16:00", **choice)[2]

    order = field(client.get("/my")[2], "order")
    client.post("/change", order=order, time="19:00")
    text = client.get("/my")[2]
    assert "2027-01-27 19:00" in text
    client.post("/cancel", order=order)
    assert "예약한 내역이 없습니다" in client.get("/my")[2]


def test_moving_to_a_taken_slot_keeps_the_original(serve):
    server = serve("escape")
    me, other = Client(server), Client(server)
    for client, name, time_ in ((me, "me", "10:00"), (other, "other", "13:00")):
        client.login(name)
        text = client.post("/hold", product="lab", date="2027-01-27", party="2", time=time_)[2]
        client.post("/pay", hold=field(text, "hold"))
    order = field(me.get("/my")[2], "order")
    text = me.post("/change", order=order, time="13:00")[2]
    assert 'data-code="TAKEN"' in text
    assert "2027-01-27 10:00" in text


def test_operator_reschedule_is_reported_when_confirming(serve):
    server = serve("escape")
    client = Client(server)
    client.login()
    text = client.post("/hold", product="lab", date="2027-01-27", party="2", time="10:00")[2]
    server.app.reschedule(SlotApp.key("lab", "2027-01-27", "10:00"), "10:20")
    text = client.post("/pay", hold=field(text, "hold"))[2]
    assert 'data-code="SLOT_CHANGED"' in text
    assert 'data-time="10:20"' in text
    assert 'data-time="10:00"' not in text


def test_restaurant_capacity_counts_people(serve):
    server = serve("booking")
    clients = [Client(server) for _ in range(6)]
    for number, client in enumerate(clients):
        client.login(f"user{number}")

    def book(client):
        text = client.post("/hold", product="dinner", date="2027-01-27", party="5", time="19:00")[2]
        if marker(text) != "page-checkout":
            return False
        return marker(client.post("/pay", hold=field(text, "hold"))[2]) == "page-completed"

    with ThreadPoolExecutor(6) as pool:
        assert sum(pool.map(book, clients)) == 3  # 정원 16명에 5명씩
    text = clients[0].get("/?product=dinner&date=2027-01-27&party=2")[2]
    slot = re.search(r'<button name="time" value="19:00".*?>', text).group()
    assert 'data-remaining="1"' in slot
    assert "disabled" in slot


@pytest.mark.parametrize("party", ["0", "9", "abc", "-1"])
def test_party_size_outside_the_limits_is_refused(serve, party):
    client = Client(serve("escape"))
    client.login()
    text = client.post("/hold", product="lab", date="2027-01-27", party=party, time="10:00")[2]
    # 숫자가 아니면 최소 인원으로 처리하고, 범위를 벗어난 숫자는 거절한다.
    assert ('data-code="PARTY"' in text) == party.isdigit()


def test_rivals_sell_seats_over_time(serve):
    clock = ManualClock()
    server = serve("concert", clock, rivals_per_second=10)
    client = Client(server)
    before = len(json.loads(client.get("/api/seats")[2])["free"])
    clock.advance(5)
    after = len(json.loads(client.get("/api/seats")[2])["free"])
    assert before - after == 50
    clock.advance(1000)
    assert json.loads(client.get("/api/seats")[2])["free"] == []


def test_faults_apply_to_the_chosen_path_and_count(serve):
    server = serve("concert")
    client = Client(server)
    for kind, status in (("error503", 503), ("blocked403", 403), ("limited429", 429)):
        server.app.faults.add(Fault(kind, "/login", times=1))
        assert client.get("/login")[0] == status
        assert client.get("/login")[0] == 200
    server.app.faults.add(Fault("reset", "/login"))
    with pytest.raises((ConnectionError, http.client.HTTPException)):
        client.get("/login")
    assert client.get("/login")[0] == 200


def test_latency_is_applied(serve):
    client = Client(serve("concert", latency=0.2))
    started = time.perf_counter()
    client.get("/")
    assert time.perf_counter() - started >= 0.2


def test_login_does_not_redirect_to_other_sites(serve):
    client = Client(serve("concert"))
    client.get("/")
    for target in ("https://evil.com/", "//evil.com/", "/\\evil.com"):
        status, _, _ = client.request(
            "POST", "/login", {"user": "me", "password": "", "next": target}, follow=False
        )
        assert status == 303
        assert client.server.access_log[-1].path == "/login"
        assert marker(client.post("/login", user="me", password="", next=target)[2]) == "page-event"


def test_user_text_is_escaped(serve):
    client = Client(serve("concert"))
    text = client.get("/login?next=%22%3E%3Cscript%3Ealert(1)%3C/script%3E")[2]
    assert "<script>alert(1)" not in text


def test_each_app_runs_on_its_own_server(serve):
    servers = [serve(name) for name in ("concert", "escape", "booking")]
    assert len({s.base_url for s in servers}) == 3
    titles = [json.loads(Client(s).get("/__mock__/identity")[2])["app"] for s in servers]
    assert titles == ["모의 콘서트 예매", "모의 방탈출 예약", "모의 식당·시설 예약"]
