"""Contract resolver, TTL cache, ambiguity guards, and tick-size validation."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
import json
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from ib_engine.clock import Clock, SystemClock
from ib_engine.models import ContractQuery, ContractSpec


class ContractResolutionError(Exception):
    """Base error for contract resolution failures."""


class ContractNotFoundError(ContractResolutionError):
    """Raised when no contract matches the query."""


class AmbiguousContractError(ContractResolutionError):
    """Raised when multiple contracts match the query, blocking unsafe execution."""

    def __init__(self, query: ContractQuery, candidates: Sequence[ContractSpec]) -> None:
        self.query = query
        self.candidates = tuple(candidates)
        summary = ", ".join(
            f"{c.symbol}(conId={c.con_id}, {c.primary_exchange}/{c.currency})" for c in candidates
        )
        super().__init__(f"Ambiguous contract query {query.cache_key()}: matched {len(candidates)} [{summary}]")


class ContractPermissionError(ContractResolutionError):
    """Raised when required trading or market-data permissions are absent."""


def load_contracts_fixture(path: str | Path) -> List[ContractSpec]:
    """Load synthetic/redistributable ContractSpec definitions from JSON."""
    with Path(path).open("r", encoding="utf-8") as handle:
        raw_items = json.load(handle)

    contracts: List[ContractSpec] = []
    for item in raw_items:
        contracts.append(
            ContractSpec(
                con_id=int(item["con_id"]),
                symbol=str(item["symbol"]).upper(),
                local_symbol=str(item.get("local_symbol", item["symbol"])).upper(),
                sec_type=str(item["sec_type"]).upper(),
                exchange=str(item["exchange"]).upper(),
                primary_exchange=str(item["primary_exchange"]).upper(),
                currency=str(item["currency"]).upper(),
                settlement_currency=str(item.get("settlement_currency", item["currency"])).upper(),
                price_multiplier=Decimal(str(item.get("price_multiplier", "1"))),
                min_tick=Decimal(str(item["min_tick"])),
                min_size=Decimal(str(item.get("min_size", "1"))),
                lot_size=Decimal(str(item.get("lot_size", "1"))),
                trading_permissions=tuple(str(p) for p in item.get("trading_permissions", [])),
                market_data_entitled=bool(item.get("market_data_entitled", True)),
                stamp_duty_applicable=bool(item.get("stamp_duty_applicable", False)),
                status=str(item.get("status", "ACTIVE")).upper(),
                description=str(item.get("description", "")),
            )
        )
    return contracts


def is_valid_tick(price: Decimal, min_tick: Decimal) -> bool:
    """Return True if price is a positive exact multiple of min_tick."""
    if price <= 0 or min_tick <= 0:
        return False
    remainder = price % min_tick
    return remainder == Decimal("0")


def required_trade_permission(contract: ContractSpec) -> str:
    """Determine the required trading permission code for an instrument."""
    if contract.sec_type == "CASH":
        return "FX_TRADE"
    if contract.primary_exchange == "LSE" or contract.settlement_currency == "GBP":
        return "UK_STK_TRADE"
    if contract.settlement_currency == "USD":
        return "US_STK_TRADE"
    return f"{contract.sec_type}_TRADE"


@dataclass
class _CacheEntry:
    contract: ContractSpec
    expires_at: datetime


class ContractResolver:
    """Resolves instruments unambiguously with TTL caching and permission validation."""

    def __init__(
        self,
        contracts: Iterable[ContractSpec] = (),
        *,
        clock: Optional[Clock] = None,
        cache_ttl_seconds: float = 3600.0,
    ) -> None:
        self._clock = clock or SystemClock()
        self._ttl = timedelta(seconds=cache_ttl_seconds)
        self._catalog: Dict[int, ContractSpec] = {}
        self._cache: Dict[Tuple, _CacheEntry] = {}
        self.cache_hits = 0
        self.cache_misses = 0
        for contract in contracts:
            self.register(contract)

    def register(self, contract: ContractSpec) -> None:
        """Add or update a contract in the resolver catalog."""
        self._catalog[contract.con_id] = contract
        # Clear query cache when catalog changes
        self._cache.clear()

    def all_contracts(self) -> List[ContractSpec]:
        return list(self._catalog.values())

    def get_by_con_id(self, con_id: int) -> ContractSpec:
        if con_id not in self._catalog:
            raise ContractNotFoundError(f"Unknown conId={con_id}")
        return self._catalog[con_id]

    def resolve(self, query: ContractQuery, *, bypass_cache: bool = False) -> ContractSpec:
        """Resolve a ContractQuery to exactly one ContractSpec, rejecting ambiguity."""
        now = self._clock.now()
        key = query.cache_key()

        if not bypass_cache and key in self._cache:
            entry = self._cache[key]
            if now <= entry.expires_at:
                self.cache_hits += 1
                return entry.contract
            del self._cache[key]

        self.cache_misses += 1
        matches = self._match_catalog(query)

        if len(matches) == 0:
            raise ContractNotFoundError(f"No contract found for query {key}")
        if len(matches) > 1:
            raise AmbiguousContractError(query, matches)

        resolved = matches[0]
        self._cache[key] = _CacheEntry(contract=resolved, expires_at=now + self._ttl)
        return resolved

    def validate_trade_eligibility(
        self,
        contract: ContractSpec,
        *,
        require_market_data: bool = True,
    ) -> None:
        """Verify contract status, trading permissions, and market-data entitlement."""
        if contract.status != "ACTIVE":
            raise ContractPermissionError(
                f"Contract {contract.symbol}(conId={contract.con_id}) status is {contract.status}, not ACTIVE."
            )
        if require_market_data and not contract.market_data_entitled:
            raise ContractPermissionError(
                f"Missing market-data entitlement for {contract.symbol}(conId={contract.con_id})."
            )
        req_perm = required_trade_permission(contract)
        if req_perm not in contract.trading_permissions:
            raise ContractPermissionError(
                f"Missing required trading permission {req_perm!r} for {contract.symbol}(conId={contract.con_id})."
            )

    def _match_catalog(self, query: ContractQuery) -> List[ContractSpec]:
        results: List[ContractSpec] = []
        for c in self._catalog.values():
            if query.con_id is not None and c.con_id != query.con_id:
                continue
            if query.symbol is not None and c.symbol != query.symbol.upper():
                continue
            if query.sec_type is not None and c.sec_type != query.sec_type.upper():
                continue
            if query.exchange is not None and c.exchange != query.exchange.upper():
                continue
            if query.primary_exchange is not None and c.primary_exchange != query.primary_exchange.upper():
                continue
            if query.currency is not None and c.currency != query.currency.upper():
                continue
            results.append(c)
        return results
