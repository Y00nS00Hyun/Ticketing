"""시간대를 고르는 예약 모의 사이트: 방탈출 회차형과 식당·시설 인원형."""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlencode

from mock_server.flow import ReservationApp
from mock_server.ledger import Ledger, LedgerError, Resource
from mock_server.pages import POLL_OPEN, esc, page, script
from mock_server.web import Request, Response, as_json, redirect

BASE_DATE = dt.date(2027, 1, 27)


@dataclass(frozen=True, slots=True)
class Product:
    id: str
    name: str
    place: str
    times: tuple[str, ...]
    capacity: int
    price: int
    min_party: int
    max_party: int


class SlotApp(ReservationApp):
    entry_path = "/"
    selection_path = "/"
    pay_label = "예약 확정하기"
    done_message = "예약이 완료되었습니다"
    products: tuple[Product, ...] = ()
    counts_people = False
    """정원을 사람 수로 세는지. 아니면 한 팀이 회차 하나를 통째로 쓴다."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.routes |= {
            ("GET", "/"): self.slots_page,
            ("POST", "/hold"): self.hold,
            ("GET", "/my"): self.my_page,
            ("POST", "/change"): self.change,
        }
        self._to_cancel = self._sell_out()
        self._cancelled = 0
        self._first_look: float | None = None

    @property
    def dates(self) -> list[dt.date]:
        first = self.scenario.first_date or BASE_DATE
        return [first + dt.timedelta(days=n) for n in range(self.scenario.days)]

    @staticmethod
    def key(product: str, date: dt.date | str, time: str) -> str:
        return f"{product}|{date}|{time}"

    def build_ledger(self) -> Ledger:
        resources = [
            Resource(
                self.key(p.id, date, time),
                p.capacity if self.counts_people else 1,
                p.price,
                group=f"{p.id}|{date}",
            )
            for p in self.products
            for date in self.dates
            for time in p.times
        ]
        return Ledger.of(resources, self.clock, self.scenario.hold_ttl)

    def product(self, product_id: str) -> Product:
        return next((p for p in self.products if p.id == product_id), self.products[0])

    def describe(self, items: Mapping[str, int]) -> str:
        key, count = next(iter(items.items()))
        product_id, date, time = key.split("|")
        product = self.product(product_id)
        people = f" · {count}명" if self.counts_people else ""
        return f"{product.place} {product.name} · {date} {time}{people}"

    def _sell_out(self) -> dict[str, list[str]]:
        """정해 둔 시각부터의 회차를 매진시킨다. (테마와 날짜 → 앞으로 취소될 회차)

        한 사람은 같은 날 같은 테마를 하나만 예약할 수 있어 회차마다 다른 이름으로 예약한다.
        """
        start = self.scenario.sold_out_from
        sold: dict[str, list[str]] = {}
        for resource in self.ledger.snapshot() if start else ():
            if dt.time.fromisoformat(resource.key.split("|")[2]) >= start:
                self.sell(resource.key)
                sold.setdefault(resource.group, []).append(resource.key)
        return sold

    def sell(self, key: str) -> None:
        """다른 사용자가 회차 하나를 예약한다."""
        rival = f"rival-{key}"
        hold = self.ledger.hold(rival, {key: self.ledger.resources[key].remaining})
        self.ledger.confirm(rival, hold.id)

    def handle(self, request: Request) -> Response:
        self._run_cancellations()
        return super().handle(request)

    def _run_cancellations(self) -> None:
        """지난 시간만큼 취소표를 낸다."""
        every = self.scenario.cancel_every
        if not every or self._first_look is None:
            return
        with self.lock:
            due = int((self.clock.now() - self._first_look) / every)
            while self._cancelled < due and any(self._to_cancel.values()):
                self._cancelled += 1
                for keys in self._to_cancel.values():
                    if keys:
                        self.ledger.cancel_someone(keys.pop())

    def reschedule(self, key: str, new_time: str) -> str:
        """운영자가 회차 시각을 바꾼다."""
        product_id, date, _ = key.split("|")
        old = self.ledger.resources[key]
        new_key = self.key(product_id, date, new_time)
        self.ledger.replace(key, Resource(new_key, old.capacity, old.price, group=old.group))
        return new_key

    # 화면 ------------------------------------------------------------------

    def _choice(self, values: Mapping[str, str]) -> tuple[Product, str, int]:
        product = self.product(values.get("product", ""))
        date = values.get("date", "")
        dates = [str(day) for day in self.dates]
        party = values.get("party", "")
        size = int(party) if party.isdigit() else product.min_party
        return product, date if date in dates else dates[0], size

    def _slots(self, product: Product, date: str) -> list[tuple[str, Resource]]:
        if self._first_look is None:
            self._first_look = self.clock.now()
        prefix = f"{product.id}|{date}|"
        found = [
            (r.key.removeprefix(prefix), r)
            for r in self.ledger.snapshot()
            if r.key.startswith(prefix) and not r.removed
        ]
        return sorted(found)

    def slots_page(self, request: Request) -> Response:
        product, date, party = self._choice(request.query)
        if not self.is_open:
            body = f"""<h1>{esc(self.title)}</h1><p class="big" id="left">확인 중</p>
<p class="muted">예약 오픈 전입니다. 열리면 화면이 저절로 바뀝니다.</p>"""
            scripts = script(POLL_OPEN, button="", left="left", reload=True)
            return Response(page(self.title, body, mark=self.mark("page-slots"), scripts=scripts))
        if blocked := self.gate(request, "/"):
            return blocked
        options = "".join(
            f'<option value="{p.id}" {"selected" if p is product else ""}>'
            f"{esc(p.place)} · {esc(p.name)}</option>"
            for p in self.products
        )
        dates = "".join(
            f"<option {'selected' if str(day) == date else ''}>{day}</option>" for day in self.dates
        )
        slots = "".join(
            self._slot_button(time, resource, party)
            for time, resource in self._slots(product, date)
        )
        body = f"""<h1>{esc(self.title)}</h1>{self.error_note(request)}
<form method="get" class="row"><select name="product" {self.mark("product")}>{options}</select>
<select name="date" {self.mark("date")}>{dates}</select>
<label>인원 <input name="party" type="number" value="{party}" min="{product.min_party}"
 max="{product.max_party}" {self.mark("party")}></label>
<button class="plain" {self.mark("search")}>조회</button></form>
<h2>{esc(product.name)} · {date}</h2>
<form method="post" action="/hold"><input type="hidden" name="product" value="{product.id}">
<input type="hidden" name="date" value="{date}"><input type="hidden" name="party" value="{party}">
<div class="slots">{slots}</div></form><p><a href="/my" {self.mark("my-link")}>내 예약</a></p>"""
        return Response(page(self.title, body, mark=self.mark("page-slots")))

    def _status(self, resource: Resource) -> tuple[str, str]:
        """(상태, 화면에 적을 글)"""
        left = resource.remaining
        if left <= 0:
            return "SOLD_OUT", "매진"
        if not self.counts_people:
            return "AVAILABLE", "예약 가능"
        limited = left <= resource.capacity // 4
        return ("LIMITED" if limited else "AVAILABLE"), f"{left}명 가능"

    def _slot_button(self, time: str, resource: Resource, party: int) -> str:
        left = resource.remaining
        status, note = self._status(resource)
        needed = party if self.counts_people else 1
        disabled = "disabled" if left < needed else ""
        return (
            f'<button name="time" value="{time}" {self.mark("slot")} data-time="{time}" '
            f'data-status="{status}" data-remaining="{left}" data-price="{resource.price}" {disabled}>'
            f"<strong>{time}</strong><br>{note} · {resource.price:,}원</button>"
        )

    def _items(self, values: Mapping[str, str]) -> dict[str, int]:
        product, date, party = self._choice(values)
        if not product.min_party <= party <= product.max_party:
            raise LedgerError("PARTY", "예약할 수 없는 인원입니다.")
        return {
            self.key(product.id, date, values.get("time", "")): party if self.counts_people else 1
        }

    def hold(self, request: Request) -> Response:
        product, date, party = self._choice(request.form)
        back = "/?" + urlencode({"product": product.id, "date": date, "party": party})
        try:
            items = self._items(request.form)
        except LedgerError as error:
            return redirect(f"{back}&error={error.code}")
        return self.try_hold(request, items, back)

    # 예약 변경 ---------------------------------------------------------------

    def my_page(self, request: Request) -> Response:
        rows = []
        for order in self.ledger.orders_of(self.user(request)):
            key, count = next(iter(order.items.items()))
            product_id, date, current = key.split("|")
            choices = "".join(
                f"<option>{time}</option>"
                for time, resource in self._slots(self.product(product_id), date)
                if time != current and resource.remaining >= count
            )
            rows.append(f"""<tr {self.mark("order")} data-order="{order.id}">
<td>{esc(self.describe(order.items))}</td>
<td><form method="post" action="/change" class="row">
<input type="hidden" name="order" value="{order.id}">
<select name="time" {self.mark("change-time")}>{choices}</select>
<button class="plain" {self.mark("change-button")}>회차 변경</button></form></td>
<td><form method="post" action="/cancel"><input type="hidden" name="order" value="{order.id}">
<button class="plain" {self.mark("cancel-button")}>취소</button></form></td></tr>""")
        table = f"<table>{''.join(rows)}</table>" if rows else "<p>예약한 내역이 없습니다.</p>"
        body = f'<h1>내 예약</h1>{self.error_note(request)}{table}<p><a href="/">돌아가기</a></p>'
        return Response(page("내 예약", body, mark=self.mark("page-my")))

    def change(self, request: Request) -> Response:
        user = self.user(request)
        order_id = request.form.get("order", "")
        order = next((o for o in self.ledger.orders_of(user) if o.id == order_id), None)
        if order is None:
            return redirect("/my?error=NOT_FOUND")
        key, count = next(iter(order.items.items()))
        product_id, date, _ = key.split("|")
        try:
            new_key = self.key(product_id, date, request.form.get("time", ""))
            self.ledger.change(user, order_id, {new_key: count})
        except LedgerError as error:
            return redirect(f"/my?error={error.code}")
        return redirect("/my")


class EscapeRoomApp(SlotApp):
    """방탈출 사이트. 다른 프로그램이 회차를 조회할 수 있는 주소도 연다. 로그인은 필요 없다."""

    title = "모의 방탈출 예약"
    products = (
        Product(
            "lab",
            "사라진 연구원",
            "연습 1호점",
            ("10:00", "11:30", "13:00", "14:30", "16:00", "17:30", "19:00", "20:30"),
            1,
            24_000,
            2,
            6,
        ),
        Product(
            "train",
            "자정의 열차",
            "연습 2호점",
            ("11:00", "12:40", "14:20", "16:00", "17:40", "19:20"),
            1,
            26_000,
            2,
            5,
        ),
    )

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.routes[("GET", "/api/products")] = self.products_api
        for product in self.products:
            for date in self.dates:
                self.routes[("GET", f"/api/slots/{product.id}/{date}")] = self.slots_api

    def products_api(self, _: Request) -> Response:
        return as_json(
            {"products": [{"id": p.id, "branch": p.place, "name": p.name} for p in self.products]}
        )

    def slots_api(self, request: Request) -> Response:
        *_, product_id, date = request.path.split("/")
        slots = [
            {
                "time": time,
                "status": self._status(resource)[0] if self.is_open else "NOT_OPEN",
                "remaining": resource.remaining,
                "price": resource.price,
            }
            for time, resource in self._slots(self.product(product_id), date)
        ]
        return as_json({"slots": slots})


class BookingApp(SlotApp):
    title = "모의 식당·시설 예약"
    counts_people = True
    products = (
        Product(
            "dinner",
            "저녁 코스",
            "연습 식당",
            ("17:00", "17:30", "18:00", "18:30", "19:00", "19:30", "20:00"),
            16,
            55_000,
            1,
            8,
        ),
        Product(
            "pottery",
            "도자기 체험",
            "연습 공방",
            ("10:00", "13:00", "15:30"),
            10,
            30_000,
            1,
            10,
        ),
    )
