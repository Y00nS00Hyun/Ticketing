"""예약처가 안내하는 지점별 오픈 규칙을 저장소에 처음 넣는다."""

from __future__ import annotations

from ticket_assistant.adapters.registry import ProviderRegistry, default_registry
from ticket_assistant.services.repository import Repository


def seed_opening_rules(repository: Repository, registry: ProviderRegistry | None = None) -> None:
    """처음 실행할 때 한 번만 넣는다. 이후 사용자가 고친 값은 건드리지 않는다."""
    if repository.flag("opening-rules-seeded"):
        return
    for adapter in registry or default_registry():
        for rule in adapter.opening_rules:
            repository.save_opening_rule(rule)
    repository.set_flag("opening-rules-seeded")
