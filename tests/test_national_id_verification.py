
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models  # noqa: F401
from app.core.security import create_access_token
from app.database.base import Base
from app.database.connection import get_db
from app.main import app
from app.models.user import UserAccount, VerificationLevel
from app.services.national_id_verification import (
    NationalIdProviderUnavailableError,
    NationalIdRejectedError,
    verify_customer_national_id,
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
        autocommit=False,
        autoflush=False,
        bind=engine,
    )

    session = TestingSession()

    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(engine)
        engine.dispose()


@pytest.fixture
def customer(db):
    user = UserAccount(
        id=uuid.uuid4(),
        full_name="Test Customer",
        phone_number="01012345678",
        email="customer@example.com",
        national_id="12345678901234",
        is_active=True,
        verification_level=VerificationLevel.BASIC,
    )

    db.add(user)
    db.commit()
    db.refresh(user)

    return user


@pytest.fixture
def client(db, monkeypatch):
    monkeypatch.setenv(
        "PAYLINK_JWT_SECRET",
        "test-jwt-secret-that-is-at-least-32-characters-long",
    )

    def override_get_db():
        yield db

    app.dependency_overrides[get_db] = override_get_db

    with TestClient(app) as test_client:
        yield test_client

    app.dependency_overrides.clear()


class AcceptingProvider:
    def verify(self, national_id: str) -> bool:
        return True


class RejectingProvider:
    def verify(self, national_id: str) -> bool:
        return False


class UnavailableProvider:
    def verify(self, national_id: str) -> bool:
        raise NationalIdProviderUnavailableError(
            "Verification provider is unavailable."
        )


def test_successful_verification_upgrades_customer(db, customer):
    result = verify_customer_national_id(
        db=db,
        user_id=customer.id,
        submitted_national_id="12345678901234",
        provider=AcceptingProvider(),
    )

    assert result.verification_level == VerificationLevel.VERIFIED


def test_rejected_verification_keeps_basic_level(db, customer):
    with pytest.raises(NationalIdRejectedError):
        verify_customer_national_id(
            db=db,
            user_id=customer.id,
            submitted_national_id="12345678901234",
            provider=RejectingProvider(),
        )

    db.refresh(customer)

    assert customer.verification_level == VerificationLevel.BASIC


def test_unavailable_provider_keeps_basic_level(db, customer):
    with pytest.raises(NationalIdProviderUnavailableError):
        verify_customer_national_id(
            db=db,
            user_id=customer.id,
            submitted_national_id="12345678901234",
            provider=UnavailableProvider(),
        )

    db.refresh(customer)

    assert customer.verification_level == VerificationLevel.BASIC


def test_unknown_user_is_rejected(db):
    with pytest.raises(NationalIdRejectedError):
        verify_customer_national_id(
            db=db,
            user_id=uuid.uuid4(),
            submitted_national_id="12345678901234",
            provider=AcceptingProvider(),
        )


def test_mismatched_national_id_is_rejected(db, customer):
    with pytest.raises(NationalIdRejectedError):
        verify_customer_national_id(
            db=db,
            user_id=customer.id,
            submitted_national_id="99999999999999",
            provider=AcceptingProvider(),
        )

    db.refresh(customer)

    assert customer.verification_level == VerificationLevel.BASIC


def test_national_id_endpoint_requires_authentication(client):
    response = client.post(
        "/api/v1/auth/verify-national-id",
        json={"national_id": "12345678901234"},
    )

    assert response.status_code == 401


def test_national_id_endpoint_verifies_authenticated_customer(
    client,
    customer,
):
    token = create_access_token(customer.id)

    response = client.post(
        "/api/v1/auth/verify-national-id",
        headers={"Authorization": f"Bearer {token}"},
        json={"national_id": "12345678901234"},
    )

    assert response.status_code == 200
    assert response.json()["user_id"] == str(customer.id)
    assert response.json()["verification_level"] == "VERIFIED"


def test_national_id_endpoint_cannot_verify_another_customer(
    client,
    db,
    customer,
):
    another_customer = UserAccount(
        full_name="Another Customer",
        phone_number="01012345679",
        email="another@example.com",
        national_id="99999999999999",
        is_active=True,
        verification_level=VerificationLevel.BASIC,
    )

    db.add(another_customer)
    db.commit()
    db.refresh(another_customer)

    token = create_access_token(customer.id)

    response = client.post(
        "/api/v1/auth/verify-national-id",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "user_id": str(another_customer.id),
            "national_id": another_customer.national_id,
        },
    )

    assert response.status_code == 400

    db.refresh(customer)
    db.refresh(another_customer)

    assert customer.verification_level == VerificationLevel.BASIC
    assert another_customer.verification_level == VerificationLevel.BASIC
