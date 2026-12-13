
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.database.connection import get_db
from app.models.user import UserAccount
from app.schemas.auth import (
    LoginRequest,
    LoginResponse,
    NationalIdVerificationRequest,
    NationalIdVerificationResponse,
    RegisterRequest,
    RegisterResponse,
    ResendOtpRequest,
    VerifyOtpRequest,
    VerifyOtpResponse,
)
from app.services.auth_service import (
    AuthError,
    DuplicateAccountError,
    InvalidCredentialsError,
    InvalidOtpError,
    OtpResendCooldownError,
    OtpResendLimitError,
    login_user,
    register_user,
    resend_user_otp,
    verify_user_otp,
)
from app.services.national_id_verification import (
    NationalIdProviderUnavailableError,
    NationalIdRejectedError,
    verify_customer_national_id,
)

router = APIRouter(
    prefix="/api/v1/auth",
    tags=["Authentication"],
)


@router.post(
    "/register",
    response_model=RegisterResponse,
    status_code=status.HTTP_201_CREATED,
)
def register(
    request: RegisterRequest,
    db: Session = Depends(get_db),
):
    try:
        user = register_user(db, request)

        return RegisterResponse(
            user_id=user.id,
            message="Registration successful. Please verify your OTP.",
        )

    except DuplicateAccountError as exc:
        raise HTTPException(
            status_code=409,
            detail=str(exc),
        ) from exc

    except AuthError as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        ) from exc


@router.post(
    "/verify-otp",
    response_model=VerifyOtpResponse,
)
def verify_otp(
    request: VerifyOtpRequest,
    db: Session = Depends(get_db),
):
    try:
        user = verify_user_otp(
            db,
            request.user_id,
            request.otp,
        )

        return VerifyOtpResponse(
            user_id=user.id,
            message="Phone number verified successfully.",
            is_active=user.is_active,
        )

    except InvalidOtpError as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        ) from exc

    except AuthError as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        ) from exc


@router.post("/resend-otp")
def resend_otp(
    request: ResendOtpRequest,
    db: Session = Depends(get_db),
):
    try:
        resend_user_otp(db, request.user_id)

        return {"message": "A new OTP has been sent."}

    except OtpResendCooldownError as exc:
        raise HTTPException(
            status_code=429,
            detail=str(exc),
        ) from exc

    except OtpResendLimitError as exc:
        raise HTTPException(
            status_code=429,
            detail=str(exc),
        ) from exc

    except AuthError as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        ) from exc


@router.post(
    "/verify-national-id",
    response_model=NationalIdVerificationResponse,
)
def verify_national_id(
    request: NationalIdVerificationRequest,
    current_user: UserAccount = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        user = verify_customer_national_id(
            db=db,
            user_id=current_user.id,
            submitted_national_id=request.national_id,
        )

        return NationalIdVerificationResponse(
            user_id=user.id,
            verification_level=user.verification_level.value,
            message="National ID verified successfully.",
        )

    except NationalIdProviderUnavailableError as exc:
        raise HTTPException(
            status_code=503,
            detail=str(exc),
        ) from exc

    except NationalIdRejectedError as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        ) from exc


@router.post(
    "/login",
    response_model=LoginResponse,
)
def login(
    request: LoginRequest,
    db: Session = Depends(get_db),
):
    try:
        access_token = login_user(
            db=db,
            phone_number=request.phone_number,
            password=request.password.get_secret_value(),
        )

        return LoginResponse(
            access_token=access_token,
            token_type="bearer",
        )

    except InvalidCredentialsError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
