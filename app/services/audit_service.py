from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.audit_log import AuditLog


def serialize_value(value: Any) -> Any:
    """Convert model values into JSON-compatible values for audit snapshots."""
    if isinstance(value, UUID):
        return str(value)

    if isinstance(value, Enum):
        return value.value

    if isinstance(value, Decimal):
        return str(value)

    if isinstance(value, (datetime, date)):
        return value.isoformat()

    return value


def snapshot_entity(entity: Any) -> dict[str, Any]:
    """Capture the persisted column values of a SQLAlchemy entity."""
    return {
        column.name: serialize_value(getattr(entity, column.key))
        for column in entity.__table__.columns
    }


def commit_with_audit(
    db: Session,
    *,
    actor_user_id: UUID,
    actor_role: str,
    action: str,
    entity_type: str,
    entity: Any,
    before_state: dict[str, Any],
    reason: str,
    ip_address: str | None,
    after_state: dict[str, Any] | None = None,
    after_state_fn: Callable[[], dict[str, Any]] | None = None,
    on_conflict: Callable[[IntegrityError], Exception] | None = None,
) -> None:
    """Commit an administrative change and its audit record atomically."""
    try:
        db.flush()

        resolved_after = (
            after_state
            if after_state is not None
            else (
                after_state_fn()
                if after_state_fn is not None
                else snapshot_entity(entity)
            )
        )

        audit = AuditLog(
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            action=action,
            entity_type=entity_type,
            entity_id=entity.id,
            amount=None,
            reason=reason,
            ip_address=ip_address,
            before_state=before_state,
            after_state=resolved_after,
        )

        db.add(audit)
        db.commit()

    except IntegrityError as exc:
        db.rollback()
        if on_conflict is not None:
            raise on_conflict(exc) from exc
        raise

    except Exception:
        db.rollback()
        raise
