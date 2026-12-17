from concurrent.futures import ThreadPoolExecutor

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.services.integrations.topupnet.mock_server import create_topupnet_router


def test_topupnet_accepts_request_and_exposes_callback_payload():
    app = FastAPI()
    app.include_router(
        create_topupnet_router(callback_url="http://paylink.test/callback")
    )
    client = TestClient(app)

    response = client.post(
        "/mock-billers/topupnet/topups",
        json={
            "phone_number": "+201000000001",
            "amount": "50.00",
            "payment_reference": "PL-1",
        },
    )

    assert response.status_code == 202

    data = response.json()
    assert data["status"] == "accepted"

    callback = client.post(
        f"/mock-billers/topupnet/transactions/{data['transaction_id']}/callback",
        json={"result": "success"},
    )

    assert callback.status_code == 200
    assert callback.json()["callback"]["payment_reference"] == "PL-1"
    assert callback.json()["callback"]["status"] == "success"


def test_topupnet_can_redeliver_same_callback_for_duplicate_handling_tests():
    app = FastAPI()
    app.include_router(
        create_topupnet_router(callback_url="http://paylink.test/callback")
    )
    client = TestClient(app)

    data = client.post(
        "/mock-billers/topupnet/topups",
        json={
            "phone_number": "+201000000001",
            "amount": "50.00",
            "payment_reference": "PL-2",
        },
    ).json()

    url = f"/mock-billers/topupnet/transactions/{data['transaction_id']}/callback"

    first = client.post(url, json={"result": "success"})
    second = client.post(url, json={"result": "success"})

    assert first.status_code == second.status_code == 200
    assert (
        first.json()["callback"]["callback_id"]
        == second.json()["callback"]["callback_id"]
    )
    assert second.json()["duplicate_delivery"] is True


def test_topupnet_concurrent_callbacks_generate_only_one_callback():
    app = FastAPI()
    app.include_router(create_topupnet_router())
    client = TestClient(app)

    data = client.post(
        "/mock-billers/topupnet/topups",
        json={
            "phone_number": "+201000000001",
            "amount": "50.00",
            "payment_reference": "PL-CONCURRENT",
        },
    ).json()

    url = f"/mock-billers/topupnet/transactions/{data['transaction_id']}/callback"

    def send_callback(_):
        return client.post(url, json={"result": "success"})

    with ThreadPoolExecutor(max_workers=20) as executor:
        responses = list(executor.map(send_callback, range(20)))

    assert all(response.status_code == 200 for response in responses)

    callback_ids = {
        response.json()["callback"]["callback_id"] for response in responses
    }

    assert len(callback_ids) == 1

    first_deliveries = [
        response
        for response in responses
        if response.json()["duplicate_delivery"] is False
    ]

    duplicate_deliveries = [
        response
        for response in responses
        if response.json()["duplicate_delivery"] is True
    ]

    assert len(first_deliveries) == 1
    assert len(duplicate_deliveries) == 19
