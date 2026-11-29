"""Loads local offline fixtures (instruments, quotes, FX rates, accounts) into domain objects."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
import json
from pathlib import Path
from typing import Any, Dict

from .clock import Clock
from .domain.models import (
    AccountSnapshot,
    AccountType,
    AssetClass,
    BrokerId,
    BrokerInstrumentRef,
    DataFreshness,
    Instrument,
    ProductClass,
    Quote,
)
from .domain.money import CurrencyCode, FxRateTable, to_decimal


@dataclass
class LoadedFixtures:
    instruments: Dict[str, Instrument]
    quote_templates: Dict[str, Dict[str, Any]]
    fx_rates: FxRateTable
    accounts: Dict[BrokerId, AccountSnapshot]


def load_fixtures(fixtures_dir: Path, clock: Clock) -> LoadedFixtures:
    base = Path(fixtures_dir).resolve()
    now = clock.now_utc()

    # 1. Instruments
    inst_raw = json.loads((base / "instruments.json").read_text(encoding="utf-8"))
    instruments: Dict[str, Instrument] = {}
    for item in inst_raw["instruments"]:
        refs: Dict[BrokerId, BrokerInstrumentRef] = {}
        for bkey, rdata in item.get("broker_refs", {}).items():
            bid = BrokerId(bkey.lower())
            refs[bid] = BrokerInstrumentRef(
                broker=bid,
                native_id=str(rdata["native_id"]),
                native_symbol=str(rdata["native_symbol"]),
                exchange=str(rdata["exchange"]),
                metadata=dict(rdata.get("metadata", {})),
            )
        margin_raw = item.get("margin_rate")
        inst = Instrument(
            canonical_symbol=str(item["canonical_symbol"]),
            name=str(item["name"]),
            product_class=ProductClass(str(item["product_class"])),
            asset_class=AssetClass(str(item["asset_class"])),
            quote_currency=CurrencyCode(str(item["quote_currency"])),
            settlement_currency=CurrencyCode(str(item["settlement_currency"])),
            tick_size=to_decimal(item["tick_size"], field_name="tick_size"),
            lot_size=to_decimal(item["lot_size"], field_name="lot_size"),
            contract_multiplier=to_decimal(item.get("contract_multiplier", "1"), field_name="contract_multiplier"),
            isin=item.get("isin"),
            mic=str(item.get("mic", "XLON")),
            margin_rate=to_decimal(margin_raw, field_name="margin_rate") if margin_raw is not None else None,
            uk_stamp_duty_applicable=bool(item.get("uk_stamp_duty_applicable", False)),
            broker_refs=refs,
        )
        instruments[inst.canonical_symbol] = inst

    # 2. Quotes
    quotes_raw = json.loads((base / "quotes.json").read_text(encoding="utf-8"))
    quote_templates: Dict[str, Dict[str, Any]] = dict(quotes_raw["quotes"])

    # 3. FX rates
    fx_raw = json.loads((base / "fx_rates.json").read_text(encoding="utf-8"))
    rates_map = {
        CurrencyCode(k): to_decimal(v, field_name=f"fx[{k}]")
        for k, v in fx_raw["rates_to_gbp"].items()
    }
    fx_rates = FxRateTable(
        rates_map,
        as_of_utc=str(fx_raw["as_of_utc"]),
        base_currency=CurrencyCode(str(fx_raw.get("base_currency", "GBP"))),
    )

    # 4. Accounts
    acct_raw = json.loads((base / "accounts.json").read_text(encoding="utf-8"))
    accounts: Dict[BrokerId, AccountSnapshot] = {}
    for bkey, adata in acct_raw["accounts"].items():
        bid = BrokerId(bkey.lower())
        cash = {
            CurrencyCode(ck): to_decimal(cv, field_name=f"cash[{ck}]")
            for ck, cv in adata["cash_balances"].items()
        }
        accounts[bid] = AccountSnapshot(
            broker=bid,
            account_id=str(adata["account_id"]),
            account_type=AccountType(str(adata["account_type"])),
            base_currency=CurrencyCode(str(adata["base_currency"])),
            cash_balances=cash,
            margin_used_gbp=to_decimal(adata["margin_used_gbp"], field_name="margin_used_gbp"),
            margin_available_gbp=to_decimal(adata["margin_available_gbp"], field_name="margin_available_gbp"),
            as_of_utc=now,
        )

    return LoadedFixtures(
        instruments=instruments,
        quote_templates=quote_templates,
        fx_rates=fx_rates,
        accounts=accounts,
    )


def materialize_quote(
    broker: BrokerId,
    symbol: str,
    template: Dict[str, Any],
    clock: Clock,
    *,
    spread_bps_adjustment: Decimal = Decimal("0"),
    force_age_seconds: int | None = None,
    force_entitled: bool | None = None,
) -> Quote:
    """Create a broker-attributed Quote from a fixture template using the current UTC clock."""
    bid = to_decimal(template["bid"], field_name="bid")
    ask = to_decimal(template["ask"], field_name="ask")
    if spread_bps_adjustment != Decimal("0"):
        half = (ask - bid) * spread_bps_adjustment / Decimal("10000")
        bid = bid - half
        ask = ask + half
    age = force_age_seconds if force_age_seconds is not None else int(template.get("age_seconds", 1))
    entitled = force_entitled if force_entitled is not None else bool(template.get("entitled", True))
    freshness = DataFreshness(str(template.get("freshness", "REALTIME")))
    if not entitled:
        freshness = DataFreshness.UNENTITLED
    ts = clock.now_utc() - timedelta(seconds=age)
    return Quote(
        broker=broker,
        canonical_symbol=symbol,
        bid=bid,
        ask=ask,
        currency=CurrencyCode(str(template["currency"])),
        timestamp_utc=ts,
        entitled=entitled,
        freshness=freshness,
    )
