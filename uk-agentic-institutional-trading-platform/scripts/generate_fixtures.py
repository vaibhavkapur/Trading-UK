#!/usr/bin/env python3
"""Deterministic generator for the flagship's synthetic scenario fixtures.

Writes the instrument master, the golden market snapshot and the fictional
GBP 10m seed portfolio. Everything is synthetic: prices are invented inputs
for a simulation, not market observations, forecasts or recommendations.
``--check`` verifies the committed files match what this script generates.

``venue_ids`` holds every sibling-native identifier an adapter needs, so
identifier translation lives in one reviewed place instead of being guessed
from symbols.
"""

from __future__ import annotations

import json
import sys
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures"
SCENARIO_ID = "golden-2026-11-30"
SCENARIO_CLOCK = "2026-11-30T09:30:00Z"
QUOTE_TIME = "2026-11-30T09:29:45Z"
PORTFOLIO_ID = "PF-DEMO-001"
ACCOUNT_ID = "ACC-DEMO-GBP-001"
TARGET_NAV = Decimal("10000000.00")
PROVENANCE = {
    "source_id": "ukt-synthetic-generator-v1",
    "synthetic": True,
    "note": "Invented simulation inputs; not market data, not investment advice.",
}

D = Decimal


def equity(iid: str, symbol: str, name: str, tick: str, venue_ids: Dict[str, str], *, asset_class: str = "EQUITY",
           quote_unit: str = "GBX", settle: str = "GBP", calendar: str = "XLON-SYNTHETIC-2026") -> Dict[str, Any]:
    return {
        "instrument_id": iid, "symbol": symbol, "name": name, "asset_class": asset_class,
        "venue_ids": venue_ids, "quote_unit": quote_unit, "settlement_currency": settle,
        "tick_size": tick, "lot_size": "1", "multiplier": "1", "calendar": calendar,
    }


def lse_ids(symbol: str, *, t212: str, isin: str, con_id: str, uic: str, saxo_type: str = "Stock",
            risk: str = "", surveillance: bool = True) -> Dict[str, str]:
    """Sibling-native identifiers for an LSE-listed cash security.

    ``ibkr`` is an IBKR conId, ``saxo`` is ``<Uic>:<AssetType>``, ``trading212``
    is the T212 ticker; the remaining keys use the ``SYMBOL.L`` convention the
    router, FIX, TCA, policy and surveillance siblings share. All are synthetic.
    """
    ids = {
        "XLON": f"{symbol}.L",
        "TRQX": f"{symbol}.L",
        "CHIX": f"{symbol}.L",
        "ibkr": con_id,
        "trading212": t212,
        "saxo": f"{uic}:{saxo_type}",
        "gateway": f"{symbol}.L",
        "router": f"{symbol}.L",
        "fix": f"{symbol}.L",
        "tca": f"{symbol}.L",
        "policy": f"{symbol}.L",
        "ledger": f"{symbol}.L",
        "isin": isin,
    }
    # Research-side identifiers (MCP servers and the reference workflow) use
    # upper-case keys so they cannot be confused with execution-side ids.
    ids.update({"IBKR": f"{symbol}.L", "T212": t212, "SAXO": f"{uic}:{saxo_type}", "mbatp": f"LSE:{symbol}"})
    if surveillance:
        ids["surveillance"] = f"{symbol}.L"
    if risk:
        ids["risk_factor"] = risk
    return ids


INSTRUMENTS: List[Dict[str, Any]] = [
    equity("EQ.AZN.XLON", "AZN", "AstraZeneca PLC (synthetic)", "2",
           lse_ids("AZN", t212="AZNl_EQ", isin="GB0009895292", con_id="26559802", uic="211", risk="AZN.L")),
    equity("EQ.HSBA.XLON", "HSBA", "HSBC Holdings PLC (synthetic)", "0.2",
           lse_ids("HSBA", t212="HSBAl_EQ", isin="GB0005405286", con_id="26559803", uic="1489", risk="HSBA.L")),
    equity("EQ.SHEL.XLON", "SHEL", "Shell PLC (synthetic)", "0.5",
           lse_ids("SHEL", t212="SHELl_EQ", isin="GB00BP6MXD84", con_id="26559801", uic="3021", risk="SHEL.L")),
    equity("EQ.VOD.XLON", "VOD", "Vodafone Group PLC (synthetic)", "0.02",
           lse_ids("VOD", t212="VODl_EQ", isin="GB00BH4HKS39", con_id="26559804", uic="214", risk="VOD.L")),
    equity("EQ.ULVR.XLON", "ULVR", "Unilever PLC (synthetic)", "1",
           lse_ids("ULVR", t212="ULVRl_EQ", isin="GB00B10RZP78", con_id="26559807", uic="215")),
    equity("EQ.BARC.XLON", "BARC", "Barclays PLC (synthetic)", "0.05",
           lse_ids("BARC", t212="BARCl_EQ", isin="GB0031348658", con_id="26559810", uic="216", risk="BARC.L")),
    equity("EQ.EMBARGO.XLON", "EMBARGO", "Synthetic restricted-list issuer", "0.5",
           lse_ids("EMBARGO", t212="EMBARGOl_EQ", isin="GB00SYNTHEMB0", con_id="26559899", uic="299", surveillance=False)),
    equity("ETF.ISF.XLON", "ISF", "Synthetic FTSE 100 UCITS ETF", "0.2",
           lse_ids("ISF", t212="ISFl_EQ", isin="IE0005042456", con_id="26559820", uic="15810", saxo_type="Etf"),
           asset_class="ETF"),
    equity("ETF.IGLT.XLON", "IGLT", "Synthetic UK Gilts UCITS ETF", "0.5",
           lse_ids("IGLT", t212="IGLTl_EQ", isin="IE00B1FZSB30", con_id="26559821", uic="221", saxo_type="Etf"),
           asset_class="ETF"),
    equity("EQ.SAP.XETR", "SAP", "SAP SE (synthetic)", "0.05",
           {"XETR": "SAP.DE", "router": "SAP.DE", "tca": "SAP.DE", "ledger": "SAP.DE", "saxo": "230:Stock",
            "isin": "DE0007164600"},
           quote_unit="EUR", settle="EUR", calendar="XETR-SYNTHETIC-2026"),
    equity("EQ.ASML.XAMS", "ASML", "ASML Holding NV (synthetic)", "0.1",
           {"XAMS": "ASML.AS", "risk_factor": "ASML.AS", "ledger": "ASML.AS", "isin": "NL0010273215"},
           quote_unit="EUR", settle="EUR", calendar="XAMS-SYNTHETIC-2026"),
    equity("EQ.MSFT.XNAS", "MSFT", "Microsoft Corp (synthetic)", "0.01",
           {"XNAS": "MSFT", "risk_factor": "MSFT.US", "ledger": "MSFT", "IBKR": "MSFT", "isin": "US5949181045"},
           quote_unit="USD", settle="USD", calendar="XNAS-SYNTHETIC-2026"),
    {
        "instrument_id": "GILT.UKT-4.125-2028", "symbol": "UKT 4.125% 22/07/2028",
        "name": "UK Treasury 4.125% 2028 (synthetic conventional gilt)", "asset_class": "GILT",
        "venue_ids": {"gilts": "UKT_4.125_2028"},
        "quote_unit": "GBP", "settlement_currency": "GBP", "tick_size": "0.01", "lot_size": "1",
        "multiplier": "0.01", "expiry": "2028-07-22", "calendar": "XLON-SYNTHETIC-2026",
    },
    {
        "instrument_id": "GILT.UKT-4.5-2036", "symbol": "UKT 4.500% 07/09/2036",
        "name": "UK Treasury 4.5% 2036 (synthetic conventional gilt)", "asset_class": "GILT",
        "venue_ids": {"gilts": "UKT_4.5_2036"},
        "quote_unit": "GBP", "settlement_currency": "GBP", "tick_size": "0.01", "lot_size": "1",
        "multiplier": "0.01", "expiry": "2036-09-07", "calendar": "XLON-SYNTHETIC-2026",
    },
    {
        "instrument_id": "GILT.UKT-4.75-2056", "symbol": "UKT 4.750% 22/10/2056",
        "name": "UK Treasury 4.75% 2056 (synthetic conventional gilt)", "asset_class": "GILT",
        "venue_ids": {"gilts": "UKT_4.75_2056"},
        "quote_unit": "GBP", "settlement_currency": "GBP", "tick_size": "0.01", "lot_size": "1",
        "multiplier": "0.01", "expiry": "2056-10-22", "calendar": "XLON-SYNTHETIC-2026",
    },
    {
        "instrument_id": "FX.GBPUSD", "symbol": "GBP/USD", "name": "Sterling / US dollar spot (USD per 1 GBP)",
        "asset_class": "FX", "venue_ids": {"oanda": "GBP_USD", "gateway": "GBP_USD", "saxo": "31:FxSpot", "SAXO": "31:FxSpot",
                                            "OANDA": "GBP_USD", "IG": "CS.D.GBPUSD.TODAY.IP"},
        "quote_unit": "USD", "settlement_currency": "USD", "tick_size": "0.00001", "lot_size": "1",
        "multiplier": "1", "calendar": "FX-24x5-SYNTHETIC",
    },
    {
        "instrument_id": "FX.EURGBP", "symbol": "EUR/GBP", "name": "Euro / sterling spot (GBP per 1 EUR)",
        "asset_class": "FX", "venue_ids": {"oanda": "EUR_GBP", "gateway": "EUR_GBP", "router": "EUR/GBP",
                                            "saxo": "21:FxSpot", "SAXO": "21:FxSpot", "OANDA": "EUR_GBP", "IG": "CS.D.EURGBP.CFD.IP"},
        "quote_unit": "GBP", "settlement_currency": "GBP", "tick_size": "0.00001", "lot_size": "1",
        "multiplier": "1", "calendar": "FX-24x5-SYNTHETIC",
    },
    {
        "instrument_id": "OPT.UKX-DEC26-P8000", "symbol": "UKX DEC26 8000 PUT",
        "name": "Synthetic FTSE 100 European put, strike 8000, GBP 10 per index point", "asset_class": "OPTION",
        "venue_ids": {"risk_factor": "UKX_DEC26_P8000", "options": "UKX"},
        "quote_unit": "GBP", "settlement_currency": "GBP", "tick_size": "0.5", "lot_size": "1",
        "multiplier": "10", "expiry": "2026-12-18", "calendar": "XLON-SYNTHETIC-2026",
    },
    {
        "instrument_id": "MTL.CU-3M", "symbol": "LME CU 3M", "name": "Synthetic LME-style copper 3-month forward",
        "asset_class": "METAL_FORWARD", "venue_ids": {"metals": "CU"},
        "quote_unit": "USD", "settlement_currency": "USD", "tick_size": "0.5", "lot_size": "1",
        "multiplier": "25", "expiry": "2027-02-26", "calendar": "XLME-SYNTHETIC-2026",
    },
    {
        "instrument_id": "CFD.FTSE100.IG", "symbol": "FTSE 100 CFD",
        "name": "Synthetic FTSE 100 cash CFD (GBP 10 per index point)", "asset_class": "CFD",
        "venue_ids": {"ig": "IX.D.FTSE.CFD.IP", "gateway": "IX.D.FTSE.CFD.IP", "IG": "IX.D.FTSE.CFD.IP"},
        "quote_unit": "GBP", "settlement_currency": "GBP", "tick_size": "0.1", "lot_size": "1",
        "multiplier": "10", "calendar": "XLON-SYNTHETIC-2026",
    },
    {
        "instrument_id": "SB.FTSE100.IG", "symbol": "FTSE 100 spread bet",
        "name": "Synthetic FTSE 100 daily spread bet (stake in GBP per point)", "asset_class": "SPREAD_BET",
        "venue_ids": {"ig": "IX.D.FTSE.DAILY.IP", "IG": "IX.D.FTSE.DAILY.IP"},
        "quote_unit": "GBP", "settlement_currency": "GBP", "tick_size": "0.1", "lot_size": "0.5",
        "multiplier": "1", "calendar": "XLON-SYNTHETIC-2026",
    },
]

# instrument_id -> (bid, ask) in the instrument's quote unit.
QUOTES = {
    "EQ.AZN.XLON": ("10410", "10414"),
    "EQ.HSBA.XLON": ("879.8", "880.2"),
    "EQ.SHEL.XLON": ("2649.5", "2650.5"),
    "EQ.VOD.XLON": ("72.10", "72.14"),
    "EQ.ULVR.XLON": ("4499", "4501"),
    "EQ.BARC.XLON": ("309.95", "310.05"),
    "EQ.EMBARGO.XLON": ("100.0", "100.5"),
    "ETF.ISF.XLON": ("849.8", "850.2"),
    "ETF.IGLT.XLON": ("1049.5", "1050.5"),
    "EQ.SAP.XETR": ("214.95", "215.05"),
    "EQ.ASML.XAMS": ("639.9", "640.1"),
    "EQ.MSFT.XNAS": ("419.98", "420.02"),
    "GILT.UKT-4.125-2028": ("100.42", "100.46"),
    "GILT.UKT-4.5-2036": ("98.10", "98.16"),
    "GILT.UKT-4.75-2056": ("95.30", "95.40"),
    "FX.GBPUSD": ("1.26480", "1.26520"),
    "FX.EURGBP": ("0.83280", "0.83320"),
    "OPT.UKX-DEC26-P8000": ("61.0", "63.0"),
    "MTL.CU-3M": ("9450.0", "9452.0"),
    "CFD.FTSE100.IG": ("8245.0", "8246.0"),
    "SB.FTSE100.IG": ("8245.0", "8246.0"),
}
EXECUTABLE = {i["instrument_id"] for i in INSTRUMENTS if i["asset_class"] in ("EQUITY", "ETF")}

FX = [("GBP", "USD", "1.26480", "1.26520"), ("EUR", "GBP", "0.83280", "0.83320")]

# Seed holdings: (instrument_id, quantity, cost basis in settlement currency).
POSITIONS = [
    # Every seed holding maps onto a risk factor of the sibling risk engine
    # (project 28), so the opening risk report has full model coverage.
    ("EQ.AZN.XLON", "14000", "1400000.00"),
    ("EQ.HSBA.XLON", "170000", "1428000.00"),
    ("EQ.SHEL.XLON", "55000", "1430000.00"),
    ("EQ.VOD.XLON", "1200000", "900000.00"),
    ("EQ.BARC.XLON", "350000", "1015000.00"),
    ("EQ.ASML.XAMS", "900", "540000.00"),
    ("EQ.MSFT.XNAS", "1500", "600000.00"),
]
FOREIGN_CASH = [("USD", "650000.00"), ("EUR", "420000.00")]

# Fixed income is represented by the gilt-ladder overlay below: the sibling
# ledger (project 24) books cash securities only and has no accrued-interest
# accounts, so direct gilt holdings are analysed, not posted.
# Analytics-only overlay. These exposures are NOT posted to the equity-style
# ledger and are never summed into allocation percentages.
GILT_LADDER_OVERLAY = [
    {"instrument_id": "GILT.UKT-4.125-2028", "nominal": "300000", "purpose": "gilt ladder under evaluation"},
    {"instrument_id": "GILT.UKT-4.5-2036", "nominal": "300000", "purpose": "gilt ladder under evaluation"},
    {"instrument_id": "GILT.UKT-4.75-2056", "nominal": "300000", "purpose": "gilt ladder under evaluation"},
]
DERIVATIVE_OVERLAY = [
    {"instrument_id": "OPT.UKX-DEC26-P8000", "quantity": "20", "purpose": "index downside hedge (illustrative)"},
    {"instrument_id": "MTL.CU-3M", "quantity": "4", "purpose": "copper forward exposure (illustrative), lots of 25t"},
]


def mid(bid: str, ask: str) -> Decimal:
    return (D(bid) + D(ask)) / 2


def cents(value: Decimal) -> Decimal:
    return value.quantize(D("0.01"), rounding=ROUND_HALF_UP)


def to_gbp(amount: Decimal, currency: str) -> Decimal:
    if currency == "GBP":
        return amount
    if currency == "USD":
        return amount / mid(FX[0][2], FX[0][3])
    if currency == "EUR":
        return amount * mid(FX[1][2], FX[1][3])
    raise ValueError(currency)


def build() -> Dict[str, str]:
    by_id = {i["instrument_id"]: i for i in INSTRUMENTS}
    instruments_doc = {"schema_version": "1.0.0", "provenance": PROVENANCE, "instruments": INSTRUMENTS}

    quotes = []
    for instrument_id, (bid, ask) in QUOTES.items():
        instrument = by_id[instrument_id]
        quotes.append({
            "instrument_id": instrument_id, "bid": bid, "ask": ask, "last": str(mid(bid, ask)),
            "quote_unit": instrument["quote_unit"], "source_time": QUOTE_TIME, "received_time": QUOTE_TIME,
            "as_of": QUOTE_TIME, "quality": "OK" if instrument_id in EXECUTABLE else "INDICATIVE",
            "source_id": PROVENANCE["source_id"], "executable": instrument_id in EXECUTABLE,
        })
    fx_rates = [
        {"base": base, "quote": quote, "bid": bid, "ask": ask, "mid": str(mid(bid, ask)),
         "timestamp": QUOTE_TIME, "source_id": PROVENANCE["source_id"], "triangulation_path": []}
        for base, quote, bid, ask in FX
    ]
    snapshot_doc = {"snapshot_id": f"MS-{SCENARIO_ID}", "scenario_id": SCENARIO_ID, "scenario_clock": SCENARIO_CLOCK,
                    "as_of": QUOTE_TIME, "provenance": PROVENANCE, "quotes": quotes, "fx_rates": fx_rates}

    positions = []
    invested_gbp = D("0")
    for instrument_id, quantity, cost in POSITIONS:
        instrument = by_id[instrument_id]
        bid, ask = QUOTES[instrument_id]
        price = mid(bid, ask)
        unit = D("0.01") if instrument["quote_unit"] == "GBX" else D("1")
        value_native = D(quantity) * price * unit * D(instrument["multiplier"])
        invested_gbp += cents(to_gbp(value_native, instrument["settlement_currency"]))
        positions.append({"instrument_id": instrument_id, "quantity": quantity, "cost_basis": cost,
                          "settlement_currency": instrument["settlement_currency"]})
    foreign_cash_gbp = sum((cents(to_gbp(D(amount), ccy)) for ccy, amount in FOREIGN_CASH), D("0"))
    gbp_cash = TARGET_NAV - invested_gbp - foreign_cash_gbp
    if gbp_cash <= 0:
        raise SystemExit("seed portfolio exceeds the target NAV")
    cash = [{"currency": "GBP", "amount": str(cents(gbp_cash))}] + [
        {"currency": ccy, "amount": amount} for ccy, amount in FOREIGN_CASH
    ]
    portfolio_doc = {
        "portfolio_id": PORTFOLIO_ID, "account_id": ACCOUNT_ID, "base_currency": "GBP",
        "description": "Fictional GBP-base paper portfolio seeded at about GBP 10m of synthetic funds. "
                       "Values are simulation inputs, not an account balance or observed performance.",
        "seed_effective_time": "2026-11-30T08:00:00Z", "market_snapshot_id": snapshot_doc["snapshot_id"],
        "target_nav_gbp": str(TARGET_NAV), "cash": cash, "positions": positions,
        "gilt_ladder_overlay": GILT_LADDER_OVERLAY, "derivative_overlay": DERIVATIVE_OVERLAY,
        "overlay_note": "Overlay exposures are analysed by the gilt, options and metals engines. They are not "
                        "posted to the ledger and are excluded from ledger NAV and allocation percentages.",
        "provenance": PROVENANCE,
    }

    def dump(doc: Any) -> str:
        return json.dumps(doc, indent=2) + "\n"

    return {
        "instruments/instruments.json": dump(instruments_doc),
        f"market-data/{SCENARIO_ID}.json": dump(snapshot_doc),
        f"portfolios/{PORTFOLIO_ID}.json": dump(portfolio_doc),
    }


def main() -> int:
    check = "--check" in sys.argv[1:]
    drift = []
    for relative, text in build().items():
        path = FIXTURES / relative
        if check:
            if not path.is_file() or path.read_text(encoding="utf-8") != text:
                drift.append(relative)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            print(f"wrote fixtures/{relative}")
    if drift:
        print(f"fixture drift: {drift}; run scripts/generate_fixtures.py")
        return 1
    if check:
        print("fixtures match the generator")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
