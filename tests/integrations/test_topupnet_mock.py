from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.services.integrations.topupnet.mock_server import create_topupnet_router


def _client():
    app = FastAPI()
    app.include_router(create_topupnet_router(callback_url="http://paylink.test/api/v1/callbacks/topupnet"))
    return TestClient(app)


def test_topupnet_posts_signed_callback_to_paylink():
    client = _client()
    accepted = client.post(
        "/mock-billers/topupnet/topups",
        json={"phone_number": "01012345678", "amount": "50.00", "payment_reference": "PL-1"},
    )
    assert accepted.status_code == 202
    transaction_id = accepted.json()["transaction_id"]
    response = Mock(status_code=200)
    response.json.return_value = {"status": "processed"}
    with patch("app.services.integrations.topupnet.mock_server.httpx.post", return_value=response) as post:
        delivered = client.post(
            f"/mock-billers/topupnet/transactions/{transaction_id}/callback",
            json={"result": "success"},
        )
    assert delivered.status_code == 200
    assert delivered.json()["status"] == "callback_delivered"
    assert post.call_count == 1
    headers = post.call_args.kwargs["headers"]
    assert headers["X-TopUpNet-Signature"].startswith("sha256=")
    assert "X-TopUpNet-Timestamp" in headers


def test_topupnet_redelivers_same_callback_id_for_duplicate_handling():
    client = _client()
    accepted = client.post(
        "/mock-billers/topupnet/topups",
        json={"phone_number": "01012345678", "amount": "50.00", "payment_reference": "PL-2"},
    )
    transaction_id = accepted.json()["transaction_id"]
    response = Mock(status_code=200)
    response.json.return_value = {"status": "processed"}
    url = f"/mock-billers/topupnet/transactions/{transaction_id}/callback"
    with patch("app.services.integrations.topupnet.mock_server.httpx.post", return_value=response) as post:
        first = client.post(url, json={"result": "success"})
        second = client.post(url, json={"result": "failed", "failure_reason": "ignored duplicate"})
    assert first.status_code == second.status_code == 200
    assert first.json()["callback"]["callback_id"] == second.json()["callback"]["callback_id"]
    assert second.json()["duplicate_delivery"] is True
    assert post.call_count == 2


def test_topupnet_requires_callback_destination(monkeypatch):
    monkeypatch.delenv("TOPUPNET_CALLBACK_URL", raising=False)
    app = FastAPI()
    app.include_router(create_topupnet_router(callback_url=None))
    client = TestClient(app)
    accepted = client.post(
        "/mock-billers/topupnet/topups",
        json={"phone_number": "01012345678", "amount": "50.00", "payment_reference": "PL-3"},
    )
    response = client.post(
        f"/mock-billers/topupnet/transactions/{accepted.json()['transaction_id']}/callback",
        json={"result": "success"},
    )
    assert response.status_code == 503
