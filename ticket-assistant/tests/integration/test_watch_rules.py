"""취소표 감시의 규칙이 무엇이 언제 일어나도 지켜지는지.

다른 시험은 생각해 낸 상황만 본다. 여기서는 매진과 취소, 조회와 전송의 실패, 사용자의 조작, 앱의
종료가 아무 때나 겹친다. 실패한 seed로 play()를 부르면 똑같이 다시 흘러간다.
"""

from collections import Counter
from unittest import mock

import pytest

from tests.watch_rules import play
from ticket_assistant.services import (
    availability_watcher,
    notification_dispatcher,
    priority_matcher,
)
from ticket_assistant.services.availability_watcher import AvailabilityWatcher
from ticket_assistant.services.watch_scheduler import WatchScheduler

SEEDS, PARTS = 120, 4


@pytest.mark.parametrize("part", range(PARTS))
def test_rules_hold_whatever_happens(part):
    happened: Counter[str] = Counter()
    for seed in range(part, SEEDS, PARTS):
        world = play(seed)
        assert world.judge.bad == [], f"seed {seed}"
        happened += world.counts
    for kind in ("조회", "전송", "문제 알림", "접근 제한", "꺼짐", "절전", "조작"):
        assert happened[kind], f"'{kind}'이(가) 한 번도 없어서 확인한 것이 없다"


@pytest.mark.parametrize(
    ("owner", "name", "wrong"),
    [
        (availability_watcher, "ABSENCES_TO_CLOSE", 1),
        (priority_matcher, "STALE_MISSES", 1),
        (notification_dispatcher, "CONFIRMED_FOR", 1e9),
        (AvailabilityWatcher, "_is_running", lambda *_: True),
        (AvailabilityWatcher, "_warn", lambda *_: None),
        (WatchScheduler, "_wait", lambda _self, _query, lookup: lookup.interval),
    ],
    ids=[
        "한 번 사라지면 매진으로 봄",
        "한 번 못 보면 알린 것을 잊음",
        "묵은 확인을 믿음",
        "멈춘 작업도 보냄",
        "문제를 알리지 않음",
        "실패해도 간격을 늘리지 않음",
    ],
)
def test_broken_rule_is_noticed(owner, name, wrong):
    """늘 통과하는 검사는 쓸모가 없다. 규칙을 일부러 틀리게 하면 알아채야 한다."""
    with mock.patch.object(owner, name, wrong):
        assert any(play(seed).judge.bad for seed in range(12))
