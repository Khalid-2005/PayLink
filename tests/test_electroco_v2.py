import hashlib
import hmac
import json
from decimal import Decimal

import httpx

from app.integrations.billers.base import BillerPaymentRequest
from app.integrations.billers.electroco import ElectroCoAdapter


def test_electroco_v2_converts_egp_to_piasters_and_signs_every_request():
    secret = "test-secret"
    def handler(request):
        timestamp = request.headers["X-ElectroCo-Timestamp"]
        canonical = b"\n".join([request.method.encode(), request.url.path.encode(), timestamp.encode(), request.content])
        expected = "sha256=" + hmac.new(secret.encode(), canonical, hashlib.sha256).hexdigest()
        assert hmac.compare_digest(expected, request.headers["X-ElectroCo-Signature"])
        payload = json.loads(request.content)
        assert payload["amount_piasters"] == 12345
        assert "amount" not in payload
        return httpx.Response(200, json={"payment_status": "PAID", "provider_reference": "EC-1"})
    client = httpx.Client(base_url="http://electroco.test", transport=httpx.MockTransport(handler))
    adapter = ElectroCoAdapter("http://electroco.test", signing_secret=secret, client=client)
    result = adapter.pay(BillerPaymentRequest("PL-1", "INV-1", "ELEC", {"meter_number": "M-1"}, Decimal("123.45")))
    assert result.outcome == "COMPLETED"
    assert result.biller_reference == "EC-1"
