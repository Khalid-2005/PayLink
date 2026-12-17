from datetime import date
from io import StringIO
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from app.api.dependencies import require_roles
from app.database.connection import get_db
from app.models.user import UserAccount, UserRole
from app.services.reconciliation.reconciliation_service import ReconciliationService

router = APIRouter(prefix="/api/v1/reconciliation", tags=["Reconciliation"])


@router.post("/billers/{biller_id}/settlement-files")
async def upload_settlement_file(
    biller_id: UUID,
    request: Request,
    file_name: str = Query(min_length=1, max_length=255),
    settlement_date: date = Query(),
    db: Session = Depends(get_db),
    actor: UserAccount = Depends(require_roles(UserRole.ADMIN, UserRole.SUPPORT)),
):
    content_type = request.headers.get("content-type", "")
    if "text/csv" not in content_type and "text/plain" not in content_type:
        raise HTTPException(status_code=415, detail="Upload CSV as text/csv")
    raw = await request.body()
    if not raw or len(raw) > 5_000_000:
        raise HTTPException(status_code=413, detail="CSV file is empty or exceeds 5 MB")
    try:
        result = ReconciliationService().reconcile(
            db,
            biller_id,
            file_name,
            settlement_date,
            StringIO(raw.decode("utf-8-sig")),
        )
    except UnicodeDecodeError as exc:
        raise HTTPException(
            status_code=400, detail="CSV must be UTF-8 encoded"
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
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
                "payment_id": str(item.payment_id) if item.payment_id else None,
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
