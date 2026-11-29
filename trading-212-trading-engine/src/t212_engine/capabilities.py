"""Explicit registry of Trading 212 beta API capabilities and unsupported surfaces."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Tuple

from t212_engine.errors import UnsupportedCapabilityError


@dataclass(frozen=True)
class CapabilityMatrix:
    """Recorded API capabilities and explicitly unsupported account/order features."""

    api_version: str = "v0-beta"
    auth_scheme: str = "HTTP Basic Auth (API_KEY:API_SECRET)"
    allowed_environments: Tuple[str, ...] = ("offline", "demo")
    blocked_environments: Tuple[str, ...] = ("live",)
    supported_account_types: Tuple[str, ...] = ("INVEST_DEMO", "ISA_DEMO")
    unsupported_account_types: Tuple[str, ...] = (
        "LIVE_INVEST",
        "LIVE_ISA",
        "CFD_DEMO",
        "CFD_LIVE",
        "SIPP",
    )
    supported_order_types: Tuple[str, ...] = (
        "MARKET",
        "LIMIT",
        "STOP",
        "STOP_LIMIT",
    )
    unsupported_order_types: Tuple[str, ...] = (
        "TRAILING_STOP",
        "OCO",
        "BRACKET",
        "VALUE_BASED_API_ORDER",
        "SHORT_SELL",
        "OPTIONS",
        "FUTURES",
        "CFD_ORDER",
    )
    supported_time_validities: Tuple[str, ...] = ("DAY", "GOOD_TILL_CANCEL")
    unsupported_features: Dict[str, str] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.unsupported_features is None:
            object.__setattr__(
                self,
                "unsupported_features",
                {
                    "STREAMING_QUOTES": (
                        "Trading 212 beta API does not provide a public streaming quote feed; "
                        "engine uses FixtureQuoteProvider and rate-limited REST polling."
                    ),
                    "SHORT_SELL": (
                        "Retail Invest/ISA equity accounts are long-only; selling more than held "
                        "position quantity is rejected."
                    ),
                    "LIVE_TRADING": (
                        "live.trading212.com is permanently blocked by the host allowlist."
                    ),
                    "CFD_ACCOUNTS": (
                        "CFD accounts and margin instruments are outside scope and unsupported."
                    ),
                    "PIE_REBALANCE_MUTATIONS": (
                        "Pie creation/rebalancing mutations are excluded from this prototype."
                    ),
                    "IDEMPOTENCY_KEY_HEADER": (
                        "Trading 212 v0 order POST endpoints do not guarantee client idempotency "
                        "keys; ambiguous HTTP outcomes trigger reconciliation before any retry."
                    ),
                },
            )

    def assert_account_type_supported(self, account_type: str) -> None:
        normalized = account_type.strip().upper()
        if normalized not in self.supported_account_types:
            raise UnsupportedCapabilityError(
                f"Account type {account_type!r} is unsupported. "
                f"Supported: {list(self.supported_account_types)}."
            )

    def assert_order_type_supported(self, order_type: str) -> None:
        normalized = order_type.strip().upper()
        if normalized not in self.supported_order_types:
            raise UnsupportedCapabilityError(
                f"Order type {order_type!r} is unsupported by Trading 212 equity beta API. "
                f"Supported: {list(self.supported_order_types)}."
            )

    def assert_time_validity_supported(self, time_validity: str) -> None:
        normalized = time_validity.strip().upper()
        if normalized not in self.supported_time_validities:
            raise UnsupportedCapabilityError(
                f"Time validity {time_validity!r} is unsupported. "
                f"Supported: {list(self.supported_time_validities)}."
            )

    def to_dict(self) -> Dict[str, object]:
        return {
            "api_version": self.api_version,
            "auth_scheme": self.auth_scheme,
            "allowed_environments": list(self.allowed_environments),
            "blocked_environments": list(self.blocked_environments),
            "supported_account_types": list(self.supported_account_types),
            "unsupported_account_types": list(self.unsupported_account_types),
            "supported_order_types": list(self.supported_order_types),
            "unsupported_order_types": list(self.unsupported_order_types),
            "supported_time_validities": list(self.supported_time_validities),
            "unsupported_features": dict(self.unsupported_features),
        }


DEFAULT_CAPABILITIES = CapabilityMatrix()
