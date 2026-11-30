"""Project 28 adapter: multi-asset portfolio risk (concentration, VaR, stress).

Translates a flagship ``PortfolioSnapshot`` into the sibling
``hedge-fund-portfolio-risk-management-system`` payloads and runs the sibling's
own engine (``RiskEngine.run_from_payloads``, exposure, VaR/ES, stress,
liquidity, backtest, limits). No risk arithmetic is re-implemented here.

Valuation is owned by the flagship snapshot: each position is handed to the
sibling with a local price chosen so that the sibling's GBP valuation equals
the snapshot's ``market_value_base`` exactly, and the two NAVs are tied out.

Return history, factor betas, ADV/spreads and stress scenarios only exist as
the sibling's synthetic fixtures. A flagship position is covered only when its
instrument names a sibling risk factor in ``venue_ids["risk_factor"]`` with the
same currency and asset class; the sibling has no proxy mechanism, so anything
else is reported in ``missing_inputs`` and the report is incomplete.
"""

from __future__ import annotations

import copy
import json
import re
from datetime import datetime
from decimal import Decimal
from typing import Any, Optional, Sequence

import hedge_fund_risk
from hedge_fund_risk.config import RiskConfig, parse_config_dict
from hedge_fund_risk.engine import RiskEngine
from hedge_fund_risk.exposure import compute_exposure_summary
from hedge_fund_risk.models import (
    DailyRiskReport,
    ExposureSummary,
    GroupExposure,
    ReportStatus,
    StressScenario,
    StressScenarioResult,
    ValuationSnapshot,
)
from hedge_fund_risk.snapshot import build_valuation_snapshot, load_market_payload, load_positions_payload
from hedge_fund_risk.stress import compute_liquidity_summary, load_stress_scenarios, run_stress_scenarios
from hedge_fund_risk.var_es import load_historical_returns

from uk_trading.domain.errors import (
    CapabilityUnsupported,
    IntegrationFailure,
    MissingFX,
    MissingMarketData,
    PlatformError,
    ValidationFailure,
)
from uk_trading.domain.models import (
    AdapterEvidence,
    AssetClass,
    CashBalance,
    Instrument,
    PortfolioSnapshot,
    Position,
    Provenance,
    RiskReport,
)
from uk_trading.domain.money import to_decimal
from uk_trading.integrations.base import IntegrationAdapter

ZERO = Decimal("0")
CENT = Decimal("0.01")
RISK_FACTOR_KEY = "risk_factor"
MODEL_NAME = "hedge_fund_risk.historical_var"

# flagship asset class -> the sibling's asset_class vocabulary
ASSET_CLASS_LABELS = {
    AssetClass.EQUITY: "equity",
    AssetClass.ETF: "etf",
    AssetClass.GILT: "rates",
    AssetClass.OPTION: "equity_option",
    AssetClass.METAL_FORWARD: "commodity_forward",
    AssetClass.FX: "fx",
    AssetClass.CFD: "cfd",
    AssetClass.SPREAD_BET: "spread_bet",
    AssetClass.CASH: "cash",
}
_FX_REF = re.compile(r"^([A-Z]{3})/([A-Z]{3})=([0-9]+(?:\.[0-9]+)?)(?:\s|$)")


class _Fixtures:
    """The sibling's own synthetic risk inputs, loaded through its loaders."""

    def __init__(self, adapter: "PortfolioRiskAdapter") -> None:
        self.config_raw: dict[str, Any] = json.loads(
            adapter.fixture_path("configs", "default_risk_config.json").read_text(encoding="utf-8")
        )
        positions, self.positions_hash = load_positions_payload(adapter.fixture_path("fixtures", "positions.json"))
        market, self.market_hash = load_market_payload(adapter.fixture_path("fixtures", "market_snapshot.json"))
        self.dates, self.returns, self.returns_hash = load_historical_returns(
            adapter.fixture_path("fixtures", "historical_returns.csv")
        )
        self.scenarios, self.scenarios_hash = load_stress_scenarios(
            adapter.fixture_path("fixtures", "stress_scenarios.json")
        )
        self.clock = str(market["as_of_timestamp"])
        self.factor_quotes: dict[str, dict[str, Any]] = dict(market["quotes"])
        self.factor_positions: dict[str, dict[str, Any]] = {str(p["instrument_id"]): p for p in positions["positions"]}

    def describe(self) -> dict[str, Any]:
        return {
            "clock": self.clock,
            "return_window": [self.dates[0], self.dates[-1]],
            "return_observations": len(self.dates),
            "hashes": {
                "positions": self.positions_hash,
                "market_snapshot": self.market_hash,
                "historical_returns": self.returns_hash,
                "stress_scenarios": self.scenarios_hash,
            },
        }


class PortfolioRiskAdapter(IntegrationAdapter):
    project_number = 28
    project_dir = "hedge-fund-portfolio-risk-management-system"
    capability = "PortfolioRiskAdapter"
    responsibility = "Multi-asset risk and scenario calculation"
    required_proof = "concentration, VaR and stress calculation; missing-FX rejection"
    operations = ["risk_report", "stress", "price_shock", "risk_factors"]
    limitations = [
        "return history (260 daily GBP-basis returns, 2025-06-17..2026-06-15), factor betas, ADV/spreads and the six "
        "stress scenarios are the sibling's synthetic fixtures (clock 2026-06-15), not flagship market data",
        "a position is covered only if instrument.venue_ids['risk_factor'] names a sibling factor with the same "
        "currency and asset class; the sibling has no proxy mechanism, so there is no automatic proxying",
        "uncovered positions make the report incomplete: var_base is None and scenarios carry complete=False",
        "non-GBP cash needs a sibling FX_<CCY>_GBP return series (USD and EUR only)",
        "historical VaR is equally weighted with sqrt-time scaling for horizons over one day",
        "options use the sibling's linear return proxy in VaR and a delta-gamma approximation in stress, with the "
        "sibling fixture delta/gamma/underlying unless sensitivities are supplied",
        "GBP base currency only",
        "sector and region come from the sibling fixture for the mapped factor; flagship instruments carry neither",
    ]

    def __init__(self, settings: Any) -> None:
        super().__init__(settings)
        self._fixture_cache: Optional[_Fixtures] = None

    # -- sibling inputs ------------------------------------------------------

    def _fixtures(self) -> _Fixtures:
        if self._fixture_cache is None:
            try:
                self._fixture_cache = _Fixtures(self)
            except (KeyError, ValueError, OSError) as exc:
                raise IntegrationFailure(f"{self.capability}: sibling fixtures unreadable: {exc}") from exc
        return self._fixture_cache

    def _risk_config(self, horizon_days: int, confidence: float) -> RiskConfig:
        raw = copy.deepcopy(self._fixtures().config_raw)
        if isinstance(horizon_days, bool) or not isinstance(horizon_days, int):
            raise ValidationFailure("horizon_days must be an integer number of trading days")
        raw["var_settings"]["horizon_days"] = horizon_days
        raw["var_settings"]["confidence_levels"] = sorted({0.95, 0.99, float(confidence)})
        try:
            return parse_config_dict(raw)
        except (ValueError, KeyError, TypeError) as exc:
            raise ValidationFailure(f"invalid VaR parameters: {exc}") from exc

    def risk_factors(self) -> dict[str, Any]:
        """The sibling risk-factor ids a flagship instrument can map onto, with fixture provenance."""
        fx = self._fixtures()
        factors = []
        for factor_id in sorted(fx.factor_quotes):
            quote = fx.factor_quotes[factor_id]
            row = fx.factor_positions.get(factor_id, {})
            factors.append(
                {
                    "risk_factor": factor_id,
                    "name": row.get("name"),
                    "asset_class": row.get("asset_class"),
                    "sector": row.get("sector"),
                    "region": row.get("region"),
                    "currency": quote.get("currency"),
                    "is_nonlinear": bool(row.get("is_nonlinear", False)),
                    "has_return_series": factor_id in fx.returns,
                    "factor_betas": dict(quote.get("factor_betas", {})),
                }
            )
        return {
            "venue_ids_key": RISK_FACTOR_KEY,
            "factors": factors,
            "fx_return_series": sorted(k for k in fx.returns if k.startswith("FX_")),
            "scenarios": [
                {"scenario_id": s.scenario_id, "name": s.name, "factor_shocks": dict(s.factor_shocks), "fx_shocks": dict(s.fx_shocks)}
                for s in fx.scenarios
            ],
            "fixtures": fx.describe(),
        }

    # -- snapshot translation ------------------------------------------------

    @staticmethod
    def _fx_to_base(snapshot: PortfolioSnapshot) -> dict[str, Decimal]:
        """Translation rate per currency: the snapshot's fx_refs when present, else implied by its largest balance."""
        base = snapshot.base_currency
        rates: dict[str, Decimal] = {base: Decimal("1")}
        for ref in snapshot.fx_refs:
            match = _FX_REF.match(ref)
            if match and match.group(2) == base and Decimal(match.group(3)) > 0:
                rates.setdefault(match.group(1), Decimal(match.group(3)))
        best: dict[str, tuple[Decimal, Decimal]] = {}
        pairs: list[tuple[str, Optional[Decimal], Optional[Decimal]]] = [
            (c.currency, c.amount, c.amount_base) for c in snapshot.cash
        ]
        pairs += [(p.settlement_currency, p.market_value_native, p.market_value_base) for p in snapshot.positions]
        for ccy, native, in_base in pairs:
            if ccy in rates or native is None or in_base is None or native == 0 or in_base == 0:
                continue
            if ccy not in best or abs(native) > abs(best[ccy][0]):
                best[ccy] = (native, in_base)
        for ccy, (native, in_base) in best.items():
            if (native > 0) == (in_base > 0):
                rates[ccy] = in_base / native
        return rates

    def _classify(
        self, snapshot: PortfolioSnapshot, instruments: dict[str, Instrument]
    ) -> tuple[dict[str, str], list[dict[str, Any]], list[str]]:
        """Map each open position to a sibling risk factor, or explain why it is uncovered."""
        fx = self._fixtures()
        mapping: dict[str, str] = {}
        uncovered: list[dict[str, Any]] = []
        missing: list[str] = []

        def reject(position: Position, token: str, reason: str) -> None:
            missing.append(token)
            uncovered.append(
                {
                    "instrument_id": position.instrument_id,
                    "reason": reason,
                    "market_value_base": str(position.market_value_base) if position.market_value_base is not None else None,
                }
            )

        for position in snapshot.positions:
            if position.quantity == 0:
                continue
            pid = position.instrument_id
            instrument = instruments.get(pid)
            factor = instrument.venue_ids.get(RISK_FACTOR_KEY) if instrument is not None else None
            if not factor:
                reject(position, f"risk_factor:{pid}", "no venue_ids['risk_factor'] mapping to a sibling risk factor")
                continue
            quote = fx.factor_quotes.get(factor)
            row = fx.factor_positions.get(factor)
            if quote is None or row is None:
                reject(position, f"risk_factor:{pid}:{factor}", f"sibling has no risk factor {factor!r}")
                continue
            if factor not in fx.returns:
                reject(position, f"return_series:{pid}:{factor}", f"sibling has no return history for {factor!r}")
                continue
            if str(quote.get("currency", "")).upper() != position.settlement_currency:
                reject(
                    position,
                    f"risk_factor_mismatch:{pid}:{factor}",
                    f"factor currency {quote.get('currency')} differs from position currency {position.settlement_currency}",
                )
                continue
            if str(row.get("asset_class")) != ASSET_CLASS_LABELS[position.asset_class]:
                reject(
                    position,
                    f"risk_factor_mismatch:{pid}:{factor}",
                    f"factor asset class {row.get('asset_class')} differs from {position.asset_class.value}",
                )
                continue
            mapping[pid] = factor

        base = snapshot.base_currency
        for cash in snapshot.cash:
            if cash.currency == base or cash.amount == 0:
                continue
            series = f"FX_{cash.currency}_{base}"
            if series not in fx.returns:
                missing.append(f"return_series:CASH_{cash.currency}:{series}")
                uncovered.append(
                    {
                        "instrument_id": f"CASH_{cash.currency}",
                        "reason": f"sibling has no FX return history {series}",
                        "market_value_base": str(cash.amount_base) if cash.amount_base is not None else None,
                    }
                )
        return mapping, uncovered, missing

    def _payloads(
        self,
        snapshot: PortfolioSnapshot,
        instruments: dict[str, Instrument],
        mapping: dict[str, str],
        *,
        only_covered: bool,
        sensitivities: Optional[dict[str, dict[str, Any]]] = None,
        price_factors: bool = False,
    ) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
        """Sibling positions/market payloads keyed by flagship instrument id.

        The local price handed over is ``market_value_base / (quantity x multiplier x fx)`` so the
        sibling's GBP valuation reproduces the snapshot value; positions or cash the snapshot could
        not value are passed without a price / FX rate so the sibling's own data gate rejects them.
        """
        fx = self._fixtures()
        rates = self._fx_to_base(snapshot)
        stamp = snapshot.as_of.isoformat()
        notes: list[str] = []
        positions: list[dict[str, Any]] = []
        quotes: dict[str, dict[str, Any]] = {}
        seen: set = set()
        for position in snapshot.positions:
            pid = position.instrument_id
            if position.quantity == 0:
                continue
            if pid in seen:
                raise ValidationFailure(f"snapshot lists {pid} more than once")
            seen.add(pid)
            factor = mapping.get(pid)
            if only_covered and factor is None:
                continue
            instrument = instruments.get(pid)
            multiplier = instrument.multiplier if instrument is not None else Decimal("1")
            row = fx.factor_positions[factor] if factor is not None and not price_factors else {}
            nonlinear = bool(row.get("is_nonlinear", False))
            positions.append(
                {
                    "instrument_id": pid,
                    "name": instrument.name if instrument is not None else pid,
                    "asset_class": ASSET_CLASS_LABELS[position.asset_class],
                    "sector": str(row.get("sector", "UNCLASSIFIED")),
                    "region": str(row.get("region", "UNCLASSIFIED")),
                    "currency": position.settlement_currency,
                    "quantity": str(position.quantity),
                    "contract_multiplier": str(multiplier),
                    "is_nonlinear": nonlinear,
                    "strategy_book": snapshot.portfolio_id,
                }
            )
            rate = rates.get(position.settlement_currency)
            value = position.market_value_base
            if value is None and position.market_value_native is not None and rate is None:
                # priced but untranslated: give the sibling a local price so it reports the missing FX rate
                price = position.market_value_native / (position.quantity * multiplier)
            elif value is None or value == 0 or rate is None:
                continue
            else:
                price = value / (position.quantity * multiplier * rate)
            if price <= 0:
                continue
            quote: dict[str, Any] = {"price": str(price), "currency": position.settlement_currency, "timestamp": stamp}
            if price_factors:
                quote["factor_betas"] = {f"PRICE:{pid}": 1.0}
            elif factor is not None:
                attrs = fx.factor_quotes[factor]
                for key in ("adv_units", "bid_ask_bps", "modified_duration", "factor_betas"):
                    if key in attrs:
                        quote[key] = copy.deepcopy(attrs[key])
                if nonlinear:
                    override = (sensitivities or {}).get(pid)
                    source = override if override is not None else attrs
                    try:
                        quote["delta"] = float(source["delta"])
                        quote["gamma"] = float(source["gamma"])
                        quote["underlying_price"] = str(to_decimal(str(source["underlying_price"]), field="underlying_price"))
                    except (KeyError, TypeError, ValueError) as exc:
                        raise ValidationFailure(f"sensitivities for {pid} need delta, gamma and underlying_price: {exc!r}") from exc
                    if override is None:
                        notes.append(
                            f"{pid}: option delta/gamma/underlying are the sibling fixture values for {factor} "
                            f"(clock {fx.clock}), not flagship market data"
                        )
            quotes[pid] = quote

        cash_rows: dict[str, Decimal] = {}
        for cash in snapshot.cash:
            cash_rows[cash.currency] = cash_rows.get(cash.currency, ZERO) + cash.amount
        unvalued_cash = {c.currency for c in snapshot.cash if c.amount_base is None}
        fx_payload = {
            ccy: {"rate": str(rate), "timestamp": stamp, "source": f"snapshot:{snapshot.snapshot_id}"}
            for ccy, rate in sorted(rates.items())
            if ccy not in unvalued_cash
        }
        positions_payload = {
            "fund_id": snapshot.portfolio_id,
            "as_of_date": snapshot.as_of.date().isoformat(),
            "as_of_timestamp": stamp,
            "base_currency": snapshot.base_currency,
            "cash_balances": [{"currency": ccy, "amount": str(amount)} for ccy, amount in sorted(cash_rows.items())],
            "positions": positions,
        }
        market_payload = {
            "as_of_date": snapshot.as_of.date().isoformat(),
            "as_of_timestamp": stamp,
            "base_currency": snapshot.base_currency,
            "fx_rates_to_gbp": fx_payload,
            "quotes": quotes,
        }
        return positions_payload, market_payload, notes

    def _valuation(
        self, positions_payload: dict[str, Any], market_payload: dict[str, Any], config: RiskConfig
    ) -> ValuationSnapshot:
        try:
            return build_valuation_snapshot(positions_payload, market_payload, config)
        except (ValueError, KeyError, ArithmeticError) as exc:
            raise ValidationFailure(f"sibling rejected the portfolio snapshot: {exc}") from exc

    def _require_complete(self, snapshot: PortfolioSnapshot, valued: ValuationSnapshot) -> None:
        """Reject a snapshot with missing FX or prices, using the sibling's own data-quality gate."""
        issues = [
            {"code": i.code, "subject": i.subject, "message": i.message}
            for i in valued.data_issues
            if i.severity.value == "ERROR"
        ]
        fx_tokens = [m for m in snapshot.missing_inputs if m.startswith("fx")]
        details = {
            "snapshot_id": snapshot.snapshot_id,
            "missing_inputs": list(snapshot.missing_inputs),
            "sibling_missing_fx": list(valued.missing_fx),
            "sibling_missing_prices": list(valued.missing_prices),
            "sibling_issues": issues,
        }
        if valued.missing_fx or fx_tokens:
            raise MissingFX(
                f"portfolio snapshot {snapshot.snapshot_id} cannot be risk-assessed: FX to "
                f"{snapshot.base_currency} is missing for {sorted(set(valued.missing_fx)) or fx_tokens}",
                details=details,
            )
        if not valued.is_complete or not snapshot.complete or snapshot.nav_base is None:
            raise MissingMarketData(
                f"portfolio snapshot {snapshot.snapshot_id} cannot be risk-assessed: prices are missing or the "
                "snapshot is flagged incomplete",
                details=details,
            )

    def _tie_out(self, snapshot: PortfolioSnapshot, valued: ValuationSnapshot) -> Decimal:
        """The sibling's valuation must reproduce the snapshot position by position and at NAV level."""
        by_id = {vp.position.instrument_id: vp.market_value_gbp for vp in valued.valued_positions}
        for position in snapshot.positions:
            if position.quantity == 0 or not position.market_value_base:
                continue
            got = by_id.get(position.instrument_id)
            if got is None or abs(got - position.market_value_base) > CENT:
                raise IntegrationFailure(
                    f"{self.capability}: sibling valued {position.instrument_id} at {got}, snapshot says "
                    f"{position.market_value_base}",
                )
        assert snapshot.nav_base is not None
        difference = valued.nav_gbp - snapshot.nav_base
        tolerance = CENT * (len(snapshot.positions) + len(snapshot.cash) + 1)
        if abs(difference) > tolerance:
            raise ValidationFailure(
                f"snapshot {snapshot.snapshot_id}: nav_base {snapshot.nav_base} does not tie to positions plus cash "
                f"({valued.nav_gbp})",
                details={"difference": str(difference), "tolerance": str(tolerance)},
            )
        return difference

    def _prepare(
        self,
        snapshot: PortfolioSnapshot,
        instruments: dict[str, Instrument],
        config: RiskConfig,
        sensitivities: Optional[dict[str, dict[str, Any]]],
    ) -> dict[str, Any]:
        if snapshot.base_currency != config.base_currency:
            raise CapabilityUnsupported(
                f"the sibling risk engine is {config.base_currency}-base only; snapshot base is {snapshot.base_currency}",
            )
        mapping, uncovered, missing = self._classify(snapshot, instruments)
        full_pos, full_mkt, notes = self._payloads(snapshot, instruments, mapping, only_covered=False, sensitivities=sensitivities)
        valued = self._valuation(full_pos, full_mkt, config)
        self._require_complete(snapshot, valued)
        nav_difference = self._tie_out(snapshot, valued)
        try:
            exposure = compute_exposure_summary(valued)
        except ValueError as exc:
            raise ValidationFailure(f"sibling cannot compute exposure: {exc}") from exc
        if uncovered:
            cov_pos, cov_mkt, _ = self._payloads(snapshot, instruments, mapping, only_covered=True, sensitivities=sensitivities)
            covered = self._valuation(cov_pos, cov_mkt, config)
        else:
            cov_pos, cov_mkt, covered = full_pos, full_mkt, valued
        return {
            "mapping": mapping,
            "uncovered": uncovered,
            "missing": missing,
            "notes": notes,
            "valued": valued,
            "exposure": exposure,
            "covered_positions": cov_pos,
            "covered_market": cov_mkt,
            "covered": covered,
            "nav_difference": nav_difference,
        }

    def _return_series(self, mapping: dict[str, str]) -> dict[str, list[float]]:
        """Sibling return history re-keyed by flagship instrument id (FX series keep their names)."""
        fx = self._fixtures()
        series = {name: values for name, values in fx.returns.items() if name.startswith("FX_")}
        for pid, factor in mapping.items():
            series[pid] = fx.returns[factor]
        return series

    def _run_stress(
        self, valued: ValuationSnapshot, scenarios: Sequence[StressScenario], config: RiskConfig
    ) -> tuple[StressScenarioResult, ...]:
        try:
            liquidity = compute_liquidity_summary(valued, config)
            return run_stress_scenarios(valued, scenarios, liquidity, config)
        except (ValueError, ArithmeticError) as exc:
            raise ValidationFailure(f"sibling cannot run stress scenarios: {exc}") from exc

    # -- result translation --------------------------------------------------

    @staticmethod
    def _groups(groups: Sequence[GroupExposure]) -> list[dict[str, Any]]:
        return [
            {
                "group": g.group,
                "long_base": str(g.long_gbp),
                "short_base": str(g.short_gbp),
                "gross_base": str(g.gross_gbp),
                "net_base": str(g.net_gbp),
                "gross_pct_nav": g.gross_pct_nav,
                "net_pct_nav": g.net_pct_nav,
            }
            for g in groups
        ]

    @staticmethod
    def _scenario(
        result: StressScenarioResult, spec: StressScenario, uncovered: Sequence[dict[str, Any]]
    ) -> dict[str, Any]:
        return {
            "scenario_id": result.scenario_id,
            "name": result.name,
            "category": result.category,
            "description": result.description,
            "factor_shocks": dict(spec.factor_shocks),
            "fx_shocks": dict(spec.fx_shocks),
            "pnl_base": str(result.pnl_gbp),
            "pnl_pct_nav": result.pnl_pct_nav,
            "liquidity_cost_base": str(result.liquidity_cost_gbp),
            "total_stressed_pnl_base": str(result.total_stressed_pnl_gbp),
            "total_stressed_pnl_pct_nav": result.total_stressed_pnl_pct_nav,
            "by_asset_class_pnl_base": {k: str(v) for k, v in result.by_asset_class_pnl_gbp.items()},
            "top_losers": [[name, str(pnl)] for name, pnl in result.top_losers],
            "top_gainers": [[name, str(pnl)] for name, pnl in result.top_gainers],
            "complete": not uncovered,
            "uncovered": [u["instrument_id"] for u in uncovered],
        }

    @staticmethod
    def _concentration(exposure: ExposureSummary) -> dict[str, Any]:
        return {
            "single_name": [
                {
                    "instrument_id": c.instrument_id,
                    "asset_class": c.asset_class,
                    "market_value_base": str(c.market_value_gbp),
                    "pct_nav": c.pct_nav,
                    "abs_pct_nav": c.abs_pct_nav,
                    "pct_gross": c.pct_gross,
                }
                for c in exposure.single_name_concentrations
            ],
            "max_single_name_pct_nav": exposure.max_single_name_pct_nav,
            "max_single_name_equity_pct_nav": exposure.max_single_name_equity_pct_nav,
            "hhi_gross": exposure.hhi_gross,
            "top_5_gross_pct": exposure.top_5_gross_pct,
            "by_sector": PortfolioRiskAdapter._groups(exposure.by_sector),
            "by_currency": PortfolioRiskAdapter._groups(exposure.by_currency),
            "by_region": PortfolioRiskAdapter._groups(exposure.by_region),
        }

    # -- operations ----------------------------------------------------------

    def risk_report(
        self,
        snapshot: PortfolioSnapshot,
        instruments: dict[str, Instrument],
        *,
        report_id: str,
        created_at: datetime,
        horizon_days: int = 1,
        confidence: float = 0.99,
        sensitivities: Optional[dict[str, dict[str, Any]]] = None,
    ) -> RiskReport:
        """Concentration, exposure, historical VaR and stress for a complete portfolio snapshot.

        Raises ``MissingFX`` / ``MissingMarketData`` for an incomplete snapshot. Positions without
        sibling risk-factor coverage are listed in ``missing_inputs``; the report is then incomplete
        and ``var_base`` is ``None`` (the covered-subset figure is reported separately, labelled).
        """
        fx = self._fixtures()
        config = self._risk_config(horizon_days, confidence)
        prep = self._prepare(snapshot, instruments, config, sensitivities)
        exposure: ExposureSummary = prep["exposure"]
        covered: ValuationSnapshot = prep["covered"]
        uncovered: list[dict[str, Any]] = prep["uncovered"]
        complete = not uncovered

        has_fx_leg = any(
            vc.currency != covered.base_currency and f"FX_{vc.currency}_{covered.base_currency}" in fx.returns
            for vc in covered.valued_cash
        )
        engine_report: Optional[DailyRiskReport] = None
        if covered.valued_positions or has_fx_leg:
            try:
                engine_report = RiskEngine(config).run_from_payloads(
                    positions_payload=prep["covered_positions"],
                    market_payload=prep["covered_market"],
                    return_dates=fx.dates,
                    return_series=self._return_series(prep["mapping"]),
                    stress_scenarios=fx.scenarios,
                    input_hashes=fx.describe()["hashes"],
                    correlation_id=report_id,
                    generated_at=created_at.isoformat(),
                )
            except (ValueError, KeyError, ArithmeticError) as exc:
                raise ValidationFailure(f"sibling risk engine rejected the portfolio: {exc}") from exc
            if engine_report.status != ReportStatus.COMPLETE or engine_report.var_es is None:
                raise IntegrationFailure(
                    f"{self.capability}: sibling risk run ended {engine_report.status.value}: {engine_report.status_reason}",
                )
            stress_results = engine_report.stress_results
        else:
            stress_results = self._run_stress(covered, fx.scenarios, config)

        var_block: dict[str, Any] = {
            "method": "historical simulation",
            "weighting": "equal",
            "quantile": "linear interpolation (Hyndman-Fan type 7)",
            "window": fx.describe()["return_window"],
            "observations": len(fx.dates),
            "horizon_days": horizon_days,
            "horizon_scaling": "sqrt-time" if horizon_days > 1 else "native 1-day",
            "confidence": float(confidence),
            "sign": "positive = loss",
        }
        covered_var: Optional[Decimal] = None
        if engine_report is not None and engine_report.var_es is not None:
            summary = engine_report.var_es
            headline = [
                m for m in summary.metrics if m.method == "historical" and abs(m.confidence_level - float(confidence)) < 1e-12
            ]
            if not headline:
                raise IntegrationFailure(f"{self.capability}: sibling returned no historical VaR at {confidence}")
            covered_var = Decimal(str(headline[0].var_gbp)).quantize(CENT)
            var_block.update(
                {
                    "metrics": [
                        {
                            "method": m.method,
                            "confidence": m.confidence_level,
                            "horizon_days": m.horizon_days,
                            "var_base": str(Decimal(str(m.var_gbp)).quantize(CENT)),
                            "es_base": str(Decimal(str(m.es_gbp)).quantize(CENT)),
                            "var_pct_nav": m.var_pct_nav,
                            "es_pct_nav": m.es_pct_nav,
                            "sample_size": m.sample_size,
                        }
                        for m in summary.metrics
                    ],
                    "component_var_99_base": dict(sorted(summary.component_var_99_gbp.items())),
                    "portfolio_daily_vol": summary.portfolio_daily_vol,
                    "nonlinear_instruments": list(summary.nonlinear_instruments),
                }
            )
            if engine_report.backtest is not None:
                bt = engine_report.backtest
                var_block["backtest"] = {
                    "confidence": bt.confidence_level,
                    "rolling_window_days": bt.rolling_window_days,
                    "observations": bt.observations_tested,
                    "exceptions": bt.exception_count,
                    "expected_exceptions": bt.expected_exceptions,
                    "kupiec_p_value": bt.kupiec_p_value,
                    "basel_zone": bt.basel_zone,
                }
        elif complete:
            covered_var = Decimal("0.00")
            var_block["note"] = "no market-risk legs: base-currency cash only"
        var_block["covered_subset_var_base"] = str(covered_var) if covered_var is not None else None
        var_base = covered_var if complete else None

        specs = {s.scenario_id: s for s in fx.scenarios}
        scenarios = [self._scenario(r, specs[r.scenario_id], uncovered) for r in stress_results]

        gross = exposure.gross_exposure_gbp
        uncovered_ids = {u["instrument_id"] for u in uncovered}
        uncovered_gross = sum(
            (c.abs_exposure_gbp for c in exposure.single_name_concentrations if c.instrument_id in uncovered_ids), ZERO
        )
        exposures: dict[str, Any] = {
            "nav_base": str(exposure.nav_gbp),
            "snapshot_nav_base": str(snapshot.nav_base),
            "nav_tie_out_difference": str(prep["nav_difference"]),
            "cash_base": str(exposure.total_cash_gbp),
            "positions_market_value_base": str(exposure.total_positions_mv_gbp),
            "long_base": str(exposure.long_exposure_gbp),
            "short_base": str(exposure.short_exposure_gbp),
            "gross_base": str(gross),
            "net_base": str(exposure.net_exposure_gbp),
            "gross_leverage": exposure.gross_leverage,
            "net_leverage": exposure.net_leverage,
            "delta_adjusted_gross_base": str(exposure.delta_adjusted_gross_gbp),
            "delta_adjusted_net_base": str(exposure.delta_adjusted_net_gbp),
            "non_base_net_exposure_base": str(exposure.non_gbp_net_exposure_gbp),
            "non_base_net_pct_nav": exposure.abs_non_gbp_net_pct_nav,
            "by_asset_class": self._groups(exposure.by_asset_class),
            "by_currency": self._groups(exposure.by_currency),
            "factor_exposures_base": dict(exposure.factor_exposures_gbp),
            "dv01_base": dict(exposure.dv01_gbp),
            "var": var_block,
            "factor_mapping": dict(sorted(prep["mapping"].items())),
            "coverage": {
                "covered_gross_pct": float((gross - uncovered_gross) / gross) if gross > 0 else 1.0,
                "uncovered": uncovered,
            },
            "sibling_fixtures": fx.describe(),
        }
        if engine_report is not None and complete:
            exposures["sibling_limits"] = [
                {
                    "limit_id": e.limit_id,
                    "metric": e.metric,
                    "observed": e.observed_value,
                    "soft": e.soft_threshold,
                    "hard": e.hard_threshold,
                    "severity": e.severity.value,
                }
                for e in engine_report.limit_evaluations
            ]

        assumptions = [
            f"VaR: historical simulation, equally weighted, {len(fx.dates)} daily GBP-basis returns "
            f"{fx.dates[0]}..{fx.dates[-1]}, Hyndman-Fan type 7 quantile, {horizon_days}-day horizon"
            + (" (sqrt-time scaled)" if horizon_days > 1 else "")
            + f", {confidence:.4g} confidence, positive = loss",
            "return history, factor betas, liquidity inputs and stress scenarios are the sibling's synthetic fixtures "
            f"(clock {fx.clock}); positions and valuations are the flagship snapshot at {snapshot.as_of.isoformat()}",
            "risk-factor mapping comes from instrument.venue_ids['risk_factor']; no automatic proxying is applied",
            "stress P&L compounds factor-beta local returns with FX shocks; liquidity cost is reported separately",
            "exposure uses market value; sector and region are the sibling fixture labels of the mapped factor",
        ]
        assumptions.extend(prep["notes"])
        if engine_report is not None and engine_report.var_es is not None:
            assumptions.extend(engine_report.var_es.nonlinear_warnings)
        if not complete:
            assumptions.append(
                "INCOMPLETE: uncovered positions are excluded from VaR and stress; var_base is withheld and the "
                "covered-subset VaR is informational only"
            )

        return RiskReport(
            report_id=report_id,
            portfolio_snapshot_id=snapshot.snapshot_id,
            model=MODEL_NAME,
            model_version=f"{hedge_fund_risk.__version__}+config-{config.config_version}-{config.config_hash}",
            horizon_days=horizon_days,
            confidence=float(confidence),
            exposures=exposures,
            var_base=var_base,
            scenarios=scenarios,
            concentration=self._concentration(exposure),
            assumptions=assumptions,
            missing_inputs=sorted(prep["missing"]),
            complete=complete,
            created_at=created_at,
        )

    def stress(
        self,
        snapshot: PortfolioSnapshot,
        scenario_id: str,
        *,
        instruments: dict[str, Instrument],
        sensitivities: Optional[dict[str, dict[str, Any]]] = None,
    ) -> dict[str, Any]:
        """One sibling stress scenario on the snapshot (``complete`` is False if any position is uncovered)."""
        fx = self._fixtures()
        spec = next((s for s in fx.scenarios if s.scenario_id == scenario_id), None)
        if spec is None:
            raise ValidationFailure(
                f"unknown stress scenario {scenario_id!r}",
                details={"available": [s.scenario_id for s in fx.scenarios]},
            )
        config = self._risk_config(1, 0.99)
        prep = self._prepare(snapshot, instruments, config, sensitivities)
        result = self._run_stress(prep["covered"], [spec], config)[0]
        out = self._scenario(result, spec, prep["uncovered"])
        out["portfolio_snapshot_id"] = snapshot.snapshot_id
        out["missing_inputs"] = sorted(prep["missing"])
        return out

    def price_shock(self, snapshot: PortfolioSnapshot, shocks: dict[str, Decimal]) -> dict[str, Any]:
        """Reference shock: an instantaneous price return per instrument id, run through the sibling stress engine.

        Each shocked position carries a unit beta to its own ``PRICE:<instrument_id>`` factor, so the
        result is ``market_value_base x shock`` per position with no FX shock and no liquidity cost.
        Needs no risk-factor coverage, only a complete snapshot.
        """
        config = self._risk_config(1, 0.99)
        if snapshot.base_currency != config.base_currency:
            raise CapabilityUnsupported(f"the sibling risk engine is {config.base_currency}-base only")
        held = {p.instrument_id for p in snapshot.positions if p.quantity != 0}
        unknown = sorted(set(shocks) - held)
        if unknown:
            raise ValidationFailure("price_shock names instruments that are not held", details={"instrument_ids": unknown})
        try:
            factor_shocks = {f"PRICE:{pid}": float(to_decimal(value, field=f"shocks[{pid}]")) for pid, value in shocks.items()}
        except PlatformError:
            raise
        positions_payload, market_payload, _ = self._payloads(snapshot, {}, {}, only_covered=False, price_factors=True)
        valued = self._valuation(positions_payload, market_payload, config)
        self._require_complete(snapshot, valued)
        self._tie_out(snapshot, valued)
        spec = StressScenario(
            scenario_id="REFERENCE_PRICE_SHOCK",
            name="Reference price shock",
            category="reference",
            description="Direct price return per instrument; no FX shock, no liquidity cost",
            factor_shocks=factor_shocks,
            fx_shocks={},
            liquidity_spread_multiplier=0.0,
        )
        result = self._run_stress(valued, [spec], config)[0]
        position_values = {vp.position.instrument_id: vp.market_value_gbp for vp in valued.valued_positions}
        return {
            "scenario_id": spec.scenario_id,
            "portfolio_snapshot_id": snapshot.snapshot_id,
            "shocks": {pid: str(to_decimal(value)) for pid, value in sorted(shocks.items())},
            "market_value_base": {pid: str(position_values[pid]) for pid in sorted(shocks)},
            "pnl_base": str(result.pnl_gbp),
            "pnl_pct_nav": result.pnl_pct_nav,
            "liquidity_cost_base": str(result.liquidity_cost_gbp),
            "top_losers": [[name, str(pnl)] for name, pnl in result.top_losers],
            "top_gainers": [[name, str(pnl)] for name, pnl in result.top_gainers],
        }

    # -- evidence ----------------------------------------------------------

    def self_check(self) -> AdapterEvidence:
        """Concentration, VaR and stress on a known two-currency book, plus missing-FX rejection."""
        clock = self.settings.scenario_clock
        prov = Provenance(source_id="risk-self-check", synthetic=True)

        def equity(iid: str, symbol: str, unit: str, ccy: str, factor: str) -> Instrument:
            return Instrument(
                instrument_id=iid, symbol=symbol, name=f"{symbol} (synthetic)", asset_class=AssetClass.EQUITY,
                venue_ids={RISK_FACTOR_KEY: factor}, quote_unit=unit, settlement_currency=ccy,
                tick_size=Decimal("0.01"), lot_size=Decimal("1"), provenance=prov,
            )

        instruments = {
            "EQ-AZN-XLON": equity("EQ-AZN-XLON", "AZN", "GBX", "GBP", "AZN.L"),
            "EQ-MSFT-XNAS": equity("EQ-MSFT-XNAS", "MSFT", "USD", "USD", "MSFT.US"),
        }

        def position(iid: str, qty: str, native: Optional[str], in_base: Optional[str], ccy: str) -> Position:
            return Position(
                instrument_id=iid, asset_class=AssetClass.EQUITY, quantity=Decimal(qty), average_cost=Decimal("1"),
                cost_basis=Decimal(qty), settlement_currency=ccy,
                market_value_native=Decimal(native) if native else None,
                market_value_base=Decimal(in_base) if in_base else None,
            )

        def snapshot(with_fx: bool) -> PortfolioSnapshot:
            return PortfolioSnapshot(
                snapshot_id="SNAP-RISK-OK" if with_fx else "SNAP-RISK-NOFX", portfolio_id="PF-SELF", account_id="ACC-SELF",
                as_of=clock, base_currency="GBP",
                positions=[
                    position("EQ-AZN-XLON", "20000", "2000000.00", "2000000.00", "GBP"),
                    position("EQ-MSFT-XNAS", "2500", "1000000.00", "800000.00" if with_fx else None, "USD"),
                ],
                cash=[
                    CashBalance(currency="GBP", amount=Decimal("7000000.00"), amount_base=Decimal("7000000.00")),
                    CashBalance(currency="USD", amount=Decimal("250000.00"), amount_base=Decimal("200000.00") if with_fx else None),
                ],
                pending_exposure_base=ZERO,
                nav_base=Decimal("10000000.00") if with_fx else None,
                valuation_policy="self-check", market_snapshot_id="MS-SELF",
                fx_refs=["USD/GBP=0.8000000000 path=USD>GBP sources=self-check"] if with_fx else [],
                complete=with_fx, missing_inputs=[] if with_fx else ["fx:USD/GBP"],
            )

        good = snapshot(True)
        report = self.risk_report(good, instruments, report_id="RISK-SELF", created_at=clock)
        shock = self.price_shock(good, {"EQ-AZN-XLON": Decimal("-0.10")})
        crash = self.stress(good, "STRESS_EQ_CRASH_15", instruments=instruments)
        try:
            self.risk_report(snapshot(False), instruments, report_id="RISK-SELF-NOFX", created_at=clock)
            rejection = "NOT REJECTED"
        except MissingFX as exc:
            rejection = exc.code
        single = {c["instrument_id"]: c["pct_nav"] for c in report.concentration["single_name"]}
        summary = {
            "nav_base": report.exposures["nav_base"],
            "single_name_pct_nav": single,
            "currency_net_pct_nav": {g["group"]: g["net_pct_nav"] for g in report.concentration["by_currency"]},
            "gross_base": report.exposures["gross_base"],
            "var_99_1d_base": str(report.var_base),
            "var_method": report.exposures["var"]["method"],
            "var_window": report.exposures["var"]["window"],
            "stress_eq_crash_15_pnl_base": crash["pnl_base"],
            "reference_shock_minus_10pct_azn_pnl_base": shock["pnl_base"],
            "missing_fx_rejection": rejection,
            "complete": report.complete,
            "factor_mapping": report.exposures["factor_mapping"],
        }
        ok = (
            report.complete
            and report.var_base is not None
            and report.var_base > 0
            and shock["pnl_base"] == "-200000.00"
            and abs(single["EQ-AZN-XLON"] - 0.2) < 1e-12
            and rejection == "MISSING_FX"
        )
        if not ok:
            raise IntegrationFailure(f"{self.capability}: self-check failed", details={"summary": summary})
        return self.evidence(
            invoked=[
                "hedge_fund_risk.config.parse_config_dict(configs/default_risk_config.json)",
                "hedge_fund_risk.snapshot.build_valuation_snapshot",
                "hedge_fund_risk.exposure.compute_exposure_summary",
                "hedge_fund_risk.engine.RiskEngine.run_from_payloads",
                "hedge_fund_risk.stress.compute_liquidity_summary",
                "hedge_fund_risk.stress.run_stress_scenarios",
                "hedge_fund_risk.var_es.load_historical_returns(fixtures/historical_returns.csv)",
                "hedge_fund_risk.stress.load_stress_scenarios(fixtures/stress_scenarios.json)",
            ],
            summary=summary,
        )
