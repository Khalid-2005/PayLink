
from decimal import Decimal
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models
from app.core.security import create_access_token
from app.database.base import Base
from app.database.connection import get_db
from app.main import app
from app.models.payment import Payment
from app.models.payment_field_value import PaymentFieldValue
from app.models.user import UserAccount, UserRole
from app.models.wallet import Wallet, WalletStatus


@pytest.fixture
def catalog_environment(monkeypatch):
    monkeypatch.setenv(
        "PAYLINK_JWT_SECRET",
        "test-jwt-secret-that-is-at-least-32-characters-long",
    )

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    TestingSessionLocal = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
    )

    Base.metadata.create_all(bind=engine)

    def override_get_db():
        session = TestingSessionLocal()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db

    with TestingSessionLocal() as db:
        admin = UserAccount(
            full_name="Catalog Admin",
            phone_number="01000000061",
            email="catalog-admin@example.com",
            national_id="62345678901234",
            role=UserRole.ADMIN,
            is_active=True,
            is_blocked=False,
        )

        customer = UserAccount(
            full_name="Catalog Customer",
            phone_number="01000000062",
            email="catalog-customer@example.com",
            national_id="72345678901234",
            role=UserRole.CUSTOMER,
            is_active=True,
            is_blocked=False,
        )

        db.add_all([admin, customer])
        db.commit()
        db.refresh(admin)
        db.refresh(customer)

        admin_token = create_access_token(admin.id)
        customer_token = create_access_token(customer.id)

    admin_headers = {
        "Authorization": f"Bearer {admin_token}",
    }

    customer_headers = {
        "Authorization": f"Bearer {customer_token}",
    }

    with TestClient(app) as client:
        client.headers.update(admin_headers)

        yield (
            client,
            TestingSessionLocal,
            admin_headers,
            customer_headers,
        )

    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


def create_biller(client, code="TEST_BILLER"):
    return client.post(
        "/api/v1/billers",
        json={
            "code": code,
            "name": "Test Biller",
            "category": "ELECTRICITY",
        },
    )


def create_service(client, biller_id, code="TEST_SERVICE"):
    return client.post(
        f"/api/v1/billers/{biller_id}/services",
        json={
            "code": code,
            "name": "Test Service",
            "min_amount": "1.00",
            "max_amount": "1000.00",
        },
    )


def create_field(client, service_id, field_key="meter_number"):
    return client.post(
        f"/api/v1/services/{service_id}/input-fields",
        json={
            "field_key": field_key,
            "label": "Meter Number",
            "data_type": "METER",
            "is_required": True,
            "display_order": 1,
        },
    )


def test_create_and_list_billers(catalog_environment):
    client, _, _, _ = catalog_environment

    response = create_biller(client)

    assert response.status_code == 201
    assert response.json()["code"] == "TEST_BILLER"
    assert response.json()["is_active"] is True

    listing = client.get("/api/v1/billers")

    assert listing.status_code == 200
    assert len(listing.json()) == 1


def test_duplicate_biller_code_is_rejected(catalog_environment):
    client, _, _, _ = catalog_environment

    assert create_biller(client).status_code == 201

    response = create_biller(client)

    assert response.status_code == 409


def test_inactive_billers_are_hidden_by_default(catalog_environment):
    client, _, _, _ = catalog_environment

    biller = create_biller(client).json()

    response = client.patch(
        f"/api/v1/billers/{biller['id']}/deactivate"
    )

    assert response.status_code == 200
    assert response.json()["is_active"] is False
    assert client.get("/api/v1/billers").json() == []
    assert len(
        client.get(
            "/api/v1/billers",
            params={"include_inactive": True},
        ).json()
    ) == 1


def test_create_service_and_reject_invalid_amount_range(
    catalog_environment,
):
    client, _, _, _ = catalog_environment

    biller = create_biller(client).json()

    response = create_service(client, biller["id"])

    assert response.status_code == 201
    assert response.json()["biller_id"] == biller["id"]

    invalid = client.post(
        f"/api/v1/billers/{biller['id']}/services",
        json={
            "code": "INVALID",
            "name": "Invalid Service",
            "min_amount": "100.00",
            "max_amount": "10.00",
        },
    )

    assert invalid.status_code == 422


def test_duplicate_service_code_is_rejected(catalog_environment):
    client, _, _, _ = catalog_environment

    biller = create_biller(client).json()

    assert create_service(client, biller["id"]).status_code == 201
    assert create_service(client, biller["id"]).status_code == 409


def test_cannot_create_service_for_inactive_biller(catalog_environment):
    client, _, _, _ = catalog_environment

    biller = create_biller(client).json()

    client.patch(
        f"/api/v1/billers/{biller['id']}/deactivate"
    )

    response = create_service(client, biller["id"])

    assert response.status_code == 409


def test_services_of_inactive_biller_are_hidden(catalog_environment):
    client, _, _, _ = catalog_environment

    biller = create_biller(client).json()
    service = create_service(client, biller["id"]).json()

    client.patch(
        f"/api/v1/billers/{biller['id']}/deactivate"
    )

    response = client.get(
        f"/api/v1/billers/{biller['id']}/services"
    )

    assert response.status_code == 200
    assert response.json() == []

    all_services = client.get(
        f"/api/v1/billers/{biller['id']}/services",
        params={"include_inactive": True},
    )

    assert len(all_services.json()) == 1
    assert all_services.json()[0]["id"] == service["id"]


def test_service_update_rejects_invalid_amount_range(catalog_environment):
    client, _, _, _ = catalog_environment

    biller = create_biller(client).json()
    service = create_service(client, biller["id"]).json()

    response = client.patch(
        f"/api/v1/services/{service['id']}",
        json={"min_amount": "2000.00"},
    )

    assert response.status_code == 409


def test_create_and_list_input_fields(catalog_environment):
    client, _, _, _ = catalog_environment

    biller = create_biller(client).json()
    service = create_service(client, biller["id"]).json()

    response = create_field(client, service["id"])

    assert response.status_code == 201
    assert response.json()["field_key"] == "meter_number"

    listing = client.get(
        f"/api/v1/services/{service['id']}/input-fields"
    )

    assert listing.status_code == 200
    assert len(listing.json()) == 1


def test_duplicate_input_field_key_is_rejected(catalog_environment):
    client, _, _, _ = catalog_environment

    biller = create_biller(client).json()
    service = create_service(client, biller["id"]).json()

    assert create_field(client, service["id"]).status_code == 201
    assert create_field(client, service["id"]).status_code == 409


def test_cannot_create_input_field_for_inactive_service(
    catalog_environment,
):
    client, _, _, _ = catalog_environment

    biller = create_biller(client).json()
    service = create_service(client, biller["id"]).json()

    client.patch(
        f"/api/v1/services/{service['id']}/deactivate"
    )

    response = create_field(client, service["id"])

    assert response.status_code == 409


def test_update_and_delete_unused_input_field(catalog_environment):
    client, _, _, _ = catalog_environment

    biller = create_biller(client).json()
    service = create_service(client, biller["id"]).json()
    field = create_field(client, service["id"]).json()

    update = client.patch(
        f"/api/v1/input-fields/{field['id']}",
        json={"label": "Updated Meter Number"},
    )

    assert update.status_code == 200
    assert update.json()["label"] == "Updated Meter Number"

    deletion = client.delete(
        f"/api/v1/input-fields/{field['id']}"
    )

    assert deletion.status_code == 204

    missing = client.get(
        f"/api/v1/input-fields/{field['id']}"
    )

    assert missing.status_code == 404


def test_cannot_delete_input_field_used_by_payment(catalog_environment):
    client, SessionLocal, _, _ = catalog_environment

    biller_response = create_biller(client)
    biller_id = biller_response.json()["id"]

    service_response = create_service(client, biller_id)
    service_id = UUID(service_response.json()["id"])

    field_response = create_field(client, str(service_id))
    field_id = UUID(field_response.json()["id"])

    with SessionLocal() as db:
        user = UserAccount(
            full_name="Catalog Payment User",
            phone_number="01000000051",
            email="catalog-payment@example.com",
            national_id="52345678901234",
        )
        db.add(user)
        db.commit()
        db.refresh(user)

        wallet = Wallet(
            user_id=user.id,
            currency="EGP",
            status=WalletStatus.ACTIVE,
        )
        db.add(wallet)
        db.commit()
        db.refresh(wallet)

        payment = Payment(
            reference="CATALOG-TEST-PAYMENT",
            idempotency_key="catalog-test-payment-key",
            wallet_id=wallet.id,
            customer_id=user.id,
            service_id=service_id,
            amount=Decimal("10.00"),
            fee_amount=Decimal("1.00"),
            commission_amount=Decimal("0.00"),
            total_amount=Decimal("11.00"),
        )
        db.add(payment)
        db.commit()
        db.refresh(payment)

        db.add(
            PaymentFieldValue(
                payment_id=payment.id,
                field_id=field_id,
                value="123456789",
            )
        )
        db.commit()

    response = client.delete(
        f"/api/v1/input-fields/{field_id}"
    )

    assert response.status_code == 409

    still_exists = client.get(
        f"/api/v1/input-fields/{field_id}"
    )

    assert still_exists.status_code == 200


def test_catalog_mutation_requires_authentication(catalog_environment):
    client, _, _, _ = catalog_environment

    client.headers.pop("Authorization")

    response = create_biller(client)

    assert response.status_code == 401


def test_catalog_mutation_requires_admin_role(catalog_environment):
    client, _, _, customer_headers = catalog_environment

    response = client.post(
        "/api/v1/billers",
        headers=customer_headers,
        json={
            "code": "CUSTOMER_BILLER",
            "name": "Customer Biller",
            "category": "ELECTRICITY",
        },
    )

    assert response.status_code == 403


def test_public_catalog_listing_does_not_require_authentication(
    catalog_environment,
):
    client, _, _, _ = catalog_environment

    client.headers.pop("Authorization")

    response = client.get("/api/v1/billers")

    assert response.status_code == 200
