import asyncio
import datetime as dt
import time

from tests.support import NOON, FakeClock
from ticket_assistant.services.clock import ClockWatch
from ticket_assistant.services.scheduler import OpeningTimer, format_lead, format_remaining


def make_timer(clock, leads=(60, 10), opening=NOON):
    alerts = []
    return OpeningTimer(opening, leads, clock, alerts.append), alerts


async def test_alerts_fire_once_each_in_order_and_wait_ends_on_time():
    clock = FakeClock(NOON - dt.timedelta(seconds=90))
    timer, alerts = make_timer(clock)
    assert await timer.wait(NOON)
    assert alerts == [60, 10]
    assert clock.now() == NOON


def test_jump_of_the_pc_clock_is_told_once(monkeypatch):
    watch, real = ClockWatch(), time.time
    assert not watch.moved()
    monkeypatch.setattr(time, "time", lambda: real() - 15.7)
    assert watch.moved()
    assert not watch.moved()


async def test_alerts_already_missed_at_start_are_skipped():
    clock = FakeClock(NOON - dt.timedelta(seconds=30))
    timer, alerts = make_timer(clock)
    await timer.wait(NOON)
    assert alerts == [10]


async def test_waking_from_sleep_gives_only_the_latest_alert():
    clock = FakeClock(NOON - dt.timedelta(minutes=30))
    timer, alerts = make_timer(clock, leads=(600, 180, 60, 10))

    class Suspends(FakeClock):
        async def sleep(self, seconds):
            clock.current = NOON - dt.timedelta(seconds=40)  # 절전에서 깨어난 시각
            clock.sleep = FakeClock.sleep.__get__(clock)
            await asyncio.sleep(0)

    clock.sleep = Suspends().sleep
    await timer.wait(NOON)
    assert alerts == [60, 10]


async def test_past_opening_returns_immediately_without_alerts():
    clock = FakeClock(NOON + dt.timedelta(minutes=5))
    timer, alerts = make_timer(clock)
    assert await timer.wait(NOON)
    assert clock.slept == 0
    assert alerts == []


async def test_interrupt_ends_the_wait_early():
    clock = FakeClock(NOON - dt.timedelta(hours=1))
    timer, _ = make_timer(clock)
    interrupt = asyncio.Event()
    interrupt.set()
    assert not await timer.wait(NOON, interrupt)
    assert clock.now() < NOON


async def test_alert_is_on_time_even_when_the_wait_starts_between_seconds():
    clock = FakeClock(NOON - dt.timedelta(seconds=12.7))
    rang_at = []
    timer = OpeningTimer(NOON, (10,), clock, lambda _: rang_at.append(clock.now()))
    await timer.wait(NOON)
    assert rang_at == [NOON - dt.timedelta(seconds=10)]


def test_texts():
    assert format_remaining(0.2) == "00:00:01"
    assert format_remaining(3661) == "01:01:01"
    assert format_remaining(90_061) == "1일 01:01:01"
    assert format_remaining(-5) == "00:00:00"
    assert [format_lead(s) for s in (3600, 600, 10, 90)] == ["1시간", "10분", "10초", "90초"]
