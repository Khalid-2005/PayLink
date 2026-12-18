import hashlib
import hmac
import time

from app.api.routes.topupnet_callbacks import _verify_signature


def test_topupnet_callback_signature_accepts_valid_recent_payload():
    body = b'{"callback_id":"cb-1"}'
    timestamp = str(int(time.time()))
    secret = "test-topupnet-secret"
    digest = hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()

    # The verifier reads the configured secret from the environment.
    import os

    old = os.environ.get("PAYLINK_TOPUPNET_CALLBACK_SECRET")
    os.environ["PAYLINK_TOPUPNET_CALLBACK_SECRET"] = secret
    try:
        assert _verify_signature(body, timestamp, f"sha256={digest}") is True
    finally:
        if old is None:
            os.environ.pop("PAYLINK_TOPUPNET_CALLBACK_SECRET", None)
        else:
            os.environ["PAYLINK_TOPUPNET_CALLBACK_SECRET"] = old


def test_topupnet_callback_signature_rejects_tampered_payload():
    body = b'{"callback_id":"cb-1"}'
    timestamp = str(int(time.time()))
    assert _verify_signature(body, timestamp, "sha256=invalid") is False


def test_topupnet_callback_signature_rejects_stale_timestamp():
    body = b'{"callback_id":"cb-1"}'
    timestamp = str(int(time.time()) - 600)
    assert _verify_signature(body, timestamp, "sha256=anything") is False
