"""여는 사이에 나간 요청이 앱의 것인지 사용자의 것인지 가려낸다."""

from types import SimpleNamespace

import pytest

from ticket_assistant.browser.manager import TabWatch

LOGIN, BOOK, OTHER = "https://a.kr/login", "https://a.kr/공연?no=1", "https://a.kr/queue"
SENT = "https://a.kr/%EA%B3%B5%EC%97%B0?no=1"  # 브라우저가 바꿔 적은 BOOK


class Tab:
    """브라우저 없이 탭의 사건만 흉내 낸다."""

    def __init__(self, url: str) -> None:
        self.url, self.main_frame = url, object()
        self.listeners = {}

    def on(self, name, listener):
        self.listeners[name] = listener

    def remove_listener(self, name, _):
        self.listeners.pop(name, None)

    def ask(self, url, *, frame=None, redirected_from=None):
        if listener := self.listeners.get("request"):
            listener(
                SimpleNamespace(
                    url=url,
                    frame=frame or self.main_frame,
                    redirected_from=redirected_from,
                    is_navigation_request=lambda: True,
                )
            )


@pytest.mark.parametrize(
    ("showing", "requests", "taken"),
    [
        (LOGIN, [SENT], False),
        (LOGIN, [SENT, LOGIN, LOGIN], False),
        (LOGIN, [LOGIN, SENT, LOGIN], False),
        (LOGIN, [SENT, OTHER], True),
        (LOGIN, [SENT, LOGIN, SENT], True),
        (SENT, [SENT], False),
        (SENT + "#seat", [SENT, SENT], True),
        (SENT, [SENT, LOGIN], True),
    ],
    ids=[
        "only the app",
        "reload of the page before",
        "reload just before the app",
        "another address",
        "the same address by hand",
        "opened again",
        "reload of the reservation page",
        "back to the login page",
    ],
)
def test_requests_of_the_user_are_told_apart(showing, requests, taken):
    tab = Tab(showing)
    watch = TabWatch(tab, BOOK)
    for url in requests:
        tab.ask(url)
    assert watch.taken.is_set() is taken


def test_frames_and_redirects_are_not_the_user():
    tab = Tab(LOGIN)
    watch = TabWatch(tab, BOOK)
    tab.ask(SENT)
    tab.ask(OTHER, redirected_from=object())
    tab.ask(OTHER, frame=object())
    assert not watch.taken.is_set()
