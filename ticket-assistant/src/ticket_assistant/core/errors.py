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


class _AnswerError(TicketAssistantError):
    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after
        """기다리라고 한 시간(초). 말하지 않았으면 None."""


class AccessRestrictedError(_AnswerError):
    """사이트가 접근을 제한했다. 다시 시도하지 않는다."""


class AvailabilityReadError(_AnswerError):
    """회차 목록을 읽지 못했다. 간격을 두고 다시 물을 수 있다."""


class DeliveryError(_AnswerError):
    """알림을 보내지 못했다."""


class WatchError(TicketAssistantError):
    """취소표 감시에서 부탁받은 일을 할 수 없다."""


class BrowserUnavailableError(TicketAssistantError):
    """브라우저를 실행하지 못했거나 연결이 끊겼다."""


class NavigationFailedError(TicketAssistantError):
    """네트워크 오류로 페이지를 열지 못했다."""


class NavigationInterruptedError(NavigationFailedError):
    """여는 사이에 사용자가 새로고침하거나 멈춰 페이지가 열리지 않았다."""
