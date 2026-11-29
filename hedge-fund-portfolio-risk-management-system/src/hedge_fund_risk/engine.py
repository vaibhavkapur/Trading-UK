"""Core daily portfolio risk orchestration engine."""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from .backtest import run_var_backtest
from .config import RiskConfig, load_config
from .exposure import compute_exposure_summary
from .limits import evaluate_limits, extract_monitored_metrics
from .models import (
    DailyRiskReport,
    DataIssueSeverity,
    DataQualityIssue,
    ReportStatus,
    StressScenario,
    ValuationSnapshot,
)
from .snapshot import build_valuation_snapshot, load_market_payload, load_positions_payload
from .stress import compute_liquidity_summary, load_stress_scenarios, run_stress_scenarios
from .var_es import build_portfolio_pnl_series, compute_var_es_summary, load_historical_returns


class RiskEngine:
    """Orchestrates snapshot valuation, exposure, VaR/ES, stress, backtesting, limits, and reporting."""

    def __init__(self, config: RiskConfig) -> None:
        self.config = config

    def run_from_payloads(
        self,
        positions_payload: Dict[str, Any],
        market_payload: Dict[str, Any],
        return_dates: Sequence[str],
        return_series: Dict[str, List[float]],
        stress_scenarios: Sequence[StressScenario],
        input_hashes: Optional[Dict[str, str]] = None,
        correlation_id: Optional[str] = None,
        generated_at: Optional[str] = None,
    ) -> DailyRiskReport:
        """Execute a full daily risk run from in-memory payloads."""
        corr_id = correlation_id or f"RISK-{uuid.uuid4().hex[:12].upper()}"
        gen_ts = generated_at or dt.datetime.now(dt.timezone.utc).isoformat()
        hashes = dict(input_hashes or {})

        snapshot = build_valuation_snapshot(
            positions_payload=positions_payload,
            market_payload=market_payload,
            config=self.config,
            input_hashes=hashes,
        )

        # Gate 1: Missing prices / missing FX / blocking stale quotes
        if not snapshot.is_complete:
            reasons: List[str] = []
            if snapshot.missing_prices:
                reasons.append(f"missing_prices={list(snapshot.missing_prices)}")
            if snapshot.missing_fx:
                reasons.append(f"missing_fx={list(snapshot.missing_fx)}")
            if snapshot.stale_quotes and self.config.data_quality.block_report_on_stale_data:
                reasons.append(f"stale_quotes={list(snapshot.stale_quotes)}")
            reason_text = "; ".join(reasons) or "blocking valuation data errors detected"

            if self.config.data_quality.block_report_on_missing_data:
                return DailyRiskReport(
                    correlation_id=corr_id,
                    generated_at=gen_ts,
                    fund_id=snapshot.fund_id,
                    fund_name=self.config.fund_name,
                    as_of_date=snapshot.as_of_date.isoformat(),
                    as_of_timestamp=snapshot.as_of_timestamp.isoformat(),
                    base_currency=self.config.base_currency,
                    valuation_timezone=self.config.valuation_timezone,
                    config_version=self.config.config_version,
                    config_hash=self.config.config_hash,
                    status=ReportStatus.BLOCKED,
                    status_reason=f"Blocked due to incomplete market data: {reason_text}",
                    input_hashes=hashes,
                    snapshot=snapshot,
                    exposure=None,
                    var_es=None,
                    liquidity=None,
                    stress_results=(),
                    backtest=None,
                    limit_evaluations=(),
                    breaches=(),
                    methodology_notes=self._methodology_notes(),
                    uncertainty_disclosures=(
                        "Risk report blocked because required prices or FX rates are missing or invalid.",
                    ),
                    reconciliation_checks={
                        "valuation_complete": False,
                        "missing_prices_count": len(snapshot.missing_prices),
                        "missing_fx_count": len(snapshot.missing_fx),
                    },
                )

        # Compute exposure and liquidity on valued positions
        exposure = compute_exposure_summary(snapshot)
        liquidity = compute_liquidity_summary(snapshot, self.config)
        stress_results = run_stress_scenarios(snapshot, stress_scenarios, liquidity, self.config)

        # Compute VaR/ES and backtest (check return history coverage)
        var_es = None
        backtest = None
        extra_issues: List[DataQualityIssue] = []
        missing_returns = [
            vp.position.instrument_id
            for vp in snapshot.valued_positions
            if vp.position.instrument_id not in return_series
        ]

        if missing_returns:
            extra_issues.append(
                DataQualityIssue(
                    code="MISSING_RETURN_SERIES",
                    severity=DataIssueSeverity.ERROR,
                    subject=",".join(missing_returns),
                    message=f"Missing historical return series for instruments: {missing_returns}.",
                )
            )
            if self.config.data_quality.block_report_on_missing_data:
                updated_snapshot = ValuationSnapshot(
                    fund_id=snapshot.fund_id,
                    as_of_date=snapshot.as_of_date,
                    as_of_timestamp=snapshot.as_of_timestamp,
                    base_currency=snapshot.base_currency,
                    valued_positions=snapshot.valued_positions,
                    valued_cash=snapshot.valued_cash,
                    total_cash_gbp=snapshot.total_cash_gbp,
                    total_positions_mv_gbp=snapshot.total_positions_mv_gbp,
                    nav_gbp=snapshot.nav_gbp,
                    data_issues=snapshot.data_issues + tuple(extra_issues),
                    missing_prices=snapshot.missing_prices,
                    missing_fx=snapshot.missing_fx,
                    stale_quotes=snapshot.stale_quotes,
                    is_complete=False,
                    input_hashes=snapshot.input_hashes,
                )
                return DailyRiskReport(
                    correlation_id=corr_id,
                    generated_at=gen_ts,
                    fund_id=updated_snapshot.fund_id,
                    fund_name=self.config.fund_name,
                    as_of_date=updated_snapshot.as_of_date.isoformat(),
                    as_of_timestamp=updated_snapshot.as_of_timestamp.isoformat(),
                    base_currency=self.config.base_currency,
                    valuation_timezone=self.config.valuation_timezone,
                    config_version=self.config.config_version,
                    config_hash=self.config.config_hash,
                    status=ReportStatus.BLOCKED,
                    status_reason=f"Blocked due to missing return history: {missing_returns}",
                    input_hashes=hashes,
                    snapshot=updated_snapshot,
                    exposure=None,
                    var_es=None,
                    liquidity=None,
                    stress_results=(),
                    backtest=None,
                    limit_evaluations=(),
                    breaches=(),
                    methodology_notes=self._methodology_notes(),
                    uncertainty_disclosures=(
                        "Risk report blocked because historical return series are incomplete.",
                    ),
                    reconciliation_checks={
                        "valuation_complete": snapshot.is_complete,
                        "returns_complete": False,
                    },
                )
        else:
            var_es = compute_var_es_summary(snapshot, return_series, self.config)
            _, _, _, pnl_series = build_portfolio_pnl_series(snapshot, return_series)
            if len(pnl_series) > self.config.backtest.rolling_window_days:
                backtest = run_var_backtest(
                    dates=return_dates,
                    pnl_series=pnl_series,
                    confidence_level=self.config.backtest.confidence_level,
                    rolling_window_days=self.config.backtest.rolling_window_days,
                    kupiec_significance_level=self.config.backtest.kupiec_significance_level,
                )

        # Evaluate limits & generate OPEN breach escalation records (never auto-acknowledged)
        monitored_metrics = extract_monitored_metrics(exposure, var_es, liquidity, stress_results)
        applicable_rules = tuple(
            r for r in self.config.limits if r.metric in monitored_metrics
        )
        if len(applicable_rules) == len(self.config.limits):
            limit_evals, breaches = evaluate_limits(
                metrics=monitored_metrics,
                config=self.config,
                correlation_id=corr_id,
                as_of_date=snapshot.as_of_date.isoformat(),
                created_at=gen_ts,
            )
        else:
            # Degraded/incomplete mode: evaluate only metrics that could be calculated
            partial_cfg = RiskConfig(
                config_version=self.config.config_version,
                config_hash=self.config.config_hash,
                fund_id=self.config.fund_id,
                fund_name=self.config.fund_name,
                base_currency=self.config.base_currency,
                valuation_timezone=self.config.valuation_timezone,
                money_decimal_places=self.config.money_decimal_places,
                rounding_mode=self.config.rounding_mode,
                data_quality=self.config.data_quality,
                var_settings=self.config.var_settings,
                liquidity=self.config.liquidity,
                backtest=self.config.backtest,
                limits=applicable_rules,
            )
            limit_evals, breaches = evaluate_limits(
                metrics=monitored_metrics,
                config=partial_cfg,
                correlation_id=corr_id,
                as_of_date=snapshot.as_of_date.isoformat(),
                created_at=gen_ts,
            )

        # Determine final report status
        if not snapshot.is_complete or bool(extra_issues):
            status = ReportStatus.INCOMPLETE
            status_reason = (
                "Incomplete data detected (degraded mode enabled); partial metrics reported "
                "with explicit data quality warnings."
            )
        elif snapshot.stale_quotes:
            status = ReportStatus.COMPLETE
            status_reason = f"Completed with stale-quote warning(s): {list(snapshot.stale_quotes)}"
        else:
            status = ReportStatus.COMPLETE
            status_reason = "All valuation, exposure, VaR/ES, stress, backtest, and limit checks completed."

        # Reconciliation checks (exact monetary invariants + Euler component VaR check)
        recon: Dict[str, Any] = {
            "valuation_complete": snapshot.is_complete,
            "nav_reconciliation_diff_gbp": str(exposure.reconciliation_nav_diff_gbp),
            "nav_reconciled": exposure.reconciliation_nav_diff_gbp == Decimal("0.00"),
            "gross_reconciliation_diff_gbp": str(exposure.reconciliation_gross_diff_gbp),
            "gross_reconciled": exposure.reconciliation_gross_diff_gbp == Decimal("0.00"),
            "net_reconciliation_diff_gbp": str(exposure.reconciliation_net_diff_gbp),
            "net_reconciled": exposure.reconciliation_net_diff_gbp == Decimal("0.00"),
        }
        if var_es is not None:
            param_99 = next(
                (m for m in var_es.metrics if m.method == "parametric_normal" and abs(m.confidence_level - 0.99) < 1e-9),
                None,
            )
            if param_99 is not None:
                comp_sum = sum(var_es.component_var_99_gbp.values())
                comp_diff = abs(comp_sum - param_99.var_gbp)
                recon["component_var_99_sum_gbp"] = round(comp_sum, 2)
                recon["parametric_var_99_gbp"] = param_99.var_gbp
                recon["component_var_euler_reconciled"] = comp_diff <= 1.0

        disclosures = list(self._uncertainty_disclosures())
        if var_es and var_es.nonlinear_warnings:
            disclosures.extend(var_es.nonlinear_warnings)
        if status == ReportStatus.INCOMPLETE:
            disclosures.append(
                "REPORT INCOMPLETE: One or more positions/FX/returns were missing; figures exclude unvalued items."
            )

        final_snapshot = (
            ValuationSnapshot(
                fund_id=snapshot.fund_id,
                as_of_date=snapshot.as_of_date,
                as_of_timestamp=snapshot.as_of_timestamp,
                base_currency=snapshot.base_currency,
                valued_positions=snapshot.valued_positions,
                valued_cash=snapshot.valued_cash,
                total_cash_gbp=snapshot.total_cash_gbp,
                total_positions_mv_gbp=snapshot.total_positions_mv_gbp,
                nav_gbp=snapshot.nav_gbp,
                data_issues=snapshot.data_issues + tuple(extra_issues),
                missing_prices=snapshot.missing_prices,
                missing_fx=snapshot.missing_fx,
                stale_quotes=snapshot.stale_quotes,
                is_complete=False,
                input_hashes=snapshot.input_hashes,
            )
            if extra_issues
            else snapshot
        )

        return DailyRiskReport(
            correlation_id=corr_id,
            generated_at=gen_ts,
            fund_id=final_snapshot.fund_id,
            fund_name=self.config.fund_name,
            as_of_date=final_snapshot.as_of_date.isoformat(),
            as_of_timestamp=final_snapshot.as_of_timestamp.isoformat(),
            base_currency=self.config.base_currency,
            valuation_timezone=self.config.valuation_timezone,
            config_version=self.config.config_version,
            config_hash=self.config.config_hash,
            status=status,
            status_reason=status_reason,
            input_hashes=hashes,
            snapshot=final_snapshot,
            exposure=exposure,
            var_es=var_es,
            liquidity=liquidity,
            stress_results=stress_results,
            backtest=backtest,
            limit_evaluations=limit_evals,
            breaches=breaches,
            methodology_notes=self._methodology_notes(),
            uncertainty_disclosures=tuple(disclosures),
            reconciliation_checks=recon,
        )

    def _methodology_notes(self) -> tuple:
        return (
            f"GBP valuation uses exact Decimal arithmetic ({self.config.money_decimal_places}dp, {self.config.rounding_mode}) at {self.config.valuation_timezone} close.",
            "Currency exposures combine funded positions and cash balances to capture full economic FX risk.",
            "Historical VaR uses Hyndman-Fan Type 7 linear interpolation; Historical ES uses the Rockafellar-Uryasev empirical tail expectation (guaranteeing ES >= VaR).",
            "Parametric VaR/ES uses multivariate normal zero-mean short-horizon variance-covariance with Euler component VaR decomposition.",
            "Stress scenarios apply multi-factor equity/rate shocks compounded with FX shocks, delta-gamma revaluation for nonlinear options, and stressed spread/impact liquidity haircuts.",
            "VaR backtesting runs strict out-of-sample rolling historical windows with Kupiec POF unconditional coverage testing and Basel 250-day traffic-light classification.",
        )

    def _uncertainty_disclosures(self) -> tuple:
        return (
            "Synthetic offline fixture data is used for educational/prototype demonstration; outputs are not investment advice or production regulatory filings.",
            "Historical VaR/ES assumes future loss distributions resemble the lookback sample and can understate regime shifts or liquidity dry-ups.",
            "Parametric Normal VaR/ES understates fat tails (leptokurtosis), tail dependence, and option convexity.",
            "ADV days-to-liquidate proxies assume constant market participation and can deteriorate sharply during market stress.",
        )


def run_daily_risk(
    config_path: Path,
    positions_path: Path,
    market_path: Path,
    returns_path: Path,
    stress_path: Path,
    correlation_id: Optional[str] = None,
) -> DailyRiskReport:
    """Convenience entry point to run a daily risk report from local files."""
    config = load_config(config_path)
    pos_payload, pos_hash = load_positions_payload(positions_path)
    mkt_payload, mkt_hash = load_market_payload(market_path)
    ret_dates, ret_series, ret_hash = load_historical_returns(returns_path)
    scenarios, stress_hash = load_stress_scenarios(stress_path)

    engine = RiskEngine(config)
    return engine.run_from_payloads(
        positions_payload=pos_payload,
        market_payload=mkt_payload,
        return_dates=ret_dates,
        return_series=ret_series,
        stress_scenarios=scenarios,
        input_hashes={
            "positions": pos_hash,
            "market_snapshot": mkt_hash,
            "historical_returns": ret_hash,
            "stress_scenarios": stress_hash,
        },
        correlation_id=correlation_id,
    )
