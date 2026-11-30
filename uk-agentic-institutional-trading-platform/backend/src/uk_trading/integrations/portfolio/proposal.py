"""Project 13 adapter: deterministic portfolio analysis and rebalance proposals.

Wraps ``ai-portfolio-management-agent`` (package ``portfolio_agent``). The
adapter translates flagship holdings, FX, constraints and an explicit risk
model into the sibling's own input contracts (through the sibling parsers),
runs the sibling valuation, constrained optimiser, narrative guard and
scenario suite, and translates the result back.

It only *proposes*. Nothing is routed or executed; every result carries
``approval_status = HUMAN_REVIEW_REQUIRED``.

Identifier and unit mapping
---------------------------
* sibling ticker = ``instrument_id.upper()`` (the sibling upper-cases tickers);
* GBP cash is the sibling line ``GBP_CASH`` (asset class ``cash``, price 1.00);
* prices are converted from the flagship ``quote_unit`` to the major currency
  (GBX -> GBP) and multiplied by the instrument ``multiplier`` (for example
  ``0.01`` for a gilt priced per GBP 100 nominal) before reaching the sibling;
* weights are fractions of NAV (``0.10`` = 10%), GBP amounts are pounds;
* asset classes: EQUITY -> equity, ETF -> etf, GILT -> fixed_income,
  CASH -> cash. Derivative and FX-pair products are unsupported.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from decimal import Decimal
from importlib import metadata
from typing import Any, Mapping, Optional, Sequence

from portfolio_agent.audit import generate_rebalance_proposal
from portfolio_agent.io_loader import (
    load_json,
    parse_market_data,
    parse_policy_config,
    parse_portfolio,
    parse_scenarios,
)
from portfolio_agent.models import (
    ConstraintReport,
    MarketDataSnapshot,
    PolicyConfig,
    PortfolioSnapshot,
    RebalanceProposal,
    RiskMetrics,
    ScenarioSpec,
    to_serializable,
)
from portfolio_agent.scenarios import run_scenario_suite
from portfolio_agent.valuation import evaluate_portfolio_valuation

from uk_trading.domain.errors import (
    CapabilityUnsupported,
    IntegrationFailure,
    MissingFX,
    MissingMarketData,
    PlatformError,
    StaleData,
    ValidationFailure,
)
from uk_trading.domain.hashing import canonical_hash, file_sha256
from uk_trading.domain.models import AdapterEvidence, AssetClass, FXRate
from uk_trading.domain.money import MINOR_UNITS, dec_str, major_currency, to_decimal, to_major
from uk_trading.integrations.base import IntegrationAdapter

CASH_ID = "GBP_CASH"
BASE_CURRENCY = "GBP"

_ASSET_CLASS_MAP = {
    AssetClass.EQUITY.value: "equity",
    AssetClass.ETF.value: "etf",
    AssetClass.GILT.value: "fixed_income",
    AssetClass.CASH.value: "cash",
}

# flagship constraint key -> (sibling policy section, sibling key)
_CONSTRAINT_KEYS = {
    "max_single_name_weight": ("constraints", "max_single_asset_weight"),
    "max_turnover": ("constraints", "max_one_way_turnover"),
    "min_cash_weight": ("constraints", "min_cash_weight"),
    "max_cash_weight": ("constraints", "max_cash_weight"),
    "max_non_gbp_exposure": ("constraints", "max_non_gbp_exposure"),
    "min_trade_gbp": ("optimizer", "min_trade_gbp"),
    "no_trade_drift_band": ("optimizer", "no_trade_drift_band"),
}
_CAP_KEYS = ("asset_class_caps", "sector_caps")

_MISSING_FX_CODES = {"MISSING_FX_RATE"}
_MISSING_PRICE_CODES = {"MISSING_PRICE", "NON_POSITIVE_PRICE", "NON_POSITIVE_FX_RATE"}
_STALE_CODES = {
    "STALE_PRICE",
    "STALE_FX_RATE",
    "FUTURE_PRICE_TIMESTAMP",
    "FUTURE_FX_TIMESTAMP",
    "SNAPSHOT_CLOCK_SKEW",
}

_MARKET_FIXTURES = {
    "base": "market_data_base.json",
    "missing_fx": "market_data_missing_fx.json",
    "stale_price": "market_data_stale_price.json",
}
_PORTFOLIO_FIXTURES = {"base": "portfolio_base.json", "no_trade": "portfolio_no_trade.json"}


def _iso(value: datetime, field: str) -> str:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValidationFailure(f"{field} must be a timezone-aware datetime")
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class PortfolioProposalService(IntegrationAdapter):
    project_number = 13
    project_dir = "ai-portfolio-management-agent"
    capability = "PortfolioProposalService"
    responsibility = "Portfolio analysis and rebalance proposals"
    required_proof = "constrained allocation (rebalance proposal) with provenance"
    operations = ["propose_rebalance", "propose_from_sibling_fixture"]
    limitations = [
        "proposal only: no order is created, routed or executed; approval_status is always HUMAN_REVIEW_REQUIRED",
        "long-only cash/equity/ETF/gilt holdings valued at market; options, CFDs, spread bets, metal forwards "
        "and FX-pair positions raise CapabilityUnsupported",
        "the caller must supply the risk model (annual volatilities, optional expected returns and correlations) "
        "for every holding and GBP_CASH; missing volatilities raise MissingMarketData, missing correlations are "
        "treated as zero by the sibling",
        "the sibling only reweights lines present in holdings; open a new position by passing a zero-quantity "
        "holding with a price",
        "trade quantities are continuous estimates rounded to 4 dp; lot/tick rounding and gilt accrued interest "
        "are left to the flagship order builder",
        "targets are weights rounded to 4 dp, so trade notionals do not net exactly to the stated cash movement "
        "(residual up to half a basis point of NAV per line; GBP 15.93 on the sibling fixture)",
        "min_cash_weight / max_cash_weight are applied by the sibling to every cash line (GBP, USD, EUR) and to "
        "total cash",
        "costs are sibling estimates: 5 bps commission, half the supplied spread, 50 bps SDRT on buys flagged "
        "uk_stamp_duty; flat/minimum broker fees are not modelled",
        "sibling asset_class_caps and sector_caps defaults are fixture-specific and are not applied unless the "
        "caller passes caps",
        "one staleness window (default 24h) applies to prices and FX; the sibling RebalanceProposal.created_at_utc "
        "uses the wall clock and is dropped from the result",
        "propose_from_sibling_fixture runs the sibling's own synthetic portfolio (UKX_ETF, AZN_SYN, SPX_ETF, "
        "EZU_ETF, TPX_ETF, IGLT_ETF, GLD_ETC, GBP_CASH; NAV about GBP 249k), not the flagship universe",
    ]

    # -- public operations -------------------------------------------------------

    def propose_rebalance(
        self,
        holdings: list[dict[str, Any]],
        cash_gbp: Decimal,
        constraints: dict[str, Any],
        as_of: datetime,
        *,
        risk_model: dict[str, Any],
        fx_rates: Optional[Sequence[FXRate]] = None,
        target_weights: Optional[Mapping[str, Any]] = None,
        scenarios: Optional[Sequence[Mapping[str, Any]]] = None,
        portfolio_id: str = "PF-DEMO-001",
        correlation_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """Constrained rebalance proposal for a flagship portfolio.

        ``holdings`` items: ``instrument_id``, ``asset_class`` (EQUITY | ETF |
        GILT | CASH), ``quantity``, ``price`` (in ``quote_unit``),
        ``quote_unit`` (GBX, GBP, USD, EUR, ...), ``price_time`` (aware
        datetime) and optionally ``multiplier``, ``name``, ``sector``,
        ``spread_bps`` and ``uk_stamp_duty``. ``constraints`` keys:
        ``max_single_name_weight``, ``max_turnover``, ``min_cash_weight``,
        ``max_cash_weight``, ``max_non_gbp_exposure``, ``asset_class_caps``,
        ``sector_caps``, ``min_trade_gbp``, ``no_trade_drift_band``,
        ``max_data_age_hours``; unspecified scalar limits use the sibling
        default policy and are reported in ``effective_constraints``.
        ``target_weights`` maps instrument ids (and ``GBP_CASH``) to target
        fractions summing to 1; when omitted the sibling-valued current
        allocation is the reference, so only constraint breaches are repaired.

        Raises ``MissingFX`` / ``MissingMarketData`` / ``StaleData`` /
        ``ValidationFailure`` / ``CapabilityUnsupported`` instead of valuing
        with a missing or stale input.
        """
        as_of_iso = _iso(as_of, "as_of")
        cash = self._decimal(cash_gbp, "cash_gbp")
        if cash < 0:
            raise ValidationFailure("cash_gbp must not be negative")
        if not isinstance(holdings, list):
            raise ValidationFailure("holdings must be a list of dictionaries")

        positions, prices, id_map, units = self._translate_holdings(holdings, cash, as_of_iso)
        fx_raw = self._translate_fx(fx_rates or (), as_of_iso)
        policy_raw, effective = self._policy_raw(constraints)
        risk_raw = self._translate_risk_model(risk_model, id_map)
        targets = self._translate_targets(target_weights, id_map)
        scenario_specs = self._translate_scenarios(scenarios, id_map)

        inputs_hash = canonical_hash(
            {
                "holdings": holdings,
                "cash_gbp": cash,
                "constraints": constraints,
                "as_of": as_of_iso,
                "risk_model": risk_model,
                "fx_rates": list(fx_rates or ()),
                "target_weights": dict(target_weights) if target_weights is not None else None,
                "scenarios": [dict(s) for s in scenarios] if scenarios is not None else None,
                "portfolio_id": portfolio_id,
            }
        )
        portfolio_raw = {
            "portfolio_id": portfolio_id,
            "portfolio_name": portfolio_id,
            "base_currency": BASE_CURRENCY,
            "as_of_utc": as_of_iso,
            "positions": positions,
        }
        market_raw = {
            "market_data_id": f"flagship-{inputs_hash[:12]}",
            "base_currency": BASE_CURRENCY,
            "as_of_utc": as_of_iso,
            "fx_rates_to_gbp": fx_raw,
            "prices": prices,
            "benchmark": {
                "benchmark_id": "flagship-target-weights",
                "benchmark_name": "Flagship target weights",
                "weights": targets if targets is not None else {positions[0]["ticker"]: "1"},
            },
            "risk_model": risk_raw,
        }
        try:
            policy = parse_policy_config(policy_raw)
            portfolio = parse_portfolio(portfolio_raw)
            market = parse_market_data(market_raw)
        except (ValueError, KeyError, ArithmeticError) as exc:
            raise ValidationFailure(f"sibling rejected the translated inputs: {exc}") from exc

        benchmark_source = "target_weights"
        if targets is None:
            # Reference = the sibling's own valuation of the current allocation.
            current = evaluate_portfolio_valuation(portfolio, market, policy)
            self._raise_for_blocking(current.issues, id_map)
            market_raw["benchmark"] = {
                "benchmark_id": "flagship-current-allocation",
                "benchmark_name": "Current allocation (no target weights supplied)",
                "weights": {ticker: str(weight) for ticker, weight in current.weights.items()},
            }
            market = parse_market_data(market_raw)
            benchmark_source = "current_allocation"

        return self._run(
            portfolio=portfolio,
            market=market,
            policy=policy,
            scenarios=scenario_specs,
            id_map=id_map,
            units=units,
            correlation_id=correlation_id or f"flagship-rebalance-{inputs_hash[:12]}",
            benchmark_source=benchmark_source,
            effective_constraints=effective,
            extra_provenance={"inputs_hash": inputs_hash, "input_source": "flagship"},
        )

    def propose_from_sibling_fixture(self, market: str = "base", portfolio: str = "base") -> dict[str, Any]:
        """Run the sibling's own fixtures (``base`` | ``missing_fx`` | ``stale_price`` market data).

        Identifiers in the result are sibling tickers. The failure fixtures
        raise ``MissingFX`` and ``StaleData`` respectively.
        """
        if market not in _MARKET_FIXTURES or portfolio not in _PORTFOLIO_FIXTURES:
            raise ValidationFailure(
                "unknown sibling fixture",
                details={"market": sorted(_MARKET_FIXTURES), "portfolio": sorted(_PORTFOLIO_FIXTURES)},
            )
        market_path = self.fixture_path("fixtures", _MARKET_FIXTURES[market])
        portfolio_path = self.fixture_path("fixtures", _PORTFOLIO_FIXTURES[portfolio])
        policy_path = self.fixture_path("configs", "default_policy.json")
        scenarios_path = self.fixture_path("fixtures", "scenarios.json")
        try:
            policy_raw = load_json(policy_path)
            policy = parse_policy_config(policy_raw)
            portfolio_snapshot = parse_portfolio(load_json(portfolio_path))
            market_snapshot = parse_market_data(load_json(market_path))
            scenario_specs = parse_scenarios(load_json(scenarios_path))
        except (ValueError, KeyError, OSError) as exc:
            raise IntegrationFailure(f"{self.capability}: sibling fixtures could not be loaded: {exc}") from exc
        id_map = {p.ticker: p.ticker for p in portfolio_snapshot.positions}
        units = {p.ticker: (p.currency, Decimal("1")) for p in portfolio_snapshot.positions}
        fixture_hashes = {
            f"fixtures/{_MARKET_FIXTURES[market]}": file_sha256(market_path),
            f"fixtures/{_PORTFOLIO_FIXTURES[portfolio]}": file_sha256(portfolio_path),
            "fixtures/scenarios.json": file_sha256(scenarios_path),
        }
        return self._run(
            portfolio=portfolio_snapshot,
            market=market_snapshot,
            policy=policy,
            scenarios=scenario_specs,
            id_map=id_map,
            units=units,
            correlation_id=f"flagship-fixture-{market}-{portfolio}",
            benchmark_source="sibling_fixture_benchmark",
            effective_constraints=self._effective_from_policy(policy_raw, source="sibling-default"),
            extra_provenance={
                "inputs_hash": canonical_hash(fixture_hashes),
                "input_source": "sibling-fixture",
                "fixture_sha256": fixture_hashes,
                "fixture_clock_utc": market_snapshot.as_of_utc,
            },
        )

    # -- translation: flagship -> sibling -------------------------------------------

    @staticmethod
    def _decimal(value: Any, field: str) -> Decimal:
        return to_decimal(value, field=field)

    def _translate_holdings(
        self, holdings: list[dict[str, Any]], cash: Decimal, as_of_iso: str
    ) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, str], dict[str, tuple[str, Decimal]]]:
        positions: list[dict[str, Any]] = []
        prices: dict[str, Any] = {}
        id_map: dict[str, str] = {}
        units: dict[str, tuple[str, Decimal]] = {}
        for index, holding in enumerate(holdings):
            if not isinstance(holding, dict):
                raise ValidationFailure(f"holdings[{index}] must be a dictionary")
            for key in ("instrument_id", "asset_class", "quantity"):
                if holding.get(key) in (None, ""):
                    raise ValidationFailure(f"holdings[{index}] is missing {key}")
            instrument_id = str(holding["instrument_id"])
            ticker = instrument_id.strip().upper()
            if ticker == CASH_ID or ticker in id_map:
                raise ValidationFailure(f"duplicate or reserved instrument_id {instrument_id!r}")
            asset_value = holding["asset_class"]
            asset_class = asset_value.value if isinstance(asset_value, AssetClass) else str(asset_value)
            if asset_class not in _ASSET_CLASS_MAP:
                raise CapabilityUnsupported(
                    f"asset class {asset_class} cannot be held in the sibling long-only weight model",
                    details={"instrument_id": instrument_id, "supported": sorted(_ASSET_CLASS_MAP)},
                )
            quantity = self._decimal(holding["quantity"], f"{instrument_id}.quantity")
            if quantity < 0:
                raise CapabilityUnsupported(
                    "short positions are not supported by the sibling long-only optimiser",
                    details={"instrument_id": instrument_id},
                )
            quote_unit = str(holding.get("quote_unit") or "")
            if holding.get("price") is None or not quote_unit:
                raise MissingMarketData(
                    f"no price/quote_unit supplied for {instrument_id}", details={"instrument_id": instrument_id}
                )
            if "/" in quote_unit or (quote_unit not in MINOR_UNITS and len(quote_unit) != 3):
                raise CapabilityUnsupported(
                    f"quote unit {quote_unit!r} is not a currency unit", details={"instrument_id": instrument_id}
                )
            price = self._decimal(holding["price"], f"{instrument_id}.price")
            multiplier = self._decimal(holding.get("multiplier", "1"), f"{instrument_id}.multiplier")
            if multiplier <= 0:
                raise ValidationFailure(f"{instrument_id}.multiplier must be positive")
            currency = major_currency(quote_unit)
            unit_price_major = to_major(price * multiplier, quote_unit)
            positions.append(
                {
                    "ticker": ticker,
                    "name": str(holding.get("name") or instrument_id),
                    "asset_class": _ASSET_CLASS_MAP[asset_class],
                    "sector": str(holding.get("sector") or "unclassified"),
                    "currency": currency,
                    "quantity": dec_str(quantity),
                    "uk_stamp_duty_applicable": bool(holding.get("uk_stamp_duty", False)),
                }
            )
            price_entry: dict[str, Any] = {
                "price": dec_str(unit_price_major),
                "currency": currency,
                "timestamp_utc": _iso(holding.get("price_time"), f"{instrument_id}.price_time"),
                "source": str(holding.get("source") or "flagship"),
            }
            if holding.get("spread_bps") is not None:
                # Analytics float inside the sibling cost model (documented tolerance 1e-8).
                price_entry["bid_ask_spread_bps"] = float(self._decimal(holding["spread_bps"], "spread_bps"))
            prices[ticker] = price_entry
            id_map[ticker] = instrument_id
            units[ticker] = (quote_unit, multiplier)

        positions.append(
            {
                "ticker": CASH_ID,
                "name": "GBP settlement cash",
                "asset_class": "cash",
                "sector": "cash",
                "currency": BASE_CURRENCY,
                "quantity": dec_str(cash),
                "uk_stamp_duty_applicable": False,
            }
        )
        prices[CASH_ID] = {
            "price": "1.00",
            "currency": BASE_CURRENCY,
            "bid_ask_spread_bps": 0.0,
            "timestamp_utc": as_of_iso,
            "source": "cash_par",
        }
        id_map[CASH_ID] = CASH_ID
        units[CASH_ID] = (BASE_CURRENCY, Decimal("1"))
        return positions, prices, id_map, units

    def _translate_fx(self, fx_rates: Sequence[FXRate], as_of_iso: str) -> dict[str, Any]:
        out: dict[str, Any] = {
            BASE_CURRENCY: {"rate": "1.000000", "timestamp_utc": as_of_iso, "source": "identity_base_currency"}
        }
        for rate in fx_rates:
            if not isinstance(rate, FXRate):
                raise ValidationFailure("fx_rates must contain FXRate contracts")
            if rate.quote == BASE_CURRENCY:
                currency, to_gbp = rate.base, rate.mid
            elif rate.base == BASE_CURRENCY:
                currency, to_gbp = rate.quote, Decimal("1") / rate.mid
            else:
                continue  # cross rates are not triangulated here
            if currency in out:
                raise ValidationFailure(f"more than one FX rate supplied for {currency}/GBP")
            out[currency] = {
                "rate": dec_str(to_gbp),
                "timestamp_utc": _iso(rate.timestamp, f"fx {currency} timestamp"),
                "source": rate.source_id,
            }
        return out

    def _default_policy_raw(self) -> dict[str, Any]:
        try:
            return load_json(self.fixture_path("configs", "default_policy.json"))
        except (ValueError, OSError) as exc:
            raise IntegrationFailure(f"{self.capability}: sibling default policy unreadable: {exc}") from exc

    def _policy_raw(self, constraints: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        if not isinstance(constraints, dict):
            raise ValidationFailure("constraints must be a dictionary")
        allowed = set(_CONSTRAINT_KEYS) | set(_CAP_KEYS) | {"max_data_age_hours"}
        unknown = sorted(set(constraints) - allowed)
        if unknown:
            raise ValidationFailure("unknown constraint keys", details={"unknown": unknown, "supported": sorted(allowed)})
        raw = json.loads(json.dumps(self._default_policy_raw()))
        raw["constraints"]["asset_class_caps"] = {}
        raw["constraints"]["sector_caps"] = {}
        sources: dict[str, str] = {}
        for key, (section, sibling_key) in _CONSTRAINT_KEYS.items():
            if key in constraints:
                value = self._decimal(constraints[key], f"constraints.{key}")
                if value < 0:
                    raise ValidationFailure(f"constraints.{key} must not be negative")
                raw[section][sibling_key] = dec_str(value)
                sources[key] = "caller"
            else:
                sources[key] = "sibling-default"
        for key in _CAP_KEYS:
            caps = constraints.get(key) or {}
            if not isinstance(caps, dict):
                raise ValidationFailure(f"constraints.{key} must be a dictionary")
            for name, cap in caps.items():
                label = name.value if isinstance(name, AssetClass) else str(name)
                if key == "asset_class_caps":
                    if label not in _ASSET_CLASS_MAP:
                        raise ValidationFailure(f"unknown asset class {label!r} in asset_class_caps")
                    label = _ASSET_CLASS_MAP[label]
                raw["constraints"][key][label] = dec_str(self._decimal(cap, f"constraints.{key}.{name}"))
            sources[key] = "caller" if caps else "not-applied"
        if "max_data_age_hours" in constraints:
            hours = self._decimal(constraints["max_data_age_hours"], "constraints.max_data_age_hours")
            if hours <= 0:
                raise ValidationFailure("constraints.max_data_age_hours must be positive")
            raw["data_quality"]["max_price_age_hours"] = float(hours)
            raw["data_quality"]["max_fx_age_hours"] = float(hours)
            sources["max_data_age_hours"] = "caller"
        else:
            sources["max_data_age_hours"] = "sibling-default"
        effective = self._effective_from_policy(raw, source=None)
        effective["sources"] = sources
        return raw, effective

    @staticmethod
    def _effective_from_policy(raw: Mapping[str, Any], source: Optional[str]) -> dict[str, Any]:
        reverse = {v: k for k, v in _ASSET_CLASS_MAP.items()}
        effective: dict[str, Any] = {
            key: str(raw[section][sibling_key]) for key, (section, sibling_key) in _CONSTRAINT_KEYS.items()
        }
        effective["asset_class_caps"] = {
            reverse.get(name, name): str(cap) for name, cap in sorted(raw["constraints"]["asset_class_caps"].items())
        }
        effective["sector_caps"] = {name: str(cap) for name, cap in sorted(raw["constraints"]["sector_caps"].items())}
        effective["max_data_age_hours"] = float(raw["data_quality"]["max_price_age_hours"])
        effective["long_only"] = bool(raw["constraints"]["long_only"])
        if source is not None:
            effective["sources"] = {key: source for key in list(_CONSTRAINT_KEYS) + list(_CAP_KEYS) + ["max_data_age_hours"]}
        return effective

    def _translate_risk_model(self, risk_model: dict[str, Any], id_map: dict[str, str]) -> dict[str, Any]:
        if not isinstance(risk_model, dict) or not isinstance(risk_model.get("volatilities"), dict):
            raise MissingMarketData("risk_model with annual volatilities is required")
        reverse = {original: ticker for ticker, original in id_map.items()}

        def _keyed(section: str) -> dict[str, float]:
            values = risk_model.get(section) or {}
            if not isinstance(values, dict):
                raise ValidationFailure(f"risk_model.{section} must be a dictionary")
            out: dict[str, float] = {}
            for key, value in values.items():
                if key not in reverse:
                    raise ValidationFailure(f"risk_model.{section} references unknown instrument {key!r}")
                out[reverse[key]] = self._number(value, f"risk_model.{section}.{key}")
            return out

        volatilities = _keyed("volatilities")
        missing = sorted(id_map[t] for t in id_map if t not in volatilities)
        if missing:
            raise MissingMarketData(
                "risk model has no volatility for some holdings", details={"missing_volatility": missing}
            )
        if any(v < 0 for v in volatilities.values()):
            raise ValidationFailure("risk model volatilities must not be negative")
        correlations: dict[str, dict[str, float]] = {}
        raw_corr = risk_model.get("correlations") or {}
        if not isinstance(raw_corr, dict):
            raise ValidationFailure("risk_model.correlations must be a dictionary")
        for row_key, row in raw_corr.items():
            if row_key not in reverse or not isinstance(row, dict):
                raise ValidationFailure(f"risk_model.correlations references unknown instrument {row_key!r}")
            for col_key, value in row.items():
                if col_key not in reverse:
                    raise ValidationFailure(f"risk_model.correlations references unknown instrument {col_key!r}")
                rho = self._number(value, f"risk_model.correlations.{row_key}.{col_key}")
                if not -1.0 <= rho <= 1.0:
                    raise ValidationFailure("risk model correlations must lie in [-1, 1]")
                correlations.setdefault(reverse[row_key], {})[reverse[col_key]] = rho
        return {
            "model_id": str(risk_model.get("model_id") or "flagship-supplied"),
            "horizon_years": 1.0,
            "expected_returns": _keyed("expected_returns"),
            "volatilities": volatilities,
            "return_uncertainty_se": _keyed("return_uncertainty_se"),
            "correlations": correlations,
        }

    @staticmethod
    def _number(value: Any, field: str) -> float:
        """Analytics inputs (volatility, correlation, shock) are floats inside the sibling."""
        if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
            raise ValidationFailure(f"{field} must be numeric")
        try:
            number = float(value)
        except ValueError as exc:
            raise ValidationFailure(f"{field} is not numeric") from exc
        if number != number or number in (float("inf"), float("-inf")):
            raise ValidationFailure(f"{field} must be finite")
        return number

    def _translate_targets(
        self, target_weights: Optional[Mapping[str, Any]], id_map: dict[str, str]
    ) -> Optional[dict[str, str]]:
        if target_weights is None:
            return None
        reverse = {original: ticker for ticker, original in id_map.items()}
        out: dict[str, str] = {}
        for key, value in target_weights.items():
            if key not in reverse:
                raise ValidationFailure(
                    f"target weight for {key!r} has no holding; add a zero-quantity holding with a price to open it"
                )
            weight = self._decimal(value, f"target_weights.{key}")
            if weight < 0:
                raise ValidationFailure("target weights must not be negative")
            out[reverse[key]] = dec_str(weight)
        return out

    def _translate_scenarios(
        self, scenarios: Optional[Sequence[Mapping[str, Any]]], id_map: dict[str, str]
    ) -> tuple[ScenarioSpec, ...]:
        if not scenarios:
            return ()
        reverse = {original: ticker for ticker, original in id_map.items()}
        raw: list[dict[str, Any]] = []
        for index, scenario in enumerate(scenarios):
            if not scenario.get("scenario_id"):
                raise ValidationFailure(f"scenarios[{index}] is missing scenario_id")
            shocks = scenario.get("asset_return_shocks") or {}
            unknown = sorted(k for k in shocks if k not in reverse)
            if unknown:
                raise ValidationFailure("scenario shocks reference unknown instruments", details={"unknown": unknown})
            raw.append(
                {
                    "scenario_id": str(scenario["scenario_id"]),
                    "name": str(scenario.get("name") or scenario["scenario_id"]),
                    "description": str(scenario.get("description") or ""),
                    "asset_return_shocks": {
                        reverse[k]: self._number(v, f"scenario shock {k}") for k, v in shocks.items()
                    },
                    "fx_shocks_to_gbp": {
                        str(k): self._number(v, f"scenario fx shock {k}")
                        for k, v in (scenario.get("fx_shocks_to_gbp") or {}).items()
                    },
                }
            )
        return parse_scenarios({"scenarios": raw})

    # -- sibling invocation and translation back ---------------------------------------

    def _raise_for_blocking(self, issues: Sequence[Any], id_map: dict[str, str]) -> None:
        blocking = [
            {"code": i.code, "subject": id_map.get(i.subject, i.subject), "message": i.message}
            for i in issues
            if i.blocking
        ]
        if not blocking:
            return
        codes = {b["code"] for b in blocking}
        details = {"issues": blocking, "codes": sorted(codes)}
        summary = "; ".join(b["message"] for b in blocking)
        if codes & _MISSING_FX_CODES:
            raise MissingFX(f"rebalance blocked: {summary}", details=details)
        if codes & _MISSING_PRICE_CODES:
            raise MissingMarketData(f"rebalance blocked: {summary}", details=details)
        if codes & _STALE_CODES:
            raise StaleData(f"rebalance blocked: {summary}", details=details)
        raise ValidationFailure(f"rebalance blocked: {summary}", details=details)

    def _run(
        self,
        *,
        portfolio: PortfolioSnapshot,
        market: MarketDataSnapshot,
        policy: PolicyConfig,
        scenarios: Sequence[ScenarioSpec],
        id_map: dict[str, str],
        units: dict[str, tuple[str, Decimal]],
        correlation_id: str,
        benchmark_source: str,
        effective_constraints: dict[str, Any],
        extra_provenance: dict[str, Any],
    ) -> dict[str, Any]:
        try:
            proposal: RebalanceProposal = generate_rebalance_proposal(
                portfolio, market, policy, correlation_id=correlation_id
            )
        except PlatformError:
            raise
        except Exception as exc:
            raise IntegrationFailure(
                f"{self.capability}: sibling proposal raised {type(exc).__name__}: {exc}"
            ) from exc
        valuation, optimisation = proposal.valuation, proposal.optimization
        self._raise_for_blocking(valuation.issues, id_map)
        if valuation.nav_gbp is None:
            raise IntegrationFailure(f"{self.capability}: sibling returned no NAV without a blocking issue")
        if proposal.approval_status != "HUMAN_REVIEW_REQUIRED" or policy.governance.allow_model_approval:
            raise IntegrationFailure(f"{self.capability}: sibling governance invariant violated")

        nav = valuation.nav_gbp
        targets = optimisation.target_weights or {}
        baseline: list[dict[str, Any]] = []
        proposed: list[dict[str, Any]] = []
        for holding in valuation.holdings:
            quote_unit, _multiplier = units[holding.ticker]
            current_weight = valuation.weights[holding.ticker]
            baseline.append(
                {
                    "instrument_id": id_map[holding.ticker],
                    "asset_class": holding.asset_class,
                    "sector": holding.sector,
                    "currency": holding.currency,
                    "quote_unit": quote_unit,
                    "quantity": dec_str(holding.quantity),
                    "unit_value_local": dec_str(holding.local_price),
                    "fx_rate_to_gbp": dec_str(holding.fx_rate_to_gbp),
                    "value_gbp": dec_str(holding.gbp_value),
                    "weight": dec_str(current_weight),
                    "reference_weight": dec_str(holding.benchmark_weight),
                }
            )
            target_weight = targets.get(holding.ticker, current_weight)
            proposed.append(
                {
                    "instrument_id": id_map[holding.ticker],
                    "weight": dec_str(target_weight),
                    "weight_change": dec_str(target_weight - current_weight),
                    "value_gbp": dec_str((nav * target_weight).quantize(Decimal("0.01"))),
                }
            )

        asset_class = {h.ticker: h.asset_class for h in valuation.holdings}
        trades: list[dict[str, Any]] = []
        cash_movements: list[dict[str, Any]] = []
        for order in optimisation.trades:
            if asset_class[order.ticker] == "cash":
                cash_movements.append(
                    {
                        "cash_id": id_map[order.ticker],
                        "currency": order.currency,
                        "direction": "INCREASE" if order.side == "BUY" else "DECREASE",
                        "amount_gbp": dec_str(order.trade_gbp),
                        "current_weight": dec_str(order.current_weight),
                        "target_weight": dec_str(order.target_weight),
                    }
                )
                continue
            quote_unit, multiplier = units[order.ticker]
            trades.append(
                {
                    "instrument_id": id_map[order.ticker],
                    "side": order.side,
                    "quantity": dec_str(abs(order.estimated_quantity_delta)),
                    "notional_gbp": dec_str(order.trade_gbp),
                    "reference_price": dec_str(self._to_quote_unit(order.local_price, quote_unit, multiplier)),
                    "quote_unit": quote_unit,
                    "currency": order.currency,
                    "fx_rate_to_gbp": dec_str(order.fx_rate_to_gbp),
                    "current_weight": dec_str(order.current_weight),
                    "target_weight": dec_str(order.target_weight),
                    "commission_gbp": dec_str(order.commission_gbp),
                    "spread_cost_gbp": dec_str(order.spread_cost_gbp),
                    "stamp_duty_gbp": dec_str(order.stamp_duty_gbp),
                    "estimated_cost_gbp": dec_str(order.total_cost_gbp),
                }
            )

        try:
            suite = run_scenario_suite(proposal, market, policy, tuple(scenarios))
        except Exception as exc:
            raise IntegrationFailure(f"{self.capability}: sibling scenario suite raised: {exc}") from exc
        baselines = [
            {
                "strategy": s.strategy_name,
                "expected_return": s.expected_return,
                "volatility": s.volatility,
                "tracking_error": s.tracking_error,
                "one_way_turnover": dec_str(s.one_way_turnover),
                "estimated_cost_gbp": dec_str(s.estimated_cost_gbp),
                "max_single_weight": dec_str(s.max_single_weight),
                "cash_weight": dec_str(s.cash_weight),
                "constraints_passed": s.constraints_passed,
                "violation_count": s.violation_count,
            }
            for s in suite.strategies
        ]
        scenario_results = [
            {
                "scenario_id": r.scenario_id,
                "scenario": r.scenario_name,
                "strategy": r.strategy_name,
                "return_pct": r.return_pct,
                "pnl_gbp": dec_str(r.pnl_gbp),
                "post_shock_nav_gbp": dec_str(r.post_shock_nav_gbp),
                "worst_contributor": id_map.get(r.worst_contributor_ticker, r.worst_contributor_ticker),
                "worst_contributor_gbp": dec_str(r.worst_contributor_gbp),
            }
            for r in suite.scenario_results
        ]

        narrative = proposal.narrative
        non_blocking = [
            {"code": i.code, "subject": id_map.get(i.subject, i.subject), "message": i.message}
            for i in valuation.issues
            if not i.blocking
        ]
        return {
            "status": proposal.status,
            "reason_codes": list(optimisation.reason_codes),
            "advisory_only": True,
            "execution": "NONE",
            "approval_status": proposal.approval_status,
            "execution_mode": proposal.execution_mode,
            "portfolio_id": valuation.portfolio_id,
            "as_of": valuation.as_of_utc,
            "base_currency": valuation.base_currency,
            "nav_gbp": dec_str(nav),
            "benchmark_source": benchmark_source,
            "baseline_allocation": baseline,
            "proposed_allocation": proposed,
            "proposed_trades": trades,
            "cash_movements": cash_movements,
            "constraint_checks": {
                "before": self._constraint_report(optimisation.current_constraints, id_map),
                "after": self._constraint_report(optimisation.target_constraints, id_map),
            },
            "effective_constraints": effective_constraints,
            "estimated_costs": {
                "total_gbp": dec_str(optimisation.estimated_total_cost_gbp),
                "bps_of_nav": optimisation.estimated_cost_bps,
                "one_way_turnover": dec_str(optimisation.one_way_turnover),
                "two_way_turnover": dec_str(optimisation.two_way_turnover),
            },
            "risk": {
                "before": self._risk(optimisation.current_risk),
                "after": self._risk(optimisation.target_risk),
                "model_id": market.risk_model.model_id,
                "note": "annualised parametric figures from the supplied covariance model; floats, tolerance 1e-6",
            },
            "baselines": baselines,
            "scenario_results": scenario_results,
            "notes": {
                "headline": narrative.headline,
                "summary": narrative.summary,
                "key_drivers": list(narrative.key_drivers),
                "risk_and_uncertainty": list(narrative.risk_and_uncertainty),
                "governance_notice": narrative.governance_notice,
                "narrative_provider": narrative.provider,
                "narrative_validated": narrative.validated,
                "narrative_fallback_used": narrative.fallback_used,
            },
            "missing_data": non_blocking,
            "solver": {
                "backend": optimisation.solver_backend,
                "iterations": optimisation.solver_iterations,
                "converged": optimisation.solver_converged,
                "constraint_repair_applied": optimisation.constraint_repair_applied,
                "net_utility_gain_bps": optimisation.net_utility_gain_bps,
            },
            "provenance": {
                **extra_provenance,
                "sibling_project": self.project_dir,
                "sibling_package": "portfolio_agent",
                "sibling_version": metadata.version("ai-portfolio-management-agent"),
                "sibling_proposal_id": proposal.proposal_id,
                "sibling_input_digest_sha256": proposal.input_digest_sha256,
                "correlation_id": proposal.correlation_id,
                "policy_name": proposal.policy_name,
                "policy_config_version": proposal.config_version,
                "default_policy_sha256": file_sha256(self.fixture_path("configs", "default_policy.json")),
                "market_data_id": market.market_data_id,
                "rounding": to_serializable(policy.rounding),
            },
        }

    @staticmethod
    def _to_quote_unit(local_price: Decimal, quote_unit: str, multiplier: Decimal) -> Decimal:
        price = local_price / multiplier
        if quote_unit in MINOR_UNITS:
            price = price * MINOR_UNITS[quote_unit][1]
        return price

    @staticmethod
    def _constraint_report(report: Optional[ConstraintReport], id_map: dict[str, str]) -> Optional[dict[str, Any]]:
        if report is None:
            return None

        def _name(name: str) -> str:
            prefix, _, subject = name.partition(":")
            return f"{prefix}:{id_map[subject]}" if subject in id_map else name

        return {
            "all_passed": report.all_passed,
            "violations": [_name(c.name) for c in report.violations],
            "checks": [
                {
                    "name": _name(c.name),
                    "category": c.category,
                    "value": dec_str(c.metric_value),
                    "operator": c.operator,
                    "limit": dec_str(c.limit_value),
                    "passed": c.passed,
                    "slack": dec_str(c.slack),
                }
                for c in report.checks
            ],
        }

    @staticmethod
    def _risk(metrics: Optional[RiskMetrics]) -> Optional[dict[str, Any]]:
        if metrics is None:
            return None
        return {
            "expected_return": metrics.expected_return,
            "expected_return_se": metrics.expected_return_se,
            "volatility": metrics.volatility,
            "tracking_error": metrics.tracking_error,
            "parametric_var_95_pct": metrics.parametric_var_95_pct,
            "parametric_var_95_gbp": dec_str(metrics.parametric_var_95_gbp)
            if metrics.parametric_var_95_gbp is not None
            else None,
            "effective_n": metrics.effective_n,
            "cash_weight": dec_str(metrics.cash_weight),
            "non_gbp_exposure": dec_str(metrics.non_gbp_exposure),
            "max_single_weight": dec_str(metrics.max_single_weight),
            "top3_weight": dec_str(metrics.top3_weight),
            "currency_exposure": {k: dec_str(v) for k, v in metrics.currency_exposure.items()},
            "asset_class_exposure": {k: dec_str(v) for k, v in metrics.asset_class_exposure.items()},
        }

    # -- contract ------------------------------------------------------------------------

    def self_check(self) -> AdapterEvidence:
        base = self.propose_from_sibling_fixture("base", "base")
        if base["status"] != "PROPOSED" or not base["constraint_checks"]["after"]["all_passed"]:
            raise IntegrationFailure(f"{self.capability}: sibling base fixture did not produce a compliant proposal")
        failures: dict[str, str] = {}
        for fixture, expected in (("missing_fx", MissingFX), ("stale_price", StaleData)):
            try:
                self.propose_from_sibling_fixture(fixture, "base")
            except expected as exc:
                failures[fixture] = exc.code
            else:
                raise IntegrationFailure(f"{self.capability}: sibling {fixture} fixture was not blocked")
        no_trade = self.propose_from_sibling_fixture("base", "no_trade")
        summary = {
            "fixture_clock_utc": base["provenance"]["fixture_clock_utc"],
            "nav_gbp": base["nav_gbp"],
            "status": base["status"],
            "reason_codes": base["reason_codes"],
            "trades": [
                {k: t[k] for k in ("instrument_id", "side", "quantity", "notional_gbp")}
                for t in base["proposed_trades"]
            ],
            "cash_movements": base["cash_movements"],
            "violations_before": len(base["constraint_checks"]["before"]["violations"]),
            "violations_after": len(base["constraint_checks"]["after"]["violations"]),
            "one_way_turnover": base["estimated_costs"]["one_way_turnover"],
            "estimated_cost_gbp": base["estimated_costs"]["total_gbp"],
            "sibling_input_digest_sha256": base["provenance"]["sibling_input_digest_sha256"],
            "missing_data_handling": failures,
            "no_trade_status": no_trade["status"],
            "approval_status": base["approval_status"],
            "as_of": base["as_of"],
        }
        return self.evidence(
            invoked=[
                "portfolio_agent.io_loader.parse_portfolio",
                "portfolio_agent.io_loader.parse_market_data",
                "portfolio_agent.io_loader.parse_policy_config",
                "portfolio_agent.audit.generate_rebalance_proposal",
                "portfolio_agent.valuation.evaluate_portfolio_valuation",
                "portfolio_agent.optimizer.optimize_rebalance",
                "portfolio_agent.scenarios.run_scenario_suite",
            ],
            summary=summary,
        )
