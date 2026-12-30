"""모의 서버의 예약 장부: 경쟁, 만료, 변경, 취소표."""

import random
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from mock_server.clock import ManualClock
from mock_server.ledger import Ledger, LedgerError, Resource


def make_ledger(*resources, ttl=60.0):
    clock = ManualClock()
    return Ledger.of(
        resources or [Resource("a", 1, 1000), Resource("b", 1, 1000)], clock, ttl
    ), clock


def remaining(ledger, key):
    return next(r.remaining for r in ledger.snapshot() if r.key == key)


def code_of(call, *args):
    with pytest.raises(LedgerError) as error:
        call(*args)
    return error.value.code


def race(workers, action):
    """모두 같은 순간에 시작시켜 결과를 모은다."""
    barrier = threading.Barrier(workers)

    def run(number):
        barrier.wait()
        try:
            return action(number)
        except LedgerError as error:
            return error.code

    with ThreadPoolExecutor(workers) as pool:
        return list(pool.map(run, range(workers)))


def test_only_one_of_many_simultaneous_requests_wins():
    ledger, _ = make_ledger()
    results = race(40, lambda n: ledger.hold(f"user{n}", {"a": 1}))
    assert sum(not isinstance(r, str) for r in results) == 1
    assert results.count("TAKEN") == 39


def test_shared_capacity_is_never_exceeded():
    ledger, _ = make_ledger(Resource("dinner", 10))

    def book(number):
        user = f"user{number}"
        return ledger.confirm(user, ledger.hold(user, {"dinner": 3}).id)

    results = race(30, book)
    assert sum(not isinstance(r, str) for r in results) == 3
    assert remaining(ledger, "dinner") == 1


def test_multi_seat_hold_is_all_or_nothing():
    ledger, _ = make_ledger()
    ledger.hold("other", {"b": 1})
    assert code_of(ledger.hold, "me", {"a": 1, "b": 1}) == "TAKEN"
    assert remaining(ledger, "a") == 1


def test_failed_reselection_keeps_the_previous_hold():
    ledger, _ = make_ledger()
    mine = ledger.hold("me", {"a": 1})
    ledger.hold("other", {"b": 1})
    assert code_of(ledger.hold, "me", {"b": 1}) == "TAKEN"
    assert ledger.hold_of("me", mine.id) is not None
    assert remaining(ledger, "a") == 0


def test_expired_hold_returns_to_everyone():
    ledger, clock = make_ledger(ttl=60)
    hold = ledger.hold("me", {"a": 1})
    clock.advance(59)
    assert ledger.hold_of("me", hold.id)
    clock.advance(1)
    assert remaining(ledger, "a") == 1
    assert code_of(ledger.confirm, "me", hold.id) == "HOLD_EXPIRED"


def test_double_click_on_confirm_creates_one_order():
    ledger, _ = make_ledger(Resource("a", 5))
    hold = ledger.hold("me", {"a": 1})
    orders = race(10, lambda _: ledger.confirm("me", hold.id))
    assert len({order.id for order in orders}) == 1
    assert remaining(ledger, "a") == 4


def test_other_users_cannot_confirm_or_cancel_mine():
    ledger, _ = make_ledger()
    hold = ledger.hold("me", {"a": 1})
    assert code_of(ledger.confirm, "thief", hold.id) == "HOLD_EXPIRED"
    order = ledger.confirm("me", hold.id)
    assert code_of(ledger.cancel, "thief", order.id) == "NOT_FOUND"


def test_same_day_duplicate_is_refused():
    ledger, _ = make_ledger(Resource("10", 1, group="d1"), Resource("12", 1, group="d1"))
    ledger.confirm("me", ledger.hold("me", {"10": 1}).id)
    assert code_of(ledger.hold, "me", {"12": 1}) == "DUPLICATE"
    assert ledger.hold("other", {"12": 1})


def test_cancelled_ticket_becomes_available_again():
    ledger, _ = make_ledger()
    ledger.confirm("other", ledger.hold("other", {"a": 1}).id)
    assert code_of(ledger.hold, "me", {"a": 1}) == "TAKEN"
    assert ledger.cancel_someone("a")
    assert ledger.hold("me", {"a": 1})


def test_change_moves_the_booking_atomically():
    ledger, _ = make_ledger(*(Resource(k, 1, group="d1") for k in ("10", "12", "14")))
    order = ledger.confirm("me", ledger.hold("me", {"10": 1}).id)
    ledger.change("me", order.id, {"12": 1})
    assert (remaining(ledger, "10"), remaining(ledger, "12")) == (1, 0)
    ledger.hold("other", {"14": 1})
    assert code_of(ledger.change, "me", order.id, {"14": 1}) == "TAKEN"
    assert ledger.orders_of("me")[0].items == {"12": 1}
    assert remaining(ledger, "12") == 0


def test_operator_changing_a_slot_is_noticed_at_confirmation():
    ledger, _ = make_ledger(Resource("10", 1))
    hold = ledger.hold("me", {"10": 1})
    ledger.replace("10", Resource("11", 1))
    assert code_of(ledger.confirm, "me", hold.id) == "SLOT_CHANGED"
    assert code_of(ledger.hold, "me", {"10": 1}) == "SLOT_CHANGED"
    assert ledger.hold("me", {"11": 1})


def test_rivals_take_everything_but_never_more():
    ledger, _ = make_ledger(*(Resource(str(n), 1) for n in range(20)))
    ledger.hold("me", {"0": 1})
    assert ledger.take_random(random.Random(1), 100) == 19
    assert remaining(ledger, "0") == 0


@pytest.mark.parametrize(
    ("items", "code"),
    [({}, "NOTHING_SELECTED"), ({"a": 0}, "NOTHING_SELECTED"), ({"zz": 1}, "NOT_FOUND")],
)
def test_bad_requests(items, code):
    ledger, _ = make_ledger()
    assert code_of(ledger.hold, "me", items) == code
