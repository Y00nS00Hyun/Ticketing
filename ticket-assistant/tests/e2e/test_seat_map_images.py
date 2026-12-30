"""브라우저가 그린 배치도를 화면 배율별로 캡처해 분석한다."""

import pytest

from mock_server.catalog import create_server
from mock_server.concert import GRADES, PLACES, SEAT_SIZE
from mock_server.scenario import Scenario
from ticket_assistant.vision import SeatDetector, SeatStatus, decode_image

SCALES = [1.0, 1.25, 1.5, 2.0]


@pytest.mark.parametrize("kind", ["dom", "svg", "canvas"])
@pytest.mark.parametrize("scale", SCALES)
async def test_browser_rendered_maps_at_each_display_scale(browser, kind, scale):
    await browser.ensure_started()
    context = await browser.context.browser.new_context(device_scale_factor=scale)
    sold = {f"B-{row}-{column}" for row in range(1, 4) for column in range(1, 7)}
    with create_server("concert", Scenario(require_login=False, seat_map=kind)) as server:
        server.app.ledger.hold("rival", dict.fromkeys(sold, 1))
        page = await context.new_page()
        await page.goto(server.base_url + "/booking")
        area = page.locator('[data-testid="seat-map"]')
        image = decode_image(await area.screenshot())
    await context.close()

    seat_map = SeatDetector().detect(image)
    assert seat_map.width == pytest.approx(880 * scale, abs=2)
    ratio = seat_map.width / 880
    expected = {
        key: ((p.x + SEAT_SIZE / 2) * ratio, (p.y + SEAT_SIZE / 2) * ratio)
        for key, p in PLACES.items()
    }
    assert len(seat_map.seats) == len(expected)
    for key, (x, y) in expected.items():
        near = min(seat_map.seats, key=lambda s: abs(s.x - x) + abs(s.y - y))
        assert abs(near.x - x) + abs(near.y - y) < 3 * ratio, key
        wanted = SeatStatus.UNAVAILABLE if key in sold else SeatStatus.AVAILABLE
        assert near.status is wanted, key
    free_colors = [c for c in seat_map.colors if c.status is SeatStatus.AVAILABLE]
    assert len(free_colors) == len(GRADES)
    assert seat_map.stage is not None
    assert len({s.section for s in seat_map.seats}) == 3
