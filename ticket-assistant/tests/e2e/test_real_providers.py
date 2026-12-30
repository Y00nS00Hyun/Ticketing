"""실제 예약 사이트용 설정으로 돌리되, 네트워크를 가로채 실제 사이트에는 접속하지 않는다."""

import asyncio
import datetime as dt

import pytest

from tests.e2e.stage import Stage
from tests.support import make_plan, until
from ticket_assistant.config.settings import ProviderSettings
from ticket_assistant.core.events import AlertKind, AlertRaised
from ticket_assistant.core.session import UserCommand
from ticket_assistant.core.state_machine import State

SITES = {
    "melon_ticket": "https://ticket.melon.com/performance/index.htm?prodId=1",
    "ticketlink": "https://www.ticketlink.co.kr/product/1",
    "keyescape": "https://www.keyescape.com/reservation.php",
    "naver_booking": "https://booking.naver.com/booking/6/bizes/1",
    "generic": "https://ticket.example.com/show/1",
}
# 앱이 무엇이든 건드리면 기록이 남는 가짜 예약 화면
PAGE = """<!doctype html><html lang="ko"><title>예약</title><body>
<h1>{title}</h1><p id="note">{text}</p>
<form action="/submitted"><input name="q"><button>예매하기</button></form>
<script>window.touched = [];
for (const name of ['click', 'input', 'keydown', 'mousedown', 'submit', 'focusin'])
  document.addEventListener(name, (e) => window.touched.push(name), true);</script></body></html>"""


class FakeSite:
    """모든 외부 요청을 가로채는 가짜 사이트."""

    def __init__(self) -> None:
        self.requests: list[str] = []
        self.status = 200
        self.text = "공연 안내"

    async def attach(self, stage: Stage) -> None:
        context = await stage.browser.ensure_started()
        await context.route("**/*", self._answer)

    async def _answer(self, route) -> None:
        self.requests.append(route.request.url)
        await route.fulfill(
            status=self.status,
            content_type="text/html; charset=utf-8",
            body=PAGE.format(title="예약", text=self.text),
        )


@pytest.fixture
def site():
    return FakeSite()


def plan_for(stage, provider, seconds=0.5, **changes):
    return make_plan(
        provider=provider,
        reservation_url=SITES[provider],
        opening_datetime=stage.clock.now() + dt.timedelta(seconds=seconds),
        **changes,
    )


@pytest.mark.parametrize("provider", SITES)
async def test_page_is_opened_once_and_never_touched(stage, site, provider):
    await site.attach(stage)
    plan = plan_for(stage, provider)
    stage.orchestrator.start(plan)
    page = await stage.page(plan)
    await stage.reach(plan, State.USER_SELECTION)
    await asyncio.sleep(0.8)
    assert site.requests == [SITES[provider]]
    assert await page.evaluate("window.touched") == []
    assert stage.alerts(plan, AlertKind.OPENED)
    # 화면을 읽지 않으므로 결과는 사용자가 기록한다.
    session = stage.orchestrator.session(plan.id)
    assert not session.observing
    stage.send(plan, UserCommand.SELECTION_DONE)
    stage.send(plan, UserCommand.MARK_COMPLETED)
    assert (await stage.finish(plan)).final_state == State.COMPLETED


async def test_login_page_is_opened_before_the_opening(tmp_path, site):
    stage = Stage(tmp_path, login_lead=dt.timedelta(minutes=10))
    try:
        await site.attach(stage)
        plan = plan_for(stage, "melon_ticket", seconds=2)
        stage.orchestrator.start(plan)
        await stage.reach(plan, State.LOGIN_REQUIRED)
        await stage.page(plan)
        assert site.requests == ["https://ticket.melon.com/", SITES["melon_ticket"]]
    finally:
        await stage.close()


@pytest.mark.parametrize("status", [403, 429])
async def test_restricted_access_is_not_retried(stage, site, status):
    await site.attach(stage)
    site.status = status
    plan = plan_for(stage, "keyescape")
    stage.orchestrator.start(plan)
    assert (await stage.finish(plan)).final_state == State.FAILED
    await asyncio.sleep(0.5)
    assert site.requests == [SITES["keyescape"]]


async def test_reading_works_only_after_the_user_turns_it_on(stage, site):
    await site.attach(stage)
    site.text = "고객님의 대기 순서는 1,234번째입니다."
    stage.settings.providers = {"generic": ProviderSettings(capabilities={"observe_page": True})}
    stage.orchestrator.update_settings(stage.settings)
    plan = plan_for(stage, "generic")
    stage.orchestrator.start(plan)
    await stage.reach(plan, State.QUEUE_WAITING)
    page = await stage.page(plan)
    await page.evaluate("document.getElementById('note').textContent = '보안문자를 입력해 주세요'")
    await stage.reach(plan, State.AUTH_REQUIRED)
    assert any("보안문자를 직접 입력" in a.message for a in stage.seen.of(AlertRaised))
    # 모르는 화면이 나와도 멈추지 않고 사용자에게 맡긴다.
    await page.evaluate("document.getElementById('note').textContent = '알 수 없는 안내'")
    await asyncio.sleep(1.3)
    assert stage.state(plan) is State.AUTH_REQUIRED
    assert await page.evaluate("window.touched") == []
    assert len(site.requests) == 1


async def test_prohibited_reading_stays_off_even_if_settings_say_on(stage, site):
    await site.attach(stage)
    site.text = "고객님의 대기 순서는 10번째입니다."
    stage.settings.providers = {"ticketlink": ProviderSettings(capabilities={"observe_page": True})}
    stage.orchestrator.update_settings(stage.settings)
    plan = plan_for(stage, "ticketlink")
    stage.orchestrator.start(plan)
    await stage.reach(plan, State.USER_SELECTION)
    await asyncio.sleep(0.4)
    assert stage.state(plan) is State.USER_SELECTION


async def test_system_browser_mode_uses_the_default_browser_once(tmp_path):
    opened = []
    stage = Stage(tmp_path, use_system_browser=True)
    stage.orchestrator._open_external = lambda url: opened.append(url) or True
    try:
        plan = plan_for(stage, "naver_booking")
        stage.orchestrator.start(plan)
        await stage.reach(plan, State.USER_SELECTION)
        assert opened == [SITES["naver_booking"]]
        assert not stage.browser.running
        await until(lambda: bool(stage.alerts(plan, AlertKind.OPENED)))
    finally:
        await stage.close()
