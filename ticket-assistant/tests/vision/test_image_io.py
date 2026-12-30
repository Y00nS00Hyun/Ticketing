import cv2
import numpy as np
import pytest

from ticket_assistant.vision import ImageLoadError, decode_image, load_image


def png(array):
    return cv2.imencode(".png", array)[1].tobytes()


def test_korean_path_is_readable(tmp_path):
    path = tmp_path / "좌석 배치도" / "올림픽홀 1층.png"
    path.parent.mkdir()
    path.write_bytes(png(np.full((10, 20, 3), 200, np.uint8)))
    assert load_image(path).shape == (10, 20, 3)


def test_transparent_parts_become_white():
    image = np.zeros((2, 2, 4), np.uint8)
    image[0, 0] = (10, 20, 30, 255)
    result = decode_image(png(image))
    assert result[0, 0].tolist() == [10, 20, 30]
    assert result[1, 1].tolist() == [255, 255, 255]


@pytest.mark.parametrize("dtype", [np.uint8, np.uint16])
def test_gray_images_become_colour(dtype):
    level = np.iinfo(dtype).max
    result = decode_image(png(np.full((3, 3), level, dtype)))
    assert result.dtype == np.uint8
    assert result.shape == (3, 3, 3)
    assert result.min() == 255


@pytest.mark.parametrize("data", [b"", b"not an image", b"\x89PNG\r\n\x1a\nbroken"])
def test_bad_data_gives_a_readable_error(data):
    with pytest.raises(ImageLoadError):
        decode_image(data)


def test_missing_file_gives_a_readable_error(tmp_path):
    with pytest.raises(ImageLoadError, match="열 수 없습니다"):
        load_image(tmp_path / "없음.png")
