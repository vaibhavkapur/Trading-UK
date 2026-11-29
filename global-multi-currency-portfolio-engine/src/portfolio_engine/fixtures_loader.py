"""Fixture loaders for offline simulation datasets with provenance metadata."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from portfolio_engine.config import EngineConfig
from portfolio_engine.engine import PortfolioEngine
from portfolio_engine.fx import FxRateGraph, FxRateQuote
from portfolio_engine.market_data import MarketPriceStore, PriceQuote
from portfolio_engine.models import Instrument, LedgerEvent, event_from_dict
from portfolio_engine.reconciliation import CustodianStatement


@dataclass(frozen=True)
class LoadedFixtures:
    instruments: List[Instrument]
    fx_quotes: List[FxRateQuote]
    price_quotes: List[PriceQuote]
    events: List[LedgerEvent]
    custodian: Optional[CustodianStatement]
    metadata: Dict[str, Any]


def _read_json(path: Path) -> Dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def load_fixtures_from_dir(fixtures_dir: Path) -> LoadedFixtures:
    """Load synthetic instruments, FX rates, prices, events, and optional custodian statement."""
    root = Path(fixtures_dir)
    inst_doc = _read_json(root / "instruments.json")
    fx_doc = _read_json(root / "fx_rates.json")
    px_doc = _read_json(root / "market_prices.json")
    evt_doc = _read_json(root / "events.json")

    instruments = [Instrument.from_dict(item) for item in inst_doc.get("instruments", [])]
    fx_lic = str(fx_doc.get("metadata", {}).get("licence", "CC0-1.0"))
    fx_quotes = [FxRateQuote.from_dict(item, default_licence=fx_lic) for item in fx_doc.get("rates", [])]
    px_lic = str(px_doc.get("metadata", {}).get("licence", "CC0-1.0"))
    price_quotes = [
        PriceQuote.from_dict(item, default_licence=px_lic) for item in px_doc.get("prices", [])
    ]
    events = [event_from_dict(item) for item in evt_doc.get("events", [])]

    custodian: Optional[CustodianStatement] = None
    cust_path = root / "custodian_statement.json"
    if cust_path.exists():
        custodian = CustodianStatement.from_dict(_read_json(cust_path))

    metadata = {
        "instruments": inst_doc.get("metadata", {}),
        "fx_rates": fx_doc.get("metadata", {}),
        "market_prices": px_doc.get("metadata", {}),
        "events": evt_doc.get("metadata", {}),
    }
    return LoadedFixtures(
        instruments=instruments,
        fx_quotes=fx_quotes,
        price_quotes=price_quotes,
        events=events,
        custodian=custodian,
        metadata=metadata,
    )


def build_engine_from_fixtures(
    fixtures_dir: Path,
    config: Optional[EngineConfig] = None,
) -> Tuple[PortfolioEngine, LoadedFixtures]:
    """Construct a populated PortfolioEngine from a local fixture directory."""
    cfg = config or EngineConfig()
    loaded = load_fixtures_from_dir(fixtures_dir)
    fx_graph = FxRateGraph(
        quotes=loaded.fx_quotes,
        max_staleness_hours=cfg.max_fx_staleness_hours,
        internal_scale=cfg.internal_scale,
    )
    price_store = MarketPriceStore(
        quotes=loaded.price_quotes,
        max_staleness_hours=cfg.max_price_staleness_hours,
    )
    engine = PortfolioEngine(
        config=cfg,
        fx_graph=fx_graph,
        price_store=price_store,
        instruments=loaded.instruments,
    )
    engine.apply_events(loaded.events)
    return engine, loaded
