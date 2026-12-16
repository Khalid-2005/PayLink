from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import TextIO

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.biller_service import BillerService
from app.models.payment import Payment
from app.models.reconciliation_discrepancy import (
    DiscrepancyType,
    ReconciliationDiscrepancy,
    ResolutionStatus,
)
from app.models.reconciliation_report import (
    ReconciliationReport,
    ReconciliationReportStatus,
)
from app.models.settlement_file import SettlementFile, SettlementFileStatus
from app.services.reconciliation.csv_parser import SettlementCSVParser, SettlementRow


@dataclass(frozen=True, slots=True)
class ReconciliationResult:
    settlement_file: SettlementFile
    report: ReconciliationReport
    discrepancies: list[ReconciliationDiscrepancy]


class ReconciliationService:
    """Compare a biller's settlement CSV with PayLink's records.

    CSV contract: biller_reference,amount,status. Amounts are EGP decimals.
    """

    def __init__(self, parser: SettlementCSVParser | None = None) -> None:
        self.parser = parser or SettlementCSVParser()

    @staticmethod
    def _normalize_status(value: str) -> str:
        normalized = value.strip().upper()
        aliases = {"SUCCESS": "COMPLETED", "PAID": "COMPLETED", "FAILED": "FAILED"}
        return aliases.get(normalized, normalized)

    def reconcile(
        self,
        db: Session,
        biller_id,
        file_name: str,
        settlement_date: date,
        source: TextIO,
    ) -> ReconciliationResult:
        rows = self.parser.parse(source)
        if not rows:
            raise ValueError("Settlement CSV must contain at least one data row")

        existing_file = db.scalar(
            select(SettlementFile).where(
                SettlementFile.biller_id == biller_id,
                SettlementFile.file_name == file_name,
                SettlementFile.settlement_date == settlement_date,
            )
        )
        if existing_file is not None:
            raise ValueError("This settlement file has already been processed")

        settlement_file = SettlementFile(
            biller_id=biller_id,
            file_name=file_name,
            settlement_date=settlement_date,
            total_records=len(rows),
            total_amount=sum((row.amount for row in rows), Decimal("0.00")),
            status=SettlementFileStatus.PARSED,
        )
        db.add(settlement_file)
        db.flush()

        payments = db.scalars(
            select(Payment)
            .join(BillerService, Payment.service_id == BillerService.id)
            .where(BillerService.biller_id == biller_id)
        ).all()
        by_reference = {p.biller_reference: p for p in payments if p.biller_reference}
        settlement_by_reference: dict[str, SettlementRow] = {}
        duplicates: list[SettlementRow] = []
        for row in rows:
            if row.biller_reference in settlement_by_reference:
                duplicates.append(row)
            else:
                settlement_by_reference[row.biller_reference] = row

        matched_count = 0
        matched_amount = Decimal("0.00")
        mismatched_amount = Decimal("0.00")
        mismatch_amounts: dict[str, Decimal] = {}
        discrepancies: list[ReconciliationDiscrepancy] = []
        seen_payment_refs: set[str] = set()

        def add_discrepancy(payment, row, kind, note):
            pay_amount = payment.amount if payment else Decimal("0.00")
            bill_amount = row.amount if row else Decimal("0.00")
            key = row.biller_reference if row else payment.biller_reference
            mismatch_amounts[key] = max(pay_amount, bill_amount)
            discrepancy = ReconciliationDiscrepancy(
                report_id=report.id,
                payment_id=payment.id if payment else None,
                biller_reference=(
                    row.biller_reference if row else payment.biller_reference
                ),
                discrepancy_type=kind,
                paylink_amount=pay_amount,
                biller_amount=bill_amount,
                resolution_status=ResolutionStatus.OPEN,
                notes=note,
            )
            db.add(discrepancy)
            discrepancies.append(discrepancy)

        report = ReconciliationReport(
            settlement_file_id=settlement_file.id,
            biller_id=biller_id,
            matched_count=0,
            mismatched_count=0,
            matched_amount=Decimal("0.00"),
            mismatched_amount=Decimal("0.00"),
            status=ReconciliationReportStatus.RUNNING,
        )
        db.add(report)
        db.flush()

        for reference, row in settlement_by_reference.items():
            payment = by_reference.get(reference)
            if payment is None:
                add_discrepancy(
                    None,
                    row,
                    DiscrepancyType.MISSING_IN_PAYLINK,
                    "Settlement row has no matching PayLink payment",
                )
                continue
            seen_payment_refs.add(reference)
            amount_matches = payment.amount == row.amount
            status_matches = self._normalize_status(
                payment.status.value
            ) == self._normalize_status(row.status)
            if not amount_matches:
                add_discrepancy(
                    payment,
                    row,
                    DiscrepancyType.AMOUNT_MISMATCH,
                    "Settlement amount differs from PayLink payment amount",
                )
            if not status_matches:
                add_discrepancy(
                    payment,
                    row,
                    DiscrepancyType.STATUS_MISMATCH,
                    "Settlement status differs from PayLink payment status",
                )
            if amount_matches and status_matches:
                matched_count += 1
                matched_amount += payment.amount

        for payment in payments:
            if (
                payment.biller_reference
                and payment.biller_reference not in seen_payment_refs
            ):
                add_discrepancy(
                    payment,
                    None,
                    DiscrepancyType.MISSING_IN_BILLER,
                    "PayLink payment is absent from the settlement file",
                )

        for row in duplicates:
            add_discrepancy(
                None,
                row,
                DiscrepancyType.DUPLICATE,
                "Duplicate biller reference in settlement file",
            )

        mismatched_amount = sum(mismatch_amounts.values(), Decimal("0.00"))
        report.matched_count = matched_count
        report.mismatched_count = len(discrepancies)
        report.matched_amount = matched_amount
        report.mismatched_amount = mismatched_amount
        report.status = ReconciliationReportStatus.COMPLETED
        settlement_file.status = SettlementFileStatus.RECONCILED
        db.commit()
        db.refresh(report)
        db.refresh(settlement_file)
        return ReconciliationResult(settlement_file, report, discrepancies)
