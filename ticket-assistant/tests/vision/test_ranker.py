import pytest

from ticket_assistant.models import NormalizedRect, SeatPreferences, StageSide
from ticket_assistant.vision import Seat, SeatMap, SeatRanker, SeatStatus

FREE, TAKEN = SeatStatus.AVAILABLE, SeatStatus.UNAVAILABLE
VIP, NORMAL = "#7a4fd0", "#2f7fe0"


def grid(rows, *, taken=(), colors=None, stage=(80, 0, 40, 10), split=None):
    """한 줄에 10석. split 뒤에는 통로가 있어 이어지지 않는다."""
    seats = []
    for row in range(1, rows + 1):
        for number in range(1, 11):
            aisle = split is not None and number > split
            seats.append(
                Seat(
                    x=number * 20 - 10 + (40 if aisle else 0),
                    y=30 + row * 20,
                    width=16,
                    height=16,
                    color=(colors or {}).get(row, NORMAL),
                    status=TAKEN if (row, number) in taken else FREE,
                    section=1,
                    row=row,
                    number=number,
                    chain=row * 2 + aisle,
                )
            )
    return SeatMap(200, 40 + rows * 20, tuple(seats), (), stage, StageSide.TOP, 20.0)


def names(recommendation):
    return [(s.row, s.number) for s in recommendation.seats]


def best(seat_map, party=1, **preferences):
    return SeatRanker().rank(seat_map, SeatPreferences(**preferences), party)[0]


def test_front_centre_wins_by_default():
    assert names(best(grid(5), 2)) == [(1, 5), (1, 6)]


def test_taken_seats_are_never_recommended():
    seat_map = grid(3, taken={(1, 5), (1, 6)})
    for item in SeatRanker().rank(seat_map, SeatPreferences(), 2):
        assert all(seat.status is FREE for seat in item.seats)
        assert not {(1, 5), (1, 6)} & set(names(item))


def test_group_does_not_cross_an_aisle_or_a_taken_seat():
    seat_map = grid(1, split=5, taken={(1, 3)})
    groups = [names(r) for r in SeatRanker().rank(seat_map, SeatPreferences(max_candidates=20), 3)]
    # 1~2번은 3번이 팔려 끊겼고, 4~5번과 6번 사이에는 통로가 있다.
    assert groups
    assert all(min(n for _, n in g) >= 6 for g in groups)


def test_no_adjacent_seats_means_no_result_unless_the_user_allows_it():
    taken = {(row, number) for row in (1, 2) for number in range(2, 11, 2)}
    seat_map = grid(2, taken=taken)
    assert SeatRanker().rank(seat_map, SeatPreferences(), 2) == []
    apart = best(seat_map, 2, require_adjacent=False)
    assert not apart.adjacent
    assert len(apart.seats) == 2


def test_adjacent_seats_are_preferred_even_when_scattered_ones_are_allowed():
    result = best(grid(4), 3, require_adjacent=False)
    assert result.adjacent


def test_aisle_preference():
    result = best(grid(3), weight_stage=10, weight_center=0, weight_aisle=100)
    assert result.seats[0].number in (1, 10)


def test_grade_priority_can_beat_distance():
    seat_map = grid(4, colors={3: VIP})
    result = best(
        seat_map, weight_grade=100, weight_stage=10, weight_center=0, grade_priority=(VIP,)
    )
    assert result.seats[0].row == 3


def test_preferred_area_pulls_the_result_inside():
    area = NormalizedRect(left=0.7, top=0.5, right=1.0, bottom=1.0)
    seat_map = grid(6)
    result = best(seat_map, 2, weight_area=100, preferred_area=area)
    for seat in result.seats:
        assert seat.x / seat_map.width >= 0.7
        assert seat.y / seat_map.height >= 0.5


@pytest.mark.parametrize("side", list(StageSide))
def test_ranking_without_a_detected_stage_uses_the_chosen_side(side):
    base = grid(5, stage=None)
    seat_map = SeatMap(base.width, base.height, base.seats, (), None, side, 20.0)
    seat = best(seat_map, weight_center=0).seats[0]
    expected = {
        StageSide.BOTTOM: seat.row == 5,
        StageSide.LEFT: seat.number == 1,
        StageSide.RIGHT: seat.number == 10,
    }.get(side, seat.row == 1)
    assert expected


def test_results_are_sorted_distinct_and_limited():
    results = SeatRanker().rank(grid(6), SeatPreferences(max_candidates=4), 2)
    assert len(results) == 4
    scores = [r.score for r in results]
    assert scores == sorted(scores, reverse=True)
    assert all(0 <= s <= 100 for s in scores)
    used = [name for r in results for name in names(r)]
    assert len(used) == len(set(used))


def test_party_larger_than_the_free_seats():
    assert (
        SeatRanker().rank(grid(1, taken={(1, n) for n in range(1, 10)}), SeatPreferences(), 2) == []
    )
    assert SeatRanker().rank(SeatMap(10, 10), SeatPreferences(), 1) == []


def test_all_weights_zero_still_works():
    preferences = SeatPreferences(weight_stage=0, weight_center=0, weight_area=0)
    assert SeatRanker().rank(grid(2), preferences, 1)


def test_explanation_names_only_the_criteria_in_use():
    text = best(grid(3), 2).explanation
    assert "무대와 가까움" in text
    assert "중앙" in text
    assert "통로" not in text
