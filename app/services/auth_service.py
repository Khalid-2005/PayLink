
import hashlib
import hmac
import logging
import os
import secrets
from datetime import datetime, timedelta, timezone
from uuid import UUID

from argon2.exceptions import VerifyMismatchError, VerificationError
from app.core.security import create_access_token

from argon2 import PasswordHasher
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.otp_verification import OtpVerification
from app.models.user import UserAccount, UserRole, VerificationLevel
from app.models.user_credential import UserCredential
from app.schemas.auth import RegisterRequest


logger = logging.getLogger(__name__)

password_hasher = PasswordHasher()

OTP_EXPIRY_MINUTES = 5
OTP_MAX_ATTEMPTS = 5
OTP_RESEND_COOLDOWN_SECONDS = 60
OTP_MAX_RESENDS = 3


class AuthError(Exception):
    """Base exception for authentication service errors."""


class DuplicateAccountError(AuthError):
    """Raised when an account identifier is already registered."""


class InvalidOtpError(AuthError):
    """Raised when an OTP is invalid, expired, or exhausted."""


class OtpResendCooldownError(AuthError):
    """Raised when an OTP resend is requested too soon."""


class OtpResendLimitError(AuthError):
    """Raised when the resend limit has been reached."""


class OtpSender:
    """Interface for sending OTP codes."""

    def send(self, phone_number: str, code: str) -> None:
        raise NotImplementedError


class ConsoleOtpSender(OtpSender):
    """Development-only OTP sender."""

    def send(self, phone_number: str, code: str) -> None:
        logger.warning(
            "DEVELOPMENT OTP for %s: %s",
            phone_number,
            code,
        )


def _get_otp_secret() -> bytes:
    secret = os.getenv("PAYLINK_OTP_SECRET")

    if not secret or len(secret) < 32:
        raise RuntimeError(
            "PAYLINK_OTP_SECRET must be configured with at least 32 characters."
        )

    return secret.encode("utf-8")


def _hash_otp(code: str) -> str:
    return hmac.new(
        _get_otp_secret(),
        code.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def _generate_otp() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def _issue_otp(
    db: Session,
    user: UserAccount,
    sender: OtpSender,
    *,
    is_resend: bool = False,
) -> None:
    code = _generate_otp()
    now = datetime.now(timezone.utc)

    existing = db.scalar(
        select(OtpVerification)
        .where(OtpVerification.user_id == user.id)
        .with_for_update()
    )

    if existing is None:
        verification = OtpVerification(
            user_id=user.id,
            otp_hash=_hash_otp(code),
            expires_at=now + timedelta(minutes=OTP_EXPIRY_MINUTES),
            attempts=0,
            resend_count=0,
            last_sent_at=now,
        )
        db.add(verification)
    else:
        existing.otp_hash = _hash_otp(code)
        existing.expires_at = now + timedelta(minutes=OTP_EXPIRY_MINUTES)
        existing.attempts = 0
        existing.verified_at = None
        existing.last_sent_at = now
        existing.updated_at = now

        if is_resend:
            existing.resend_count += 1

    sender.send(user.phone_number, code)


def register_user(
    db: Session,
    request: RegisterRequest,
    sender: OtpSender | None = None,
) -> UserAccount:
    sender = sender or ConsoleOtpSender()

    normalized_email = request.email.strip().lower()
    normalized_phone = request.phone_number.strip()
    normalized_national_id = request.national_id.strip()

    existing_user = db.scalar(
        select(UserAccount).where(
            (UserAccount.email == normalized_email)
            | (UserAccount.phone_number == normalized_phone)
            | (UserAccount.national_id == normalized_national_id)
        )
    )

    if existing_user is not None:
        raise DuplicateAccountError(
            "An account already exists with one or more supplied identifiers."
        )

    user = UserAccount(
        full_name=request.full_name.strip(),
        email=normalized_email,
        national_id=normalized_national_id,
        phone_number=normalized_phone,
        role=UserRole.CUSTOMER,
        verification_level=VerificationLevel.BASIC,
        is_active=False,
        is_blocked=False,
    )

    try:
        db.add(user)
        db.flush()

        credential = UserCredential(
            user_id=user.id,
            password_hash=password_hasher.hash(
                request.password.get_secret_value()
            ),
        )
        db.add(credential)

        _issue_otp(db, user, sender)

        db.commit()
        db.refresh(user)
        return user

    except IntegrityError as exc:
        db.rollback()
        raise DuplicateAccountError(
            "An account already exists with one or more supplied identifiers."
        ) from exc

    except Exception:
        db.rollback()
        raise


def verify_user_otp(
    db: Session,
    user_id: UUID,
    supplied_code: str,
) -> UserAccount:
    now = datetime.now(timezone.utc)

    try:
        user = db.scalar(
            select(UserAccount)
            .where(UserAccount.id == user_id)
            .with_for_update()
        )

        if user is None:
            raise InvalidOtpError("Invalid or expired verification code.")

        if user.is_active:
            raise InvalidOtpError("This account has already been verified.")

        verification = db.scalar(
            select(OtpVerification)
            .where(OtpVerification.user_id == user_id)
            .with_for_update()
        )

        if verification is None or verification.verified_at is not None:
            raise InvalidOtpError("Invalid or expired verification code.")

        if verification.attempts >= OTP_MAX_ATTEMPTS:
            raise InvalidOtpError("Maximum verification attempts reached.")

        expires_at = verification.expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)

        if expires_at <= now:
            raise InvalidOtpError("Invalid or expired verification code.")

        expected_hash = verification.otp_hash
        supplied_hash = _hash_otp(supplied_code)

        if not hmac.compare_digest(expected_hash, supplied_hash):
            verification.attempts += 1
            db.commit()
            raise InvalidOtpError("Invalid or expired verification code.")

        verification.verified_at = now
        verification.updated_at = now
        user.is_active = True
        user.updated_at = now

        db.commit()
        db.refresh(user)
        return user

    except InvalidOtpError:
        if db.in_transaction():
            db.rollback()
        raise

    except Exception:
        db.rollback()
        raise


def resend_user_otp(
    db: Session,
    user_id: UUID,
    sender: OtpSender | None = None,
) -> None:
    sender = sender or ConsoleOtpSender()

    try:
        user = db.scalar(
            select(UserAccount)
            .where(UserAccount.id == user_id)
            .with_for_update()
        )

        if user is None or user.is_active:
            raise InvalidOtpError(
                "Unable to resend verification code."
            )

        verification = db.scalar(
            select(OtpVerification)
            .where(OtpVerification.user_id == user_id)
            .with_for_update()
        )

        if verification is None or verification.verified_at is not None:
            raise InvalidOtpError(
                "Unable to resend verification code."
            )

        if verification.resend_count >= OTP_MAX_RESENDS:
            raise OtpResendLimitError(
                "Maximum OTP resend limit reached."
            )

        last_sent_at = verification.last_sent_at
        if last_sent_at.tzinfo is None:
            last_sent_at = last_sent_at.replace(tzinfo=timezone.utc)

        now = datetime.now(timezone.utc)
        elapsed = (now - last_sent_at).total_seconds()

        if elapsed < OTP_RESEND_COOLDOWN_SECONDS:
            remaining = OTP_RESEND_COOLDOWN_SECONDS - int(elapsed)
            raise OtpResendCooldownError(
                f"Please wait {remaining} seconds before requesting another code."
            )

        _issue_otp(db, user, sender, is_resend=True)
        db.commit()

    except AuthError:
        db.rollback()
        raise

    except Exception:
        db.rollback()
        raise

class InvalidCredentialsError(AuthError):
    """Raised when login credentials are invalid."""


def login_user(
    db: Session,
    phone_number: str,
    password: str,
) -> str:
    normalized_phone = phone_number.strip()

    user = db.scalar(
        select(UserAccount).where(
            UserAccount.phone_number == normalized_phone
        )
    )

    if user is None:
        raise InvalidCredentialsError("Invalid phone number or password.")

    credential = db.scalar(
        select(UserCredential).where(
            UserCredential.user_id == user.id
        )
    )

    if credential is None:
        raise InvalidCredentialsError("Invalid phone number or password.")

    try:
        password_hasher.verify(
            credential.password_hash,
            password,
        )
    except (VerifyMismatchError, VerificationError):
        raise InvalidCredentialsError(
            "Invalid phone number or password."
        )

    if not user.is_active:
        raise InvalidCredentialsError(
            "Please verify your phone number before logging in."
        )

    if user.is_blocked:
        raise InvalidCredentialsError(
            "This account is blocked."
        )

    return create_access_token(user.id)
