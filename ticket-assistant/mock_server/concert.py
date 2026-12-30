"""좌석을 고르는 공연 예매 모의 사이트."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from mock_server.flow import ReservationApp
from mock_server.ledger import Ledger, Resource
from mock_server.pages import POLL_OPEN, esc, page, script
from mock_server.web import Request, Response, as_json, redirect

SEAT_SIZE = 20
SEAT_GAP = 6
MAP_WIDTH = 880
MAP_HEIGHT = 420
STAGE = (300, 16, 280, 44)
MAX_SEATS = 4

GRADES = {
    "VIP": ("#7a4fd0", 165_000),
    "R": ("#1f9d6b", 143_000),
    "S": ("#2f7fe0", 121_000),
}
TAKEN_COLOR = "#d5d4da"
PICKED_COLOR = "#e5383b"


@dataclass(frozen=True, slots=True)
class SeatPlace:
    key: str
    x: int
    y: int
    grade: str
    label: str


def _places() -> dict[str, SeatPlace]:
    """왼쪽·가운데·오른쪽 세 구역. 구역 사이에 통로가 있다."""
    pitch = SEAT_SIZE + SEAT_GAP
    places = {}
    for section, columns, left in (("A", 7, 40), ("B", 12, 285), ("C", 7, 660)):
        for row in range(1, 12):
            grade = "VIP" if row <= 3 else "R" if row <= 7 else "S"
            for column in range(1, columns + 1):
                key = f"{section}-{row}-{column}"
                places[key] = SeatPlace(
                    key,
                    left + (column - 1) * pitch,
                    96 + (row - 1) * (pitch + 2),
                    grade,
                    f"{section}구역 {row}열 {column}번 ({grade}석)",
                )
    return places


PLACES = _places()

_COMMON = """
const count = document.getElementById('picked-count');
const names = document.getElementById('picked-names');
const field = document.getElementById('picked-field');
const submit = document.getElementById('picked-submit');
const seats = new Map(data.seats.map((seat) => [seat.key, seat]));
const picked = new Set();
let draw = () => {};
const refresh = () => {
  count.textContent = picked.size;
  names.textContent = [...picked].map((key) => seats.get(key).label).join(', ');
  field.value = [...picked].join(',');
  submit.disabled = picked.size === 0;
  draw();
};
const toggle = (key) => {
  const seat = seats.get(key);
  if (!seat || !seat.free) return;
  if (picked.has(key)) picked.delete(key);
  else if (picked.size < data.max) picked.add(key);
  refresh();
};
const colorOf = (seat) => picked.has(seat.key) ? data.pickedColor : seat.free ? seat.color : data.takenColor;
document.getElementById('picked-form').addEventListener('submit', (event) => {
  if (data.confirm && !window.confirm('선택한 좌석으로 예매할까요?')) event.preventDefault();
});
const poll = async () => {
  try {
    const free = new Set((await (await fetch('/api/seats')).json()).free);
    for (const seat of seats.values()) {
      seat.free = free.has(seat.key);
      if (!seat.free) picked.delete(seat.key);
    }
    document.getElementById('sold-out').hidden = free.size > 0;
    refresh();
  } catch (error) { /* 다음 확인 때 다시 시도한다 */ }
  setTimeout(poll, 700);
};
setTimeout(poll, 700);
"""

_ELEMENTS = """
const nodes = [...document.querySelectorAll('[data-seat]')];
draw = () => nodes.forEach((node) => {
  const seat = seats.get(node.dataset.seat);
  node.dataset.status = picked.has(seat.key) ? 'picked' : seat.free ? 'free' : 'taken';
  if (data.kind === 'svg') node.setAttribute('fill', colorOf(seat));
  else node.style.background = colorOf(seat);
});
nodes.forEach((node) => node.addEventListener('click', () => toggle(node.dataset.seat)));
refresh();
"""

_CANVAS = """
const canvas = document.getElementById('seat-canvas');
const ratio = window.devicePixelRatio || 1;
canvas.width = data.width * ratio;
canvas.height = data.height * ratio;
const ctx = canvas.getContext('2d');
ctx.scale(ratio, ratio);
draw = () => {
  ctx.fillStyle = '#fff';
  ctx.fillRect(0, 0, data.width, data.height);
  const [x, y, w, h] = data.stage;
  ctx.fillStyle = '#33313c';
  ctx.fillRect(x, y, w, h);
  ctx.fillStyle = '#fff';
  ctx.font = '14px sans-serif';
  ctx.textAlign = 'center';
  ctx.fillText('S T A G E', x + w / 2, y + h / 2 + 5);
  for (const seat of seats.values()) {
    ctx.fillStyle = colorOf(seat);
    ctx.beginPath();
    ctx.roundRect(seat.x, seat.y, data.size, data.size, 4);
    ctx.fill();
  }
};
canvas.addEventListener('click', (event) => {
  const box = canvas.getBoundingClientRect();
  const x = event.clientX - box.left;
  const y = event.clientY - box.top;
  for (const seat of seats.values()) {
    if (x >= seat.x && x < seat.x + data.size && y >= seat.y && y < seat.y + data.size) {
      toggle(seat.key);
      return;
    }
  }
});
refresh();
"""


class ConcertApp(ReservationApp):
    title = "모의 콘서트 예매"

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.routes |= {
            ("GET", "/"): self.event_page,
            ("GET", "/booking"): self.booking,
            ("GET", "/seats"): self.seats_page,
            ("GET", "/api/seats"): self.seat_status,
            ("POST", "/hold"): self.hold,
        }

    def build_ledger(self) -> Ledger:
        resources = [
            Resource(place.key, 1, GRADES[place.grade][1], label=place.label)
            for place in PLACES.values()
        ]
        return Ledger.of(resources, self.clock, self.scenario.hold_ttl)

    def describe(self, items: Mapping[str, int]) -> str:
        return ", ".join(PLACES[key].label for key in items)

    def event_page(self, _: Request) -> Response:
        action = (
            "window.open('/booking', 'booking', 'width=1040,height=800')"
            if self.scenario.popup
            else "location.href='/booking'"
        )
        body = f"""<h1>모의 콘서트 2027</h1><p class="muted">연습 공연장 · 2027년 1월 27일 19:30</p>
<p class="big" id="left">확인 중</p>
<button id="book" {self.mark("book-button")} disabled onclick="{esc(action)}">예매하기</button>
<h2>등급별 가격</h2><p>{" · ".join(f"{g}석 {price:,}원" for g, (_, price) in GRADES.items())}</p>"""
        scripts = script(POLL_OPEN, button="book", left="left", reload=False)
        return Response(page(self.title, body, mark=self.mark("page-event"), scripts=scripts))

    def booking(self, request: Request) -> Response:
        return self.gate(request, "/booking") or redirect("/seats")

    def _free_keys(self) -> set[str]:
        return {r.key for r in self.ledger.snapshot() if r.remaining > 0}

    def seats_page(self, request: Request) -> Response:
        if blocked := self.gate(request, "/seats"):
            return blocked
        free = self._free_keys()
        kind = self.scenario.seat_map
        x, y, w, h = STAGE
        if kind == "canvas":
            inner = f'<canvas id="seat-canvas" style="width:{MAP_WIDTH}px;height:{MAP_HEIGHT}px"></canvas>'
        elif kind == "svg":
            rects = "".join(
                f'<rect {self.mark("seat")} data-seat="{p.key}" x="{p.x}" y="{p.y}" '
                f'width="{SEAT_SIZE}" height="{SEAT_SIZE}" rx="4" style="cursor:pointer"/>'
                for p in PLACES.values()
            )
            inner = f"""<svg width="{MAP_WIDTH}" height="{MAP_HEIGHT}">
<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="6" fill="#33313c"/>
<text x="{x + w / 2}" y="{y + h / 2 + 5}" fill="#fff" text-anchor="middle" font-size="14">S T A G E</text>
{rects}</svg>"""
        else:
            inner = (
                f'<div class="stage" style="left:{x}px;top:{y}px;width:{w}px;height:{h}px">STAGE</div>'
                + "".join(
                    f'<button type="button" class="seat" {self.mark("seat")} data-seat="{p.key}" '
                    f'style="left:{p.x}px;top:{p.y}px;width:{SEAT_SIZE}px;height:{SEAT_SIZE}px"></button>'
                    for p in PLACES.values()
                )
            )
        body = f"""<h1>좌석 선택</h1>{self.error_note(request)}
<p class="error" id="sold-out" {self.mark("sold-out")} {"hidden" if free else ""}>전석 매진되었습니다</p>
<div class="map" {self.mark("seat-map")} style="width:{MAP_WIDTH}px;height:{MAP_HEIGHT}px">{inner}</div>
<form id="picked-form" method="post" action="/hold" class="row">
<input type="hidden" name="seats" id="picked-field">
<span>선택 <strong id="picked-count" {self.mark("selected-count")}>0</strong>석</span>
<span class="muted" id="picked-names" {self.mark("selected-names")}></span>
<button id="picked-submit" {self.mark("submit-selection")} disabled>선택 완료</button></form>"""
        scripts = script(
            _COMMON + (_CANVAS if kind == "canvas" else _ELEMENTS),
            kind=kind,
            seats=[
                {
                    "key": p.key,
                    "x": p.x,
                    "y": p.y,
                    "label": p.label,
                    "color": GRADES[p.grade][0],
                    "free": p.key in free,
                }
                for p in PLACES.values()
            ],
            size=SEAT_SIZE,
            stage=STAGE,
            width=MAP_WIDTH,
            height=MAP_HEIGHT,
            max=MAX_SEATS,
            takenColor=TAKEN_COLOR,
            pickedColor=PICKED_COLOR,
            confirm=self.scenario.confirm_dialog,
        )
        return Response(page("좌석 선택", body, mark=self.mark("page-seats"), scripts=scripts))

    def seat_status(self, _: Request) -> Response:
        return as_json({"free": sorted(self._free_keys())})

    def hold(self, request: Request) -> Response:
        keys = [key for key in request.form.get("seats", "").split(",") if key][:MAX_SEATS]
        return self.try_hold(request, dict.fromkeys(keys, 1), "/seats")
