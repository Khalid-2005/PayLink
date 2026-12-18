import uuid
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app.integrations.billers.base import BillerInquiryResult
from app.models.biller import Biller, BillerCategory
from app.models.biller_service import BillerService
from app.models.fee_rule import FeeRule, FeeType
from app.models.fee_tier import FeeTier
from app.models.payment import Payment
from app.models.promotion import Promotion
from app.models.service_input_field import InputDataType, ServiceInputField
from app.scripts.seed_fees import run_seed
from app.services import fee_service
from app.services.fee_service import FeeConfigurationError


def _create_biller_and_service(
    db,
    *,
    code: str,
    category: BillerCategory,
    service_code: str,
    field_key: str = "account_number",
):
    biller = Biller(
        code=code,
        name=f"{code} Name",
        category=category,
        is_active=True,
    )
    db.add(biller)
    db.flush()

    service = BillerService(
        biller_id=biller.id,
        code=service_code,
        name=f"{service_code} Service",
        min_amount=Decimal("5.00"),
        max_amount=Decimal("10000.00"),
        is_active=True,
    )
    db.add(service)
    db.flush()

    db.add(
        ServiceInputField(
            service_id=service.id,
            field_key=field_key,
            label="Account Number",
            data_type=InputDataType.NUMBER,
            is_required=True,
            display_order=1,
        )
    )
    db.commit()
    return biller, service


def test_seeded_default_fee_rules_by_category(payment_env):
    with payment_env.SessionLocal() as db:
        elec_biller, elec_service = _create_biller_and_service(
            db,
            code="ELEC2",
            category=BillerCategory.ELECTRICITY,
            service_code="ELEC2-BILL",
        )
        water_biller, water_service = _create_biller_and_service(
            db,
            code="AQUACO",
            category=BillerCategory.WATER,
            service_code="WATER-BILL",
        )
        telco_biller, telco_service = _create_biller_and_service(
            db,
            code="TOPUPNET",
            category=BillerCategory.TELCO,
            service_code="MOBILE-TOPUP",
        )
        net_biller, net_service = _create_biller_and_service(
            db,
            code="NETCO",
            category=BillerCategory.INTERNET,
            service_code="INTERNET-BILL",
        )

        # payment_env already created one FeeRule on payment_env.service_id
        summary = fee_service.seed_default_fee_rules(
            db, effective_from=date(2026, 12, 1)
        )
        assert summary["rules_created"] == 4
        assert summary["tiers_created"] == 2
        assert summary["services_skipped"] == 1

        # Electricity and Water -> fixed 2.50 EGP
        elec_fee = fee_service.calculate_fee(
            db,
            service_id=elec_service.id,
            biller_id=elec_biller.id,
            amount=Decimal("250.00"),
            at_date=date(2026, 12, 17),
        )
        water_fee = fee_service.calculate_fee(
            db,
            service_id=water_service.id,
            biller_id=water_biller.id,
            amount=Decimal("80.00"),
            at_date=date(2026, 12, 17),
        )
        assert elec_fee.fee_amount == Decimal("2.50")
        assert elec_fee.total_amount == Decimal("252.50")
        assert water_fee.fee_amount == Decimal("2.50")
        assert water_fee.total_amount == Decimal("82.50")

        # Telco -> 1.5%, min 1.00, ROUND_HALF_UP, no max cap
        telco_min = fee_service.calculate_fee(
            db,
            service_id=telco_service.id,
            biller_id=telco_biller.id,
            amount=Decimal("50.00"),
            at_date=date(2026, 12, 17),
        )
        telco_round_up = fee_service.calculate_fee(
            db,
            service_id=telco_service.id,
            biller_id=telco_biller.id,
            amount=Decimal("101.00"),
            at_date=date(2026, 12, 17),
        )
        telco_uncapped = fee_service.calculate_fee(
            db,
            service_id=telco_service.id,
            biller_id=telco_biller.id,
            amount=Decimal("10000.00"),
            at_date=date(2026, 12, 17),
        )
        assert telco_min.fee_amount == Decimal("1.00")
        assert telco_min.total_amount == Decimal("51.00")
        # 101.00 * 0.0150 = 1.515 -> ROUND_HALF_UP = 1.52
        assert telco_round_up.fee_amount == Decimal("1.52")
        assert telco_round_up.total_amount == Decimal("102.52")
        assert telco_uncapped.fee_amount == Decimal("150.00")
        assert telco_uncapped.total_amount == Decimal("10150.00")

        # Internet -> 2.00 for <= 200.00 (incl 200.00), 4.00 for > 200.00
        net_low = fee_service.calculate_fee(
            db,
            service_id=net_service.id,
            biller_id=net_biller.id,
            amount=Decimal("120.00"),
            at_date=date(2026, 12, 17),
        )
        net_boundary_low = fee_service.calculate_fee(
            db,
            service_id=net_service.id,
            biller_id=net_biller.id,
            amount=Decimal("200.00"),
            at_date=date(2026, 12, 17),
        )
        net_boundary_high = fee_service.calculate_fee(
            db,
            service_id=net_service.id,
            biller_id=net_biller.id,
            amount=Decimal("200.01"),
            at_date=date(2026, 12, 17),
        )
        assert net_low.fee_amount == Decimal("2.00")
        assert net_low.total_amount == Decimal("122.00")
        assert net_boundary_low.fee_amount == Decimal("2.00")
        assert net_boundary_low.total_amount == Decimal("202.00")
        assert net_boundary_high.fee_amount == Decimal("4.00")
        assert net_boundary_high.total_amount == Decimal("204.01")


def test_promotion_active_expired_future_and_other_target(payment_env):
    with payment_env.SessionLocal() as db:
        biller, service = _create_biller_and_service(
            db,
            code="PROMO-BILLER",
            category=BillerCategory.ELECTRICITY,
            service_code="PROMO-SVC",
        )
        other_biller, other_service = _create_biller_and_service(
            db,
            code="OTHER-BILLER",
            category=BillerCategory.WATER,
            service_code="OTHER-SVC",
        )
        fee_service.seed_default_fee_rules(db, effective_from=date(2026, 12, 1))

        promo, created = fee_service.seed_zero_fee_promotion(
            db,
            biller_id=biller.id,
            service_id=service.id,
            start_date=date(2026, 12, 10),
            end_date=date(2026, 12, 20),
        )
        assert created is True

        # Active promotion
        active = fee_service.calculate_fee(
            db,
            service_id=service.id,
            biller_id=biller.id,
            amount=Decimal("150.00"),
            at_date=date(2026, 12, 15),
        )
        assert active.fee_amount == Decimal("0.00")
        assert active.total_amount == Decimal("150.00")
        assert active.promotion_id == promo.id
        assert active.rule_id is None

        # Future (before start_date)
        future = fee_service.calculate_fee(
            db,
            service_id=service.id,
            biller_id=biller.id,
            amount=Decimal("150.00"),
            at_date=date(2026, 12, 9),
        )
        assert future.fee_amount == Decimal("2.50")
        assert future.total_amount == Decimal("152.50")
        assert future.promotion_id is None

        # Expired (after end_date)
        expired = fee_service.calculate_fee(
            db,
            service_id=service.id,
            biller_id=biller.id,
            amount=Decimal("150.00"),
            at_date=date(2026, 12, 21),
        )
        assert expired.fee_amount == Decimal("2.50")
        assert expired.total_amount == Decimal("152.50")
        assert expired.promotion_id is None

        # Different biller/service falls back to normal rule
        other = fee_service.calculate_fee(
            db,
            service_id=other_service.id,
            biller_id=other_biller.id,
            amount=Decimal("150.00"),
            at_date=date(2026, 12, 15),
        )
        assert other.fee_amount == Decimal("2.50")
        assert other.promotion_id is None


def test_cairo_timezone_effective_date_and_tie_breaking(
    payment_env, monkeypatch
):
    class FakeCairoMidnight:
        @staticmethod
        def now(tz=None):
            # 22:30 UTC on Dec 17 == 00:30 Africa/Cairo on Dec 18
            return datetime(2026, 12, 17, 22, 30, tzinfo=timezone.utc)

    monkeypatch.setattr(fee_service, "datetime", FakeCairoMidnight)

    with payment_env.SessionLocal() as db:
        biller, service = _create_biller_and_service(
            db,
            code="TZ-BILLER",
            category=BillerCategory.ELECTRICITY,
            service_code="TZ-SVC",
        )
        older_rule = FeeRule(
            service_id=service.id,
            fee_type=FeeType.FIXED,
            fixed_amount=Decimal("2.50"),
            effective_from=date(2026, 12, 1),
            effective_to=date(2026, 12, 17),
            is_active=True,
        )
        newer_rule_a = FeeRule(
            service_id=service.id,
            fee_type=FeeType.FIXED,
            fixed_amount=Decimal("3.00"),
            effective_from=date(2026, 12, 18),
            effective_to=None,
            is_active=True,
            created_at=datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc),
        )
        newer_rule_b = FeeRule(
            service_id=service.id,
            fee_type=FeeType.FIXED,
            fixed_amount=Decimal("3.50"),
            effective_from=date(2026, 12, 18),
            effective_to=None,
            is_active=True,
            created_at=datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc),
        )
        db.add_all([older_rule, newer_rule_a, newer_rule_b])
        db.commit()

        # In Africa/Cairo it is Dec 18, so newer_rule_b wins deterministically
        result = fee_service.calculate_fee(
            db,
            service_id=service.id,
            biller_id=biller.id,
            amount=Decimal("100.00"),
        )
        assert result.fee_amount == Decimal("3.50")
        assert result.rule_id == newer_rule_b.id

        # Promotion tie-breaking: later start_date, then created_at wins
        promo_early = Promotion(
            biller_id=biller.id,
            service_id=service.id,
            name="Early promo",
            start_date=date(2026, 12, 10),
            end_date=date(2026, 12, 25),
            fee_override=Decimal("1.00"),
            is_active=True,
            created_at=datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc),
        )
        promo_late = Promotion(
            biller_id=biller.id,
            service_id=service.id,
            name="Late promo",
            start_date=date(2026, 12, 18),
            end_date=date(2026, 12, 25),
            fee_override=Decimal("0.00"),
            is_active=True,
            created_at=datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc),
        )
        db.add_all([promo_early, promo_late])
        db.commit()

        promo_result = fee_service.calculate_fee(
            db,
            service_id=service.id,
            biller_id=biller.id,
            amount=Decimal("100.00"),
        )
        assert promo_result.fee_amount == Decimal("0.00")
        assert promo_result.promotion_id == promo_late.id


@pytest.mark.parametrize(
    ("bad_amount", "exc_type"),
    [
        (100.0, TypeError),
        ("100.00", TypeError),
        (Decimal("0.00"), ValueError),
        (Decimal("-10.00"), ValueError),
        (Decimal("10.123"), ValueError),
        (Decimal("NaN"), ValueError),
        (Decimal("Infinity"), ValueError),
    ],
)
def test_calculate_fee_rejects_invalid_amounts(
    payment_env, bad_amount, exc_type
):
    with payment_env.SessionLocal() as db:
        with pytest.raises(exc_type):
            fee_service.calculate_fee(
                db,
                service_id=payment_env.service_id,
                biller_id=payment_env.biller_id,
                amount=bad_amount,
            )


def test_missing_or_misconfigured_rules_fail_closed_and_api_returns_409(
    payment_env,
):
    with payment_env.SessionLocal() as db:
        biller, service = _create_biller_and_service(
            db,
            code="NO-RULE",
            category=BillerCategory.ELECTRICITY,
            service_code="NO-RULE-SVC",
        )

        # Missing rule raises FeeConfigurationError
        with pytest.raises(FeeConfigurationError):
            fee_service.calculate_fee(
                db,
                service_id=service.id,
                biller_id=biller.id,
                amount=Decimal("50.00"),
            )

    # Inquiry API maps FeeConfigurationError to HTTP 409
    resp = payment_env.client.post(
        "/api/v1/bill-inquiries",
        json={
            "service_id": str(service.id),
            "input_values": {"account_number": "12345"},
        },
        headers=payment_env.customer_headers,
    )
    assert resp.status_code == 409

    with payment_env.SessionLocal() as db:
        # Misconfigured FIXED rule with fixed_amount=None must fail closed
        bad_fixed = FeeRule(
            service_id=service.id,
            fee_type=FeeType.FIXED,
            fixed_amount=None,
            effective_from=date(2026, 12, 1),
            is_active=True,
        )
        db.add(bad_fixed)
        db.commit()

        with pytest.raises(FeeConfigurationError):
            fee_service.calculate_fee(
                db,
                service_id=service.id,
                biller_id=biller.id,
                amount=Decimal("50.00"),
                at_date=date(2026, 12, 17),
            )

        bad_fixed.is_active = False
        # Misconfigured PERCENTAGE rule with percentage_rate=None fails closed
        bad_pct = FeeRule(
            service_id=service.id,
            fee_type=FeeType.PERCENTAGE,
            percentage_rate=None,
            effective_from=date(2026, 12, 1),
            is_active=True,
        )
        db.add(bad_pct)
        db.commit()

        with pytest.raises(FeeConfigurationError):
            fee_service.calculate_fee(
                db,
                service_id=service.id,
                biller_id=biller.id,
                amount=Decimal("50.00"),
                at_date=date(2026, 12, 17),
            )

        bad_pct.is_active = False
        # Tiered rule with non-matching gap raises FeeConfigurationError
        gapped_tiered = FeeRule(
            service_id=service.id,
            fee_type=FeeType.TIERED,
            effective_from=date(2026, 12, 1),
            is_active=True,
        )
        db.add(gapped_tiered)
        db.flush()
        db.add(
            FeeTier(
                fee_rule_id=gapped_tiered.id,
                from_amount=Decimal("0.00"),
                to_amount=Decimal("40.00"),
                fee_amount=Decimal("2.00"),
                percentage_rate=Decimal("0.0000"),
            )
        )
        db.commit()

        with pytest.raises(FeeConfigurationError):
            fee_service.calculate_fee(
                db,
                service_id=service.id,
                biller_id=biller.id,
                amount=Decimal("50.00"),
                at_date=date(2026, 12, 17),
            )


def test_seed_default_fee_rules_idempotent_across_dates(payment_env):
    with payment_env.SessionLocal() as db:
        _, net_service = _create_biller_and_service(
            db,
            code="NET-IDEMP",
            category=BillerCategory.INTERNET,
            service_code="NET-IDEMP-SVC",
        )
        # Admin-configured custom open-ended rule before seeding
        admin_rule = FeeRule(
            service_id=net_service.id,
            fee_type=FeeType.FIXED,
            fixed_amount=Decimal("3.00"),
            effective_from=date(2026, 12, 1),
            effective_to=None,
            is_active=True,
        )
        db.add(admin_rule)
        db.commit()

        # Seeding on same day skips both existing services
        first = fee_service.seed_default_fee_rules(
            db, effective_from=date(2026, 12, 1)
        )
        assert first["rules_created"] == 0
        assert first["services_skipped"] == 2

        # Seeding on a later day also skips without duplicating/shadowing
        second = fee_service.seed_default_fee_rules(
            db, effective_from=date(2026, 12, 17)
        )
        assert second["rules_created"] == 0
        assert second["services_skipped"] == 2

        # Create a brand new service with no rules yet
        _, fresh_service = _create_biller_and_service(
            db,
            code="WATER-IDEMP",
            category=BillerCategory.WATER,
            service_code="WATER-IDEMP-SVC",
        )
        third = fee_service.seed_default_fee_rules(
            db, effective_from=date(2026, 12, 10)
        )
        fourth = fee_service.seed_default_fee_rules(
            db, effective_from=date(2026, 12, 18)
        )
        assert third["rules_created"] == 1
        assert fourth["rules_created"] == 0

        rule_count = db.scalar(
            select(func.count(FeeRule.id)).where(
                FeeRule.service_id == fresh_service.id
            )
        )
        assert rule_count == 1

        # run_seed works idempotently and configures zero-fee promotion
        seed_out = run_seed(
            db,
            effective_from=date(2026, 12, 18),
            promotion_biller_code="WATER-IDEMP",
            promotion_service_code="WATER-IDEMP-SVC",
            promotion_start=date(2026, 12, 18),
            promotion_end=date(2026, 12, 31),
        )
        assert seed_out["fees"]["rules_created"] == 0
        assert seed_out["promotion"]["created"] is True


def test_inquiry_fee_and_promotion_snapshot_preserved_on_payment(payment_env):
    payment_env.fund(Decimal("500.00"))
    payment_env.adapter.inquiry_result = BillerInquiryResult(
        bill_amount=Decimal("100.00"),
        biller_reference="SNAP-REF-1",
        raw={},
    )

    with payment_env.SessionLocal() as db:
        promo = Promotion(
            biller_id=payment_env.biller_id,
            service_id=payment_env.service_id,
            name="Snap Promo",
            start_date=date(2000, 1, 1),
            end_date=date(2099, 12, 31),
            fee_override=Decimal("0.00"),
            is_active=True,
        )
        db.add(promo)
        db.commit()
        promo_id = promo.id

    inq_resp = payment_env.client.post(
        "/api/v1/bill-inquiries",
        json={
            "service_id": str(payment_env.service_id),
            "input_values": {"meter_number": "M-100"},
        },
        headers=payment_env.customer_headers,
    )
    assert inq_resp.status_code == 201
    inquiry = inq_resp.json()
    assert inquiry["fee_amount"] == "0.00"
    assert inquiry["total_amount"] == "100.00"

    # Deactivate promotion and add a higher FeeRule after inquiry creation
    with payment_env.SessionLocal() as db:
        promo_row = db.get(Promotion, promo_id)
        promo_row.is_active = False
        db.add(
            FeeRule(
                service_id=payment_env.service_id,
                fee_type=FeeType.FIXED,
                fixed_amount=Decimal("9.99"),
                effective_from=date(2000, 1, 2),
                is_active=True,
            )
        )
        db.commit()

    pay_resp = payment_env.client.post(
        "/api/v1/payments",
        json={
            "inquiry_reference": inquiry["reference"],
            "idempotency_key": f"snap-{uuid.uuid4().hex[:8]}",
        },
        headers=payment_env.customer_headers,
    )
    assert pay_resp.status_code == 201
    body = pay_resp.json()
    assert body["fee_amount"] == "0.00"
    assert body["total_amount"] == "100.00"

    with payment_env.SessionLocal() as db:
        payment = db.get(Payment, uuid.UUID(body["id"]))
        assert payment.promotion_id == promo_id
        assert payment.fee_amount == Decimal("0.00")
        assert payment.total_amount == Decimal("100.00")
