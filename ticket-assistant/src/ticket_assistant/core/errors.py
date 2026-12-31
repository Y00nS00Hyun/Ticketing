"""앱이 구분해서 다루는 오류. 메시지는 사용자에게 그대로 보인다."""

from __future__ import annotations


class TicketAssistantError(Exception):
    """이 앱이 던지는 오류의 부모."""


class InvalidTransitionError(TicketAssistantError):
    """허용되지 않은 상태 전이."""


class PolicyViolationError(TicketAssistantError):
    """Provider 정책이 허용하지 않는 동작."""


class LayoutChangedError(TicketAssistantError):
    """페이지에서 알고 있던 요소를 찾지 못했다."""


class AccessRestrictedError(TicketAssistantError):
    """사이트가 접근을 제한했다. 다시 시도하지 않는다."""


class BrowserUnavailableError(TicketAssistantError):
    """브라우저를 실행하지 못했거나 연결이 끊겼다."""


class NavigationFailedError(TicketAssistantError):
    """네트워크 오류로 페이지를 열지 못했다."""


class NavigationInterruptedError(NavigationFailedError):
    """여는 사이에 사용자가 새로고침하거나 멈춰 페이지가 열리지 않았다."""
