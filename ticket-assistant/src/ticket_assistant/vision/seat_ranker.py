"""선호 조건에 따라 좌석에 점수를 매기고 추천한다."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

import numpy as np

from ticket_assistant.models import SeatPreferences, StageSide
from ticket_assistant.vision.seat_detector import (
    SAME_COLOR,
    Seat,
    SeatMap,
    SeatStatus,
    color_distance,
)

_NAMES = {
    "stage": "무대와 가까움",
    "center": "중앙",
    "aisle": "통로 옆",
    "grade": "선호 등급",
    "area": "선호 구역",
}
# 떨어진 좌석을 묶을 때, 좌석 한 칸만큼 벌어질 때마다 빼는 점수
_SPREAD_PENALTY = 0.06


@dataclass(frozen=True, slots=True)
class Recommendation:
    seats: tuple[Seat, ...]
    score: float
    """0~100"""
    parts: dict[str, float]
    """기준별 0~1 점수. 사용자가 가중치를 0으로 둔 기준은 들어 있지 않다."""
    adjacent: bool = True

    @property
    def label(self) -> str:
        first = self.seats[0]
        if len(self.seats) == 1:
            return first.label
        if self.adjacent:
            last = self.seats[-1]
            return f"{first.section}구역 {first.row}줄 {first.number}~{last.number}번째"
        return ", ".join(seat.label for seat in self.seats)

    @property
    def explanation(self) -> str:
        return " · ".join(f"{_NAMES[name]} {value:.0%}" for name, value in self.parts.items())


class SeatRanker:
    def rank(
        self, seat_map: SeatMap, preferences: SeatPreferences, party_size: int = 1
    ) -> list[Recommendation]:
        """점수가 높은 순서로, 서로 겹치지 않는 추천을 돌려준다."""
        seats = seat_map.seats
        free = [i for i, seat in enumerate(seats) if seat.status is SeatStatus.AVAILABLE]
        if len(free) < party_size:
            return []
        weights, parts = self._score_parts(seat_map, preferences)
        total = sum(weights.values())
        scores = (
            sum(weights[name] * parts[name] for name in weights) / total
            if total
            else np.full(len(seats), 0.5)
        )
        groups = self._adjacent_groups(seats, party_size)
        ranked = [(float(scores[list(g)].mean()), g, True) for g in groups]
        if not preferences.require_adjacent and party_size > 1:
            ranked += self._scattered_groups(seats, free, scores, party_size, seat_map.pitch)
        ranked.sort(key=lambda item: (-item[0], item[1]))

        result: list[Recommendation] = []
        used: set[int] = set()
        for score, group, adjacent in ranked:
            if used & set(group):
                continue
            used |= set(group)
            detail = {
                name: float(parts[name][list(group)].mean())
                for name in weights
                if weights[name] > 0
            }
            members = tuple(seats[i] for i in group)
            result.append(Recommendation(members, 100 * max(0.0, score), detail, adjacent))
            if len(result) == preferences.max_candidates:
                break
        return result

    # 점수 ------------------------------------------------------------------

    @staticmethod
    def _score_parts(
        seat_map: SeatMap, preferences: SeatPreferences
    ) -> tuple[dict[str, int], dict[str, np.ndarray]]:
        seats = seat_map.seats
        points = np.array([(s.x, s.y) for s in seats])
        depth, offset = _stage_distances(seat_map, points)
        weights = {
            "stage": preferences.weight_stage,
            "center": preferences.weight_center,
            "aisle": preferences.weight_aisle,
            "grade": preferences.weight_grade if preferences.grade_priority else 0,
            "area": preferences.weight_area if preferences.preferred_area else 0,
        }
        parts = {
            "stage": 1 - _normalized(depth),
            "center": 1 - offset / (offset.max() or 1.0),
            "aisle": _aisle_scores(seats),
            "grade": _grade_scores(seats, preferences.grade_priority),
            "area": np.zeros(len(seats)),
        }
        if (area := preferences.preferred_area) is not None:
            x, y = points[:, 0] / seat_map.width, points[:, 1] / seat_map.height
            inside = (x >= area.left) & (x <= area.right) & (y >= area.top) & (y <= area.bottom)
            parts["area"] = inside.astype(float)
        return weights, parts

    # 묶음 ------------------------------------------------------------------

    @staticmethod
    def _adjacent_groups(seats: tuple[Seat, ...], party_size: int) -> list[tuple[int, ...]]:
        """한 줄에서 통로나 팔린 좌석 없이 이어진 좌석들."""
        chains: dict[int, list[int]] = defaultdict(list)
        for index, seat in enumerate(seats):
            chains[seat.chain].append(index)
        groups = []
        for members in chains.values():
            members.sort(key=lambda i: (seats[i].number, seats[i].x, seats[i].y))
            run: list[int] = []
            for index in members:
                if seats[index].status is not SeatStatus.AVAILABLE:
                    run = []
                    continue
                run.append(index)
                if len(run) >= party_size:
                    groups.append(tuple(run[-party_size:]))
        return groups

    @staticmethod
    def _scattered_groups(
        seats: tuple[Seat, ...], free: list[int], scores: np.ndarray, party_size: int, pitch: float
    ) -> list[tuple[float, tuple[int, ...], bool]]:
        """붙은 자리가 부족할 때 쓰는, 되도록 가까운 좌석 묶음."""
        points = np.array([(seats[i].x, seats[i].y) for i in free])
        best = sorted(range(len(free)), key=lambda n: -scores[free[n]])[:200]
        groups = []
        for start in best:
            distance = np.linalg.norm(points - points[start], axis=1)
            near = np.argsort(distance, kind="stable")[:party_size]
            spread = float(distance[near].max()) / (pitch or 1.0) - (party_size - 1)
            group = tuple(sorted(free[n] for n in near))
            score = float(scores[list(group)].mean()) - _SPREAD_PENALTY * max(0.0, spread)
            groups.append((score - _SPREAD_PENALTY, group, False))
        return groups


def _normalized(values: np.ndarray) -> np.ndarray:
    low, high = values.min(), values.max()
    return (values - low) / (high - low) if high > low else np.zeros_like(values)


def _stage_distances(seat_map: SeatMap, points: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(무대까지의 거리, 무대 중심선에서 벗어난 거리)."""
    if seat_map.stage is not None:
        x, y, width, height = seat_map.stage
    else:
        # 무대를 찾지 못했으면 좌석 바로 바깥, 정해진 쪽의 가운데에 있다고 본다.
        left, top = points.min(axis=0)
        right, bottom = points.max(axis=0)
        margin = 2 * (seat_map.pitch or 1.0)
        x, y = (left + right) / 2, (top + bottom) / 2
        width = height = 0.0
        match seat_map.stage_side:
            case StageSide.BOTTOM:
                y = bottom + margin
            case StageSide.LEFT:
                x = left - margin
            case StageSide.RIGHT:
                x = right + margin
            case _:
                y = top - margin
    dx = np.maximum(np.maximum(x - points[:, 0], points[:, 0] - (x + width)), 0)
    dy = np.maximum(np.maximum(y - points[:, 1], points[:, 1] - (y + height)), 0)
    if seat_map.stage_side in (StageSide.LEFT, StageSide.RIGHT):
        offset = np.abs(points[:, 1] - (y + height / 2))
    else:
        offset = np.abs(points[:, 0] - (x + width / 2))
    return np.hypot(dx, dy), offset


def _aisle_scores(seats: tuple[Seat, ...]) -> np.ndarray:
    """줄의 끝이면 1, 안쪽으로 한 칸 갈 때마다 절반으로 줄어든다."""
    chains: dict[int, list[int]] = defaultdict(list)
    for index, seat in enumerate(seats):
        chains[seat.chain].append(index)
    result = np.zeros(len(seats))
    for members in chains.values():
        members.sort(key=lambda i: (seats[i].number, seats[i].x, seats[i].y))
        last = len(members) - 1
        for position, index in enumerate(members):
            result[index] = 0.5 ** min(position, last - position)
    return result


def _grade_scores(seats: tuple[Seat, ...], priority: tuple[str, ...]) -> np.ndarray:
    if not priority:
        return np.zeros(len(seats))
    by_color: dict[str, float] = {}
    for color in {seat.color for seat in seats}:
        by_color[color] = 0.0
        for rank, wanted in enumerate(priority):
            if color_distance(color, wanted) < SAME_COLOR:
                by_color[color] = 1 - rank / len(priority)
                break
    return np.array([by_color[seat.color] for seat in seats])
