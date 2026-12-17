from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class OutboundMessage:
    recipient: str
    subject: str | None
    body: str


class ProviderDeliveryError(Exception):
    """Raised when a notification provider cannot deliver a message."""


class NotificationProvider(Protocol):
    def send(self, message: OutboundMessage) -> None:
        """Send a message or raise ProviderDeliveryError."""
