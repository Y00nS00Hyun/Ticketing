"""로컬 모의 서버에서만 동작하는 자동 사용자.

예약 전체 흐름을 시험하려고 만든 코드다. 배포하는 실행 파일에는 넣지 않는다.
동작할 때마다 두 가지를 확인하고, 하나라도 어긋나면 아무것도 누르지 않는다.
  1. 현재 페이지 주소가 이 PC(루프백)인지
  2. 그 주소의 서버가 이 프로젝트의 모의 서버인지
"""

from __future__ import annotations

from urllib.parse import urlsplit

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Locator, Page

from mock_server.web import IDENTITY_NAME, IDENTITY_PATH
from ticket_assistant.core.errors import PolicyViolationError
from ticket_assistant.core.policy import require_loopback
from ticket_assistant.models import SeatPreferences
from ticket_assistant.vision import Recommendation, SeatDetector, SeatRanker, decode_image


class Autopilot:
    def __init__(self, page: Page) -> None:
        self.page = page
        self._verified: set[str] = set()

    async def _guard(self) -> None:
        require_loopback(self.page.url)
        parts = urlsplit(self.page.url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin in self._verified:
            return
        try:
            response = await self.page.request.get(origin + IDENTITY_PATH, max_redirects=0)
            name = (await response.json()).get("name")
        except (PlaywrightError, ValueError, AttributeError):
            name = None
        if name != IDENTITY_NAME:
            raise PolicyViolationError("모의 서버가 아닌 주소에서는 자동 조작을 하지 않습니다.")
        self._verified.add(origin)

    def find(self, name: str) -> Locator:
        return self.page.locator(f'[data-testid="{name}"], [aria-label="{name}"]')

    async def _click(self, target: Locator) -> None:
        await target.wait_for()
        await self._guard()
        await target.click()

    async def _type(self, name: str, text: str) -> None:
        target = self.find(name)
        await target.wait_for()
        await self._guard()
        await target.fill(text)

    # 단계별 동작 --------------------------------------------------------------

    async def login(self, user: str = "tester") -> None:
        await self._type("login-user", user)
        await self._type("login-password", "not-a-real-password")
        await self._click(self.find("login-submit"))

    async def start_booking(self, *, popup: bool = True) -> Autopilot:
        """예매 버튼이 열릴 때까지 기다렸다가 누른다. 팝업이 뜨면 그 창을 맡는 객체를 준다."""
        button = self.find("book-button")
        if not popup:
            await self._click(button)
            return self
        async with self.page.expect_popup() as opened:
            await self._click(button)
        return Autopilot(await opened.value)

    async def answer_challenge(self, answer: str) -> None:
        """사람이 읽은 보안문자를 입력한다. 그림을 읽는 기능은 없다."""
        await self._type("auth-answer", answer)
        await self._click(self.find("auth-submit"))

    async def pick_seats(self, keys: list[str]) -> None:
        for key in keys:
            await self._click(self.page.locator(f'[data-seat="{key}"]'))

    async def pick_seats_by_image(
        self, party_size: int, preferences: SeatPreferences | None = None
    ) -> Recommendation:
        """배치도를 화면 그림으로만 보고 추천 좌석을 누른다. 캔버스 배치도에도 쓸 수 있다."""
        area = self.find("seat-map")
        await area.wait_for()
        image = decode_image(await area.screenshot())
        seat_map = SeatDetector().detect(image)
        choices = SeatRanker().rank(seat_map, preferences or SeatPreferences(), party_size)
        if not choices:
            raise LookupError("추천할 좌석이 없습니다.")
        box = await area.bounding_box()
        assert box is not None  # noqa: S101
        ratio = box["width"] / seat_map.width
        for seat in choices[0].seats:
            await self._guard()
            await self.page.mouse.click(box["x"] + seat.x * ratio, box["y"] + seat.y * ratio)
        return choices[0]

    async def submit_selection(self) -> None:
        await self._click(self.find("submit-selection"))

    async def pick_slot(self, time: str) -> None:
        slot = f'[data-testid="slot"][data-time="{time}"], [aria-label="slot"][data-time="{time}"]'
        await self._click(self.page.locator(slot))

    async def pay(self) -> str:
        """결제 단계를 마치고 예약 번호를 돌려준다."""
        await self._click(self.find("pay-button"))
        return (await self.find("order-id").inner_text()).strip()

    async def click(self, name: str) -> None:
        await self._click(self.find(name))
