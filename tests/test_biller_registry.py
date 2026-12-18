import pytest

from app.integrations.billers.aquaco import AquaCoAdapter
from app.integrations.billers.topupnet import TopUpNetAdapter
from app.integrations.billers.config import get_biller_timeout
from app.integrations.billers.registry import (
    UnsupportedBiller,
    get_biller_gateway,
)
from app.models.biller import Biller, BillerCategory


def _biller(code: str = "AQUACO") -> Biller:
    return Biller(
        code=code,
        name="AquaCo",
        category=BillerCategory.WATER,
        is_active=True,
    )


def test_gateway_builds_aquaco_adapter_from_environment(monkeypatch):
    monkeypatch.setenv(
        "PAYLINK_AQUACO_BASE_URL",
        "http://aquaco.test:9002",
    )
    monkeypatch.setenv("PAYLINK_BILLER_TIMEOUT_SECONDS", "7.5")

    adapter = get_biller_gateway().get_adapter(_biller())

    assert isinstance(adapter, AquaCoAdapter)
    assert adapter.base_url == "http://aquaco.test:9002"
    assert adapter.timeout == get_biller_timeout()
    assert adapter.timeout == 7.5


def test_aquaco_base_url_defaults_to_localhost(monkeypatch):
    monkeypatch.delenv("PAYLINK_AQUACO_BASE_URL", raising=False)

    adapter = get_biller_gateway().get_adapter(_biller())

    assert isinstance(adapter, AquaCoAdapter)
    assert adapter.base_url == "http://localhost:9002"


def test_gateway_normalizes_code_and_caches_adapter(monkeypatch):
    monkeypatch.setenv(
        "PAYLINK_AQUACO_BASE_URL",
        "http://aquaco.test:9002",
    )
    gateway = get_biller_gateway()

    first = gateway.get_adapter(_biller(" aquaco "))
    second = gateway.get_adapter(_biller("AQUACO"))

    assert isinstance(first, AquaCoAdapter)
    assert first is second


def test_gateway_builds_topupnet_adapter_from_environment(monkeypatch):
    monkeypatch.setenv("PAYLINK_TOPUPNET_BASE_URL", "http://topupnet.test:9003")
    adapter = get_biller_gateway().get_adapter(_biller("TOPUPNET"))
    assert isinstance(adapter, TopUpNetAdapter)
    assert adapter.base_url == "http://topupnet.test:9003"


def test_gateway_rejects_unknown_biller():
    with pytest.raises(UnsupportedBiller):
        get_biller_gateway().get_adapter(_biller("UNKNOWN"))
