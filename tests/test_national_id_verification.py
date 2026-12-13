
import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models  # noqa: F401
from app.database.base import Base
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
