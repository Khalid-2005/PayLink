import hashlib
from datetime import date
from io import StringIO
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.dependencies import require_roles
from app.database.connection import get_db
from app.models.biller import Biller
from app.models.outbox_event import OutboxEvent
from app.models.user import UserAccount, UserRole
from app.services.reconciliation.csv_parser import SettlementCSVParser
from app.services.reconciliation.reconciliation_service import (
    ReconciliationService,
)

router = APIRouter(
    prefix="/api/v1/reconciliation",
    tags=["Reconciliation"],
)


def _validate_csv(request: Request, raw: bytes) -> str:
    content_type = request.headers.get("content-type", "")

    if "text/csv" not in content_type and "text/plain" not in content_type:
        raise HTTPException(
            status_code=415,
            detail="Upload CSV as text/csv",
        )

    if not raw or len(raw) > 5_000_000:
        raise HTTPException(
            status_code=413,
            detail="CSV file is empty or exceeds 5 MB",
        )

    try:
        content = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise HTTPException(
            status_code=400,
            detail="CSV must be UTF-8 encoded",
        ) from exc

    try:
        rows = SettlementCSVParser().parse(StringIO(content))
        if not rows:
            raise ValueError("Settlement CSV must contain at least one data row")
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        ) from exc

    return content


@router.post("/billers/{biller_id}/settlement-files")
async def upload_settlement_file(
    biller_id: UUID,
    request: Request,
    file_name: str = Query(min_length=1, max_length=255),
    settlement_date: date = Query(),
    db: Session = Depends(get_db),
    actor: UserAccount = Depends(require_roles(UserRole.ADMIN, UserRole.SUPPORT)),
):
    raw = await request.body()
    csv_content = _validate_csv(request, raw)

    try:
        result = ReconciliationService().reconcile(
            db,
            biller_id,
            file_name,
            settlement_date,
            StringIO(csv_content),
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        ) from exc

    return {
        "settlement_file_id": str(result.settlement_file.id),
        "report_id": str(result.report.id),
        "status": result.report.status.value,
        "matched_count": result.report.matched_count,
        "mismatched_count": result.report.mismatched_count,
        "matched_amount": str(result.report.matched_amount),
        "mismatched_amount": str(result.report.mismatched_amount),
        "discrepancies": [
            {
                "id": str(item.id),
                "payment_id": (str(item.payment_id) if item.payment_id else None),
                "biller_reference": item.biller_reference,
                "type": item.discrepancy_type.value,
                "paylink_amount": str(item.paylink_amount),
                "biller_amount": str(item.biller_amount),
                "resolution_status": item.resolution_status.value,
                "notes": item.notes,
            }
            for item in result.discrepancies
        ],
    }


@router.post(
    "/billers/{biller_id}/settlement-files/async",
    status_code=202,
)
async def upload_settlement_file_async(
    biller_id: UUID,
    request: Request,
    file_name: str = Query(min_length=1, max_length=255),
    settlement_date: date = Query(),
    db: Session = Depends(get_db),
    actor: UserAccount = Depends(require_roles(UserRole.ADMIN, UserRole.SUPPORT)),
):
    raw = await request.body()
    csv_content = _validate_csv(request, raw)

    if db.get(Biller, biller_id) is None:
        raise HTTPException(
            status_code=404,
            detail="Biller not found",
        )

    identity = f"{biller_id}:{file_name}:{settlement_date.isoformat()}"

    event_key = "reconciliation:" + hashlib.sha256(identity.encode("utf-8")).hexdigest()

    existing = db.scalar(select(OutboxEvent).where(OutboxEvent.event_key == event_key))

    if existing is not None:
        raise HTTPException(
            status_code=409,
            detail="This settlement file has already been submitted",
        )

    event_id = uuid4()

    event = OutboxEvent(
        id=event_id,
        event_key=event_key,
        event_type="reconciliation.requested",
        aggregate_type="settlement",
        aggregate_id=event_id,
        payload={
            "event_version": 1,
            "event_id": str(event_id),
            "biller_id": str(biller_id),
            "file_name": file_name,
            "settlement_date": settlement_date.isoformat(),
            "csv_content": csv_content,
            "uploaded_by": str(actor.id),
        },
    )

    try:
        db.add(event)
        db.commit()
    except Exception:
        db.rollback()
        raise

    return {
        "event_id": str(event_id),
        "status": "QUEUED",
        "message": "Settlement file queued for reconciliation",
    }
