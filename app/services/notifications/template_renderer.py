from dataclasses import dataclass
from string import Formatter
from typing import Any

from app.models.notification_template import NotificationTemplate


@dataclass(frozen=True, slots=True)
class RenderedNotification:
    subject: str | None
    body: str


class TemplateRenderer:
    """Render notification templates using explicitly supplied scalar values."""

    @staticmethod
    def _render_text(value: str | None, context: dict[str, Any]) -> str | None:
        if value is None:
            return None

        required_fields: set[str] = set()
        try:
            for _, field_name, format_spec, conversion in Formatter().parse(value):
                if field_name is None:
                    continue
                if not field_name.isidentifier() or format_spec or conversion:
                    raise ValueError(f"Unsupported template expression: {field_name}")
                required_fields.add(field_name)
        except ValueError:
            raise

        missing = sorted(required_fields.difference(context))
        if missing:
            raise ValueError("Missing template variables: " + ", ".join(missing))

        try:
            return value.format_map(context)
        except (KeyError, ValueError, TypeError) as exc:
            raise ValueError(f"Could not render notification template: {exc}") from exc

    def render(
        self,
        template: NotificationTemplate,
        context: dict[str, Any],
    ) -> RenderedNotification:
        return RenderedNotification(
            subject=self._render_text(template.subject, context),
            body=self._render_text(template.body, context) or "",
        )
