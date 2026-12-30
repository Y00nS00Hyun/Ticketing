"""세 모의 사이트가 함께 쓰는 과정: 로그인, 대기열, 보안문자, 결제, 완료."""

from __future__ import annotations

import math
import random
from abc import abstractmethod
from collections.abc import Mapping

from mock_server.clock import ServerClock
from mock_server.ledger import Ledger, LedgerError
from mock_server.pages import (
    HOLD_TIMER,
    POLL_QUEUE,
    Marks,
    challenge_image,
    esc,
    page,
    script,
)
from mock_server.scenario import Scenario
from mock_server.web import MockApp, Request, Response, as_json, redirect

GUEST = "guest"
_LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"

ERROR_MESSAGES = {
    "TAKEN": "다른 사용자가 먼저 선택했습니다. 다시 골라 주세요.",
    "SLOT_CHANGED": "운영자가 시간을 변경했습니다. 다시 골라 주세요.",
    "DUPLICATE": "같은 날 이미 예약한 내역이 있습니다.",
    "NOTHING_SELECTED": "먼저 선택해 주세요.",
    "NOT_FOUND": "없는 좌석이나 시간입니다.",
    "PARTY": "예약할 수 없는 인원입니다.",
}


def _local_path(value: str) -> str:
    """다른 사이트로 넘어가는 주소를 막는다."""
    return value if value.startswith("/") and not value.startswith(("//", "/\\")) else "/"


class ReservationApp(MockApp):
    entry_path = "/booking"
    selection_path = "/seats"
    pay_label = "모의 결제하기"
    done_message = "예매가 완료되었습니다"

    def __init__(self, scenario: Scenario, clock: ServerClock | None = None) -> None:
        super().__init__(scenario, clock)
        self.mark = Marks(scenario.layout)
        self.rng = random.Random(scenario.seed)
        self.ledger = self.build_ledger()
        self._rivals_at = self.started_at + scenario.opens_in
        self._rivals_owed = 0.0
        self.routes |= {
            ("GET", "/login"): self.login_page,
            ("POST", "/login"): self.login,
            ("GET", "/queue"): self.queue_page,
            ("GET", "/api/queue"): self.queue_status,
            ("GET", "/api/open"): self.open_status,
            ("GET", "/auth"): self.auth_page,
            ("POST", "/auth"): self.auth,
            ("GET", "/checkout"): self.checkout_page,
            ("POST", "/pay"): self.pay,
            ("GET", "/complete"): self.complete_page,
            ("GET", "/expired"): self.expired_page,
            ("POST", "/cancel"): self.cancel,
        }

    @abstractmethod
    def build_ledger(self) -> Ledger: ...

    @abstractmethod
    def describe(self, items: Mapping[str, int]) -> str:
        """예약 내용을 사람이 읽는 글로 바꾼다."""

    def handle(self, request: Request) -> Response:
        self.run_rivals()
        return super().handle(request)

    def run_rivals(self) -> None:
        """지난 시간만큼 다른 사용자의 예약을 반영한다."""
        if not self.scenario.rivals_per_second or not self.is_open:
            return
        with self.lock:
            now = self.clock.now()
            self._rivals_owed += (now - self._rivals_at) * self.scenario.rivals_per_second
            self._rivals_at = now
            count = int(self._rivals_owed)
            self._rivals_owed -= count
        if count:
            self.ledger.take_random(self.rng, count)

    # 입장 순서 --------------------------------------------------------------

    def user(self, request: Request) -> str:
        return request.session.user or f"{GUEST}-{request.session.id}"

    def gate(self, request: Request, target: str) -> Response | None:
        """로그인, 대기열, 보안문자를 차례로 통과했는지 확인한다. 통과했으면 None."""
        session = request.session
        if not self.is_open:
            return redirect("/")
        if self.scenario.require_login and not session.user:
            return redirect(f"/login?next={target}")
        if self.scenario.queue_ahead and not session.passed_queue:
            return redirect("/queue")
        if self.scenario.captcha and not session.passed_auth:
            return redirect("/auth")
        return None

    def open_status(self, _: Request) -> Response:
        return as_json({"open": self.is_open, "seconds": max(0.0, self.seconds_until_open)})

    # 로그인 -----------------------------------------------------------------

    def login_page(self, request: Request) -> Response:
        expired = '<p class="error">로그인이 만료되었습니다.</p>' if request.session.expired else ""
        target = esc(_local_path(request.query.get("next", "/")))
        body = f"""<h1>로그인</h1>{expired}
<p class="muted">연습용입니다. 아무 이름이나 쓰면 되고 비밀번호는 저장하지 않습니다.</p>
<form method="post" action="/login"><input type="hidden" name="next" value="{target}">
<label>이름 <input name="user" {self.mark("login-user")} autocomplete="off" required></label>
<label>비밀번호 <input name="password" type="password" {self.mark("login-password")}
 autocomplete="off"></label>
<button {self.mark("login-submit")}>로그인</button></form>"""
        return Response(page("로그인", body, mark=self.mark("page-login")))

    def login(self, request: Request) -> Response:
        name = request.form.get("user", "").strip()
        if not name:
            return redirect("/login")
        request.session.user = name
        request.session.expired = False
        return redirect(_local_path(request.form.get("next", "/")))

    # 대기열 -----------------------------------------------------------------

    def queue_position(self, request: Request) -> int:
        session = request.session
        now = self.clock.now()
        with self.lock:
            if session.ticket is None:
                session.ticket = now
            passed = (now - session.ticket) * self.scenario.queue_rate
            position = max(0, math.ceil(self.scenario.queue_ahead - passed))
            if position == 0 and self.is_open:
                session.passed_queue = True
        return position

    def queue_page(self, request: Request) -> Response:
        if not self.is_open:
            return redirect("/")
        position = self.queue_position(request)
        body = f"""<h1>접속 대기 중입니다</h1><p>대기 순서</p>
<p class="big" id="position" {self.mark("queue-position")}>{position:,}</p>
<p class="muted">전체 대기 인원 <span {self.mark("queue-total")}>{self.scenario.queue_ahead:,}</span>명.
 새로고침하지 말고 기다려 주세요.</p>"""
        scripts = script(POLL_QUEUE, next=self.entry_path)
        return Response(page("접속 대기", body, mark=self.mark("page-queue"), scripts=scripts))

    def queue_status(self, request: Request) -> Response:
        return as_json({"position": self.queue_position(request)})

    # 보안문자 ----------------------------------------------------------------

    def auth_page(self, request: Request) -> Response:
        session = request.session
        if not session.auth_answer:
            session.auth_answer = "".join(self.rng.choices(_LETTERS, k=5))
        wrong = '<p class="error">글자가 다릅니다.</p>' if "wrong" in request.query else ""
        body = f"""<h1>보안문자 입력</h1>{wrong}
<p>아래 그림의 글자를 직접 입력해 주세요.</p>{challenge_image(session.auth_answer)}
<form method="post" action="/auth"><label>글자
<input name="answer" {self.mark("auth-answer")} autocomplete="off" required></label>
<button {self.mark("auth-submit")}>확인</button></form>"""
        return Response(page("보안문자", body, mark=self.mark("page-auth")))

    def auth(self, request: Request) -> Response:
        session = request.session
        answer = request.form.get("answer", "").strip().upper()
        if session.auth_answer and answer == session.auth_answer:
            session.passed_auth = True
            return redirect(self.entry_path)
        session.auth_answer = ""
        return redirect("/auth?wrong=1")

    # 선점, 결제, 완료 ----------------------------------------------------------

    def try_hold(self, request: Request, items: Mapping[str, int], back: str) -> Response:
        """선택한 항목을 선점한다. back은 실패했을 때 돌아갈 선택 화면 주소."""
        if blocked := self.gate(request, self.selection_path):
            return blocked
        try:
            hold = self.ledger.hold(self.user(request), items)
        except LedgerError as error:
            joiner = "&" if "?" in back else "?"
            return redirect(f"{back}{joiner}error={error.code}")
        return redirect(f"/checkout?hold={hold.id}")

    def error_note(self, request: Request) -> str:
        code = request.query.get("error", "")
        if not code:
            return ""
        message = ERROR_MESSAGES.get(code, "예약하지 못했습니다.")
        return f'<p class="error" {self.mark("error")} data-code="{esc(code)}">{message}</p>'

    def checkout_page(self, request: Request) -> Response:
        if blocked := self.gate(request, self.entry_path):
            return blocked
        hold = self.ledger.hold_of(self.user(request), request.query.get("hold", ""))
        if hold is None:
            return redirect("/expired")
        seconds = hold.expires_at - self.clock.now()
        body = f"""<h1>예약 내용 확인</h1><table>
<tr><th>선택</th><td {self.mark("summary")}>{esc(self.describe(hold.items))}</td></tr>
<tr><th>금액</th><td {self.mark("amount")}>{self.ledger.amount(hold.items):,}원</td></tr>
<tr><th>남은 시간</th><td id="hold-left"></td></tr></table>
<h2>결제 수단</h2><p class="muted">연습용이라 실제 결제는 없습니다.</p>
<div class="row"><form method="post" action="/pay"><input type="hidden" name="hold" value="{hold.id}">
<button {self.mark("pay-button")}>{self.pay_label}</button></form>
<a class="button plain" href="{self.selection_path}">다시 선택</a></div>"""
        scripts = script(HOLD_TIMER, seconds=max(0.0, seconds))
        return Response(page("예약 확인", body, mark=self.mark("page-checkout"), scripts=scripts))

    def pay(self, request: Request) -> Response:
        if self.scenario.require_login and not request.session.user:
            return redirect(f"/login?next={self.entry_path}")
        try:
            order = self.ledger.confirm(self.user(request), request.form.get("hold", ""))
        except LedgerError as error:
            if error.code == "HOLD_EXPIRED":
                return redirect("/expired")
            return redirect(f"{self.selection_path}?error={error.code}")
        return redirect(f"/complete?order={order.id}")

    def complete_page(self, request: Request) -> Response:
        orders = {o.id: o for o in self.ledger.orders_of(self.user(request))}
        order = orders.get(request.query.get("order", ""))
        if order is None:
            return redirect("/")
        body = f"""<h1>{self.done_message}</h1>
<p>예약 번호 <strong {self.mark("order-id")}>{order.id}</strong></p>
<p {self.mark("summary")}>{esc(self.describe(order.items))}</p><p>{order.amount:,}원</p>
<form method="post" action="/cancel"><input type="hidden" name="order" value="{order.id}">
<button class="plain" {self.mark("cancel-button")}>예약 취소</button></form>"""
        return Response(page("예약 완료", body, mark=self.mark("page-completed")))

    def expired_page(self, _: Request) -> Response:
        body = f"""<h1>선점 시간이 지났습니다</h1><p>선택한 항목이 다른 사용자에게 열렸습니다.</p>
<a class="button" href="{self.entry_path}" {self.mark("retry-button")}>다시 선택하기</a>"""
        return Response(page("시간 초과", body, mark=self.mark("page-expired")))

    def cancel(self, request: Request) -> Response:
        try:
            self.ledger.cancel(self.user(request), request.form.get("order", ""))
        except LedgerError as error:
            return Response(page("취소 실패", f"<h1>{esc(error)}</h1>"), 409)
        return redirect("/")
