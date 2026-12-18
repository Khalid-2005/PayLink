import hashlib
import hmac
import json
import uuid
from decimal import Decimal

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models
from app.database.base import Base
from app.database.connection import get_db
from app.models.biller import Biller, BillerCategory
from app.models.biller_service import BillerService
from app.models.ledger import (
    AccountType,
    LedgerDirection,
    LedgerEntry,
    LedgerEntryType,
    ReferenceType,
)
from app.models.payment import Payment, PaymentStatus
from app.models.topupnet_callback import TopUpNetCallback
from app.models.user import UserAccount, UserRole
from app.models.wallet import Wallet, WalletStatus
from app.services.payment_state import claim_payment_for_biller, mark_payment_unknown
from app.services.wallet_service import create_wallet_hold
from app.api.routes.topupnet_callbacks import router


def test_topupnet_callback_completes_once_and_logs_duplicate(monkeypatch):
    secret = "topupnet-e2e-test-secret"
    monkeypatch.setenv("PAYLINK_TOPUPNET_CALLBACK_SECRET", secret)
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    with factory() as db:
        unique = uuid.uuid4().hex
        user = UserAccount(
            full_name="TopUpNet Callback Test",
            phone_number=f"010{unique[:8]}",
            email=f"topup-{unique}@example.com",
            national_id=unique[:14],
            role=UserRole.CUSTOMER,
            is_active=True,
            is_blocked=False,
        )
        db.add(user)
        db.flush()
        wallet = Wallet(user_id=user.id, currency="EGP", status=WalletStatus.ACTIVE)
        db.add(wallet)
        db.flush()
        biller = Biller(code="TOPUPNET", name="TopUpNet", category=BillerCategory.TELCO, is_active=True)
        db.add(biller)
        db.flush()
        service = BillerService(biller_id=biller.id, code="MOBILE", name="Mobile Top Up", min_amount=Decimal("5.00"), max_amount=Decimal("10000.00"), is_active=True)
        db.add(service)
        db.flush()
        payment = Payment(
            reference=f"PL-TN-{unique[:12]}",
            idempotency_key=f"idem-tn-{unique}",
            wallet_id=wallet.id,
            customer_id=user.id,
            service_id=service.id,
            amount=Decimal("50.00"),
            fee_amount=Decimal("1.00"),
            commission_amount=Decimal("0.00"),
            total_amount=Decimal("51.00"),
            status=PaymentStatus.INITIATED,
        )
        db.add(payment)
        db.flush()
        topup = LedgerEntry(
            entry_group_id=uuid.uuid4(), wallet_id=wallet.id, hold_id=None,
            account_type=AccountType.USER_WALLET, entry_type=LedgerEntryType.TOPUP,
            direction=LedgerDirection.CREDIT, amount=Decimal("100.00"),
            running_balance=Decimal("100.00"), reference_type=ReferenceType.TOPUP,
            reference_id=uuid.uuid4(), idempotency_key=f"tn-fund-{unique}",
        )
        db.add(topup)
        db.commit()
        user_id, wallet_id, payment_id = user.id, wallet.id, payment.id

        create_wallet_hold(db, wallet_id, payment_id, user_id, "CUSTOMER")
        claim_payment_for_biller(db, payment_id)
        mark_payment_unknown(db, payment_id, "TopUpNet accepted; waiting for callback", actor_user_id=user_id, actor_role="SYSTEM")
        payment = db.get(Payment, payment_id)
        transaction_id = f"TN-TX-{unique[:12]}"
        payment.biller_reference = transaction_id
        db.commit()
        payment_reference = payment.reference

    def override_get_db():
        session = factory()
        try:
            yield session
        finally:
            session.close()

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db] = override_get_db
    client = TestClient(app)
    payload = {
        "callback_id": f"cb-{uuid.uuid4()}",
        "transaction_id": transaction_id,
        "payment_reference": payment_reference,
        "phone_number": "01012345678",
        "amount": "50.00",
        "status": "success",
        "failure_reason": None,
        "occurred_at": "2026-12-18T12:00:00+00:00",
    }
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
    timestamp = str(int(__import__("time").time()))
    digest = hmac.new(secret.encode(), timestamp.encode() + b"." + raw, hashlib.sha256).hexdigest()
    headers = {"Content-Type": "application/json", "X-TopUpNet-Timestamp": timestamp, "X-TopUpNet-Signature": f"sha256={digest}"}

    first = client.post("/api/v1/callbacks/topupnet", content=raw, headers=headers)
    second = client.post("/api/v1/callbacks/topupnet", content=raw, headers=headers)
    assert first.status_code == 200, first.text
    assert first.json()["payment_status"] == "Completed"
    assert second.status_code == 200
    assert second.json()["status"] == "duplicate_ignored"

    with factory() as db:
        saved_payment = db.get(Payment, payment_id)
        assert saved_payment.status == PaymentStatus.COMPLETED
        receipts = db.scalars(select(TopUpNetCallback).where(TopUpNetCallback.callback_id == payload["callback_id"])).all()
        assert len(receipts) == 1
        assert receipts[0].duplicate_count == 1
        charges = db.scalars(
            select(LedgerEntry).where(
                LedgerEntry.reference_id == payment_id,
                LedgerEntry.entry_type == LedgerEntryType.CHARGE,
            )
        ).all()
        assert len(charges) == 1

    app.dependency_overrides.clear()
    Base.metadata.drop_all(engine)
    engine.dispose()
