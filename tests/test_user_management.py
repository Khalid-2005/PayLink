
import uuid

import pytest
from argon2 import PasswordHasher
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, func
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models  # noqa: F401
from app.main import app as fastapi_app
from app.database.base import Base
from app.database.connection import get_db
from app.core.security import create_access_token
from app.models.audit_log import AuditLog
from app.models.user import UserAccount, UserRole
from app.services.user_management import (
    UserNotFoundError,
    UserPermissionError,
    UserManagementConflictError,
    block_user,
    unblock_user,
)


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    Base.metadata.create_all(engine)

    TestingSession = sessionmaker(
        bind=engine,
        autoflush=False,
        expire_on_commit=False,
    )

    session = TestingSession()

    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(engine)
        engine.dispose()


@pytest.fixture
def client(db):
    def override_get_db():
        yield db

    fastapi_app.dependency_overrides[get_db] = override_get_db

    try:
        with TestClient(fastapi_app) as test_client:
            yield test_client
    finally:
        fastapi_app.dependency_overrides.clear()


def create_user(
    db,
    role=UserRole.CUSTOMER,
    is_active=True,
    is_blocked=False,
):
    user = UserAccount(
        full_name=f"Test {role.value}",
        email=f"{uuid.uuid4()}@example.com",
        phone_number=f"+201{uuid.uuid4().int % 10**9:09d}",
        national_id=str(uuid.uuid4().int)[:14],
        role=role,
        is_active=is_active,
        is_blocked=is_blocked,
    )

    db.add(user)
    db.commit()
    db.refresh(user)

    return user


def create_authenticated_user(db, role=UserRole.CUSTOMER):
    user = create_user(db, role=role)
    token = create_access_token(user.id)
    return user, token


def audit_count(db):
    return db.scalar(
        select(func.count()).select_from(AuditLog)
    )


# --------------------------------------------------
# Service tests
# --------------------------------------------------


def test_admin_can_block_customer(db):
    admin = create_user(db, UserRole.ADMIN)
    customer = create_user(db)

    result = block_user(
        db,
        admin.id,
        customer.id,
        "Suspicious account activity",
        "127.0.0.1",
    )

    assert result.is_blocked is True
    assert result.block_reason == "Suspicious account activity"
    assert result.blocked_until is None

    audit = db.scalar(select(AuditLog))

    assert audit is not None
    assert audit.actor_user_id == admin.id
    assert audit.actor_role == "ADMIN"
    assert audit.action == "USER_BLOCK"
    assert audit.entity_type == "USER_ACCOUNT"
    assert audit.entity_id == customer.id
    assert audit.reason == "Suspicious account activity"
    assert audit.ip_address == "127.0.0.1"
    assert audit.amount is None
    assert audit.before_state["is_blocked"] is False
    assert audit.after_state["is_blocked"] is True


def test_support_can_block_customer(db):
    support = create_user(db, UserRole.SUPPORT)
    customer = create_user(db)

    result = block_user(
        db,
        support.id,
        customer.id,
        "Policy violation",
    )

    assert result.is_blocked is True
    assert audit_count(db) == 1


def test_unblock_customer_creates_audit_record(db):
    admin = create_user(db, UserRole.ADMIN)
    customer = create_user(db)

    block_user(db, admin.id, customer.id, "Initial reason")

    result = unblock_user(
        db,
        admin.id,
        customer.id,
        "Issue resolved",
    )

    assert result.is_blocked is False
    assert result.block_reason is None
    assert result.blocked_until is None

    audits = db.scalars(
        select(AuditLog).order_by(AuditLog.action)
    ).all()

    assert len(audits) == 2

    unblock_audit = next(
        audit for audit in audits
        if audit.action == "USER_UNBLOCK"
    )

    assert unblock_audit.actor_user_id == admin.id
    assert unblock_audit.actor_role == "ADMIN"
    assert unblock_audit.entity_id == customer.id
    assert unblock_audit.reason == "Issue resolved"
    assert unblock_audit.before_state["is_blocked"] is True
    assert unblock_audit.after_state["is_blocked"] is False


@pytest.mark.parametrize(
    "role",
    [UserRole.CUSTOMER, UserRole.AGENT],
)
def test_unauthorized_roles_cannot_block_users(db, role):
    actor = create_user(db, role)
    customer = create_user(db)

    with pytest.raises(UserPermissionError):
        block_user(db, actor.id, customer.id, "Test reason")

    assert customer.is_blocked is False
    assert audit_count(db) == 0


def test_inactive_staff_cannot_block_users(db):
    admin = create_user(
        db,
        UserRole.ADMIN,
        is_active=False,
    )
    customer = create_user(db)

    with pytest.raises(UserPermissionError):
        block_user(db, admin.id, customer.id, "Test reason")

    assert audit_count(db) == 0


def test_blocked_staff_cannot_block_users(db):
    admin = create_user(
        db,
        UserRole.ADMIN,
        is_blocked=True,
    )
    customer = create_user(db)

    with pytest.raises(UserPermissionError):
        block_user(db, admin.id, customer.id, "Test reason")

    assert audit_count(db) == 0


def test_nonexistent_actor_is_rejected(db):
    customer = create_user(db)

    with pytest.raises(UserPermissionError):
        block_user(
            db,
            uuid.uuid4(),
            customer.id,
            "Test reason",
        )

    assert audit_count(db) == 0


def test_nonexistent_target_is_rejected(db):
    admin = create_user(db, UserRole.ADMIN)

    with pytest.raises(UserNotFoundError):
        block_user(
            db,
            admin.id,
            uuid.uuid4(),
            "Test reason",
        )

    assert audit_count(db) == 0


def test_already_blocked_customer_cannot_be_blocked_again(db):
    admin = create_user(db, UserRole.ADMIN)
    customer = create_user(db)

    block_user(db, admin.id, customer.id, "First reason")

    with pytest.raises(UserManagementConflictError):
        block_user(db, admin.id, customer.id, "Second reason")

    assert audit_count(db) == 1


def test_unblocked_customer_cannot_be_unblocked(db):
    admin = create_user(db, UserRole.ADMIN)
    customer = create_user(db)

    with pytest.raises(UserManagementConflictError):
        unblock_user(db, admin.id, customer.id, "Test reason")

    assert audit_count(db) == 0


@pytest.mark.parametrize("operation", ["block", "unblock"])
def test_empty_reason_is_rejected(db, operation):
    admin = create_user(db, UserRole.ADMIN)
    customer = create_user(db)

    if operation == "unblock":
        block_user(db, admin.id, customer.id, "Initial reason")

    previous_audit_count = audit_count(db)

    with pytest.raises(ValueError):
        if operation == "block":
            block_user(db, admin.id, customer.id, "   ")
        else:
            unblock_user(db, admin.id, customer.id, "   ")

    assert audit_count(db) == previous_audit_count


# --------------------------------------------------
# API tests
# --------------------------------------------------


def test_block_endpoint_requires_authentication(client, db):
    customer = create_user(db)

    response = client.post(
        f"/api/v1/users/{customer.id}/block",
        json={"reason": "Test reason"},
    )

    assert response.status_code == 401
    assert customer.is_blocked is False


def test_customer_cannot_block_user_through_api(client, db):
    _, token = create_authenticated_user(
        db,
        UserRole.CUSTOMER,
    )
    target = create_user(db)

    response = client.post(
        f"/api/v1/users/{target.id}/block",
        json={"reason": "Test reason"},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 403
    assert target.is_blocked is False
    assert audit_count(db) == 0


def test_admin_can_block_customer_through_api(client, db):
    admin, token = create_authenticated_user(
        db,
        UserRole.ADMIN,
    )
    customer = create_user(db)

    response = client.post(
        f"/api/v1/users/{customer.id}/block",
        json={"reason": "Suspicious activity"},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    assert response.json()["is_blocked"] is True
    assert response.json()["block_reason"] == "Suspicious activity"

    audit = db.scalar(select(AuditLog))

    assert audit is not None
    assert audit.actor_user_id == admin.id
    assert audit.entity_id == customer.id
    assert audit.reason == "Suspicious activity"


def test_support_can_unblock_customer_through_api(client, db):
    admin = create_user(db, UserRole.ADMIN)
    customer = create_user(db)

    block_user(db, admin.id, customer.id, "Initial reason")

    support, token = create_authenticated_user(
        db,
        UserRole.SUPPORT,
    )

    response = client.post(
        f"/api/v1/users/{customer.id}/unblock",
        json={"reason": "Issue resolved"},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    assert response.json()["is_blocked"] is False

    audits = db.scalars(
        select(AuditLog).order_by(AuditLog.action)
    ).all()

    unblock_audit = next(
        audit for audit in audits
        if audit.action == "USER_UNBLOCK"
    )

    assert unblock_audit.actor_user_id == support.id
    assert unblock_audit.reason == "Issue resolved"


def test_invalid_token_is_rejected(client, db):
    customer = create_user(db)

    response = client.post(
        f"/api/v1/users/{customer.id}/block",
        json={"reason": "Test reason"},
        headers={"Authorization": "Bearer invalid-token"},
    )

    assert response.status_code == 401
    assert customer.is_blocked is False


def test_blocked_user_cannot_use_existing_token(client, db):
    admin, admin_token = create_authenticated_user(
        db,
        UserRole.ADMIN,
    )
    customer, customer_token = create_authenticated_user(
        db,
        UserRole.CUSTOMER,
    )

    response = client.post(
        f"/api/v1/users/{customer.id}/block",
        json={"reason": "Test reason"},
        headers={"Authorization": f"Bearer {admin_token}"},
    )

    assert response.status_code == 200

    response = client.post(
        f"/api/v1/users/{admin.id}/block",
        json={"reason": "Another test"},
        headers={"Authorization": f"Bearer {customer_token}"},
    )

    assert response.status_code == 401


def test_block_endpoint_rejects_empty_reason(client, db):
    _, token = create_authenticated_user(
        db,
        UserRole.ADMIN,
    )
    customer = create_user(db)

    response = client.post(
        f"/api/v1/users/{customer.id}/block",
        json={"reason": ""},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 422
    assert customer.is_blocked is False
