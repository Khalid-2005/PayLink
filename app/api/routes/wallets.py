
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.database.connection import get_db
from app.models.user import UserAccount, UserRole
from app.models.wallet import Wallet
from app.schemas.wallet import (
    CardTopUpRead,
    CardTopUpRequest,
    LedgerHistoryRead,
    WalletBalanceRead,
    WalletCreateRequest,
    WalletHoldCreateRequest,
    WalletHoldOperationRead,
    WalletRead,
)
from app.services.wallet_service import (
    HoldConflictError,
    IdempotencyConflictError,
    PaymentFailedError,
    WalletUnavailableError,
    capture_wallet_hold,
    create_card_top_up,
    create_wallet_for_user,
    create_wallet_hold,
    get_wallet_balance,
    get_wallet_transactions,
    release_wallet_hold,
)


router = APIRouter(
    prefix="/api/v1/wallets",
    tags=["Wallets"],
)


STAFF_WALLET_ROLES = {
    UserRole.ADMIN,
    UserRole.SUPPORT,
}


def _get_accessible_wallet(
    db: Session,
    wallet_id: UUID,
    current_user: UserAccount,
) -> Wallet:
    wallet = db.scalar(
        select(Wallet).where(Wallet.id == wallet_id)
    )

    if wallet is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Wallet not found.",
        )

    is_staff = current_user.role in STAFF_WALLET_ROLES
    is_owner = wallet.user_id == current_user.id

    if not is_staff and not is_owner:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have permission to access this wallet.",
        )

    return wallet


@router.post(
    "",
    response_model=WalletRead,
    status_code=status.HTTP_201_CREATED,
)
def create_wallet(
    request: WalletCreateRequest,
    db: Session = Depends(get_db),
    current_user: UserAccount = Depends(get_current_user),
):
    if current_user.role == UserRole.CUSTOMER:
        if request.user_id is not None and request.user_id != current_user.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You can only create a wallet for yourself.",
            )

        target_user_id = current_user.id

    elif current_user.role in STAFF_WALLET_ROLES:
        if request.user_id is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Staff must provide a customer user_id.",
            )

        target_user_id = request.user_id

        target_user = db.scalar(
            select(UserAccount).where(UserAccount.id == target_user_id)
        )

        if target_user is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="User not found.",
            )

        if target_user.role != UserRole.CUSTOMER:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Wallets can only be created for customers.",
            )

    else:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have permission to create wallets.",
        )

    try:
        return create_wallet_for_user(db, target_user_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except WalletUnavailableError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get(
    "/{wallet_id}/balance",
    response_model=WalletBalanceRead,
)
def read_wallet_balance(
    wallet_id: UUID,
    db: Session = Depends(get_db),
    current_user: UserAccount = Depends(get_current_user),
):
    _get_accessible_wallet(db, wallet_id, current_user)

    try:
        return get_wallet_balance(db, wallet_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get(
    "/{wallet_id}/transactions",
    response_model=LedgerHistoryRead,
)
def read_wallet_transactions(
    wallet_id: UUID,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: UserAccount = Depends(get_current_user),
):
    _get_accessible_wallet(db, wallet_id, current_user)

    try:
        return get_wallet_transactions(
            db=db,
            wallet_id=wallet_id,
            page=page,
            page_size=page_size,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post(
    "/{wallet_id}/topups",
    response_model=CardTopUpRead,
    status_code=status.HTTP_201_CREATED,
)
def card_top_up(
    wallet_id: UUID,
    request: CardTopUpRequest,
    db: Session = Depends(get_db),
    current_user: UserAccount = Depends(get_current_user),
):
    _get_accessible_wallet(db, wallet_id, current_user)

    try:
        return create_card_top_up(
            db=db,
            wallet_id=wallet_id,
            amount=request.amount,
            idempotency_key=request.idempotency_key,
            actor_user_id=current_user.id,
            actor_role=current_user.role.value,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except IdempotencyConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except WalletUnavailableError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except PaymentFailedError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post(
    "/{wallet_id}/holds",
    response_model=WalletHoldOperationRead,
    status_code=status.HTTP_201_CREATED,
)
def create_hold(
    wallet_id: UUID,
    request: WalletHoldCreateRequest,
    db: Session = Depends(get_db),
    current_user: UserAccount = Depends(get_current_user),
):
    _get_accessible_wallet(db, wallet_id, current_user)

    try:
        return create_wallet_hold(
            db=db,
            wallet_id=wallet_id,
            payment_id=request.payment_id,
            actor_user_id=current_user.id,
            actor_role=current_user.role.value,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (HoldConflictError, IdempotencyConflictError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except WalletUnavailableError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post(
    "/{wallet_id}/holds/{hold_id}/capture",
    response_model=WalletHoldOperationRead,
)
def capture_hold(
    wallet_id: UUID,
    hold_id: UUID,
    db: Session = Depends(get_db),
    current_user: UserAccount = Depends(get_current_user),
):
    _get_accessible_wallet(db, wallet_id, current_user)

    try:
        return capture_wallet_hold(
            db=db,
            wallet_id=wallet_id,
            hold_id=hold_id,
            actor_user_id=current_user.id,
            actor_role=current_user.role.value,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except HoldConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post(
    "/{wallet_id}/holds/{hold_id}/release",
    response_model=WalletHoldOperationRead,
)
def release_hold(
    wallet_id: UUID,
    hold_id: UUID,
    db: Session = Depends(get_db),
    current_user: UserAccount = Depends(get_current_user),
):
    _get_accessible_wallet(db, wallet_id, current_user)

    try:
        return release_wallet_hold(
            db=db,
            wallet_id=wallet_id,
            hold_id=hold_id,
            actor_user_id=current_user.id,
            actor_role=current_user.role.value,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except HoldConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
