import asyncio
import datetime as dt

from tests.support import NOON, FakeClock
from ticket_assistant.services.scheduler import OpeningTimer, format_lead, format_remaining


def make_timer(clock, leads=(60, 10), opening=NOON):
    ticks, alerts = [], []
    return OpeningTimer(opening, leads, clock, ticks.append, alerts.append), ticks, alerts


async def test_alerts_fire_once_each_in_order_and_wait_ends_on_time():
    clock = FakeClock(NOON - dt.timedelta(seconds=90))
    timer, ticks, alerts = make_timer(clock)
    assert await timer.wait(NOON)
    assert alerts == [60, 10]
    assert clock.now() == NOON
    assert ticks[0] == 90
    assert ticks[-1] <= 0


async def test_alerts_already_missed_at_start_are_skipped():
    clock = FakeClock(NOON - dt.timedelta(seconds=30))
    timer, _, alerts = make_timer(clock)
    await timer.wait(NOON)
    assert alerts == [10]


async def test_waking_from_sleep_gives_only_the_latest_alert():
    clock = FakeClock(NOON - dt.timedelta(minutes=30))
    timer, _, alerts = make_timer(clock, leads=(600, 180, 60, 10))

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
    timer, _, alerts = make_timer(clock)
    assert await timer.wait(NOON)
    assert clock.slept == 0
    assert alerts == []


async def test_interrupt_ends_the_wait_early():
    clock = FakeClock(NOON - dt.timedelta(hours=1))
    timer, _, _ = make_timer(clock)
    interrupt = asyncio.Event()
    interrupt.set()
    assert not await timer.wait(NOON, interrupt)
    assert clock.now() < NOON


async def test_countdown_updates_every_second():
    clock = FakeClock(NOON - dt.timedelta(seconds=5.4))
    timer, ticks, _ = make_timer(clock)
    await timer.wait(NOON)
    assert [round(t, 1) for t in ticks] == [5.4, 5.0, 4.0, 3.0, 2.0, 1.0, 0.0]


def test_texts():
    assert format_remaining(0.2) == "00:00:01"
    assert format_remaining(3661) == "01:01:01"
    assert format_remaining(90_061) == "1일 01:01:01"
    assert format_remaining(-5) == "00:00:00"
    assert [format_lead(s) for s in (3600, 600, 10, 90)] == ["1시간", "10분", "10초", "90초"]
