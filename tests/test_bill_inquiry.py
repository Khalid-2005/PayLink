
from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app.integrations.billers.base import (
    BillerRejected,
    BillerTimeout,
    BillerValidationError,
)
from app.models.bill_inquiry import BillInquiry
from app.models.fee_rule import FeeRule, FeeType
from app.models.fee_tier import FeeTier
from app.models.promotion import Promotion
from app.services.payment_service import (
    InvalidInputError,
    ServiceUnavailableError,
    create_bill_inquiry,
)


def _add_fee_rule(env, fee_type=FeeType.FIXED, fixed="2.50"):
    with env.SessionLocal() as db:
        rule = FeeRule(
            service_id=env.service_id,
            fee_type=fee_type,
            fixed_amount=Decimal(fixed) if fixed else None,
            percentage_rate=(
                Decimal("0.0150")
                if fee_type == FeeType.PERCENTAGE
                else None
            ),
            min_fee=(
                Decimal("1.00")
                if fee_type == FeeType.PERCENTAGE
                else None
            ),
            effective_from=date.today() - timedelta(days=1),
            is_active=True,
        )
        db.add(rule)
        db.commit()


def _inquiry(env, input_values=None, service_id=None):
    with env.SessionLocal() as db:
        from app.models.user import UserAccount

        customer = db.get(UserAccount, env.customer_id)
        return create_bill_inquiry(
            db,
            customer=customer,
            service_id=service_id or env.service_id,
            input_values=(
                input_values
                if input_values is not None
                else {"meter_number": "M-100"}
            ),
            gateway=env.gateway,
        )


def test_inquiry_success_calculates_fee_and_total(payment_env):
    _add_fee_rule(payment_env, FeeType.FIXED, "2.50")

    result = _inquiry(payment_env)

    assert result["bill_amount"] == Decimal("100.00")
    assert result["fee_amount"] == Decimal("2.50")
    assert result["total_amount"] == Decimal("102.50")
    assert result["biller_reference"] == "BILL-REF-001"
    assert len(payment_env.adapter.inquiry_calls) == 1

    with payment_env.SessionLocal() as db:
        inquiry = db.scalar(
            select(BillInquiry).where(
                BillInquiry.reference == result["reference"]
            )
        )
        assert inquiry is not None
        assert inquiry.status.value == "ACTIVE"
        assert inquiry.input_values == {"meter_number": "M-100"}


def test_inquiry_percentage_fee_and_promotion(payment_env):
    _add_fee_rule(payment_env, FeeType.PERCENTAGE, None)

    result = _inquiry(payment_env)
    assert result["fee_amount"] == Decimal("1.50")
    assert result["total_amount"] == Decimal("101.50")

    with payment_env.SessionLocal() as db:
        promotion = Promotion(
            biller_id=payment_env.biller_id,
            service_id=payment_env.service_id,
            name="Free fee test",
            start_date=date.today() - timedelta(days=1),
            end_date=date.today() + timedelta(days=1),
            fee_override=Decimal("0.00"),
            is_active=True,
        )
        db.add(promotion)
        db.commit()

    result = _inquiry(payment_env)
    assert result["fee_amount"] == Decimal("0.00")
    assert result["total_amount"] == Decimal("100.00")


def test_inquiry_rejects_missing_required_field(payment_env):
    with pytest.raises(InvalidInputError):
        _inquiry(payment_env, input_values={})

    assert payment_env.adapter.inquiry_calls == []

    with payment_env.SessionLocal() as db:
        assert db.scalar(select(func.count(BillInquiry.id))) == 0


def test_inquiry_rejects_unknown_field(payment_env):
    with pytest.raises(InvalidInputError):
        _inquiry(
            payment_env,
            input_values={
                "meter_number": "M-100",
                "unexpected": "value",
            },
        )


def test_inquiry_rejects_inactive_service(payment_env):
    from app.models.biller_service import BillerService

    with payment_env.SessionLocal() as db:
        service = db.get(BillerService, payment_env.service_id)
        service.is_active = False
        db.commit()

    with pytest.raises(ServiceUnavailableError):
        _inquiry(payment_env)

    assert payment_env.adapter.inquiry_calls == []


def test_inquiry_biller_failure_and_timeout_create_no_inquiry(payment_env):
    payment_env.adapter.inquiry_error = BillerRejected(
        "Invalid meter.",
        code="BAD_METER",
    )

    with pytest.raises(BillerRejected):
        _inquiry(payment_env)

    payment_env.adapter.inquiry_error = BillerTimeout("Timed out.")

    with pytest.raises(BillerTimeout):
        _inquiry(payment_env)

    with payment_env.SessionLocal() as db:
        assert db.scalar(select(func.count(BillInquiry.id))) == 0


def test_inquiry_rejects_bill_amount_outside_service_bounds(payment_env):
    from app.integrations.billers.base import BillerInquiryResult

    payment_env.adapter.inquiry_result = BillerInquiryResult(
        bill_amount=Decimal("999999.00"),
        biller_reference="BIG",
        raw={},
    )

    with pytest.raises(BillerValidationError):
        _inquiry(payment_env)

    with payment_env.SessionLocal() as db:
        assert db.scalar(select(func.count(BillInquiry.id))) == 0


def test_inquiry_api_endpoint(payment_env):
    _add_fee_rule(payment_env, FeeType.FIXED, "2.50")

    response = payment_env.client.post(
        "/api/v1/bill-inquiries",
        json={
            "service_id": str(payment_env.service_id),
            "input_values": {"meter_number": "M-100"},
        },
        headers=payment_env.customer_headers,
    )

    assert response.status_code == 201
    body = response.json()
    assert body["bill_amount"] == "100.00"
    assert body["fee_amount"] == "2.50"
    assert body["total_amount"] == "102.50"


def test_tiered_fee_calculation(payment_env):
    from app.services import fee_service

    with payment_env.SessionLocal() as db:
        rule = FeeRule(
            service_id=payment_env.service_id,
            fee_type=FeeType.TIERED,
            effective_from=date.today() - timedelta(days=1),
            is_active=True,
        )
        db.add(rule)
        db.flush()
        db.add_all(
            [
                FeeTier(
                    fee_rule_id=rule.id,
                    from_amount=Decimal("0.00"),
                    to_amount=Decimal("200.00"),
                    fee_amount=Decimal("2.00"),
                    percentage_rate=Decimal("0.0100"),
                ),
                FeeTier(
                    fee_rule_id=rule.id,
                    from_amount=Decimal("200.01"),
                    to_amount=Decimal("1000.00"),
                    fee_amount=Decimal("4.00"),
                    percentage_rate=Decimal("0.0000"),
                ),
            ]
        )
        db.commit()

    with payment_env.SessionLocal() as db:
        low = fee_service.calculate_fee(
            db,
            service_id=payment_env.service_id,
            biller_id=payment_env.biller_id,
            amount=Decimal("100.00"),
        )
        high = fee_service.calculate_fee(
            db,
            service_id=payment_env.service_id,
            biller_id=payment_env.biller_id,
            amount=Decimal("300.00"),
        )

    assert low.fee_amount == Decimal("3.00")
    assert low.total_amount == Decimal("103.00")
    assert high.fee_amount == Decimal("4.00")
    assert high.total_amount == Decimal("304.00")
