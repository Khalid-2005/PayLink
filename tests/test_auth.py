from uuid import UUID
from datetime import datetime, timedelta, timezone

import pytest
from argon2 import PasswordHasher
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models
from app.database.base import Base
from app.database.connection import get_db
from app.main import app
from app.models.otp_verification import OtpVerification
from app.models.user import UserAccount
from app.models.user_credential import UserCredential
from app.schemas.auth import RegisterRequest
from app.services.auth_service import (
    DuplicateAccountError,
    InvalidOtpError,
    OtpResendCooldownError,
    OtpResendLimitError,
    register_user,
    resend_user_otp,
    verify_user_otp,
)


class FakeOtpSender:
    def __init__(self):
        self.sent_codes = []

    def send(self, phone_number: str, code: str):
        self.sent_codes.append((phone_number, code))


@pytest.fixture
def db(monkeypatch):
    monkeypatch.setenv(
        "PAYLINK_OTP_SECRET",
        "test-secret-that-is-at-least-32-characters-long",
    )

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
def sender():
    return FakeOtpSender()


@pytest.fixture
def registration_request():
    return RegisterRequest(
        full_name="Test Customer",
        email="customer@example.com",
        national_id="12345678901234",
        phone_number="+201000000001",
        password="StrongTestPassword123",
    )


@pytest.fixture
def client(db, sender, monkeypatch):
    from app.services import auth_service

    monkeypatch.setattr(
        auth_service,
        "ConsoleOtpSender",
        lambda: sender,
    )

    app.dependency_overrides[get_db] = lambda: db

    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()

def test_register_creates_inactive_customer(
    db,
    sender,
    registration_request,
):
    user = register_user(db, registration_request, sender)

    assert user.id is not None
    assert user.full_name == "Test Customer"
    assert user.email == "customer@example.com"
    assert user.is_active is False
    assert user.verification_level.value == "BASIC"

    credential = db.scalar(
        select(UserCredential).where(
            UserCredential.user_id == user.id
        )
    )

    assert credential is not None
    assert credential.password_hash != "StrongTestPassword123"
    assert PasswordHasher().verify(
        credential.password_hash,
        "StrongTestPassword123",
    )

    verification = db.scalar(
        select(OtpVerification).where(
            OtpVerification.user_id == user.id
        )
    )

    assert verification is not None
    assert verification.attempts == 0
    assert verification.resend_count == 0
    assert verification.verified_at is None
    assert verification.last_sent_at is not None
    assert len(sender.sent_codes) == 1


def test_register_rejects_duplicate_email(
    db,
    sender,
    registration_request,
):
    register_user(db, registration_request, sender)

    duplicate = RegisterRequest(
        full_name="Another Customer",
        email="customer@example.com",
        national_id="98765432109876",
        phone_number="+201000000002",
        password="AnotherStrongPassword123",
    )

    with pytest.raises(DuplicateAccountError):
        register_user(db, duplicate, sender)


def test_verify_otp_activates_account(
    db,
    sender,
    registration_request,
):
    user = register_user(db, registration_request, sender)
    code = sender.sent_codes[-1][1]

    verified_user = verify_user_otp(db, user.id, code)

    assert verified_user.is_active is True

    verification = db.scalar(
        select(OtpVerification).where(
            OtpVerification.user_id == user.id
        )
    )

    assert verification.verified_at is not None


def test_wrong_otp_increments_attempts(
    db,
    sender,
    registration_request,
):
    user = register_user(db, registration_request, sender)

    with pytest.raises(InvalidOtpError):
        verify_user_otp(db, user.id, "000000")

    verification = db.scalar(
        select(OtpVerification).where(
            OtpVerification.user_id == user.id
        )
    )

    assert verification.attempts == 1
    assert user.is_active is False


def test_fifth_wrong_attempt_blocks_verification(
    db,
    sender,
    registration_request,
):
    user = register_user(db, registration_request, sender)

    for _ in range(5):
        with pytest.raises(InvalidOtpError):
            verify_user_otp(db, user.id, "000000")

    verification = db.scalar(
        select(OtpVerification).where(
            OtpVerification.user_id == user.id
        )
    )

    assert verification.attempts == 5

    with pytest.raises(InvalidOtpError):
        verify_user_otp(
            db,
            user.id,
            sender.sent_codes[-1][1],
        )


def test_expired_otp_is_rejected(
    db,
    sender,
    registration_request,
):
    user = register_user(db, registration_request, sender)

    verification = db.scalar(
        select(OtpVerification).where(
            OtpVerification.user_id == user.id
        )
    )

    verification.expires_at = (
        datetime.now(timezone.utc) - timedelta(minutes=1)
    )
    db.commit()

    with pytest.raises(InvalidOtpError):
        verify_user_otp(
            db,
            user.id,
            sender.sent_codes[-1][1],
        )

    assert user.is_active is False


def test_resend_replaces_previous_otp(
    db,
    sender,
    registration_request,
):
    user = register_user(db, registration_request, sender)
    old_code = sender.sent_codes[-1][1]

    make_resend_available(db, user.id)
    resend_user_otp(db, user.id, sender)

    new_code = sender.sent_codes[-1][1]

    assert len(sender.sent_codes) == 2
    assert old_code != new_code

    verification = db.scalar(
        select(OtpVerification).where(
            OtpVerification.user_id == user.id
        )
    )

    assert verification.resend_count == 1
    assert verification.attempts == 0

    with pytest.raises(InvalidOtpError):
        verify_user_otp(db, user.id, old_code)

    verified_user = verify_user_otp(db, user.id, new_code)

    assert verified_user.is_active is True


def test_verified_otp_cannot_be_reused(
    db,
    sender,
    registration_request,
):
    user = register_user(db, registration_request, sender)
    code = sender.sent_codes[-1][1]

    verify_user_otp(db, user.id, code)

    with pytest.raises(InvalidOtpError):
        verify_user_otp(db, user.id, code)

def make_resend_available(db, user_id):
    user_id = UUID(str(user_id))

    verification = db.scalar(
        select(OtpVerification).where(
            OtpVerification.user_id == user_id
        )
    )

    verification.last_sent_at = (
        datetime.now(timezone.utc) - timedelta(seconds=61)
    )
    db.commit()

def test_resend_cooldown_is_enforced(
    db,
    sender,
    registration_request,
):
    user = register_user(db, registration_request, sender)

    with pytest.raises(OtpResendCooldownError):
        resend_user_otp(db, user.id, sender)

    assert len(sender.sent_codes) == 1


def test_resend_limit_is_three(
    db,
    sender,
    registration_request,
):
    user = register_user(db, registration_request, sender)

    for expected_count in range(1, 4):
        make_resend_available(db, user.id)
        resend_user_otp(db, user.id, sender)

        verification = db.scalar(
            select(OtpVerification).where(
                OtpVerification.user_id == user.id
            )
        )

        assert verification.resend_count == expected_count

    make_resend_available(db, user.id)

    with pytest.raises(OtpResendLimitError):
        resend_user_otp(db, user.id, sender)

    assert len(sender.sent_codes) == 4


def test_http_register_and_verify(client, sender):
    response = client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "HTTP Customer",
            "email": "http@example.com",
            "national_id": "11111111111111",
            "phone_number": "+201000000010",
            "password": "StrongTestPassword123",
        },
    )

    assert response.status_code == 201

    user_id = response.json()["user_id"]

    assert len(sender.sent_codes) == 1

    code = sender.sent_codes[-1][1]

    verify_response = client.post(
        "/api/v1/auth/verify-otp",
        json={
            "user_id": user_id,
            "otp": code,
        },
    )

    assert verify_response.status_code == 200
    assert verify_response.json()["is_active"] is True


def test_http_resend_requires_only_user_id(client, sender, db):
    register_response = client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Resend Customer",
            "email": "resend@example.com",
            "national_id": "22222222222222",
            "phone_number": "+201000000011",
            "password": "StrongTestPassword123",
        },
    )

    assert register_response.status_code == 201

    user_id = register_response.json()["user_id"]

    # No OTP field is required for this endpoint.
    response = client.post(
        "/api/v1/auth/resend-otp",
        json={"user_id": user_id},
    )

    assert response.status_code == 429

    make_resend_available(db, user_id)

    response = client.post(
        "/api/v1/auth/resend-otp",
        json={"user_id": user_id},
    )

    assert response.status_code == 200
    assert len(sender.sent_codes) == 2


def test_http_resend_limit_returns_429(client, sender, db):
    register_response = client.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Limit Customer",
            "email": "limit@example.com",
            "national_id": "33333333333333",
            "phone_number": "+201000000012",
            "password": "StrongTestPassword123",
        },
    )

    assert register_response.status_code == 201

    user_id = register_response.json()["user_id"]

    for _ in range(3):
        make_resend_available(db, user_id)

        response = client.post(
            "/api/v1/auth/resend-otp",
            json={"user_id": user_id},
        )

        assert response.status_code == 200

    make_resend_available(db, user_id)

    response = client.post(
        "/api/v1/auth/resend-otp",
        json={"user_id": user_id},
    )

    assert response.status_code == 429
    assert len(sender.sent_codes) == 4
