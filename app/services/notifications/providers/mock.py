from app.services.notifications.providers.base import (
    OutboundMessage,
    ProviderDeliveryError,
)


class MockNotificationProvider:
    """In-memory provider used for local development and automated tests."""

    channel_name = "notification"

    def __init__(self) -> None:
        self.should_fail = False
        self.sent_messages: list[OutboundMessage] = []

    def send(self, message: OutboundMessage) -> None:
        if self.should_fail:
            raise ProviderDeliveryError(
                f"Mock {self.channel_name} provider is unavailable"
            )
        self.sent_messages.append(message)


class MockSmsProvider(MockNotificationProvider):
    channel_name = "SMS"


class MockPushProvider(MockNotificationProvider):
    channel_name = "PUSH"


class MockEmailProvider(MockNotificationProvider):
    channel_name = "EMAIL"
