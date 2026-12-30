"""좌석 배치도 이미지에서 좌석을 찾는다.

좌석은 '색이 고르고 크기가 비슷한 작은 조각이 일정한 간격으로 놓인 것'으로 본다.
배경색을 가정하지 않으므로 어두운 바탕이나 그라데이션 위의 좌석도 찾을 수 있다.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from enum import StrEnum

import cv2
import numpy as np

from ticket_assistant.models import StageSide

# 이웃한 화소의 밝기·색 차이가 이보다 작으면 같은 면으로 본다(8비트 Lab 기준).
# 작은 값은 배경과 색이 비슷한 좌석을, 큰 값은 압축 잡음이 낀 좌석을 찾는다.
FLATNESS_LEVELS = (14, 7, 28)
# 이미 찾은 좌석과 이만큼 비슷한 화소를 같은 색으로 본다(8비트 Lab 기준).
COLOR_REACH = 20.0
# 작업용 이미지의 긴 변 길이. 너무 작은 좌석은 확대해서 찾는다.
MAX_WORKING_SIDE = 2600
MAX_UPSCALED_SIDE = 4800
MIN_CLEAR_SEAT = 11.0
MAX_SEATS = 12_000
NEUTRAL_CHROMA = 9.0
SAME_COLOR = 9.0


class SeatStatus(StrEnum):
    AVAILABLE = "available"
    UNAVAILABLE = "unavailable"
    IGNORED = "ignored"

    @property
    def label(self) -> str:
        return {
            SeatStatus.AVAILABLE: "예매 가능",
            SeatStatus.UNAVAILABLE: "예매 불가",
            SeatStatus.IGNORED: "좌석 아님",
        }[self]


@dataclass(frozen=True, slots=True)
class Seat:
    x: float
    y: float
    width: float
    height: float
    color: str
    status: SeatStatus
    section: int = 0
    row: int = 0
    number: int = 0
    chain: int = 0
    """끊기지 않고 옆으로 이어진 좌석 묶음. 같은 값이면 통로 없이 이어져 있다."""

    @property
    def label(self) -> str:
        return f"{self.section}구역 {self.row}줄 {self.number}번째"


@dataclass(frozen=True, slots=True)
class ColorGroup:
    color: str
    count: int
    status: SeatStatus


@dataclass(frozen=True)
class SeatMap:
    width: int
    height: int
    seats: tuple[Seat, ...] = ()
    colors: tuple[ColorGroup, ...] = ()
    stage: tuple[float, float, float, float] | None = None
    """무대로 본 영역 (x, y, 너비, 높이). 찾지 못했으면 None."""
    stage_side: StageSide = StageSide.TOP
    pitch: float = 0.0

    @property
    def available(self) -> tuple[Seat, ...]:
        return tuple(s for s in self.seats if s.status is SeatStatus.AVAILABLE)


@dataclass
class _Blobs:
    """크기와 모양이 좌석처럼 보이는 조각들. 행 하나가 조각 하나다."""

    centers: np.ndarray
    sizes: np.ndarray
    colors: np.ndarray
    others: list[tuple[float, float, float, float, float]] = field(default_factory=list)
    """좌석보다 훨씬 큰 조각 (x, y, 너비, 높이, 채움 비율). 무대 후보로 쓴다."""
    background: np.ndarray = field(default_factory=lambda: np.full(3, 255.0))

    @property
    def side(self) -> np.ndarray:
        return np.sqrt(self.sizes.prod(axis=1))

    def join(self, other: _Blobs) -> _Blobs:
        """무대 후보와 배경은 첫 번째 것을 쓴다."""
        return replace(
            self,
            centers=np.concatenate([self.centers, other.centers]),
            sizes=np.concatenate([self.sizes, other.sizes]),
            colors=np.concatenate([self.colors, other.colors]),
        )

    def without_repeats(self) -> _Blobs:
        """같은 자리에서 여러 번 찾은 조각은 가장 큰 것만 남긴다."""
        if len(self) < 2:
            return self
        order = np.argsort(-self.side, kind="stable")
        reach = 0.5 * float(np.median(self.side))
        cells: dict[tuple[int, int], list[int]] = {}
        keep = np.zeros(len(self), dtype=bool)
        for index in order:
            x, y = self.centers[index]
            column, row = int(x // reach), int(y // reach)
            near = (
                other
                for i in (-1, 0, 1)
                for j in (-1, 0, 1)
                for other in cells.get((column + i, row + j), ())
            )
            if any(math.dist(self.centers[other], (x, y)) < reach for other in near):
                continue
            keep[index] = True
            cells.setdefault((column, row), []).append(int(index))
        return self.pick(keep)

    def pick(self, mask: np.ndarray) -> _Blobs:
        return replace(
            self,
            centers=self.centers[mask],
            sizes=self.sizes[mask],
            colors=self.colors[mask],
        )

    def __len__(self) -> int:
        return len(self.centers)


def _to_lab(colors_bgr: np.ndarray) -> np.ndarray:
    pixels = (colors_bgr.reshape(-1, 1, 3) / 255).astype(np.float32)
    return cv2.cvtColor(pixels, cv2.COLOR_BGR2LAB).reshape(-1, 3)


def _to_lab8(colors_bgr: np.ndarray) -> np.ndarray:
    """이미지와 같은 8비트 눈금의 Lab."""
    pixels = colors_bgr.reshape(-1, 1, 3).round().clip(0, 255).astype(np.uint8)
    return cv2.cvtColor(pixels, cv2.COLOR_BGR2LAB).reshape(-1, 3).astype(np.float64)


def _to_hex(bgr: np.ndarray) -> str:
    blue, green, red = (round(float(c)) for c in bgr)
    return f"#{red:02x}{green:02x}{blue:02x}"


def hex_to_bgr(color: str) -> np.ndarray:
    value = color.removeprefix("#")
    return np.array([int(value[i : i + 2], 16) for i in (4, 2, 0)], dtype=np.float64)


def color_distance(first: str, second: str) -> float:
    lab = _to_lab(np.stack([hex_to_bgr(first), hex_to_bgr(second)]))
    return float(np.linalg.norm(lab[0] - lab[1]))


def _nearest(points: np.ndarray, count: int) -> tuple[np.ndarray, np.ndarray]:
    """점마다 가까운 이웃 count개의 (번호, 거리). 가까운 순서로 준다."""
    total = len(points)
    count = min(count, total - 1)
    data = np.ascontiguousarray(points, dtype=np.float32)
    # algorithm 4는 KD-트리 하나로 찾는 방식이고, checks -1은 근사하지 않는다는 뜻이다.
    tree = cv2.flann_Index(data, {"algorithm": 4, "leaf_max_size": 10})
    found, squares = tree.knnSearch(
        data, count + 1, params={"checks": -1, "eps": 0.0, "sorted": True}
    )
    itself = found == np.arange(total)[:, None]
    itself[~itself.any(axis=1), -1] = True
    shape = (total, count)
    return found[~itself].reshape(shape), np.sqrt(squares[~itself]).reshape(shape)


class _Groups:
    """합집합 찾기(union-find)."""

    def __init__(self, count: int) -> None:
        self._parent = list(range(count))

    def find(self, item: int) -> int:
        parent = self._parent
        while parent[item] != item:
            parent[item] = parent[parent[item]]
            item = parent[item]
        return item

    def join(self, first: int, second: int) -> None:
        self._parent[self.find(first)] = self.find(second)

    def labels(self) -> np.ndarray:
        roots = [self.find(i) for i in range(len(self._parent))]
        return np.unique(roots, return_inverse=True)[1]


class SeatDetector:
    def detect(
        self,
        image: np.ndarray,
        *,
        statuses: Mapping[str, SeatStatus] | None = None,
        stage_side: StageSide = StageSide.AUTO,
    ) -> SeatMap:
        """statuses는 사용자가 고친 색상별 판정이다."""
        height, width = image.shape[:2]
        blobs, scale = self._search(image)
        if len(blobs) == 0:
            return SeatMap(width, height)
        centers = blobs.centers / scale
        sizes = blobs.sizes / scale
        groups, membership = self._group_colors(blobs, statuses or {})
        keep = np.array([groups[m].status is not SeatStatus.IGNORED for m in membership])
        colors = tuple(groups)
        if not keep.any():
            return SeatMap(width, height, colors=colors)
        centers, sizes, membership = centers[keep], sizes[keep], membership[keep]

        stage = self._find_stage(blobs, centers, sizes, scale, stage_side)
        side = self._resolve_side(stage, centers, stage_side)
        layout = _Layout(centers, side)
        seats = tuple(
            Seat(
                float(centers[i, 0]),
                float(centers[i, 1]),
                float(sizes[i, 0]),
                float(sizes[i, 1]),
                groups[membership[i]].color,
                groups[membership[i]].status,
                int(layout.section[i]),
                int(layout.row[i]),
                int(layout.number[i]),
                int(layout.chain[i]),
            )
            for i in range(len(centers))
        )
        return SeatMap(width, height, seats, colors, stage, side, layout.pitch)

    # 좌석 조각 찾기 -----------------------------------------------------------

    def _search(self, image: np.ndarray) -> tuple[_Blobs, float]:
        longest = max(image.shape[:2])
        base = min(1.0, MAX_WORKING_SIDE / longest)
        best, best_scale = self._find_blobs(image, base), base
        for factor in (2, 3):
            clear = len(best) > 0 and float(np.median(best.sizes)) >= MIN_CLEAR_SEAT
            if clear or longest * base * factor > MAX_UPSCALED_SIDE:
                break
            blobs = self._find_blobs(image, base * factor)
            if len(blobs) >= len(best):
                best, best_scale = blobs, base * factor
        return best, best_scale

    def _find_blobs(self, image: np.ndarray, scale: float) -> _Blobs:
        if scale != 1.0:
            method = cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC
            image = cv2.resize(image, None, fx=scale, fy=scale, interpolation=method)
        lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
        gradient = cv2.morphologyEx(lab, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8)).max(axis=2)
        blobs = self._measure(image, gradient < FLATNESS_LEVELS[0])
        for level in FLATNESS_LEVELS[1:]:
            known = self._around(blobs, image.shape)
            blobs = blobs.join(self._measure(image, gradient < level, known=known))
        if len(blobs) < 3:
            return blobs.pick(np.zeros(len(blobs), dtype=bool))
        blobs = self._keep_regular(self._keep_common_size(blobs).without_repeats())
        if len(blobs):
            blobs = self._keep_regular(self._search_by_color(image, lab, blobs))
        return blobs

    def _search_by_color(self, image: np.ndarray, lab: np.ndarray, blobs: _Blobs) -> _Blobs:
        """찾은 좌석과 같은 색을 다시 찾는다. 번호가 적혀 조각난 좌석을 되찾는다."""
        side = float(np.median(blobs.side))
        background = _to_lab8(blobs.background[None])[0]
        colors = _to_lab8(blobs.colors)
        left = np.ones(len(colors), dtype=bool)
        found = blobs
        while left.any():
            seed = np.median(colors[left], axis=0)
            seed = colors[left][int(np.argmin(np.linalg.norm(colors[left] - seed, axis=1)))]
            near = left & (np.linalg.norm(colors - seed, axis=1) < COLOR_REACH)
            left &= ~near
            center = np.median(colors[near], axis=0)
            reach = min(COLOR_REACH, 0.4 * float(np.linalg.norm(center - background)))
            if near.sum() < 3 or reach < 3:
                continue
            low, high = (np.clip(center + d, 0, 255) for d in (-reach, reach))
            mask = cv2.inRange(lab, low, high)
            known = self._around(found, image.shape)
            extra = self._measure(image, mask, margin=0, known=known)
            if len(extra):
                extra = extra.pick(np.abs(np.log(extra.side / side)) <= math.log(1.25))
                found = found.join(extra)
        return found.without_repeats()

    def _around(self, blobs: _Blobs, shape: tuple[int, ...]) -> np.ndarray | None:
        """이미 찾은 좌석의 중심 둘레. 같은 좌석을 다시 재지 않으려고 쓴다."""
        if len(blobs) < 3:
            return None
        seats = self._keep_common_size(blobs)
        marks = np.zeros(shape[:2], np.uint8)
        x, y = seats.centers.round().astype(int).T
        marks[y.clip(0, shape[0] - 1), x.clip(0, shape[1] - 1)] = 1
        reach = max(3, int(0.5 * float(np.median(seats.side))) | 1)
        return cv2.dilate(marks, np.ones((reach, reach), np.uint8))

    @staticmethod
    def _measure(
        image: np.ndarray, mask: np.ndarray, *, margin: int = 2, known: np.ndarray | None = None
    ) -> _Blobs:
        """margin은 mask에서 빠진 좌석 테두리의 두께(양쪽 합). known 위의 조각은 건너뛴다."""
        _, labels, stats, _ = cv2.connectedComponentsWithStats(
            mask.astype(np.uint8, copy=False), connectivity=4
        )
        height, width = labels.shape
        w, h = stats[:, cv2.CC_STAT_WIDTH], stats[:, cv2.CC_STAT_HEIGHT]
        area = stats[:, cv2.CC_STAT_AREA]
        ids = np.arange(len(stats))
        longest_seat = 0.12 * max(height, width)
        looks_like_seat = (
            (np.minimum(w, h) >= 3)
            & (np.maximum(w, h) <= longest_seat)
            & (np.maximum(w, h) <= 2.4 * np.minimum(w, h))
            & (area >= 0.35 * w * h)
            & (ids > 0)
        )
        if known is not None:
            middle_x = stats[:, cv2.CC_STAT_LEFT] + w // 2
            middle_y = stats[:, cv2.CC_STAT_TOP] + h // 2
            looks_like_seat &= known[middle_y, middle_x] == 0
        centers, sizes, colors = [], [], []
        for index in np.flatnonzero(looks_like_seat):
            x, y, bw, bh = stats[index, :4]
            window = (slice(y, y + bh), slice(x, x + bw))
            mask = (labels[window] == index).astype(np.uint8)
            outline = max(
                cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)[0],
                key=len,
            )
            (cx, cy), (rw, rh), _ = cv2.minAreaRect(outline)
            if min(rw, rh) < 2 or max(rw, rh) > 2.0 * min(rw, rh):
                continue
            # 원은 약 0.785, 사각형은 1에 가깝다. 글자나 화살표는 이보다 훨씬 작다.
            if cv2.contourArea(outline) < 0.66 * rw * rh:
                continue
            centers.append((x + cx, y + cy))
            sizes.append((bw + margin, bh + margin))
            colors.append(cv2.mean(image[window], mask)[:3])

        big = np.flatnonzero((np.maximum(w, h) > 0.05 * max(height, width)) & (ids > 0))
        others = [(*(float(v) for v in stats[i, :4]), float(area[i] / (w[i] * h[i]))) for i in big]
        background = np.full(3, 255.0)
        if len(stats) > 1:
            largest = 1 + int(np.argmax(area[1:]))
            background = np.array(cv2.mean(image, (labels == largest).astype(np.uint8))[:3])
        return _Blobs(
            np.array(centers, dtype=np.float64).reshape(-1, 2),
            np.array(sizes, dtype=np.float64).reshape(-1, 2),
            np.array(colors, dtype=np.float64).reshape(-1, 3),
            others,
            background,
        )

    @staticmethod
    def _keep_common_size(blobs: _Blobs) -> _Blobs:
        """가장 흔한 크기의 조각만 남긴다."""
        side = np.log(blobs.side)
        ordered = np.sort(side)
        window = math.log(1.4)
        ends = np.searchsorted(ordered, ordered + window, side="right")
        start = int(np.argmax(ends - np.arange(len(ordered))))
        middle = float(np.median(ordered[start : ends[start]]))
        return blobs.pick(np.abs(side - middle) <= math.log(1.3))

    @staticmethod
    def _keep_regular(blobs: _Blobs) -> _Blobs:
        """일정한 간격으로 이웃한 조각만 남긴다. 범례와 글자를 걸러 낸다."""
        if len(blobs) < 3:
            return blobs.pick(np.zeros(len(blobs), dtype=bool))
        if len(blobs) > MAX_SEATS:
            blobs = blobs.pick(np.arange(len(blobs)) < MAX_SEATS)
        indexes, distances = _nearest(blobs.centers, 6)
        pitch = float(np.median(distances[:, 0]))
        side = float(np.median(blobs.side))
        # 글자 속 빈칸도 작은 조각이지만 좌석과 달리 간격이 제각각이다.
        steady = np.abs(distances[:, 0] - pitch) <= max(1.0, 0.15 * pitch)
        if pitch > 4 * side or steady.mean() < 0.6:
            return blobs.pick(np.zeros(len(blobs), dtype=bool))
        groups = _Groups(len(blobs))
        for i, j in zip(*np.nonzero(distances <= 1.7 * pitch), strict=True):
            groups.join(int(i), int(indexes[i, j]))
        labels = groups.labels()
        return blobs.pick(np.bincount(labels)[labels] >= 4)

    # 색상 ------------------------------------------------------------------

    @staticmethod
    def _group_colors(
        blobs: _Blobs, statuses: Mapping[str, SeatStatus]
    ) -> tuple[list[ColorGroup], np.ndarray]:
        lab = _to_lab(blobs.colors)
        membership = np.full(len(lab), -1)
        members: list[np.ndarray] = []
        while (left := np.flatnonzero(membership < 0)).size:
            # 가장 많은 좌석이 비슷하게 가진 색을 기준으로 묶는다.
            sample = left[:: max(1, len(left) // 400)]
            gaps = np.linalg.norm(lab[sample, None] - lab[left][None], axis=2)
            seed = sample[int(np.argmax((gaps < SAME_COLOR).sum(axis=1)))]
            near = left[np.linalg.norm(lab[left] - lab[seed], axis=1) < SAME_COLOR]
            membership[near] = len(members)
            members.append(near)
        order = sorted(range(len(members)), key=lambda i: -len(members[i]))
        rename = np.empty(len(order), dtype=np.int64)
        rename[order] = np.arange(len(order))

        background = _to_lab(blobs.background[None])[0]
        groups = []
        for index in order:
            color = np.median(blobs.colors[members[index]], axis=0)
            color_lab = _to_lab(color[None])[0]
            neutral = float(np.hypot(color_lab[1], color_lab[2])) < NEUTRAL_CHROMA
            hidden = float(np.linalg.norm(color_lab - background)) < SAME_COLOR
            status = SeatStatus.UNAVAILABLE if neutral or hidden else SeatStatus.AVAILABLE
            name = _to_hex(color)
            for chosen, override in statuses.items():
                if color_distance(chosen, name) < SAME_COLOR:
                    status = override
            groups.append(ColorGroup(name, len(members[index]), status))
        return groups, rename[membership]

    # 무대 ------------------------------------------------------------------

    @staticmethod
    def _find_stage(
        blobs: _Blobs,
        centers: np.ndarray,
        sizes: np.ndarray,
        scale: float,
        wanted: StageSide,
    ) -> tuple[float, float, float, float] | None:
        """좌석 바깥에 있는 크고 네모난 면을 무대로 본다."""
        seat_area = float(np.median(sizes.prod(axis=1)))
        left, top = centers.min(axis=0)
        right, bottom = centers.max(axis=0)
        best, best_area = None, 0.0
        for x, y, w, h, fill in blobs.others:
            x, y, w, h = x / scale, y / scale, w / scale, h / scale
            inside = (
                (centers[:, 0] > x)
                & (centers[:, 0] < x + w)
                & (centers[:, 1] > y)
                & (centers[:, 1] < y + h)
            )
            if inside.any() or fill < 0.55 or w * h < 6 * seat_area:
                continue
            cx, cy = x + w / 2, y + h / 2
            side = _side_of(cx, cy, left, top, right, bottom)
            if side is None or (wanted is not StageSide.AUTO and side is not wanted):
                continue
            if w * h > best_area:
                best, best_area = (x, y, w, h), w * h
        return best

    @staticmethod
    def _resolve_side(
        stage: tuple[float, float, float, float] | None, centers: np.ndarray, wanted: StageSide
    ) -> StageSide:
        if wanted is not StageSide.AUTO:
            return wanted
        if stage is None:
            return StageSide.TOP
        x, y, w, h = stage
        left, top = centers.min(axis=0)
        right, bottom = centers.max(axis=0)
        return _side_of(x + w / 2, y + h / 2, left, top, right, bottom) or StageSide.TOP


def _side_of(
    x: float, y: float, left: float, top: float, right: float, bottom: float
) -> StageSide | None:
    """점이 좌석 영역의 어느 쪽 바깥에 있는지. 안쪽이면 None."""
    outside = {
        StageSide.TOP: top - y,
        StageSide.BOTTOM: y - bottom,
        StageSide.LEFT: left - x,
        StageSide.RIGHT: x - right,
    }
    side = max(outside, key=lambda s: outside[s])
    return side if outside[side] > 0 else None


class _Layout:
    """좌석 중심점만으로 구역, 줄, 순번을 정한다. 기울거나 휜 줄도 다룬다."""

    def __init__(self, centers: np.ndarray, side: StageSide) -> None:
        total = len(centers)
        self.section = np.ones(total, dtype=np.int64)
        self.row = np.ones(total, dtype=np.int64)
        self.number = np.arange(1, total + 1)
        self.chain = np.arange(total)
        self.pitch = 0.0
        if total < 2:
            return
        indexes, distances = _nearest(centers, 10)
        offsets = centers[indexes] - centers[:, None]
        nearest = offsets[:, 0] / np.maximum(distances[:, :1], 1e-6)
        along = np.abs(np.einsum("nkd,nd->nk", offsets, nearest))
        across = np.abs(
            offsets[:, :, 0] * nearest[:, None, 1] - offsets[:, :, 1] * nearest[:, None, 0]
        )
        first = float(np.median(distances[:, 0]))
        sideways = np.where(across > 1.4 * along, distances, np.inf).min(axis=1)
        second = (
            float(np.median(sideways[np.isfinite(sideways)]))
            if np.isfinite(sideways).any()
            else first
        )
        second = min(second, 2.6 * first)
        self.pitch = first

        connected = ((along <= 1.5 * first) & (across <= 0.45 * second)) | (
            (across <= 1.45 * second) & (along <= 0.65 * first)
        )
        groups = _Groups(total)
        for i, j in zip(*np.nonzero(connected), strict=True):
            groups.join(int(i), int(indexes[i, j]))
        labels = groups.labels()

        horizontal_stage = side in (StageSide.TOP, StageSide.BOTTOM, StageSide.AUTO)
        chain_offset = 0
        for name, label in enumerate(self._reading_order(centers, labels, first), 1):
            members = np.flatnonzero(labels == label)
            self.section[members] = name
            axis = self._row_axis(offsets[members], horizontal_stage)
            chain_offset += self._arrange_rows(
                centers,
                members,
                indexes,
                offsets,
                distances,
                axis,
                side,
                first,
                second,
                chain_offset,
            )

    @staticmethod
    def _reading_order(centers: np.ndarray, labels: np.ndarray, pitch: float) -> list[int]:
        """구역을 위에서 아래로, 왼쪽에서 오른쪽으로 늘어놓는다.

        줄 수가 달라 높이가 다른 구역도 절반 넘게 나란하면 같은 층으로 본다.
        """
        groups = [centers[labels == n] for n in range(int(labels.max()) + 1)]
        left = [float(points[:, 0].min()) for points in groups]
        top = [float(points[:, 1].min()) - pitch / 2 for points in groups]
        bottom = [float(points[:, 1].max()) + pitch / 2 for points in groups]
        floors: list[list[int]] = []
        for n in sorted(range(len(groups)), key=lambda n: top[n]):
            for floor in floors:
                head = floor[0]
                shared = min(bottom[n], bottom[head]) - max(top[n], top[head])
                if shared >= 0.5 * min(bottom[n] - top[n], bottom[head] - top[head]):
                    floor.append(n)
                    break
            else:
                floors.append([n])
        return [n for floor in floors for n in sorted(floor, key=lambda n: left[n])]

    @staticmethod
    def _row_axis(offsets: np.ndarray, horizontal: bool) -> np.ndarray:
        """줄이 뻗은 방향. 격자의 두 축 가운데 무대와 나란한 쪽을 고른다."""
        nearest = offsets[:, 0]
        angle = np.arctan2(nearest[:, 1], nearest[:, 0]) * 4
        tilt = math.atan2(float(np.sin(angle).mean()), float(np.cos(angle).mean())) / 4
        if not horizontal:
            tilt += math.pi / 2
        return np.array([math.cos(tilt), math.sin(tilt)])

    def _arrange_rows(
        self,
        centers: np.ndarray,
        members: np.ndarray,
        indexes: np.ndarray,
        offsets: np.ndarray,
        distances: np.ndarray,
        axis: np.ndarray,
        side: StageSide,
        first: float,
        second: float,
        chain_offset: int,
    ) -> int:
        """한 구역 안의 줄과 순번을 정하고, 새로 만든 묶음 수를 돌려준다."""
        order = {int(seat): position for position, seat in enumerate(members)}
        forward = offsets[members] @ axis
        reach = distances[members]
        in_row = np.abs(forward) >= 0.82 * reach
        steps = reach[in_row & (reach <= 1.5 * max(first, second))]
        spacing = float(np.median(steps)) if steps.size else first

        chains = _Groups(len(members))
        for position in range(len(members)):
            for direction in (1, -1):
                ok = in_row[position] & (forward[position] * direction > 0)
                ok &= reach[position] <= 1.5 * spacing
                if ok.any():
                    neighbor = int(indexes[members[position], int(np.argmax(ok))])
                    if neighbor in order:
                        chains.join(position, order[neighbor])
        chain = chains.labels()
        self.chain[members] = chain + chain_offset

        depth_axis = np.array([-axis[1], axis[0]])
        toward = {
            StageSide.TOP: (0, 1),
            StageSide.BOTTOM: (0, -1),
            StageSide.LEFT: (1, 0),
            StageSide.RIGHT: (-1, 0),
        }.get(side, (0, 1))
        if float(depth_axis @ np.array(toward)) < 0:
            depth_axis = -depth_axis
        depth = centers[members] @ depth_axis
        count = int(chain.max()) + 1
        chain_depth = np.array([depth[chain == c].mean() for c in range(count)])
        gap = 0.5 * (second if abs(spacing - first) <= abs(spacing - second) else first)
        row_of_chain = np.empty(count, dtype=np.int64)
        row, last = 0, -np.inf
        for c in np.argsort(chain_depth):
            if chain_depth[c] - last > gap:
                row += 1
                last = chain_depth[c]
            row_of_chain[c] = row
        rows = row_of_chain[chain]
        self.row[members] = rows

        reading = axis if axis[0] > 0.01 or (abs(axis[0]) <= 0.01 and axis[1] > 0) else -axis
        position = centers[members] @ reading
        start = position.min()
        self.number[members] = np.round((position - start) / spacing).astype(np.int64) + 1
        return count
