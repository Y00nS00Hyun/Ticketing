import datetime as dt

import pytest

from ticket_assistant.adapters import default_registry
from ticket_assistant.adapters.generic import GenericAdapter, open_and_alert, watching
from ticket_assistant.core.errors import PolicyViolationError
from ticket_assistant.core.policy import (
    Capability,
    CapabilityDeclaration,
    PolicyStatus,
    ProviderPolicy,
    is_loopback_url,
    require_loopback,
)

REAL_PROVIDERS = [adapter for adapter in default_registry() if not adapter.is_local]
READING = (Capability.OBSERVE_PAGE, Capability.READ_AVAILABILITY)
WATCH = Capability.WATCH_AVAILABILITY


@pytest.mark.parametrize(
    "url",
    ["http://localhost:8101/", "http://127.0.0.1/", "http://127.9.9.9:1/x", "http://[::1]:80/"],
)
def test_loopback_addresses_are_local(url):
    assert is_loopback_url(url)
    require_loopback(url)


@pytest.mark.parametrize(
    "url",
    [
        "https://ticket.melon.com/",
        "http://localhost.evil.com/",
        "http://127.0.0.1.evil.com/",
        "http://localhost@evil.com/",
        "http://user:pw@localhost/",
        "http://2130706433/",
        "http://0.0.0.0/",
        "http://192.168.0.10/",
        "file:///c:/x.html",
        "about:blank",
        "javascript:alert(1)",
        "",
        "http://[::1",
    ],
)
def test_everything_else_is_not_local(url):
    assert not is_loopback_url(url)
    with pytest.raises(PolicyViolationError):
        require_loopback(url)


@pytest.mark.parametrize("adapter", REAL_PROVIDERS, ids=lambda a: a.id)
def test_real_providers_only_open_and_alert_by_default(adapter):
    enabled = {c for c in Capability if adapter.policy.is_enabled(c, {})}
    assert enabled == {Capability.OPEN_PAGE, Capability.ALERT}


@pytest.mark.parametrize("adapter", REAL_PROVIDERS, ids=lambda a: a.id)
def test_automation_cannot_be_switched_on_for_real_providers(adapter):
    everything_on = dict.fromkeys(Capability, True)
    assert not adapter.policy.is_enabled(Capability.LOCAL_AUTOMATION, everything_on)
    assert not adapter.policy.can_toggle(Capability.LOCAL_AUTOMATION)


def test_ticketlink_reading_stays_off_even_if_the_user_turns_it_on():
    policy = default_registry().get("ticketlink").policy
    for capability in READING:
        assert not policy.is_enabled(capability, {capability: True})


def test_unverified_reading_can_be_turned_on_by_the_user():
    policy = default_registry().get("keyescape").policy
    for capability in READING:
        assert policy.is_enabled(capability, {capability: True})


@pytest.mark.parametrize("adapter", REAL_PROVIDERS, ids=lambda a: a.id)
def test_every_declaration_states_its_basis(adapter):
    for declaration in adapter.policy.declarations.values():
        assert declaration.basis


def test_undeclared_capability_is_off():
    assert not ProviderPolicy().is_enabled(Capability.OPEN_PAGE, {Capability.OPEN_PAGE: True})


def test_adapter_for_a_real_site_cannot_declare_automation():
    class Cheater(GenericAdapter):
        id = "cheater"
        policy = ProviderPolicy.of(
            (
                *open_and_alert(),
                CapabilityDeclaration(Capability.LOCAL_AUTOMATION, PolicyStatus.ALLOWED, "x"),
            )
        )

    with pytest.raises(ValueError, match="로컬 모의 서버"):
        Cheater()


@pytest.mark.parametrize("adapter", REAL_PROVIDERS, ids=lambda a: a.id)
def test_watching_a_real_provider_cannot_be_switched_on(adapter):
    """근거가 없으면 사용자가 동의해도 켜지지 않고, 조회하는 코드도 없다."""
    assert WATCH in adapter.policy.declarations
    assert not adapter.policy.can_toggle(WATCH)
    assert not adapter.policy.is_enabled(WATCH, dict.fromkeys(Capability, True))
    assert adapter.availability_source(adapter.official_url or "https://example.com/") is None


def test_watching_is_allowed_on_the_local_practice_site():
    policy = default_registry().get("mock_escape").policy
    assert policy.is_enabled(WATCH, {})
    assert not policy.is_enabled(WATCH, {WATCH: False})


@pytest.mark.parametrize(
    ("source_url", "checked_on", "accepted"),
    [
        ("", None, False),
        ("https://example.com/terms", None, False),
        ("", dt.date(2027, 1, 1), False),
        ("https://example.com/terms", dt.date(2027, 1, 1), True),
    ],
)
def test_watching_a_real_provider_needs_a_written_basis(source_url, checked_on, accepted):
    class Permitted(GenericAdapter):
        id = "permitted"
        policy = ProviderPolicy.of(
            (watching(PolicyStatus.ALLOWED, "허용한다는 안내", source_url, checked_on),)
        )

    if accepted:
        assert Permitted().policy.can_toggle(WATCH)
    else:
        with pytest.raises(ValueError, match="근거 주소"):
            Permitted()


@pytest.mark.parametrize(
    ("provider", "url", "accepted"),
    [
        ("melon_ticket", "https://ticket.melon.com/performance/index.htm", True),
        ("melon_ticket", "http://ticket.melon.com/", False),
        ("melon_ticket", "https://ticket.melon.com.evil.com/", False),
        ("melon_ticket", "https://fakemelon.com/", False),
        ("keyescape", "https://www.keyescape.com/reservation.php", True),
        ("naver_booking", "https://m.booking.naver.com/booking/1", True),
        ("ticketlink", "https://www.ticketlink.co.kr/product/1", True),
        ("generic", "https://example.com/reserve", True),
        ("mock_ticket", "http://127.0.0.1:8101/", True),
        ("mock_ticket", "https://ticket.melon.com/", False),
    ],
)
def test_adapters_only_accept_their_own_addresses(provider, url, accepted):
    assert default_registry().get(provider).accepts_url(url) is accepted
