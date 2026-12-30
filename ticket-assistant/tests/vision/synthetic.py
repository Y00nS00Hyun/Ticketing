"""정답을 아는 좌석 배치도를 그린다.

실제 예매 사이트의 화면을 쓰지 않고, 흔히 보이는 모양·색·배경·해상도를 흉내 낸다.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import cv2
import numpy as np

SUPERSAMPLE = 4

PALETTES = {
    "vivid": ((122, 79, 208), (31, 157, 107), (47, 127, 224), (240, 140, 40)),
    "pastel": ((190, 170, 240), (160, 220, 190), (165, 200, 245), (250, 205, 150)),
    "warm": ((214, 64, 69), (240, 140, 40), (233, 190, 60), (150, 80, 50)),
}
SOLD = (213, 212, 218)
SOLD_ON_DARK = (92, 95, 104)


@dataclass(frozen=True)
class Block:
    rows: int
    columns: int
    x: float
    y: float
    angle: float = 0.0
    curve: float = 0.0
    """줄이 휘는 정도. 가운데보다 양 끝이 이만큼 무대 쪽으로 나온다."""


@dataclass(frozen=True)
class Spec:
    blocks: tuple[Block, ...] = (
        Block(8, 7, 60, 150),
        Block(10, 12, 290, 150),
        Block(8, 7, 680, 150),
    )
    size: float = 20
    gap: float = 6
    row_gap: float = 8
    shape: str = "rounded"
    palette: str = "vivid"
    sold_ratio: float = 0.35
    background: str = "white"
    scale: float = 1.0
    jpeg: int | None = None
    noise: float = 0.0
    numbers: bool = False
    labels: bool = True
    stage: str = "top"
    outline: bool = False
    seed: int = 3
    canvas: tuple[int, int] = (920, 480)


@dataclass
class Truth:
    image: np.ndarray
    centers: np.ndarray
    free: np.ndarray
    size: float
    blocks: np.ndarray
    rows: np.ndarray
    columns: np.ndarray
    colors: list = field(default_factory=list)


def _bgr(rgb):
    return tuple(int(c) for c in reversed(rgb))


def _background(spec: Spec, height: int, width: int) -> np.ndarray:
    fills = {"white": (255, 255, 255), "beige": (245, 238, 226), "dark": (28, 30, 38)}
    image = np.empty((height, width, 3), np.uint8)
    if spec.background == "gradient":
        ramp = np.linspace(0, 1, height)[:, None, None]
        top, bottom = np.array(_bgr((236, 240, 252))), np.array(_bgr((198, 208, 235)))
        image[:] = (top * (1 - ramp) + bottom * ramp).round()
    else:
        image[:] = _bgr(fills[spec.background])
    return image


def render(spec: Spec) -> Truth:
    rng = np.random.default_rng(spec.seed)
    zoom = SUPERSAMPLE
    width, height = spec.canvas
    image = _background(spec, height * zoom, width * zoom)
    dark = spec.background == "dark"
    ink = (225, 225, 230) if dark else (70, 68, 80)
    sold_color = SOLD_ON_DARK if dark else SOLD

    def put_text(text, x, y, size, color):
        cv2.putText(
            image,
            text,
            (round(x * zoom), round(y * zoom)),
            cv2.FONT_HERSHEY_SIMPLEX,
            size * zoom / 30,
            _bgr(color),
            max(1, round(zoom * size / 14)),
            cv2.LINE_AA,
        )

    stage = {
        "top": (300, 30, 280, 46),
        "bottom": (300, height - 70, 280, 46),
        "left": (8, 150, 34, 200),
    }.get(spec.stage)
    if stage:
        x, y, w, h = (v * zoom for v in stage)
        cv2.rectangle(image, (x, y), (x + w, y + h), _bgr((51, 49, 60)), -1)
        if spec.stage != "left":
            put_text("STAGE", stage[0] + 100, stage[1] + 30, 16, (255, 255, 255))

    centers, free, block_ids, rows, columns, colors = [], [], [], [], [], []
    palette = PALETTES[spec.palette]
    pitch, row_pitch = spec.size + spec.gap, spec.size + spec.row_gap
    for number, block in enumerate(spec.blocks):
        turn = math.radians(block.angle)
        cos, sin = math.cos(turn), math.sin(turn)
        middle = (block.columns - 1) / 2
        for row in range(block.rows):
            grade = palette[min(row * len(palette) // block.rows, len(palette) - 1)]
            if spec.labels and not block.angle and not block.curve:
                put_text(
                    str(row + 1),
                    block.x - spec.size * 1.5,
                    block.y + row * row_pitch + spec.size * 0.7,
                    spec.size * 0.5,
                    ink,
                )
            for column in range(block.columns):
                bend = block.curve * ((column - middle) / max(middle, 1)) ** 2
                dx, dy = column * pitch + spec.size / 2, row * row_pitch + spec.size / 2 - bend
                cx = block.x + dx * cos - dy * sin
                cy = block.y + dx * sin + dy * cos
                is_free = rng.random() >= spec.sold_ratio
                color = grade if is_free else sold_color
                _draw_seat(image, spec, cx * zoom, cy * zoom, block.angle, color, zoom)
                if spec.numbers:
                    light = (255, 255, 255) if is_free else (120, 120, 126)
                    text = str(column + 1)
                    put_text(
                        text,
                        cx - spec.size * 0.16 * len(text),
                        cy + spec.size * 0.17,
                        spec.size * 0.42,
                        light,
                    )
                centers.append((cx, cy))
                free.append(is_free)
                block_ids.append(number)
                rows.append(row)
                columns.append(column)
                colors.append(color)

    if spec.labels:
        # 범례: 좌석과 비슷한 크기의 색 상자와 글자
        for index, color in enumerate((*palette, sold_color)):
            x, y = 60 + index * 130, height - 24
            cv2.rectangle(
                image,
                (x * zoom, y * zoom),
                ((x + 14) * zoom, (y + 14) * zoom),
                _bgr(color),
                -1,
            )
            put_text(f"GRADE {index + 1}", x + 20, y + 12, 12, ink)

    target = (round(width * spec.scale), round(height * spec.scale))
    image = cv2.resize(image, target, interpolation=cv2.INTER_AREA)
    if spec.noise:
        noisy = image + rng.normal(0, spec.noise, image.shape)
        image = noisy.clip(0, 255).astype(np.uint8)
    if spec.jpeg:
        ok, data = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, spec.jpeg])
        assert ok
        image = cv2.imdecode(data, cv2.IMREAD_COLOR)
    return Truth(
        image,
        np.array(centers) * spec.scale,
        np.array(free),
        spec.size * spec.scale,
        np.array(block_ids),
        np.array(rows),
        np.array(columns),
        colors,
    )


def _draw_seat(image, spec: Spec, cx, cy, angle, color, zoom) -> None:
    half = spec.size * zoom / 2
    fill = _bgr(color)
    if spec.shape == "circle":
        cv2.circle(image, (round(cx), round(cy)), round(half), fill, -1, cv2.LINE_AA)
        return
    corners = np.array([(-half, -half), (half, -half), (half, half), (-half, half)])
    radius = half * 0.35 if spec.shape == "rounded" else 0
    if radius:
        arcs = []
        for (x, y), start in zip(corners, (180, 270, 0, 90), strict=True):
            ox, oy = x - math.copysign(radius, x), y - math.copysign(radius, y)
            for step in range(0, 91, 15):
                a = math.radians(start + step)
                arcs.append((ox + radius * math.cos(a), oy + radius * math.sin(a)))
        corners = np.array(arcs)
    turn = math.radians(angle)
    matrix = np.array([[math.cos(turn), math.sin(turn)], [-math.sin(turn), math.cos(turn)]])
    points = (corners @ matrix + (cx, cy)).round().astype(np.int32)
    cv2.fillPoly(image, [points], fill, cv2.LINE_AA)
    if spec.outline:
        edge = tuple(int(c * 0.7) for c in fill)
        cv2.polylines(image, [points], True, edge, zoom, cv2.LINE_AA)


@dataclass(frozen=True)
class Accuracy:
    found: float
    """실제 좌석 가운데 찾은 비율"""
    correct: float
    """찾았다고 한 것 가운데 진짜 좌석인 비율"""
    status: float
    """찾은 좌석의 예매 가능 여부를 맞힌 비율"""
    position: float
    """중심점 오차의 평균(좌석 크기 대비)"""


def measure(truth: Truth, seat_map) -> Accuracy:
    if not seat_map.seats:
        return Accuracy(0, 0, 0, 1)
    points = np.array([(s.x, s.y) for s in seat_map.seats])
    gaps = np.linalg.norm(truth.centers[:, None] - points[None], axis=2)
    nearest = gaps.argmin(axis=1)
    hit = gaps[np.arange(len(nearest)), nearest] < 0.35 * truth.size
    matched = nearest[hit]
    unique = len(set(matched.tolist()))
    guess = np.array([seat_map.seats[i].status.value == "available" for i in matched])
    return Accuracy(
        found=unique / len(truth.centers),
        correct=unique / len(points),
        status=float((guess == truth.free[hit]).mean()) if len(matched) else 0.0,
        position=float(gaps[np.arange(len(nearest)), nearest][hit].mean() / truth.size)
        if len(matched)
        else 1.0,
    )
