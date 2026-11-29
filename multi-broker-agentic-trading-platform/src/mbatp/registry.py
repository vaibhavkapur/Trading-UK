"""Broker capability registry with paper-only enforcement and explicit account rules."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from mbatp.models import (
    BrokerAccountSpec,
    BrokerCapability,
    OrderType,
    TradingMode,
    to_decimal,
)
from mbatp.network_policy import NetworkPolicy


class BrokerRegistryError(ValueError):
    """Raised when broker registration or lookup violates safety or capability rules."""


class BrokerCapabilityRegistry:
    """Authoritative registry of supported paper brokers, accounts, and capabilities."""

    def __init__(
        self,
        brokers: Dict[str, BrokerCapability],
        registry_version: str,
        network_policy: Optional[NetworkPolicy] = None,
    ) -> None:
        self.registry_version = registry_version
        self._brokers: Dict[str, BrokerCapability] = {}
        self._network_policy = network_policy
        for cap in brokers.values():
            self.register(cap)

    @classmethod
    def from_file(
        cls,
        path: Path,
        network_policy: Optional[NetworkPolicy] = None,
    ) -> "BrokerCapabilityRegistry":
        raw = json.loads(path.read_text(encoding="utf-8"))
        return cls.from_dict(raw, network_policy=network_policy)

    @classmethod
    def from_dict(
        cls,
        raw: Dict[str, object],
        network_policy: Optional[NetworkPolicy] = None,
    ) -> "BrokerCapabilityRegistry":
        registry_version = str(raw["registry_version"])
        brokers: Dict[str, BrokerCapability] = {}
        for item in raw["brokers"]:  # type: ignore[index]
            mode = TradingMode(item["mode"])
            accounts = tuple(
                BrokerAccountSpec(
                    account_id=str(acc["account_id"]),
                    currency=str(acc["currency"]),
                    mode=TradingMode(acc["mode"]),
                    enabled=bool(acc.get("enabled", True)),
                )
                for acc in item["accounts"]
            )
            cap = BrokerCapability(
                broker_id=str(item["broker_id"]),
                display_name=str(item["display_name"]),
                mode=mode,
                endpoint=str(item["endpoint"]),
                supported_currencies=tuple(item["supported_currencies"]),
                supported_order_types=tuple(OrderType(t) for t in item["supported_order_types"]),
                supported_instruments=tuple(item["supported_instruments"]),
                commission_flat_gbp=to_decimal(item["commission_flat_gbp"], "commission_flat_gbp"),
                estimated_spread_bps=to_decimal(item["estimated_spread_bps"], "estimated_spread_bps"),
                lot_size=to_decimal(item["lot_size"], "lot_size"),
                tick_size=to_decimal(item["tick_size"], "tick_size"),
                max_order_notional_gbp=to_decimal(
                    item["max_order_notional_gbp"], "max_order_notional_gbp"
                ),
                accounts=accounts,
            )
            brokers[cap.broker_id] = cap
        return cls(brokers=brokers, registry_version=registry_version, network_policy=network_policy)

    def register(self, capability: BrokerCapability) -> None:
        if capability.mode == TradingMode.LIVE:
            raise BrokerRegistryError(
                f"Live broker registration is strictly prohibited: {capability.broker_id!r}"
            )
        for acc in capability.accounts:
            if acc.mode == TradingMode.LIVE:
                raise BrokerRegistryError(
                    f"Live account registration is strictly prohibited: {acc.account_id!r}"
                )
        if self._network_policy is not None:
            self._network_policy.assert_allowed(capability.endpoint)
        self._brokers[capability.broker_id] = capability

    def get(self, broker_id: str) -> BrokerCapability:
        if broker_id not in self._brokers:
            raise BrokerRegistryError(f"Unknown broker_id: {broker_id!r}")
        return self._brokers[broker_id]

    def list_brokers(self) -> Tuple[BrokerCapability, ...]:
        return tuple(self._brokers[k] for k in sorted(self._brokers.keys()))

    def validate_explicit_account(self, broker_id: str, account_id: str) -> BrokerAccountSpec:
        if not account_id or not account_id.strip():
            raise BrokerRegistryError("Explicit account_id is required; implicit routing is forbidden")
        cap = self.get(broker_id)
        acc = cap.get_account(account_id)
        if acc is None:
            raise BrokerRegistryError(
                f"Account {account_id!r} is not registered under broker {broker_id!r}"
            )
        if not acc.enabled:
            raise BrokerRegistryError(
                f"Account {account_id!r} under broker {broker_id!r} is disabled"
            )
        if acc.mode == TradingMode.LIVE:
            raise BrokerRegistryError(f"Account {account_id!r} is marked LIVE and prohibited")
        return acc

    def brokers_supporting(self, instrument: str) -> List[BrokerCapability]:
        return [
            cap
            for cap in self.list_brokers()
            if instrument in cap.supported_instruments
        ]
