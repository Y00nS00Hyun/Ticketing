"""화면을 읽은 결과를 단계로 바꾸는 규칙."""

import datetime as dt

import pytest

from ticket_assistant.adapters import ElementState, PageKind, PageSnapshot, default_registry
from ticket_assistant.models import AvailabilityStatus

URL = "http://127.0.0.1:1/x"
MOCK = default_registry().get("mock_ticket")
GENERIC = default_registry().get("generic")


def shown(text="", *, enabled=True, index=0, items=()):
    return ElementState(True, enabled, text, index, items)


def mock(status=200, **elements):
    named = {name.replace("_", "-"): state for name, state in elements.items()}
    return MOCK.classify(PageSnapshot(URL, http_status=status, elements=named))


def generic(text, status=200, **elements):
    return GENERIC.classify(
        PageSnapshot(URL, http_status=status, elements=elements, text=text)
    ).kind


@pytest.mark.parametrize(
    ("marker", "kind"),
    [
        ("page_login", PageKind.LOGIN),
        ("page_auth", PageKind.AUTH),
        ("page_checkout", PageKind.CHECKOUT),
        ("page_completed", PageKind.COMPLETED),
        ("page_expired", PageKind.EXPIRED),
    ],
)
def test_mock_pages_are_recognised_by_their_marker(marker, kind):
    assert mock(**{marker: shown()}).kind is kind


def test_queue_numbers_are_read():
    page = mock(page_queue=shown(), queue_position=shown("137,723"), queue_total=shown("150,904"))
    assert (page.kind, page.queue_position, page.queue_total) == (PageKind.QUEUE, 137_723, 150_904)


def test_book_button_state_decides_open_or_not():
    assert mock(book_button=shown(enabled=False)).kind is PageKind.NOT_OPEN
    assert mock(book_button=shown()).kind is PageKind.OPEN


def test_seat_map_reports_selection_and_sold_out():
    assert mock(page_seats=shown(), selected_count=shown("2")).selected_count == 2
    assert mock(page_seats=shown(), sold_out=shown("전석 매진")).kind is PageKind.SOLD_OUT


def test_slots_are_parsed_and_broken_rows_skipped():
    items = (
        {
            "time": "14:00",
            "status": "AVAILABLE",
            "remaining": "3",
            "price": "24000",
            "label": "14시",
        },
        {"time": "bad", "status": "AVAILABLE"},
        {"time": "16:00", "status": "SOLD_OUT", "remaining": "0", "price": ""},
    )
    page = mock(page_slots=shown(), slot=shown(items=items))
    assert page.kind is PageKind.SLOT_LIST
    assert [(s.time, s.status, s.remaining, s.price) for s in page.slots] == [
        (dt.time(14), AvailabilityStatus.AVAILABLE, 3, 24_000),
        (dt.time(16), AvailabilityStatus.SOLD_OUT, 0, None),
    ]


def test_slot_page_without_slots_is_not_open_yet():
    assert mock(page_slots=shown()).kind is PageKind.NOT_OPEN


@pytest.mark.parametrize("status", [403, 429, 451])
def test_blocked_status_wins_over_page_content(status):
    assert mock(status, page_seats=shown()).kind is PageKind.BLOCKED
    assert generic("좌석 선택", status) is PageKind.BLOCKED


def test_server_error_and_unknown_page():
    assert mock(500).kind is PageKind.ERROR
    assert mock().kind is PageKind.UNKNOWN


def test_fallback_selectors_are_reported():
    assert mock(page_login=shown(index=1)).used_fallback
    assert not mock(page_login=shown()).used_fallback


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("현재 접속 대기 중입니다. 나의 대기순서 137,723번", PageKind.QUEUE),
        ("보안문자를 입력해 주세요", PageKind.AUTH),
        ("자동입력 방지 문자", PageKind.AUTH),
        ("예매가 완료되었습니다. 예매번호 M123", PageKind.COMPLETED),
        ("예약이 확정되었습니다", PageKind.COMPLETED),
        ("선택하신 회차는 매진되었습니다", PageKind.SOLD_OUT),
        ("결제수단을 선택하세요", PageKind.CHECKOUT),
        ("비정상적인 접근이 감지되었습니다", PageKind.BLOCKED),
        ("접근이 차단되었습니다", PageKind.BLOCKED),
        ("공연 안내와 출연진", PageKind.UNKNOWN),
        ("", PageKind.UNKNOWN),
    ],
)
def test_generic_site_is_guessed_from_visible_text(text, kind):
    assert generic(text) is kind


def test_generic_login_and_queue_number():
    assert generic("회원 로그인", password=shown()) is PageKind.LOGIN
    page = GENERIC.classify(PageSnapshot(URL, text="나의 대기순서\n137,723번"))
    assert page.queue_position == 137_723
