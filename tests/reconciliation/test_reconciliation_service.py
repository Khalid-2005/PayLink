
from datetime import date
from decimal import Decimal
from io import StringIO

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.database.base import Base
from app.models.biller import Biller, BillerCategory
from app.models.biller_service import BillerService
from app.models.payment import Payment, PaymentStatus
from app.models.reconciliation_discrepancy import DiscrepancyType
from app.models.user import UserAccount, UserRole, VerificationLevel
from app.models.wallet import Wallet
from app.services.reconciliation.reconciliation_service import (
    ReconciliationService,
)


def _db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    db = Session(engine)

    user = UserAccount(
        full_name="R",
        phone_number="+201000000011",
        email="r@example.com",
        national_id="12345678901236",
        role=UserRole.CUSTOMER,
        verification_level=VerificationLevel.BASIC,
        is_active=True,
        is_blocked=False,
    )

    biller = Biller(
        code="ELECTRO",
        name="ElectroCo",
        category=BillerCategory.ELECTRICITY,
        is_active=True,
    )

    db.add_all([user, biller])
    db.flush()

    wallet = Wallet(user_id=user.id)
    db.add(wallet)
    db.flush()

    service = BillerService(
        biller_id=biller.id,
        code="ELEC",
        name="Electricity",
        min_amount=Decimal("5.00"),
        max_amount=Decimal("10000.00"),
        is_active=True,
    )

    db.add(service)
    db.flush()

    payment = Payment(
        reference="PL-REC-1",
        idempotency_key="IDEM-REC-1",
        wallet_id=wallet.id,
        customer_id=user.id,
        service_id=service.id,
        amount=Decimal("100.00"),
        fee_amount=Decimal("2.50"),
        commission_amount=Decimal("0.00"),
        total_amount=Decimal("102.50"),
        status=PaymentStatus.FAILED,
        biller_reference="BILL-1",
    )

    db.add(payment)
    db.commit()

    return engine, db, biller, payment


def test_reconciliation_flags_failed_payment_present_in_settlement():
    engine, db, biller, payment = _db()

    try:
        csv_data = (
            "biller_reference,amount,status\n"
            "BILL-1,100.00,COMPLETED\n"
        )

        result = ReconciliationService().reconcile(
            db,
            biller.id,
            "settlement.csv",
            date(2026, 12, 16),
            StringIO(csv_data),
        )

        assert result.report.status.value == "COMPLETED"
        assert result.report.mismatched_count == 1
        assert (
            result.discrepancies[0].discrepancy_type
            == DiscrepancyType.STATUS_MISMATCH
        )
        assert result.discrepancies[0].payment_id == payment.id

    finally:
        db.close()
        engine.dispose()


def test_reconciliation_flags_amount_mismatch_and_unknown_biller_payment():
    engine, db, biller, _payment = _db()

    try:
        csv_data = (
            "biller_reference,amount,status\n"
            "BILL-1,90.00,FAILED\n"
            "UNKNOWN-1,20.00,COMPLETED\n"
        )

        result = ReconciliationService().reconcile(
            db,
            biller.id,
            "settlement-2.csv",
            date(2026, 12, 16),
            StringIO(csv_data),
        )

        types = {
            item.discrepancy_type
            for item in result.discrepancies
        }

        assert DiscrepancyType.AMOUNT_MISMATCH in types
        assert DiscrepancyType.MISSING_IN_PAYLINK in types

    finally:
        db.close()
        engine.dispose()


def test_reconciliation_rejects_invalid_csv():
    engine, db, biller, _payment = _db()

    try:
        with pytest.raises(ValueError, match="requires columns"):
            ReconciliationService().reconcile(
                db,
                biller.id,
                "bad.csv",
                date(2026, 12, 16),
                StringIO("ref,total\nx,1\n"),
            )

    finally:
        db.close()
        engine.dispose()
