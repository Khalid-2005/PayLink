
from datetime import date, datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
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
from app.models.payment import PaymentStatus
from app.models.user import UserAccount, UserRole
from app.schemas.payment import (
    BillInquiryRead,
    BillInquiryRequest,
    PaymentCreateRequest,
    PaymentDetailRead,
    PaymentRead,
    PaymentSearchResponse,
)
from app.services import payment_service
from app.services.commission_service import CommissionConfigurationError
from app.services.fee_service import FeeConfigurationError
from app.services.payment_service import (
    IdempotencyConflictError,
    InquiryConsumedError,
    InquiryExpiredError,
    InquiryNotFoundError,
    InvalidInputError,
    PaymentAuthorizationError,
    ServiceUnavailableError,
    TargetCustomerNotFoundError,
    TargetCustomerRequiredError,
    TargetCustomerUnavailableError,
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
    responses={
        409: {
            "description": (
                "Service unavailable or fee rules/tiers are missing or "
                "misconfigured (FeeConfigurationError)."
            ),
        },
    },
)
def create_bill_inquiry(
    request: BillInquiryRequest,
    db: Session = Depends(get_db),
    current_user: UserAccount = Depends(
        require_roles(UserRole.CUSTOMER, UserRole.AGENT)
    ),
    gateway: BillerGateway = Depends(get_biller_gateway),
):
    """Create a bill inquiry and snapshot the applicable service fee.

    Maps ``FeeConfigurationError`` and ``ServiceUnavailableError`` to HTTP 409
    when no valid fee rule covers the service or the service/biller is inactive.
    """
    try:
        return payment_service.create_bill_inquiry(
            db,
            customer=current_user,
            service_id=request.service_id,
            input_values=request.input_values,
            gateway=gateway,
            target_customer_id=request.customer_id,
        )
    except PaymentAuthorizationError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (
        TargetCustomerNotFoundError,
        TargetCustomerUnavailableError,
    ) as exc:
        status_code = (
            404
            if isinstance(exc, TargetCustomerNotFoundError)
            else 403
        )
        raise HTTPException(
            status_code=status_code,
            detail=str(exc),
        ) from exc
    except TargetCustomerRequiredError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except FeeConfigurationError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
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
    responses={
        409: {
            "description": (
                "Idempotency conflict, consumed inquiry, unavailable wallet or "
                "service, or missing/invalid commission configuration "
                "(CommissionConfigurationError)."
            ),
        },
    },
)
def create_payment(
    request: PaymentCreateRequest,
    http_request: Request,
    response: Response,
    db: Session = Depends(get_db),
    current_user: UserAccount = Depends(
        require_roles(UserRole.CUSTOMER, UserRole.AGENT)
    ),
    gateway: BillerGateway = Depends(get_biller_gateway),
):
    """Execute or replay an idempotent bill payment.

    Maps ``CommissionConfigurationError`` to HTTP 409 when an agent-assisted
    payment completes with a positive fee but no active commission rule covers
    the completion date.
    """
    try:
        result = payment_service.create_payment(
            db,
            customer=current_user,
            inquiry_reference=request.inquiry_reference,
            idempotency_key=request.idempotency_key,
            gateway=gateway,
            target_customer_id=request.customer_id,
            ip_address=(
                http_request.client.host if http_request.client else None
            ),
        )
    except PaymentAuthorizationError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (
        TargetCustomerNotFoundError,
        TargetCustomerUnavailableError,
    ) as exc:
        status_code = (
            404
            if isinstance(exc, TargetCustomerNotFoundError)
            else 403
        )
        raise HTTPException(
            status_code=status_code,
            detail=str(exc),
        ) from exc
    except TargetCustomerRequiredError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except InvalidInputError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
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
    except CommissionConfigurationError as exc:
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
    "/payments",
    response_model=PaymentSearchResponse,
)
def search_payments(
    http_request: Request,
    reference: str | None = Query(default=None),
    biller_reference: str | None = Query(default=None),
    customer_id: UUID | None = Query(default=None),
    payment_status: PaymentStatus | None = Query(default=None, alias="status"),
    date_from: date | datetime | None = Query(default=None),
    date_to: date | datetime | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: UserAccount = Depends(get_current_user),
):
    try:
        return payment_service.search_payments(
            db,
            current_user=current_user,
            reference=reference,
            biller_reference=biller_reference,
            customer_id=customer_id,
            status=payment_status,
            date_from=date_from,
            date_to=date_to,
            page=page,
            page_size=page_size,
        )
    except PermissionError as exc:
        payment_service.record_unauthorized_payment_access(
            db,
            actor=current_user,
            action="PAYMENT_SEARCH_UNAUTHORIZED",
            reason=str(exc),
            ip_address=(
                http_request.client.host if http_request.client else None
            ),
            details={
                "reference": reference,
                "biller_reference": biller_reference,
                "customer_id": str(customer_id) if customer_id else None,
                "status": payment_status.value if payment_status else None,
            },
        )
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get(
    "/payments/{payment_id}",
    response_model=PaymentDetailRead,
)
def read_payment(
    payment_id: UUID,
    http_request: Request,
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
        payment_service.record_unauthorized_payment_access(
            db,
            actor=current_user,
            action="PAYMENT_DETAIL_UNAUTHORIZED",
            entity_id=payment_id,
            reason=str(exc),
            ip_address=(
                http_request.client.host if http_request.client else None
            ),
        )
        raise HTTPException(status_code=403, detail=str(exc)) from exc
