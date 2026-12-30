"""좌석 배치도 이미지 읽기."""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

MAX_PIXELS = 60_000_000


class ImageLoadError(ValueError):
    """이미지를 열 수 없다. 메시지는 사용자에게 그대로 보인다."""


def load_image(path: Path) -> np.ndarray:
    # cv2.imread는 Windows에서 한글이 든 경로를 열지 못해 바이트로 읽는다.
    try:
        data = path.read_bytes()
    except OSError as error:
        raise ImageLoadError("파일을 열 수 없습니다.") from error
    return decode_image(data)


def decode_image(data: bytes) -> np.ndarray:
    """8비트 BGR 배열로 바꾼다. 투명한 부분은 흰 바탕으로 채운다."""
    if not data:
        raise ImageLoadError("빈 파일입니다.")
    # JPEG는 촬영 방향 정보를 반영하는 방식으로 읽는다. 나머지는 투명도를 살려서 읽는다.
    flag = cv2.IMREAD_COLOR if data[:3] == b"\xff\xd8\xff" else cv2.IMREAD_UNCHANGED
    try:
        image = cv2.imdecode(np.frombuffer(data, np.uint8), flag)
    except cv2.error as error:
        raise ImageLoadError("지원하지 않는 이미지입니다.") from error
    if image is None:
        raise ImageLoadError("이미지 파일이 아니거나 손상됐습니다.")
    if image.shape[0] * image.shape[1] > MAX_PIXELS:
        raise ImageLoadError("이미지가 너무 큽니다. 6천만 화소 이하로 줄여 주세요.")
    return to_bgr(image)


def to_bgr(image: np.ndarray) -> np.ndarray:
    if image.dtype == np.uint16:
        image = (image / 257).round().astype(np.uint8)
    elif image.dtype != np.uint8:
        raise ImageLoadError("지원하지 않는 색 형식입니다.")
    if image.ndim == 2 or image.shape[2] == 1:
        return cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
    if image.shape[2] == 4:
        alpha = image[:, :, 3:].astype(np.float32) / 255
        blended = image[:, :, :3] * alpha + 255 * (1 - alpha)
        return blended.round().astype(np.uint8)
    return image
