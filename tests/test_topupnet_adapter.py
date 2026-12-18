import json
from decimal import Decimal

import httpx

from app.integrations.billers.base import BillerInquiryRequest, BillerPaymentRequest
from app.integrations.billers.topupnet import TopUpNetAdapter


def test_topupnet_inquiry_and_async_payment_contract():
    seen = []
    def handler(request):
        seen.append(request)
        if request.url.path.endswith("/inquiries"):
            return httpx.Response(200, json={"invoice_reference": "TN-INV-1", "amount": "50.00"})
        return httpx.Response(202, json={"status": "accepted", "transaction_id": "TN-TX-1"})
    client = httpx.Client(base_url="http://topupnet.test", transport=httpx.MockTransport(handler))
    adapter = TopUpNetAdapter("http://topupnet.test", client=client)
    inquiry = adapter.inquire(BillerInquiryRequest("MOBILE", {"phone_number": "01012345678", "amount": "50.00"}))
    assert inquiry.bill_amount == Decimal("50.00")
    result = adapter.pay(BillerPaymentRequest("PL-1", "TN-INV-1", "MOBILE", {"phone_number": "01012345678"}, Decimal("50.00")))
    assert result.outcome == "UNKNOWN"
    assert result.biller_reference == "TN-TX-1"
    assert json.loads(seen[-1].content)["payment_reference"] == "PL-1"
