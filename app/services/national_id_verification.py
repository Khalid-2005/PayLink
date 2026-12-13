
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.user import UserAccount, VerificationLevel


class NationalIdVerificationError(Exception):
    pass


class NationalIdRejectedError(NationalIdVerificationError):
    pass


class NationalIdProviderUnavailableError(NationalIdVerificationError):
    pass


class NationalIdVerificationProvider:
    def verify(self, national_id: str) -> bool:
        raise NotImplementedError


class MockNationalIdVerificationProvider(NationalIdVerificationProvider):
    """
    Development-only mock provider.

    This does not perform real government identity verification.
    The service separately checks that the submitted ID matches
    the ID registered to the authenticated account.
    """

    def verify(self, national_id: str) -> bool:
        return bool(national_id.strip())


def verify_customer_national_id(
    db: Session,
    user_id: UUID,
    submitted_national_id: str,
    provider: NationalIdVerificationProvider | None = None,
) -> UserAccount:
    provider = provider or MockNationalIdVerificationProvider()

    try:
        user = db.scalar(
            select(UserAccount)
            .where(UserAccount.id == user_id)
            .with_for_update()
        )

        if user is None:
            raise NationalIdRejectedError("User account was not found.")

        if user.verification_level == VerificationLevel.VERIFIED:
            raise NationalIdRejectedError("User is already verified.")

        normalized_submitted_id = submitted_national_id.strip()
        normalized_registered_id = user.national_id.strip()

        if normalized_submitted_id != normalized_registered_id:
            raise NationalIdRejectedError(
                "The submitted National ID does not match "
                "the ID registered to this account."
            )

        accepted = provider.verify(normalized_submitted_id)

        if not accepted:
            raise NationalIdRejectedError(
                "The National ID verification provider rejected the request."
            )

        user.verification_level = VerificationLevel.VERIFIED
        db.commit()
        db.refresh(user)

        return user

    except Exception:
        db.rollback()
        raise
