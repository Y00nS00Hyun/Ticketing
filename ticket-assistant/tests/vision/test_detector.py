"""좌석 인식 정확도. 해상도, 화면 배율, 색상, 배경, 압축 조건별로 정답과 비교한다."""

import cv2
import numpy as np
import pytest

from tests.vision.synthetic import Block, Spec, measure, render
from ticket_assistant.models import StageSide
from ticket_assistant.vision import SeatDetector, SeatStatus

LOW_BLOCKS = (Block(8, 7, 60, 40), Block(10, 12, 290, 40), Block(8, 7, 680, 40))
ANGLED = (Block(7, 7, 70, 130, 18), Block(9, 12, 300, 150), Block(7, 7, 690, 180, -18))

CASES = {
    # 좌석 모양
    "둥근 사각형": Spec(),
    "사각형": Spec(shape="square"),
    "원": Spec(shape="circle"),
    "테두리": Spec(outline=True),
    "번호가 적힌 좌석": Spec(numbers=True, size=24, canvas=(940, 540), labels=False),
    # 색상과 배경
    "파스텔": Spec(palette="pastel"),
    "따뜻한 색": Spec(palette="warm"),
    "베이지 배경": Spec(background="beige"),
    "어두운 배경": Spec(background="dark"),
    "어두운 배경 파스텔": Spec(background="dark", palette="pastel"),
    "그라데이션 배경": Spec(background="gradient"),
    # 해상도와 화면 배율
    "50%": Spec(scale=0.5),
    "75%": Spec(scale=0.75),
    "125%": Spec(scale=1.25),
    "150%": Spec(scale=1.5),
    "200%": Spec(scale=2.0),
    "300%": Spec(scale=3.0),
    "작은 좌석": Spec(size=10, gap=3, row_gap=4),
    "작은 좌석 75%": Spec(size=10, gap=3, row_gap=4, scale=0.75),
    # 화질
    "JPEG 90": Spec(jpeg=90),
    "JPEG 50": Spec(jpeg=50),
    "JPEG 70 축소": Spec(jpeg=70, scale=0.75),
    "잡음": Spec(noise=4),
    # 배치
    "좁은 간격": Spec(gap=2, row_gap=3),
    "넓은 줄 간격": Spec(row_gap=18, canvas=(920, 600)),
    "기울어진 구역": Spec(blocks=ANGLED),
    "휜 줄": Spec(blocks=(Block(9, 24, 120, 170, 0, 30),)),
    "전석 매진": Spec(sold_ratio=1.0),
    "모두 예매 가능": Spec(sold_ratio=0.0),
}


@pytest.mark.parametrize("spec", CASES.values(), ids=CASES)
def test_accuracy(spec):
    truth = render(spec)
    result = measure(truth, SeatDetector().detect(truth.image))
    assert result.found >= 0.98
    assert result.correct >= 0.98
    assert result.status >= 0.99
    assert result.position <= 0.10


@pytest.mark.parametrize(
    "spec",
    [Spec(), Spec(scale=0.5), Spec(blocks=ANGLED), Spec(blocks=(Block(9, 24, 120, 170, 0, 30),))],
    ids=["기본", "50%", "기울어진 구역", "휜 줄"],
)
def test_rows_and_neighbours_match_the_drawing(spec):
    truth = render(spec)
    seat_map = SeatDetector().detect(truth.image)
    points = np.array([(s.x, s.y) for s in seat_map.seats])
    found = [
        seat_map.seats[int(np.linalg.norm(points - center, axis=1).argmin())]
        for center in truth.centers
    ]
    for block in range(len(spec.blocks)):
        in_block = truth.blocks == block
        # 구역 번호는 줄 수가 달라도 왼쪽부터 매긴다.
        assert {found[i].section for i in np.flatnonzero(in_block)} == {block + 1}
        for row in np.unique(truth.rows[in_block]):
            members = [found[i] for i in np.flatnonzero(in_block & (truth.rows == row))]
            assert {s.row for s in members} == {row + 1}
            assert [s.number for s in members] == list(range(1, len(members) + 1))
            assert len({s.chain for s in members}) == 1


def test_sections_are_numbered_from_the_top_left():
    balcony = (Block(4, 6, 60, 330), Block(3, 14, 270, 340), Block(4, 6, 700, 330))
    floor = (Block(5, 6, 60, 120), Block(7, 14, 270, 110), Block(5, 6, 700, 120))
    spec = Spec(blocks=(*floor, *balcony), labels=False, canvas=(920, 500))
    truth = render(spec)
    seats = SeatDetector().detect(truth.image).seats
    points = np.array([(s.x, s.y) for s in seats])
    names = [
        seats[int(np.linalg.norm(points - truth.centers[truth.blocks == n][0], axis=1).argmin())]
        for n in range(6)
    ]
    assert [s.section for s in names] == [1, 2, 3, 4, 5, 6]


@pytest.mark.parametrize(
    ("spec", "side"),
    [
        (Spec(), StageSide.TOP),
        (Spec(stage="bottom", labels=False, blocks=LOW_BLOCKS), StageSide.BOTTOM),
        (Spec(stage="left", labels=False), StageSide.LEFT),
    ],
)
def test_stage_is_found_on_any_side(spec, side):
    seat_map = SeatDetector().detect(render(spec).image)
    assert seat_map.stage is not None
    assert seat_map.stage_side is side


def test_missing_stage_is_reported_instead_of_guessed():
    seat_map = SeatDetector().detect(render(Spec(stage="none")).image)
    assert seat_map.stage is None


def test_user_can_override_the_stage_side():
    seat_map = SeatDetector().detect(render(Spec()).image, stage_side=StageSide.BOTTOM)
    assert seat_map.stage_side is StageSide.BOTTOM
    # 무대에서 가장 가까운 줄이 1줄이므로, 아래쪽이 무대면 맨 아랫줄이 1줄이다.
    first_row = [s for s in seat_map.seats if s.row == 1]
    assert min(s.y for s in first_row) > min(s.y for s in seat_map.seats)


def test_user_can_correct_a_colour():
    image = render(Spec()).image
    detector = SeatDetector()
    before = detector.detect(image)
    grade = next(c for c in before.colors if c.status is SeatStatus.AVAILABLE)
    after = detector.detect(image, statuses={grade.color: SeatStatus.UNAVAILABLE})
    assert len(before.available) - len(after.available) == grade.count
    ignored = detector.detect(image, statuses={grade.color: SeatStatus.IGNORED})
    assert len(before.seats) - len(ignored.seats) == grade.count


def _page_of_text():
    image = np.full((600, 800, 3), 255, np.uint8)
    for line in range(18):
        cv2.putText(
            image,
            "The quick brown fox jumps over the lazy dog 0123456789",
            (30, 40 + line * 30),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.7,
            (40, 40, 40),
            1,
            cv2.LINE_AA,
        )
    return image


@pytest.mark.parametrize(
    "image",
    [
        np.full((400, 600, 3), 255, np.uint8),
        np.zeros((5, 5, 3), np.uint8),
        np.random.default_rng(1).integers(0, 255, (400, 600, 3), dtype=np.uint8),
        np.tile(np.linspace(0, 255, 600, dtype=np.uint8)[None, :, None], (400, 1, 3)),
        _page_of_text(),
    ],
    ids=["빈 이미지", "아주 작은 이미지", "잡음", "그라데이션", "글자만 있는 이미지"],
)
def test_images_without_seats_give_an_empty_result(image):
    seat_map = SeatDetector().detect(image)
    assert seat_map.seats == ()
    assert seat_map.available == ()


def test_large_map_is_analysed_quickly_enough():
    import time

    blocks = tuple(Block(40, 45, 30 + 620 * n, 100) for n in range(3))
    truth = render(Spec(blocks=blocks, size=10, gap=3, row_gap=3, canvas=(1900, 660), labels=False))
    assert len(truth.centers) == 5400
    started = time.perf_counter()
    result = measure(truth, SeatDetector().detect(truth.image))
    assert result.found >= 0.98
    assert time.perf_counter() - started < 20
