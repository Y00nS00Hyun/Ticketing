"""예약처가 안내하는 지점별 오픈 규칙을 저장소에 넣는다."""

from __future__ import annotations

from ticket_assistant.adapters.registry import ProviderRegistry, default_registry
from ticket_assistant.services.repository import Repository


def seed_opening_rules(repository: Repository, registry: ProviderRegistry | None = None) -> None:
    adapters = registry or default_registry()
    repository.add_opening_rules(rule for adapter in adapters for rule in adapter.opening_rules)
