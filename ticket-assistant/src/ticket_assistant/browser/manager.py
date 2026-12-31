"""앱이 관리하는 브라우저. 실행, 탭과 팝업 추적, 비정상 종료 복구를 맡는다.

페이지를 여는 것 말고는 페이지를 조작하지 않는다.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urldefrag

from playwright.async_api import (
    Browser,
    BrowserContext,
    Dialog,
    Download,
    Frame,
    Page,
    Playwright,
    Request,
    Response,
    async_playwright,
)
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeout

from ticket_assistant.config.settings import BrowserKind
from ticket_assistant.core.errors import (
    BrowserUnavailableError,
    NavigationFailedError,
    NavigationInterruptedError,
)
from ticket_assistant.core.events import BrowserStatusChanged, EventBus, FileDownloaded, TabInfo
from ticket_assistant.core.redaction import redact_url

logger = logging.getLogger(__name__)

NAVIGATION_TIMEOUT_MS = 30_000
CLOSE_TIMEOUT = 5.0
"""브라우저가 스스로 닫히기를 기다리는 시간(초). 넘으면 강제로 끝낸다."""
FORCE_TIMEOUT = 3.0
"""강제로 끝나기를 기다리는 시간(초). 넘으면 뒷정리를 드라이버에 맡기고 넘어간다."""
# 여는 사이에 사용자가 새로고침하거나, 멈추거나, 다른 곳으로 옮겼을 때 Playwright가 하는 말
_INTERRUPTED = ("net::ERR_ABORTED", "interrupted by another navigation")
# 다시 여는 일은 간격과 횟수를 정해 둔 앱이 맡는다. 끄지 않으면 Chromium도 실패한 화면을 스스로
# 다시 불러, 그렇게 들어간 화면을 앱이 또 열어 밀어낼 수 있다.
_NO_AUTO_RELOAD = "--disable-auto-reload"
# 화면의 내용은 읽지 않고, 브라우저가 적어 둔 받은 경로만 본다.
_IS_OLD_COPY = """() => {
  const [entry] = performance.getEntriesByType('navigation');
  return entry?.deliveryType === 'cache' && entry.transferSize === 0;
}"""


@dataclass(frozen=True, slots=True)
class BrowserOptions:
    kind: BrowserKind = BrowserKind.CHROMIUM
    headless: bool = False
    profile_dir: Path | None = None
    """지정하면 로그인 쿠키가 이 폴더에 남는다."""
    downloads_dir: Path | None = None
    """받은 파일을 둘 폴더. 지정하지 않으면 브라우저를 닫을 때 없어진다."""

    def __post_init__(self) -> None:
        # 창 없는 모드는 쿠키를 암호화하지 않고 저장하는 것을 확인했다.
        if self.headless and self.profile_dir is not None:
            raise ValueError("창 없는 모드에서는 로그인 정보를 저장할 수 없습니다.")


@dataclass(frozen=True, slots=True)
class NavigationResult:
    status: int | None
    retry_after: float | None = None


def _plain(url: str) -> str:
    """같은 화면의 주소인지 견줄 때 쓴다. 브라우저는 한글을 바꿔 적고 빈 경로에 /를 붙인다."""
    return unquote(urldefrag(url).url).rstrip("/")


class TabWatch:
    """예약 페이지를 여는 동안과 다시 열기를 기다리는 동안, 사용자가 그 탭을 쓰기 시작하는지 지켜본다.

    여는 사이에 누른 새로고침은 예약 페이지가 아니라 그전 화면을 다시 부른다. 그것은 사용자가
    다른 곳으로 옮긴 것이 아니므로 셈하지 않는다.
    """

    def __init__(self, page: Page, url: str) -> None:
        self.taken = asyncio.Event()
        self.given_up = False
        """기다리다 그만둔 페이지가 늦게라도 도착하면 사용자가 이어서 쓰게 둔다."""
        self._page = page
        self._before = _plain(page.url)
        self._reopening = self._before == _plain(url)
        self._asked = False
        """앱의 요청이 나갔는지. 그전 화면을 부르는 것을 빼면, 처음 나가는 요청이 앱의 것이다."""
        page.on("request", self._on_request)
        page.on("framenavigated", self._on_arrival)

    def _on_request(self, request: Request) -> None:
        if (
            request.is_navigation_request()
            and request.redirected_from is None
            and request.frame == self._page.main_frame
            and self._counts(request.url)
        ):
            if self._asked:
                self._take()
            self._asked = True

    def _on_arrival(self, frame: Frame) -> None:
        if (
            self.given_up
            and frame == self._page.main_frame
            and not frame.url.startswith("chrome-error:")
            and self._counts(frame.url)
        ):
            self._take()

    def _counts(self, url: str) -> bool:
        return self._reopening or _plain(url) != self._before

    def _take(self) -> None:
        self.taken.set()
        self.stop()

    def stop(self) -> None:
        self._page.remove_listener("request", self._on_request)
        self._page.remove_listener("framenavigated", self._on_arrival)


@dataclass
class SessionTabs:
    """예약 하나가 쓰는 탭들. 마지막에 열린 팝업이 현재 화면이다."""

    plan_id: str
    pages: list[Page] = field(default_factory=list)
    watch: TabWatch | None = None

    def watch_again(self, page: Page, url: str) -> TabWatch:
        if self.watch is not None:
            self.watch.stop()
        self.watch = TabWatch(page, url)
        return self.watch

    @property
    def main(self) -> Page | None:
        return next((page for page in self.pages if not page.is_closed()), None)

    @property
    def active(self) -> Page | None:
        return next((page for page in reversed(self.pages) if not page.is_closed()), None)


def _keep_open(_: Dialog) -> None:
    """사이트의 확인창을 사용자가 직접 누르게 둔다.

    리스너가 하나도 없으면 Playwright가 모든 확인창을 자동으로 '취소'한다.
    """


def _claim_name(folder: Path, name: str) -> Path:
    """빈 파일을 만들어 이름을 맡아 둔다. 같은 이름이 있으면 브라우저처럼 번호를 붙인다."""
    folder.mkdir(parents=True, exist_ok=True)
    stem, extension = os.path.splitext(name)
    target, number = folder / name, 0
    while True:
        try:
            target.touch(exist_ok=False)
            return target
        except FileExistsError:
            number += 1
            target = folder / f"{stem} ({number}){extension}"


async def _save(download: Download, folder: Path) -> Path:
    target = await asyncio.to_thread(_claim_name, folder, Path(download.suggested_filename).name)
    try:
        await download.save_as(target)
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    return target


async def _is_old_copy(page: Page) -> bool:
    """사이트에 묻지 않고, 브라우저에 남아 있던 화면을 보여 준 것인지."""
    # 확인창이 떠 있는 화면은 답하지 않는다. 그때는 묻고 받은 것으로 본다.
    with contextlib.suppress(PlaywrightError, TimeoutError):
        return await asyncio.wait_for(page.evaluate(_IS_OLD_COPY), 1)
    return False


def _retry_after(response: Response) -> float | None:
    value = response.headers.get("retry-after", "")
    return float(value) if value.isdigit() else None


def _erase_login(profile_dir: Path) -> None:
    if not profile_dir.exists():
        return
    shutil.rmtree(profile_dir, ignore_errors=True)
    if profile_dir.exists():
        logger.warning("남겨 둔 로그인 정보를 다 지우지 못했습니다. 다음에 다시 지웁니다.")
    else:
        logger.info("남겨 둔 로그인 정보를 지웠습니다.")


class BrowserManager:
    """모든 메서드는 엔진 스레드의 asyncio 루프에서 불러야 한다."""

    def __init__(self, options: BrowserOptions, bus: EventBus) -> None:
        self._options = options
        self._bus = bus
        self._playwright: Playwright | None = None
        self._driver: asyncio.subprocess.Process | None = None
        """Playwright가 띄운 드라이버. 브라우저는 이 프로세스 아래에서 돈다."""
        self._driver_watch: asyncio.Task[None] | None = None
        self._browser: Browser | None = None
        self._context: BrowserContext | None = None
        self._sessions: dict[str, SessionTabs] = {}
        self._lock = asyncio.Lock()
        self._stopping = False
        self._closed = False
        self._lost_callbacks: list[Callable[[], None]] = []
        self._status_task: asyncio.Task[None] | None = None
        self._status_stale = False

    @property
    def running(self) -> bool:
        return self._context is not None

    @property
    def context(self) -> BrowserContext | None:
        return self._context

    def configure(self, options: BrowserOptions) -> None:
        """다음에 브라우저를 실행할 때부터 적용된다."""
        self._options = options

    def on_lost(self, callback: Callable[[], None]) -> Callable[[], None]:
        """브라우저가 예기치 않게 닫혔을 때 부를 함수를 등록한다."""
        self._lost_callbacks.append(callback)
        return lambda: self._lost_callbacks.remove(callback)

    async def _one_at_a_time[T](self, work: Callable[[], Coroutine[Any, Any, T]]) -> T:
        """켜고 끄는 일을 한 번에 하나씩, 시작했으면 끝까지 한다.

        켜는 중에 예약이 중단돼도 마저 켜야 주인 없는 브라우저나 드라이버가 남지 않는다.
        """

        async def run() -> T:
            async with self._lock:
                return await work()

        return await asyncio.shield(asyncio.ensure_future(run()))

    async def ensure_started(self) -> BrowserContext:
        return await self._one_at_a_time(self._ensure_context)

    async def _ensure_context(self) -> BrowserContext:
        if self._context is None:
            self._context = await self._launch()
            logger.info("브라우저를 실행했습니다: %s", self._options.kind.label)
            self._refresh_status()
        return self._context

    async def _ensure_driver(self) -> Playwright:
        if self._closed:
            raise BrowserUnavailableError("앱을 종료하는 중입니다.")
        if self._playwright is None:
            starter = async_playwright()
            self._playwright = await starter.start()
            # 버전을 고정한 Playwright의 내부 값이다. 드라이버가 죽은 것을 알 다른 방법이 없다.
            self._driver = starter._client._transport._proc
            self._driver_watch = asyncio.ensure_future(
                self._watch_driver(self._playwright, self._driver)
            )
        return self._playwright

    async def _watch_driver(
        self, playwright: Playwright, process: asyncio.subprocess.Process
    ) -> None:
        """드라이버가 혼자 죽으면 브라우저를 잃은 것으로 보고, 다음에 새로 켜게 한다."""
        await process.wait()
        if playwright is self._playwright and not self._stopping:
            logger.warning("브라우저 드라이버가 예기치 않게 끝났습니다.")
            self._playwright = None
            if self._context is not None:
                self._handle_lost(self._context)

    async def _launch(self) -> BrowserContext:
        chromium = (await self._ensure_driver()).chromium
        channel = None if self._options.kind is BrowserKind.CHROMIUM else self._options.kind.value
        launch = {
            "headless": self._options.headless,
            "channel": channel,
            "args": [_NO_AUTO_RELOAD, *([] if self._options.headless else ["--start-maximized"])],
        }
        view = {} if self._options.headless else {"no_viewport": True}
        try:
            if self._options.profile_dir is not None:
                self._options.profile_dir.mkdir(parents=True, exist_ok=True)
                context = await chromium.launch_persistent_context(
                    self._options.profile_dir, **launch, **view
                )
                context.on("close", lambda _: self._handle_lost(context))
            else:
                self._browser = await chromium.launch(**launch)
                context = await self._browser.new_context(**view)
                self._browser.on("disconnected", lambda _: self._handle_lost(context))
        except PlaywrightError as error:
            self._browser = None
            raise BrowserUnavailableError(self._launch_problem(error)) from error
        context.on("dialog", _keep_open)
        context.on("page", self._track_unassigned)
        context.on("download", self._keep_download)
        return context

    def _launch_problem(self, error: PlaywrightError) -> str:
        text = str(error)
        if "Executable doesn't exist" in text or "is not found at" in text:
            return (
                f"{self._options.kind.label} 브라우저가 설치돼 있지 않습니다. "
                "설정 화면에서 브라우저를 설치하거나 다른 브라우저를 골라 주세요."
            )
        if self._options.profile_dir is not None and "existing browser session" in text:
            return "앱 전용 브라우저가 이미 열려 있습니다. 그 창을 닫고 다시 시도해 주세요."
        logger.error("브라우저 실행 오류: %s", text)
        return "브라우저를 실행하지 못했습니다. 실행 로그에서 자세한 내용을 볼 수 있습니다."

    def _handle_lost(self, context: BrowserContext) -> None:
        if context is not self._context:
            return
        self._context = None
        self._browser = None
        for tabs in self._sessions.values():
            tabs.pages.clear()
        if self._stopping:
            return
        logger.warning("브라우저 연결이 끊겼습니다.")
        self._bus.publish(BrowserStatusChanged(False, "브라우저가 닫혔습니다."))
        for callback in tuple(self._lost_callbacks):
            callback()

    # 탭 -------------------------------------------------------------------

    def tabs(self, plan_id: str) -> SessionTabs:
        return self._sessions.setdefault(plan_id, SessionTabs(plan_id))

    async def prepare(self, plan_id: str) -> Page:
        """브라우저를 켜고 예약이 쓸 탭을 마련한다. 이미 있으면 그대로 쓴다."""
        # 탭을 만드는 순간에 브라우저를 닫으면 드라이버가 둘 다 응답하지 않는다.
        return await self._one_at_a_time(partial(self._ensure_page, plan_id))

    async def _ensure_page(self, plan_id: str) -> Page:
        context = await self._ensure_context()
        tabs = self.tabs(plan_id)
        page = tabs.main
        if page is None:
            try:
                page = await context.new_page()
            except PlaywrightError as error:
                raise BrowserUnavailableError("브라우저에서 새 탭을 열지 못했습니다.") from error
            self._track(page, tabs)
        return page

    async def open(
        self, plan_id: str, url: str, timeout_ms: float = NAVIGATION_TIMEOUT_MS
    ) -> NavigationResult:
        """예약의 기본 탭에서 주소를 한 번 연다."""
        page = await self.prepare(plan_id)
        context, tabs = self._context, self.tabs(plan_id)
        watch = tabs.watch_again(page, url)
        try:
            await page.bring_to_front()
            # 답이 온 것까지만 확인한다. 딸린 파일이 늦다고 다시 열면 이미 뜬 대기 번호를 잃는다.
            response = await page.goto(url, wait_until="commit", timeout=timeout_ms)
            if await _is_old_copy(page):
                # 로그인할 때 받아 둔 화면이다. 새로고침해야 사이트에 지금 화면을 묻는다.
                watch = tabs.watch_again(page, page.url)
                response = await page.reload(wait_until="commit", timeout=timeout_ms)
        except PlaywrightTimeout as error:
            watch.given_up = True
            raise NavigationFailedError("응답이 늦어 페이지를 열지 못했습니다.") from error
        except PlaywrightError as error:
            if self._context is not context:
                raise BrowserUnavailableError(
                    "페이지를 여는 중에 브라우저가 닫혔습니다."
                ) from error
            if any(words in str(error) for words in _INTERRUPTED):
                raise NavigationInterruptedError(
                    "여는 사이에 새로고침하거나 멈춰서 페이지가 열리지 않았습니다."
                ) from error
            logger.warning("페이지 열기 실패: %s", error)
            raise NavigationFailedError("네트워크 문제로 페이지를 열지 못했습니다.") from error
        if response is None or response.status < 500:
            watch.stop()
        if response is None:
            return NavigationResult(None)
        return NavigationResult(response.status, _retry_after(response))

    async def taken(self, plan_id: str) -> None:
        """열지 못한 예약 탭을 사용자가 직접 쓰기 시작할 때까지 기다린다."""
        watch = self.tabs(plan_id).watch
        assert watch is not None  # noqa: S101
        await watch.taken.wait()

    async def show(self, plan_id: str) -> bool:
        """예약이 쓰는 창을 앞으로 가져온다."""
        page = self.tabs(plan_id).active
        if page is None:
            return False
        await page.bring_to_front()
        return True

    def _track(self, page: Page, tabs: SessionTabs) -> None:
        if page in tabs.pages:
            return
        tabs.pages.append(page)
        page.on("popup", lambda popup: self._track(popup, tabs))
        page.on("crash", lambda _: self._handle_crash(page, tabs))
        page.on("close", lambda _: self._refresh_status())
        page.on("domcontentloaded", lambda _: self._refresh_status())
        self._refresh_status()

    def _handle_crash(self, page: Page, tabs: SessionTabs) -> None:
        """멈춘 탭은 다시 쓸 수 없으므로 목록에서 뺀다. '페이지 다시 열기'가 새 탭을 만든다."""
        logger.warning("탭이 비정상 종료됐습니다: %s", redact_url(page.url))
        if page in tabs.pages:
            tabs.pages.remove(page)
        self._refresh_status()

    def _track_unassigned(self, page: Page) -> None:
        """사용자가 직접 연 탭도 상태 화면에 보이도록 갱신만 한다."""
        page.on("close", lambda _: self._refresh_status())
        page.on("domcontentloaded", lambda _: self._refresh_status())

    async def _keep_download(self, download: Download) -> None:
        """받은 파일을 다운로드 폴더에 남긴다. 그냥 두면 Playwright가 브라우저를 닫을 때 지운다."""
        folder, context = self._options.downloads_dir, self._context
        if folder is None:
            return
        path = None
        try:
            canceled = await download.failure() == "canceled"
            if canceled and self._context is context and not self._stopping:
                # 사용자가 취소했거나 연결이 끊긴 것은 브라우저가 이미 보여 준다.
                return
            path = await _save(download, folder)
            logger.info("받은 파일을 다운로드 폴더에 저장했습니다.")
        except (PlaywrightError, OSError) as error:
            logger.warning("받은 파일을 저장하지 못했습니다: %s", error)
        self._bus.publish(FileDownloaded(download.suggested_filename, path))

    # 상태 -----------------------------------------------------------------

    def _refresh_status(self) -> None:
        self._status_stale = True
        if self._status_task is None or self._status_task.done():
            self._status_task = asyncio.ensure_future(self._publish_status())

    async def _publish_status(self) -> None:
        # 제목을 모으는 사이에 또 바뀌었으면 한 번 더 모은다.
        while self._status_stale:
            await asyncio.sleep(0.05)
            self._status_stale = False
            if (context := self._context) is not None:
                tabs = await self._read_tabs(context)
                if context is self._context:
                    self._bus.publish(BrowserStatusChanged(True, "실행 중", tabs))

    async def _read_tabs(self, context: BrowserContext) -> tuple[TabInfo, ...]:
        owners = {page: tabs for tabs in self._sessions.values() for page in tabs.pages}
        infos = []
        for page in context.pages:
            tabs = owners.get(page)
            try:
                title = await asyncio.wait_for(page.title(), 1)
            except (PlaywrightError, TimeoutError):
                title = ""
            infos.append(
                TabInfo(
                    plan_id=tabs.plan_id if tabs else "",
                    title=title,
                    url=redact_url(page.url),
                    popup=tabs is not None and page is not tabs.main,
                    active=tabs is not None and page is tabs.active,
                )
            )
        return tuple(infos)

    async def stop(self) -> None:
        """브라우저를 닫는다. 나중에 다시 켤 수 있다."""
        self._stopping = True
        await self._one_at_a_time(self._shut)
        self._bus.publish(BrowserStatusChanged(False, "실행하지 않음"))

    async def close(self) -> None:
        """앱을 끝낼 때 한 번 부른다. 이 뒤로는 다시 켜지 않는다."""
        self._closed = True
        try:
            # 켜는 중이었으면 다 켜진 뒤에 닫게 되므로, 그 시간까지 합쳐 상한을 둔다.
            async with asyncio.timeout(CLOSE_TIMEOUT + FORCE_TIMEOUT + 1):
                await self.stop()
        except TimeoutError:
            # 드라이버는 입력이 끊기면 켜던 브라우저까지 정리하고 스스로 끝난다.
            if self._driver is not None:
                self._driver.stdin.close()

    async def forget_login(self, profile_dir: Path) -> None:
        """남겨 둔 로그인 정보를 지운다. 브라우저가 떠 있거나 켜지는 중이면 쓰고 있을 수 있어 그냥 둔다."""

        async def clear() -> None:
            if self._context is None:
                await asyncio.to_thread(_erase_login, profile_dir)

        if not self._lock.locked():
            await self._one_at_a_time(clear)

    async def _shut(self) -> None:
        if self._status_task:
            self._status_task.cancel()
        try:
            # 로그인을 남기는 프로필은 컨텍스트가 곧 브라우저다. 그 밖에는 브라우저를 바로 닫는다.
            # 방금 탭을 만든 컨텍스트를 따로 닫으면 Chromium이 몇 초씩 멈출 때가 있다.
            if target := self._browser or self._context:
                await asyncio.wait_for(target.close(), CLOSE_TIMEOUT)
        except TimeoutError:
            logger.warning("브라우저가 제때 닫히지 않아 강제로 끝냅니다.")
        except PlaywrightError as error:
            logger.warning("브라우저를 닫는 중 오류: %s", error)
        try:
            # 드라이버는 남은 브라우저를 강제로 끝낸 뒤 스스로 끝난다.
            if self._playwright is not None:
                await asyncio.wait_for(self._playwright.stop(), FORCE_TIMEOUT)
        except TimeoutError:
            # PC가 아주 바쁘면 강제로 끝낸 프로세스도 한참 뒤에 사라진다. 그때까지 기다리지 않는다.
            logger.warning("브라우저를 끝내는 일이 늦어져 드라이버에 맡깁니다.")
        except PlaywrightError as error:
            logger.warning("브라우저 드라이버 종료 중 오류: %s", error)
        finally:
            self._context = self._browser = self._playwright = self._driver = None
            self._sessions.clear()
            self._stopping = False

    # 설치 -----------------------------------------------------------------

    async def is_installed(self) -> bool:
        if self._options.kind is not BrowserKind.CHROMIUM:
            return True
        playwright = await self._one_at_a_time(self._ensure_driver)
        program = Path(playwright.chromium.executable_path)
        # 압축을 풀다 멈춘 폴더에도 실행 파일은 있다. 끝까지 설치된 폴더에만 이 표시가 있다.
        marks = [folder / "INSTALLATION_COMPLETE" for folder in program.parents]
        return await asyncio.to_thread(lambda: program.exists() and any(m.exists() for m in marks))


async def install_chromium() -> None:
    """앱 전용 Chromium을 내려받는다. 몇 분 걸릴 수 있다. 취소하면 내려받기를 멈추고 받던 것을 지운다."""
    # 버전을 고정한 Playwright의 내부 함수다. 실행 파일에는 `python -m playwright`가 없다.
    from playwright._impl._driver import compute_driver_executable, get_driver_env

    node, cli = compute_driver_executable()
    with tempfile.TemporaryDirectory(prefix="ticket-assistant-", ignore_cleanup_errors=True) as tmp:
        env = {**get_driver_env(), "TEMP": tmp, "TMP": tmp}
        if browsers := os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
            env["PLAYWRIGHT_BROWSERS_PATH"] = browsers
        installer = await asyncio.create_subprocess_exec(
            node,
            cli,
            "install",
            "chromium",
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        try:
            output, _ = await installer.communicate()
        except asyncio.CancelledError:
            installer.kill()
            # 파일을 받는 일은 다른 프로세스가 한다. 그 프로세스도 따라 끝나야 받던 것을 지울 수 있다.
            await installer.communicate()
            raise
    if installer.returncode:
        text = output.decode("utf-8", "replace")
        logger.error("브라우저 설치 실패:\n%s", text)
        found = re.search(r"^Error: (.{1,200})", text, re.MULTILINE)
        raise BrowserUnavailableError(
            "브라우저를 설치하지 못했습니다. 인터넷 연결과 디스크의 남은 공간을 확인해 주세요."
            + (f" ({found[1]})" if found else "")
        )
