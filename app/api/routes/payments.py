
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user, require_roles
from app.database.connection import get_db
from app.integrations.billers.base import (
    BillerProtocolError,
    BillerRejected,
    BillerTimeout,
    BillerUnavailable,
    BillerValidationError,
)
from app.integrations.billers.registry import (
    BillerGateway,
    UnsupportedBiller,
    get_biller_gateway,
)
from app.models.user import UserAccount, UserRole
from app.schemas.payment import (
    BillInquiryRead,
    BillInquiryRequest,
    PaymentCreateRequest,
    PaymentDetailRead,
    PaymentRead,
)
from app.services import payment_service
from app.services.payment_service import (
    IdempotencyConflictError,
    InquiryConsumedError,
    InquiryExpiredError,
    InquiryNotFoundError,
    InvalidInputError,
    ServiceUnavailableError,
    WalletNotFoundError,
)

router = APIRouter(
    prefix="/api/v1",
    tags=["Payments"],
)


@router.post(
    "/bill-inquiries",
    response_model=BillInquiryRead,
    status_code=status.HTTP_201_CREATED,
)
def create_bill_inquiry(
    request: BillInquiryRequest,
    db: Session = Depends(get_db),
    current_user: UserAccount = Depends(
        require_roles(UserRole.CUSTOMER)
    ),
    gateway: BillerGateway = Depends(get_biller_gateway),
):
    try:
        return payment_service.create_bill_inquiry(
            db,
            customer=current_user,
            service_id=request.service_id,
            input_values=request.input_values,
            gateway=gateway,
        )
    except ServiceUnavailableError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except InvalidInputError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except UnsupportedBiller as exc:
        raise HTTPException(status_code=501, detail=str(exc)) from exc
    except BillerTimeout as exc:
        raise HTTPException(status_code=504, detail=str(exc)) from exc
    except (
        BillerUnavailable,
        BillerProtocolError,
    ) as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except (BillerRejected, BillerValidationError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post(
    "/payments",
    response_model=PaymentRead,
)
def create_payment(
    request: PaymentCreateRequest,
    response: Response,
    db: Session = Depends(get_db),
    current_user: UserAccount = Depends(
        require_roles(UserRole.CUSTOMER)
    ),
    gateway: BillerGateway = Depends(get_biller_gateway),
):
    try:
        result = payment_service.create_payment(
            db,
            customer=current_user,
            inquiry_reference=request.inquiry_reference,
            idempotency_key=request.idempotency_key,
            gateway=gateway,
        )
    except IdempotencyConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except InquiryNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except InquiryExpiredError as exc:
        raise HTTPException(status_code=410, detail=str(exc)) from exc
    except InquiryConsumedError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ServiceUnavailableError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except WalletNotFoundError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except UnsupportedBiller as exc:
        raise HTTPException(status_code=501, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    payment_status = result["status"]

    if result["duplicate"]:
        response.status_code = status.HTTP_200_OK
    elif payment_status == "Rejected":
        if result["failure_code"] == "WALLET_UNAVAILABLE":
            response.status_code = status.HTTP_409_CONFLICT
        else:
            response.status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
    elif payment_status == "Unknown":
        response.status_code = status.HTTP_202_ACCEPTED
    else:
        response.status_code = status.HTTP_201_CREATED

    return result


@router.get(
    "/payments/{payment_id}",
    response_model=PaymentDetailRead,
)
def read_payment(
    payment_id: UUID,
    db: Session = Depends(get_db),
    current_user: UserAccount = Depends(get_current_user),
):
    try:
        return payment_service.get_payment_detail(
            db,
            payment_id=payment_id,
            current_user=current_user,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
