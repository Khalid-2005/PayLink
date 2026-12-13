
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models
from app.core.security import create_access_token
from app.database.base import Base
from app.database.connection import get_db
from app.main import app
from app.models.audit_log import AuditLog
from app.models.user import UserAccount, UserRole


@pytest.fixture
def catalog_audit_environment(monkeypatch):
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
            full_name="Catalog Audit Admin",
            phone_number="01000000071",
            email="catalog-audit-admin@example.com",
            national_id="82345678901234",
            role=UserRole.ADMIN,
            is_active=True,
            is_blocked=False,
        )
        db.add(admin)
        db.commit()
        db.refresh(admin)

        admin_id = admin.id
        admin_token = create_access_token(admin.id)

    headers = {
        "Authorization": f"Bearer {admin_token}",
    }

    with TestClient(app) as client:
        client.headers.update(headers)

        yield client, TestingSessionLocal, admin_id

    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


def test_all_catalog_mutations_create_audit_records(
    catalog_audit_environment,
):
    client, SessionLocal, admin_id = catalog_audit_environment

    # 1. Create a biller.
    biller_response = client.post(
        "/api/v1/billers",
        json={
            "code": "AUDIT_BILLER",
            "name": "Audit Test Biller",
            "category": "ELECTRICITY",
        },
    )
    assert biller_response.status_code == 201
    biller_id = biller_response.json()["id"]

    # 2. Update the biller.
    biller_update = client.patch(
        f"/api/v1/billers/{biller_id}",
        json={"name": "Updated Audit Biller"},
    )
    assert biller_update.status_code == 200

    # 3. Create a service.
    service_response = client.post(
        f"/api/v1/billers/{biller_id}/services",
        json={
            "code": "AUDIT_SERVICE",
            "name": "Audit Test Service",
            "min_amount": "1.00",
            "max_amount": "1000.00",
        },
    )
    assert service_response.status_code == 201
    service_id = service_response.json()["id"]

    # 4. Update the service.
    service_update = client.patch(
        f"/api/v1/services/{service_id}",
        json={"name": "Updated Audit Service"},
    )
    assert service_update.status_code == 200

    # 5. Create an input field.
    field_response = client.post(
        f"/api/v1/services/{service_id}/input-fields",
        json={
            "field_key": "audit_meter_number",
            "label": "Audit Meter Number",
            "data_type": "METER",
            "is_required": True,
            "display_order": 1,
        },
    )
    assert field_response.status_code == 201
    field_id = field_response.json()["id"]

    # 6. Update the input field.
    field_update = client.patch(
        f"/api/v1/input-fields/{field_id}",
        json={"label": "Updated Audit Meter Number"},
    )
    assert field_update.status_code == 200

    # 7. Delete the input field.
    field_delete = client.delete(
        f"/api/v1/input-fields/{field_id}"
    )
    assert field_delete.status_code == 204

    # 8. Deactivate the service.
    service_deactivate = client.patch(
        f"/api/v1/services/{service_id}/deactivate"
    )
    assert service_deactivate.status_code == 200
    assert service_deactivate.json()["is_active"] is False

    # 9. Deactivate the biller.
    biller_deactivate = client.patch(
        f"/api/v1/billers/{biller_id}/deactivate"
    )
    assert biller_deactivate.status_code == 200
    assert biller_deactivate.json()["is_active"] is False

    expected_actions = {
        "BILLER_CREATE",
        "BILLER_UPDATE",
        "BILLER_DEACTIVATE",
        "BILLER_SERVICE_CREATE",
        "BILLER_SERVICE_UPDATE",
        "BILLER_SERVICE_DEACTIVATE",
        "SERVICE_INPUT_FIELD_CREATE",
        "SERVICE_INPUT_FIELD_UPDATE",
        "SERVICE_INPUT_FIELD_DELETE",
    }

    with SessionLocal() as db:
        audit_records = list(
            db.scalars(select(AuditLog)).all()
        )

    assert len(audit_records) == 9
    assert {record.action for record in audit_records} == expected_actions

    for record in audit_records:
        assert record.actor_user_id == admin_id
        assert record.actor_role == "ADMIN"
        assert record.reason
        assert record.ip_address is not None

    records_by_action = {
        record.action: record
        for record in audit_records
    }

    # Creation records contain the resulting entity state.
    assert (
        records_by_action["BILLER_CREATE"].before_state
        == {}
    )
    assert (
        records_by_action["BILLER_CREATE"].after_state["code"]
        == "AUDIT_BILLER"
    )

    assert (
        records_by_action["BILLER_SERVICE_CREATE"]
        .after_state["code"]
        == "AUDIT_SERVICE"
    )

    assert (
        records_by_action["SERVICE_INPUT_FIELD_CREATE"]
        .after_state["field_key"]
        == "audit_meter_number"
    )

    # Update records preserve both the old and new values.
    biller_update_record = records_by_action["BILLER_UPDATE"]
    assert biller_update_record.before_state["name"] == "Audit Test Biller"
    assert biller_update_record.after_state["name"] == "Updated Audit Biller"

    service_update_record = records_by_action["BILLER_SERVICE_UPDATE"]
    assert service_update_record.before_state["name"] == "Audit Test Service"
    assert service_update_record.after_state["name"] == "Updated Audit Service"

    field_update_record = records_by_action["SERVICE_INPUT_FIELD_UPDATE"]
    assert field_update_record.before_state["label"] == "Audit Meter Number"
    assert (
        field_update_record.after_state["label"]
        == "Updated Audit Meter Number"
    )

    # Deactivation records show the active-state transition.
    assert (
        records_by_action["BILLER_DEACTIVATE"]
        .before_state["is_active"]
        is True
    )
    assert (
        records_by_action["BILLER_DEACTIVATE"]
        .after_state["is_active"]
        is False
    )

    assert (
        records_by_action["BILLER_SERVICE_DEACTIVATE"]
        .before_state["is_active"]
        is True
    )
    assert (
        records_by_action["BILLER_SERVICE_DEACTIVATE"]
        .after_state["is_active"]
        is False
    )

    # Deletion records preserve the deleted entity's previous state.
    delete_record = records_by_action["SERVICE_INPUT_FIELD_DELETE"]
    assert delete_record.before_state["field_key"] == "audit_meter_number"
    assert delete_record.after_state == {}


def test_failed_catalog_mutation_does_not_create_audit_record(
    catalog_audit_environment,
):
    client, SessionLocal, _ = catalog_audit_environment

    first_response = client.post(
        "/api/v1/billers",
        json={
            "code": "DUPLICATE_AUDIT_BILLER",
            "name": "First Biller",
            "category": "ELECTRICITY",
        },
    )
    assert first_response.status_code == 201

    with SessionLocal() as db:
        initial_count = len(
            db.scalars(select(AuditLog)).all()
        )

    duplicate_response = client.post(
        "/api/v1/billers",
        json={
            "code": "DUPLICATE_AUDIT_BILLER",
            "name": "Duplicate Biller",
            "category": "ELECTRICITY",
        },
    )
    assert duplicate_response.status_code == 409

    with SessionLocal() as db:
        final_records = list(
            db.scalars(select(AuditLog)).all()
        )

    assert len(final_records) == initial_count
    assert sum(
        record.action == "BILLER_CREATE"
        for record in final_records
    ) == 1
