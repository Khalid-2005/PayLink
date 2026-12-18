from collections.abc import Callable

from app.integrations.billers.aquaco import AquaCoAdapter
from app.integrations.billers.base import BillerAdapter
from app.integrations.billers.config import (
    get_aquaco_base_url,
    get_biller_timeout,
    get_electroco_base_url,
    get_electroco_signing_secret,
    get_topupnet_base_url,
)
from app.integrations.billers.electroco import ElectroCoAdapter
from app.integrations.billers.topupnet import TopUpNetAdapter
from app.models.biller import Biller


class UnsupportedBiller(Exception):
    pass


# Backwards-compatible alias for the pre-rename exception name.
UnsupportedBillerError = UnsupportedBiller


class BillerGateway:
    """Resolve a biller code to its integration adapter."""

    def __init__(
        self,
        adapter_factories: dict[str, Callable[[], BillerAdapter]] | None = None,
    ) -> None:
        self._factories = adapter_factories or {
            "ELECTROCO": self._build_electroco,
            "AQUACO": self._build_aquaco,
            "TOPUPNET": self._build_topupnet,
        }
        self._adapters: dict[str, BillerAdapter] = {}

    @staticmethod
    def _build_electroco() -> BillerAdapter:
        return ElectroCoAdapter(
            base_url=get_electroco_base_url(),
            signing_secret=get_electroco_signing_secret(),
            timeout=get_biller_timeout(),
        )

    @staticmethod
    def _build_aquaco() -> BillerAdapter:
        return AquaCoAdapter(
            base_url=get_aquaco_base_url(),
            timeout=get_biller_timeout(),
        )


    @staticmethod
    def _build_topupnet() -> BillerAdapter:
        return TopUpNetAdapter(
            base_url=get_topupnet_base_url(),
            timeout=get_biller_timeout(),
        )

    def get_adapter(self, biller: Biller) -> BillerAdapter:
        code = biller.code.strip().upper()

        if code not in self._factories:
            raise UnsupportedBiller(
                f"No integration is configured for biller {biller.code!r}."
            )

        if code not in self._adapters:
            self._adapters[code] = self._factories[code]()

        return self._adapters[code]


def get_biller_gateway() -> BillerGateway:
    return BillerGateway()
