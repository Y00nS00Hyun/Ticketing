"""좌석과 시간대를 함께 다루는 예약 장부.

좌석은 정원 1인 자원, 방탈출 회차는 한 팀짜리 자원, 식당 시간대는 정원이 여러 명인 자원이다.
모든 변경은 하나의 잠금 안에서 일어나므로 동시에 요청해도 정원을 넘지 않는다.
"""

from __future__ import annotations

import random
import secrets
import threading
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from mock_server.clock import ServerClock


class LedgerError(Exception):
    """예약을 처리할 수 없는 이유. code는 화면과 시험에서 쓴다."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(slots=True)
class Resource:
    key: str
    capacity: int
    price: int = 0
    group: str = ""
    """같은 사용자가 한 번만 예약할 수 있는 묶음. 비어 있으면 제한하지 않는다."""
    label: str = ""
    removed: bool = False
    booked: int = 0
    held: int = 0

    @property
    def remaining(self) -> int:
        return 0 if self.removed else self.capacity - self.booked - self.held


@dataclass(slots=True)
class Hold:
    id: str
    user: str
    items: dict[str, int]
    expires_at: float


@dataclass(slots=True)
class Order:
    id: str
    user: str
    items: dict[str, int]
    amount: int
    cancelled: bool = False


@dataclass
class Ledger:
    resources: dict[str, Resource]
    clock: ServerClock
    hold_ttl: float = 300.0
    holds: dict[str, Hold] = field(default_factory=dict)
    orders: dict[str, Order] = field(default_factory=dict)
    _confirmed: dict[str, str] = field(default_factory=dict)
    """이미 확정한 선점 번호 → 주문 번호. 확정을 두 번 눌러도 주문은 하나만 생긴다."""
    _lock: threading.RLock = field(default_factory=threading.RLock)

    @classmethod
    def of(cls, resources: Iterable[Resource], clock: ServerClock, hold_ttl: float) -> Ledger:
        return cls({r.key: r for r in resources}, clock, hold_ttl)

    # 조회 -----------------------------------------------------------------

    def snapshot(self) -> list[Resource]:
        with self._lock:
            self._expire()
            return [
                Resource(r.key, r.capacity, r.price, r.group, r.label, r.removed, r.booked, r.held)
                for r in self.resources.values()
            ]

    def hold_of(self, user: str, hold_id: str) -> Hold | None:
        with self._lock:
            self._expire()
            hold = self.holds.get(hold_id)
            return hold if hold is not None and hold.user == user else None

    def orders_of(self, user: str) -> list[Order]:
        with self._lock:
            return [o for o in self.orders.values() if o.user == user and not o.cancelled]

    def amount(self, items: Mapping[str, int]) -> int:
        return sum(self.resources[key].price * count for key, count in items.items())

    # 예약 -----------------------------------------------------------------

    def hold(self, user: str, items: Mapping[str, int]) -> Hold:
        """모두 잡거나 하나도 잡지 않는다. 같은 사용자의 이전 선점은 풀린다."""
        with self._lock:
            self._expire()
            self._check_items(items)
            previous = [h for h in self.holds.values() if h.user == user]
            for hold in previous:
                self._drop(hold)
            try:
                self._check_available(user, items)
            except LedgerError:
                for hold in previous:
                    self._put(hold)
                raise
            hold = Hold(secrets.token_hex(8), user, dict(items), self.clock.now() + self.hold_ttl)
            self._put(hold)
            return hold

    def release(self, user: str, hold_id: str) -> None:
        with self._lock:
            hold = self.holds.get(hold_id)
            if hold is not None and hold.user == user:
                self._drop(hold)

    def confirm(self, user: str, hold_id: str) -> Order:
        with self._lock:
            if order_id := self._confirmed.get(hold_id):
                order = self.orders[order_id]
                if order.user == user:
                    return order
            self._expire()
            hold = self.holds.get(hold_id)
            if hold is None or hold.user != user:
                raise LedgerError("HOLD_EXPIRED", "선점 시간이 지났습니다.")
            if any(self.resources[key].removed for key in hold.items):
                self._drop(hold)
                raise LedgerError("SLOT_CHANGED", "운영자가 시간을 변경했습니다. 다시 골라 주세요.")
            self._drop(hold)
            for key, count in hold.items.items():
                self.resources[key].booked += count
            order = Order(secrets.token_hex(4), user, dict(hold.items), self.amount(hold.items))
            self.orders[order.id] = order
            self._confirmed[hold_id] = order.id
            return order

    def cancel(self, user: str, order_id: str) -> None:
        with self._lock:
            self._cancel(self._order(user, order_id))

    def change(self, user: str, order_id: str, items: Mapping[str, int]) -> Order:
        """새 시간대를 잡을 수 있을 때만 옮긴다. 실패하면 기존 예약이 그대로 남는다."""
        with self._lock:
            self._expire()
            self._check_items(items)
            order = self._order(user, order_id)
            self._book(order.items, -1)
            order.cancelled = True
            try:
                self._check_available(user, items)
            except LedgerError:
                self._book(order.items, +1)
                order.cancelled = False
                raise
            self._book(items, +1)
            order.cancelled = False
            order.items = dict(items)
            order.amount = self.amount(items)
            return order

    # 운영자와 다른 사용자 ----------------------------------------------------

    def take_random(self, rng: random.Random, count: int = 1, user: str = "rival") -> int:
        """다른 사용자가 남은 자원을 예약한 상황을 만든다. 실제로 잡은 수를 돌려준다."""
        with self._lock:
            self._expire()
            taken = 0
            for _ in range(count):
                free = [r for r in self.resources.values() if r.remaining > 0]
                if not free:
                    break
                resource = rng.choice(free)
                resource.booked += 1
                order = Order(secrets.token_hex(4), user, {resource.key: 1}, resource.price)
                self.orders[order.id] = order
                taken += 1
            return taken

    def cancel_someone(self, key: str) -> bool:
        """key를 예약한 다른 사용자 한 명이 취소한다(취소표)."""
        with self._lock:
            for order in self.orders.values():
                if not order.cancelled and key in order.items:
                    self._cancel(order)
                    return True
            return False

    def replace(self, old_key: str, new: Resource) -> None:
        """운영자가 회차를 바꾼다. 이미 잡아 둔 사용자는 확정할 때 알게 된다."""
        with self._lock:
            self.resources[old_key].removed = True
            self.resources[new.key] = new

    # 내부 -----------------------------------------------------------------

    def _check_items(self, items: Mapping[str, int]) -> None:
        if not items or any(count < 1 for count in items.values()):
            raise LedgerError("NOTHING_SELECTED", "선택한 항목이 없습니다.")
        for key in items:
            resource = self.resources.get(key)
            if resource is None:
                raise LedgerError("NOT_FOUND", "없는 좌석이나 시간입니다.")
            if resource.removed:
                raise LedgerError("SLOT_CHANGED", "운영자가 시간을 변경했습니다. 다시 골라 주세요.")

    def _check_available(self, user: str, items: Mapping[str, int]) -> None:
        for key, count in items.items():
            if self.resources[key].remaining < count:
                raise LedgerError("TAKEN", "다른 사용자가 먼저 선택했습니다.")
        groups = {self.resources[key].group for key in items} - {""}
        for order in self.orders_of(user):
            if groups & {self.resources[key].group for key in order.items}:
                raise LedgerError("DUPLICATE", "같은 날 이미 예약한 내역이 있습니다.")

    def _order(self, user: str, order_id: str) -> Order:
        order = self.orders.get(order_id)
        if order is None or order.user != user or order.cancelled:
            raise LedgerError("NOT_FOUND", "예약 내역을 찾을 수 없습니다.")
        return order

    def _cancel(self, order: Order) -> None:
        order.cancelled = True
        self._book(order.items, -1)

    def _book(self, items: Mapping[str, int], sign: int) -> None:
        for key, count in items.items():
            self.resources[key].booked += sign * count

    def _put(self, hold: Hold) -> None:
        self.holds[hold.id] = hold
        for key, count in hold.items.items():
            self.resources[key].held += count

    def _drop(self, hold: Hold) -> None:
        del self.holds[hold.id]
        for key, count in hold.items.items():
            self.resources[key].held -= count

    def _expire(self) -> None:
        now = self.clock.now()
        for hold in [h for h in self.holds.values() if h.expires_at <= now]:
            self._drop(hold)
