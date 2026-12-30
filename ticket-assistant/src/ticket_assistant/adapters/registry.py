"""사용할 수 있는 Provider 목록."""

from __future__ import annotations

from collections.abc import Iterable, Iterator

from ticket_assistant.adapters.base import ProviderAdapter
from ticket_assistant.adapters.generic import GenericAdapter
from ticket_assistant.adapters.keyescape import KeyescapeAdapter
from ticket_assistant.adapters.melon_ticket import MelonTicketAdapter
from ticket_assistant.adapters.mock_ticket import (
    MockBookingAdapter,
    MockEscapeAdapter,
    MockTicketAdapter,
)
from ticket_assistant.adapters.naver_booking import NaverBookingAdapter
from ticket_assistant.adapters.ticketlink import TicketlinkAdapter


class ProviderRegistry:
    def __init__(self, adapters: Iterable[ProviderAdapter]) -> None:
        self._adapters: dict[str, ProviderAdapter] = {}
        for adapter in adapters:
            if adapter.id in self._adapters:
                raise ValueError(f"Provider 이름이 겹칩니다: {adapter.id}")
            self._adapters[adapter.id] = adapter

    def __iter__(self) -> Iterator[ProviderAdapter]:
        return iter(self._adapters.values())

    def __contains__(self, provider_id: object) -> bool:
        return provider_id in self._adapters

    def get(self, provider_id: str) -> ProviderAdapter:
        try:
            return self._adapters[provider_id]
        except KeyError:
            raise KeyError(f"등록되지 않은 Provider입니다: {provider_id}") from None

    def name_of(self, provider_id: str) -> str:
        adapter = self._adapters.get(provider_id)
        return adapter.display_name if adapter else provider_id


def default_registry() -> ProviderRegistry:
    return ProviderRegistry(
        (
            MelonTicketAdapter(),
            TicketlinkAdapter(),
            KeyescapeAdapter(),
            NaverBookingAdapter(),
            GenericAdapter(),
            MockTicketAdapter(),
            MockEscapeAdapter(),
            MockBookingAdapter(),
        )
    )
