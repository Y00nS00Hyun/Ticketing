import itertools

import pytest

from tests.support import NOON
from ticket_assistant.core.errors import InvalidTransitionError
from ticket_assistant.core.state_machine import TRANSITIONS, State, StateMachine

# 지시서가 요구한 상태 12개
REQUIRED = {
    "IDLE",
    "INITIALIZING",
    "LOGIN_REQUIRED",
    "WAITING_FOR_OPEN",
    "QUEUE_WAITING",
    "AUTH_REQUIRED",
    "SEAT_MAP_READY",
    "USER_SELECTION",
    "USER_CONFIRMATION",
    "COMPLETED",
    "FAILED",
    "STOPPED",
}


def machine_at(*path: State) -> StateMachine:
    machine = StateMachine(lambda: NOON)
    for state in path:
        machine.transition(state)
    return machine


def reach(target: State) -> StateMachine:
    """target까지 가는 가장 짧은 길을 밟은 기계."""
    paths = [(State.IDLE,)]
    seen = {State.IDLE}
    while paths:
        path = paths.pop(0)
        if path[-1] is target:
            return machine_at(*path[1:])
        for step in TRANSITIONS[path[-1]] - seen:
            seen.add(step)
            paths.append((*path, step))
    raise AssertionError(f"{target}에 갈 수 없습니다")


def test_states_match_the_specification():
    assert {state.value for state in State} == REQUIRED
    assert set(TRANSITIONS) == set(State)


@pytest.mark.parametrize(("source", "target"), list(itertools.product(State, State)))
def test_every_pair_is_either_allowed_or_rejected_without_side_effects(source, target):
    machine = reach(source)
    before = machine.history
    if target in TRANSITIONS[source]:
        assert machine.transition(target, "이유").target is target
        assert machine.state is target
    else:
        with pytest.raises(InvalidTransitionError):
            machine.transition(target)
        assert machine.state is source
        assert machine.history == before


def test_completion_always_passes_user_confirmation():
    sources = {state for state, targets in TRANSITIONS.items() if State.COMPLETED in targets}
    assert sources == {State.USER_CONFIRMATION}


def test_every_active_state_can_stop_and_fail():
    for state in State:
        if state is State.IDLE or state.terminal:
            continue
        assert {State.STOPPED, State.FAILED} <= TRANSITIONS[state]


def test_finished_states_only_return_to_idle():
    for state in (State.COMPLETED, State.FAILED, State.STOPPED):
        assert TRANSITIONS[state] == {State.IDLE}
        machine = reach(state)
        machine.reset()
        assert machine.state is State.IDLE


def test_transitions_are_logged_and_published(caplog):
    seen = []
    machine = StateMachine(lambda: NOON, seen.append, "시험")
    with caplog.at_level("INFO"):
        machine.transition(State.INITIALIZING, "준비")
    assert [t.target for t in seen] == [State.INITIALIZING]
    assert "IDLE -> INITIALIZING: 준비" in caplog.text


def test_advance_records_skipped_steps_as_inferred():
    machine = reach(State.QUEUE_WAITING)
    assert machine.advance(State.COMPLETED, "완료 화면")
    tail = [(t.target, t.inferred) for t in machine.history[-3:]]
    assert tail == [
        (State.USER_SELECTION, True),
        (State.USER_CONFIRMATION, True),
        (State.COMPLETED, False),
    ]


def test_advance_to_the_same_state_does_nothing():
    machine = reach(State.USER_SELECTION)
    before = machine.history
    assert not machine.advance(State.USER_SELECTION)
    assert machine.history == before


def test_advance_cannot_leave_a_finished_state():
    machine = reach(State.STOPPED)
    assert not machine.can_advance(State.COMPLETED)
    with pytest.raises(InvalidTransitionError):
        machine.advance(State.COMPLETED)
