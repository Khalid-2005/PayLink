
from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.audit_log import AuditLog
from app.models.user import UserAccount, UserRole


class UserManagementError(Exception):
    pass


class UserNotFoundError(UserManagementError):
    pass


class UserPermissionError(UserManagementError):
    pass


class UserManagementConflictError(UserManagementError):
    pass


def _get_authorized_actor(
    db: Session,
    actor_user_id: UUID,
) -> UserAccount:
    actor = db.scalar(
        select(UserAccount)
        .where(UserAccount.id == actor_user_id)
        .with_for_update()
    )

    if actor is None:
        raise UserPermissionError("Staff account not found.")

    if not actor.is_active or actor.is_blocked:
        raise UserPermissionError("Staff account is not active.")

    if actor.role not in (UserRole.ADMIN, UserRole.SUPPORT):
        raise UserPermissionError(
            "You do not have permission to manage user accounts."
        )

    return actor


def block_user(
    db: Session,
    actor_user_id: UUID,
    target_user_id: UUID,
    reason: str,
    ip_address: str | None = None,
) -> UserAccount:
    reason = reason.strip()

    if not reason:
        raise ValueError("A reason is required to block a user.")

    try:
        actor = _get_authorized_actor(db, actor_user_id)

        target = db.scalar(
            select(UserAccount)
            .where(UserAccount.id == target_user_id)
            .with_for_update()
        )

        if target is None:
            raise UserNotFoundError("User account not found.")

        if target.role != UserRole.CUSTOMER:
            raise UserManagementConflictError(
                "Only customer accounts can be blocked."
            )

        if target.is_blocked:
            raise UserManagementConflictError(
                "This user is already blocked."
            )

        now = datetime.now(timezone.utc)

        before_state = {
            "is_blocked": target.is_blocked,
            "blocked_until": (
                target.blocked_until.isoformat()
                if target.blocked_until else None
            ),
            "block_reason": target.block_reason,
        }

        target.is_blocked = True
        target.blocked_until = None
        target.block_reason = reason
        target.updated_at = now

        after_state = {
            "is_blocked": target.is_blocked,
            "blocked_until": None,
            "block_reason": target.block_reason,
        }

        audit = AuditLog(
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            action="USER_BLOCK",
            entity_type="USER_ACCOUNT",
            entity_id=target.id,
            amount=None,
            reason=reason,
            ip_address=ip_address,
            before_state=before_state,
            after_state=after_state,
        )

        db.add(audit)
        db.commit()
        db.refresh(target)

        return target

    except Exception:
        db.rollback()
        raise


def unblock_user(
    db: Session,
    actor_user_id: UUID,
    target_user_id: UUID,
    reason: str,
    ip_address: str | None = None,
) -> UserAccount:
    reason = reason.strip()

    if not reason:
        raise ValueError("A reason is required to unblock a user.")

    try:
        actor = _get_authorized_actor(db, actor_user_id)

        target = db.scalar(
            select(UserAccount)
            .where(UserAccount.id == target_user_id)
            .with_for_update()
        )

        if target is None:
            raise UserNotFoundError("User account not found.")

        if target.role != UserRole.CUSTOMER:
            raise UserManagementConflictError(
                "Only customer accounts can be unblocked."
            )

        now = datetime.now(timezone.utc)
        blocked_until = target.blocked_until
        if blocked_until is not None and blocked_until.tzinfo is None:
            blocked_until = blocked_until.replace(tzinfo=timezone.utc)

        has_active_temp_block = (
            blocked_until is not None and blocked_until > now
        )

        if not target.is_blocked and not has_active_temp_block:
            raise UserManagementConflictError(
                "This user is not currently blocked."
            )

        before_state = {
            "is_blocked": target.is_blocked,
            "blocked_until": (
                target.blocked_until.isoformat()
                if target.blocked_until else None
            ),
            "block_reason": target.block_reason,
        }

        target.is_blocked = False
        target.blocked_until = None
        target.block_reason = None
        target.updated_at = now

        after_state = {
            "is_blocked": target.is_blocked,
            "blocked_until": None,
            "block_reason": None,
        }

        audit = AuditLog(
            actor_user_id=actor.id,
            actor_role=actor.role.value,
            action="USER_UNBLOCK",
            entity_type="USER_ACCOUNT",
            entity_id=target.id,
            amount=None,
            reason=reason,
            ip_address=ip_address,
            before_state=before_state,
            after_state=after_state,
        )

        db.add(audit)
        db.commit()
        db.refresh(target)

        return target

    except Exception:
        db.rollback()
        raise
