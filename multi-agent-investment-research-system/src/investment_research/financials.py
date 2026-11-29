"""Deterministic Decimal financial extraction, ratio engine, fact/assumption separation,
and cross-source numeric conflict detection for UK equities (GBP/GBX).
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Dict, List, Optional, Sequence, Tuple

from investment_research.models import (
    ConflictSeverity,
    DerivedMetric,
    ExplicitAssumption,
    FinancialStatement,
    MarketSnapshot,
    ReportedFact,
    ResearchConfig,
    SourceConflict,
    SourceDocument,
    gbx_to_gbp,
    round_gbp,
    round_pct,
    round_ratio,
)


_HUNDRED = Decimal("100")


def _safe_div(numerator: Decimal, denominator: Decimal) -> Optional[Decimal]:
    if denominator == Decimal("0"):
        return None
    return numerator / denominator


def extract_reported_facts(
    statements: Sequence[FinancialStatement],
    market_snapshot: Optional[MarketSnapshot],
) -> List[ReportedFact]:
    """Extract immutable ReportedFacts directly from IFRS statements and market snapshots."""
    facts: List[ReportedFact] = []
    for st in statements:
        p = st.fiscal_period
        sid = st.source_id
        pub = st.published_at_utc
        spec = [
            ("revenue_gbp_m", st.revenue_m, "GBP_m", "IFRS_STATUTORY", f"{p} statutory revenue"),
            ("gross_profit_gbp_m", st.gross_profit_m, "GBP_m", "IFRS_STATUTORY", f"{p} statutory gross profit"),
            ("operating_profit_gbp_m", st.operating_profit_m, "GBP_m", "IFRS_STATUTORY", f"{p} statutory operating profit"),
            (
                "adjusted_operating_profit_gbp_m",
                st.adjusted_operating_profit_m,
                "GBP_m",
                "ADJUSTED_NON_GAAP",
                f"{p} management-adjusted operating profit",
            ),
            ("depreciation_amortisation_gbp_m", st.depreciation_amortisation_m, "GBP_m", "IFRS_STATUTORY", f"{p} D&A"),
            ("finance_costs_gbp_m", st.finance_costs_m, "GBP_m", "IFRS_STATUTORY", f"{p} finance costs"),
            ("net_income_gbp_m", st.net_income_m, "GBP_m", "IFRS_STATUTORY", f"{p} statutory net income"),
            ("operating_cash_flow_gbp_m", st.operating_cash_flow_m, "GBP_m", "IFRS_STATUTORY", f"{p} operating cash flow"),
            ("capex_gbp_m", st.capex_m, "GBP_m", "IFRS_STATUTORY", f"{p} capital expenditure"),
            ("total_assets_gbp_m", st.total_assets_m, "GBP_m", "IFRS_STATUTORY", f"{p} total assets"),
            ("current_assets_gbp_m", st.current_assets_m, "GBP_m", "IFRS_STATUTORY", f"{p} current assets"),
            ("cash_and_equivalents_gbp_m", st.cash_and_equivalents_m, "GBP_m", "IFRS_STATUTORY", f"{p} cash & equivalents"),
            ("current_liabilities_gbp_m", st.current_liabilities_m, "GBP_m", "IFRS_STATUTORY", f"{p} current liabilities"),
            ("total_debt_gbp_m", st.total_debt_m, "GBP_m", "IFRS_STATUTORY", f"{p} total debt incl. IFRS 16 leases"),
            ("total_equity_gbp_m", st.total_equity_m, "GBP_m", "IFRS_STATUTORY", f"{p} shareholders' equity"),
            ("diluted_shares_m", st.diluted_shares_m, "shares_m", "IFRS_STATUTORY", f"{p} diluted share count"),
            ("dividend_per_share_gbx", st.dividend_per_share_gbx, "GBX", "IFRS_STATUTORY", f"{p} declared DPS (pence)"),
        ]
        for metric_name, val, unit, basis, note in spec:
            facts.append(
                ReportedFact(
                    fact_id=f"FACT-{st.statement_id}-{metric_name}",
                    source_id=sid,
                    fiscal_period=p,
                    metric_name=metric_name,
                    value=val,
                    unit=unit,
                    currency=st.currency if unit != "GBX" else "GBX",
                    reported_basis=basis,
                    published_at_utc=pub,
                    verbatim_note=note,
                )
            )

    if market_snapshot is not None:
        facts.append(
            ReportedFact(
                fact_id=f"FACT-{market_snapshot.snapshot_id}-share_price_gbx",
                source_id=market_snapshot.snapshot_id,
                fiscal_period="SPOT",
                metric_name="share_price_gbx",
                value=market_snapshot.share_price_gbx,
                unit="GBX",
                currency="GBX",
                reported_basis="MARKET_DATA",
                published_at_utc=market_snapshot.as_of_utc,
                verbatim_note=f"LSE closing price in pence from {market_snapshot.source_name}",
            )
        )
        facts.append(
            ReportedFact(
                fact_id=f"FACT-{market_snapshot.snapshot_id}-share_price_gbp",
                source_id=market_snapshot.snapshot_id,
                fiscal_period="SPOT",
                metric_name="share_price_gbp",
                value=gbx_to_gbp(market_snapshot.share_price_gbx),
                unit="GBP",
                currency="GBP",
                reported_basis="MARKET_DATA",
                published_at_utc=market_snapshot.as_of_utc,
                verbatim_note="Exact GBX->GBP conversion (share_price_gbx * 0.01)",
            )
        )
    return facts


def build_explicit_assumptions(config: ResearchConfig) -> List[ExplicitAssumption]:
    """Return explicitly separated valuation/modelling assumptions (never mixed into reported facts)."""
    va = config.valuation_assumptions
    return [
        ExplicitAssumption(
            assumption_id="ASSUMP-UK-RFR",
            label="UK 10Y Gilt Risk-Free Rate",
            value=round_pct(va.uk_risk_free_rate * _HUNDRED),
            unit="%",
            rationale="Synthetic UK sovereign yield benchmark for cost-of-equity reference.",
            sensitivity_note="Each +50 bps rise increases implied cost of equity by +50 bps.",
        ),
        ExplicitAssumption(
            assumption_id="ASSUMP-UK-ERP",
            label="UK Equity Risk Premium",
            value=round_pct(va.equity_risk_premium * _HUNDRED),
            unit="%",
            rationale="Synthetic FTSE 250 equity risk premium assumption.",
            sensitivity_note="Higher ERP compresses justified valuation multiples.",
        ),
        ExplicitAssumption(
            assumption_id="ASSUMP-BETA",
            label="Assumed Equity Beta",
            value=va.assumed_beta,
            unit="x",
            rationale=va.note,
            sensitivity_note="Cyclical industrial exposure can push realised beta above 1.2x in downturns.",
        ),
        ExplicitAssumption(
            assumption_id="ASSUMP-LTG",
            label="Terminal Long-Term Growth Rate",
            value=round_pct(va.long_term_growth_rate * _HUNDRED),
            unit="%",
            rationale="Assumed nominal UK GDP / inflation-aligned terminal growth cap.",
            sensitivity_note="Not a company forecast; used strictly for illustrative CAPM/Gordon sensitivity.",
        ),
    ]


def compute_deterministic_metrics(
    statements: Sequence[FinancialStatement],
    market_snapshot: Optional[MarketSnapshot],
    assumptions: Sequence[ExplicitAssumption],
    config: ResearchConfig,
) -> List[DerivedMetric]:
    """Compute exact Decimal financial ratios strictly separating fact-only vs assumption-dependent outputs."""
    metrics: List[DerivedMetric] = []
    tol_pct = config.numeric_tolerances.percentage_points
    tol_gbp = config.numeric_tolerances.currency_gbp
    tol_ratio = config.numeric_tolerances.ratio_decimal

    annuals = [s for s in statements if s.period_type == "ANNUAL"]
    interims = [s for s in statements if s.period_type == "INTERIM"]

    def _add_period_ratios(st: FinancialStatement, prior_annual: Optional[FinancialStatement] = None) -> None:
        p = st.fiscal_period
        prefix = p.lower()
        sid = st.statement_id

        # Profitability margins (fact-only)
        gross_margin = _safe_div(st.gross_profit_m * _HUNDRED, st.revenue_m)
        if gross_margin is not None:
            metrics.append(
                DerivedMetric(
                    metric_id=f"{prefix}_gross_margin_pct",
                    fiscal_period=p,
                    name=f"{p} Gross Margin",
                    value=round_pct(gross_margin),
                    unit="%",
                    formula="gross_profit_m / revenue_m * 100",
                    source_fact_ids=(f"FACT-{sid}-gross_profit_gbp_m", f"FACT-{sid}-revenue_gbp_m"),
                    assumption_ids=(),
                    uses_assumptions=False,
                    tolerance=tol_pct,
                )
            )

        op_margin = _safe_div(st.operating_profit_m * _HUNDRED, st.revenue_m)
        if op_margin is not None:
            metrics.append(
                DerivedMetric(
                    metric_id=f"{prefix}_operating_margin_pct",
                    fiscal_period=p,
                    name=f"{p} Statutory Operating Margin",
                    value=round_pct(op_margin),
                    unit="%",
                    formula="operating_profit_m / revenue_m * 100",
                    source_fact_ids=(f"FACT-{sid}-operating_profit_gbp_m", f"FACT-{sid}-revenue_gbp_m"),
                    assumption_ids=(),
                    uses_assumptions=False,
                    tolerance=tol_pct,
                )
            )

        adj_op_margin = _safe_div(st.adjusted_operating_profit_m * _HUNDRED, st.revenue_m)
        if adj_op_margin is not None:
            metrics.append(
                DerivedMetric(
                    metric_id=f"{prefix}_adjusted_operating_margin_pct",
                    fiscal_period=p,
                    name=f"{p} Adjusted Operating Margin (Non-GAAP)",
                    value=round_pct(adj_op_margin),
                    unit="%",
                    formula="adjusted_operating_profit_m / revenue_m * 100",
                    source_fact_ids=(f"FACT-{sid}-adjusted_operating_profit_gbp_m", f"FACT-{sid}-revenue_gbp_m"),
                    assumption_ids=(),
                    uses_assumptions=False,
                    tolerance=tol_pct,
                )
            )

        # Statutory vs Adjusted add-back gap
        addback_gap = round_gbp(st.adjusted_operating_profit_m - st.operating_profit_m)
        addback_pct = _safe_div(addback_gap * _HUNDRED, st.operating_profit_m)
        metrics.append(
            DerivedMetric(
                metric_id=f"{prefix}_nongaap_addback_gbp_m",
                fiscal_period=p,
                name=f"{p} Non-GAAP Operating Add-Back",
                value=addback_gap,
                unit="GBP_m",
                formula="adjusted_operating_profit_m - operating_profit_m",
                source_fact_ids=(
                    f"FACT-{sid}-adjusted_operating_profit_gbp_m",
                    f"FACT-{sid}-operating_profit_gbp_m",
                ),
                assumption_ids=(),
                uses_assumptions=False,
                tolerance=tol_gbp,
            )
        )
        if addback_pct is not None:
            metrics.append(
                DerivedMetric(
                    metric_id=f"{prefix}_nongaap_addback_pct",
                    fiscal_period=p,
                    name=f"{p} Non-GAAP Add-Back (% of Statutory EBIT)",
                    value=round_pct(addback_pct),
                    unit="%",
                    formula="(adjusted_operating_profit_m - operating_profit_m) / operating_profit_m * 100",
                    source_fact_ids=(
                        f"FACT-{sid}-adjusted_operating_profit_gbp_m",
                        f"FACT-{sid}-operating_profit_gbp_m",
                    ),
                    assumption_ids=(),
                    uses_assumptions=False,
                    tolerance=tol_pct,
                )
            )

        # EBITDA & Net Debt & FCF
        ebitda = round_gbp(st.operating_profit_m + st.depreciation_amortisation_m)
        metrics.append(
            DerivedMetric(
                metric_id=f"{prefix}_ebitda_gbp_m",
                fiscal_period=p,
                name=f"{p} Statutory EBITDA",
                value=ebitda,
                unit="GBP_m",
                formula="operating_profit_m + depreciation_amortisation_m",
                source_fact_ids=(
                    f"FACT-{sid}-operating_profit_gbp_m",
                    f"FACT-{sid}-depreciation_amortisation_gbp_m",
                ),
                assumption_ids=(),
                uses_assumptions=False,
                tolerance=tol_gbp,
            )
        )

        net_debt = round_gbp(st.total_debt_m - st.cash_and_equivalents_m)
        metrics.append(
            DerivedMetric(
                metric_id=f"{prefix}_net_debt_gbp_m",
                fiscal_period=p,
                name=f"{p} Net Debt (incl. IFRS 16)",
                value=net_debt,
                unit="GBP_m",
                formula="total_debt_m - cash_and_equivalents_m",
                source_fact_ids=(
                    f"FACT-{sid}-total_debt_gbp_m",
                    f"FACT-{sid}-cash_and_equivalents_gbp_m",
                ),
                assumption_ids=(),
                uses_assumptions=False,
                tolerance=tol_gbp,
            )
        )

        fcf = round_gbp(st.operating_cash_flow_m - st.capex_m)
        metrics.append(
            DerivedMetric(
                metric_id=f"{prefix}_fcf_gbp_m",
                fiscal_period=p,
                name=f"{p} Free Cash Flow",
                value=fcf,
                unit="GBP_m",
                formula="operating_cash_flow_m - capex_m",
                source_fact_ids=(f"FACT-{sid}-operating_cash_flow_gbp_m", f"FACT-{sid}-capex_gbp_m"),
                assumption_ids=(),
                uses_assumptions=False,
                tolerance=tol_gbp,
            )
        )

        cash_conv = _safe_div(fcf * _HUNDRED, st.net_income_m)
        if cash_conv is not None:
            metrics.append(
                DerivedMetric(
                    metric_id=f"{prefix}_fcf_conversion_pct",
                    fiscal_period=p,
                    name=f"{p} FCF Conversion (FCF / Net Income)",
                    value=round_pct(cash_conv),
                    unit="%",
                    formula="(operating_cash_flow_m - capex_m) / net_income_m * 100",
                    source_fact_ids=(
                        f"FACT-{sid}-operating_cash_flow_gbp_m",
                        f"FACT-{sid}-capex_gbp_m",
                        f"FACT-{sid}-net_income_gbp_m",
                    ),
                    assumption_ids=(),
                    uses_assumptions=False,
                    tolerance=tol_pct,
                )
            )

        current_ratio = _safe_div(st.current_assets_m, st.current_liabilities_m)
        if current_ratio is not None:
            metrics.append(
                DerivedMetric(
                    metric_id=f"{prefix}_current_ratio",
                    fiscal_period=p,
                    name=f"{p} Current Ratio",
                    value=round_ratio(current_ratio),
                    unit="x",
                    formula="current_assets_m / current_liabilities_m",
                    source_fact_ids=(
                        f"FACT-{sid}-current_assets_gbp_m",
                        f"FACT-{sid}-current_liabilities_gbp_m",
                    ),
                    assumption_ids=(),
                    uses_assumptions=False,
                    tolerance=tol_ratio,
                )
            )

        int_cov = _safe_div(st.operating_profit_m, st.finance_costs_m)
        if int_cov is not None:
            metrics.append(
                DerivedMetric(
                    metric_id=f"{prefix}_interest_coverage",
                    fiscal_period=p,
                    name=f"{p} Interest Coverage",
                    value=round_ratio(int_cov),
                    unit="x",
                    formula="operating_profit_m / finance_costs_m",
                    source_fact_ids=(
                        f"FACT-{sid}-operating_profit_gbp_m",
                        f"FACT-{sid}-finance_costs_gbp_m",
                    ),
                    assumption_ids=(),
                    uses_assumptions=False,
                    tolerance=tol_ratio,
                )
            )

        if st.period_type == "ANNUAL":
            net_debt_ebitda = _safe_div(net_debt, ebitda)
            if net_debt_ebitda is not None:
                metrics.append(
                    DerivedMetric(
                        metric_id=f"{prefix}_net_debt_to_ebitda",
                        fiscal_period=p,
                        name=f"{p} Net Debt / EBITDA",
                        value=round_ratio(net_debt_ebitda),
                        unit="x",
                        formula="(total_debt_m - cash_and_equivalents_m) / (operating_profit_m + depreciation_amortisation_m)",
                        source_fact_ids=(
                            f"FACT-{sid}-total_debt_gbp_m",
                            f"FACT-{sid}-cash_and_equivalents_gbp_m",
                            f"FACT-{sid}-operating_profit_gbp_m",
                            f"FACT-{sid}-depreciation_amortisation_gbp_m",
                        ),
                        assumption_ids=(),
                        uses_assumptions=False,
                        tolerance=tol_ratio,
                    )
                )

            roe = _safe_div(st.net_income_m * _HUNDRED, st.total_equity_m)
            if roe is not None:
                metrics.append(
                    DerivedMetric(
                        metric_id=f"{prefix}_roe_pct",
                        fiscal_period=p,
                        name=f"{p} Return on Equity (ROE)",
                        value=round_pct(roe),
                        unit="%",
                        formula="net_income_m / total_equity_m * 100",
                        source_fact_ids=(f"FACT-{sid}-net_income_gbp_m", f"FACT-{sid}-total_equity_gbp_m"),
                        assumption_ids=(),
                        uses_assumptions=False,
                        tolerance=tol_pct,
                    )
                )

            cap_emp = st.total_assets_m - st.current_liabilities_m
            roce = _safe_div(st.operating_profit_m * _HUNDRED, cap_emp)
            if roce is not None:
                metrics.append(
                    DerivedMetric(
                        metric_id=f"{prefix}_roce_pct",
                        fiscal_period=p,
                        name=f"{p} Return on Capital Employed (ROCE)",
                        value=round_pct(roce),
                        unit="%",
                        formula="operating_profit_m / (total_assets_m - current_liabilities_m) * 100",
                        source_fact_ids=(
                            f"FACT-{sid}-operating_profit_gbp_m",
                            f"FACT-{sid}-total_assets_gbp_m",
                            f"FACT-{sid}-current_liabilities_gbp_m",
                        ),
                        assumption_ids=(),
                        uses_assumptions=False,
                        tolerance=tol_pct,
                    )
                )

            eps_gbx = _safe_div(st.net_income_m * _HUNDRED, st.diluted_shares_m)
            if eps_gbx is not None:
                metrics.append(
                    DerivedMetric(
                        metric_id=f"{prefix}_basic_eps_gbx",
                        fiscal_period=p,
                        name=f"{p} Diluted Statutory EPS",
                        value=round_pct(eps_gbx),
                        unit="GBX",
                        formula="net_income_m / diluted_shares_m * 100",
                        source_fact_ids=(f"FACT-{sid}-net_income_gbp_m", f"FACT-{sid}-diluted_shares_m"),
                        assumption_ids=(),
                        uses_assumptions=False,
                        tolerance=tol_pct,
                    )
                )

            if prior_annual is not None:
                rev_growth = _safe_div((st.revenue_m - prior_annual.revenue_m) * _HUNDRED, prior_annual.revenue_m)
                if rev_growth is not None:
                    metrics.append(
                        DerivedMetric(
                            metric_id=f"{prefix}_revenue_growth_pct",
                            fiscal_period=p,
                            name=f"{p} YoY Revenue Growth",
                            value=round_pct(rev_growth),
                            unit="%",
                            formula=f"({p}_revenue_m - {prior_annual.fiscal_period}_revenue_m) / {prior_annual.fiscal_period}_revenue_m * 100",
                            source_fact_ids=(
                                f"FACT-{sid}-revenue_gbp_m",
                                f"FACT-{prior_annual.statement_id}-revenue_gbp_m",
                            ),
                            assumption_ids=(),
                            uses_assumptions=False,
                            tolerance=tol_pct,
                        )
                    )
                op_growth = _safe_div(
                    (st.operating_profit_m - prior_annual.operating_profit_m) * _HUNDRED,
                    prior_annual.operating_profit_m,
                )
                if op_growth is not None:
                    metrics.append(
                        DerivedMetric(
                            metric_id=f"{prefix}_operating_profit_growth_pct",
                            fiscal_period=p,
                            name=f"{p} YoY Statutory Operating Profit Growth",
                            value=round_pct(op_growth),
                            unit="%",
                            formula=f"({p}_op - {prior_annual.fiscal_period}_op) / {prior_annual.fiscal_period}_op * 100",
                            source_fact_ids=(
                                f"FACT-{sid}-operating_profit_gbp_m",
                                f"FACT-{prior_annual.statement_id}-operating_profit_gbp_m",
                            ),
                            assumption_ids=(),
                            uses_assumptions=False,
                            tolerance=tol_pct,
                        )
                    )

    for idx, st in enumerate(annuals):
        prior = annuals[idx - 1] if idx > 0 else None
        _add_period_ratios(st, prior)
    for st in interims:
        _add_period_ratios(st, None)

    # Valuation metrics from latest annual statement + spot market snapshot
    if annuals and market_snapshot is not None:
        latest_annual = annuals[-1]
        latest_bs = interims[-1] if interims else latest_annual
        price_gbp = gbx_to_gbp(market_snapshot.share_price_gbx)
        mkt_cap = round_gbp(price_gbp * market_snapshot.diluted_shares_m)
        latest_net_debt = round_gbp(latest_bs.total_debt_m - latest_bs.cash_and_equivalents_m)
        ev = round_gbp(mkt_cap + latest_net_debt)
        annual_ebitda = round_gbp(latest_annual.operating_profit_m + latest_annual.depreciation_amortisation_m)

        metrics.append(
            DerivedMetric(
                metric_id="spot_market_cap_gbp_m",
                fiscal_period="SPOT",
                name="Market Capitalisation (GBP m)",
                value=mkt_cap,
                unit="GBP_m",
                formula="(share_price_gbx * 0.01) * diluted_shares_m",
                source_fact_ids=(f"FACT-{market_snapshot.snapshot_id}-share_price_gbp",),
                assumption_ids=(),
                uses_assumptions=False,
                tolerance=tol_gbp,
            )
        )
        metrics.append(
            DerivedMetric(
                metric_id="spot_enterprise_value_gbp_m",
                fiscal_period="SPOT",
                name="Enterprise Value (GBP m)",
                value=ev,
                unit="GBP_m",
                formula=f"market_cap_gbp_m + {latest_bs.fiscal_period}_net_debt_gbp_m",
                source_fact_ids=(
                    f"FACT-{market_snapshot.snapshot_id}-share_price_gbp",
                    f"FACT-{latest_bs.statement_id}-total_debt_gbp_m",
                    f"FACT-{latest_bs.statement_id}-cash_and_equivalents_gbp_m",
                ),
                assumption_ids=(),
                uses_assumptions=False,
                tolerance=tol_gbp,
            )
        )
        pe = _safe_div(mkt_cap, latest_annual.net_income_m)
        if pe is not None:
            metrics.append(
                DerivedMetric(
                    metric_id="spot_trailing_pe",
                    fiscal_period="SPOT",
                    name=f"Trailing Statutory P/E ({latest_annual.fiscal_period})",
                    value=round_ratio(pe),
                    unit="x",
                    formula=f"market_cap_gbp_m / {latest_annual.fiscal_period}_net_income_m",
                    source_fact_ids=(
                        f"FACT-{market_snapshot.snapshot_id}-share_price_gbp",
                        f"FACT-{latest_annual.statement_id}-net_income_gbp_m",
                    ),
                    assumption_ids=(),
                    uses_assumptions=False,
                    tolerance=tol_ratio,
                )
            )
        ev_ebitda = _safe_div(ev, annual_ebitda)
        if ev_ebitda is not None:
            metrics.append(
                DerivedMetric(
                    metric_id="spot_trailing_ev_to_ebitda",
                    fiscal_period="SPOT",
                    name=f"Trailing EV / EBITDA ({latest_annual.fiscal_period})",
                    value=round_ratio(ev_ebitda),
                    unit="x",
                    formula=f"enterprise_value_gbp_m / {latest_annual.fiscal_period}_ebitda_gbp_m",
                    source_fact_ids=(
                        f"FACT-{market_snapshot.snapshot_id}-share_price_gbp",
                        f"FACT-{latest_annual.statement_id}-operating_profit_gbp_m",
                        f"FACT-{latest_annual.statement_id}-depreciation_amortisation_gbp_m",
                    ),
                    assumption_ids=(),
                    uses_assumptions=False,
                    tolerance=tol_ratio,
                )
            )
        div_yield = _safe_div(latest_annual.dividend_per_share_gbx * _HUNDRED, market_snapshot.share_price_gbx)
        if div_yield is not None:
            metrics.append(
                DerivedMetric(
                    metric_id="spot_dividend_yield_pct",
                    fiscal_period="SPOT",
                    name=f"Trailing Dividend Yield ({latest_annual.fiscal_period})",
                    value=round_pct(div_yield),
                    unit="%",
                    formula="dividend_per_share_gbx / share_price_gbx * 100",
                    source_fact_ids=(
                        f"FACT-{latest_annual.statement_id}-dividend_per_share_gbx",
                        f"FACT-{market_snapshot.snapshot_id}-share_price_gbx",
                    ),
                    assumption_ids=(),
                    uses_assumptions=False,
                    tolerance=tol_pct,
                )
            )

        # Assumption-dependent illustrative CAPM Cost of Equity & FCF Yield Spread (explicitly tagged uses_assumptions=True)
        va = config.valuation_assumptions
        coe = round_pct((va.uk_risk_free_rate + va.assumed_beta * va.equity_risk_premium) * _HUNDRED)
        metrics.append(
            DerivedMetric(
                metric_id="assumed_capm_cost_of_equity_pct",
                fiscal_period="MODEL_ASSUMPTION",
                name="Illustrative CAPM Cost of Equity (Assumption-Based)",
                value=coe,
                unit="%",
                formula="(uk_risk_free_rate + assumed_beta * equity_risk_premium) * 100",
                source_fact_ids=(),
                assumption_ids=("ASSUMP-UK-RFR", "ASSUMP-UK-ERP", "ASSUMP-BETA"),
                uses_assumptions=True,
                tolerance=tol_pct,
            )
        )

    return metrics


def detect_numeric_conflicts(
    documents: Sequence[SourceDocument],
    statements: Sequence[FinancialStatement],
    rel_threshold: Decimal = Decimal("0.005"),
) -> List[SourceConflict]:
    """Compare numeric metrics across documents and statements for the same fiscal period.

    Conflicts exceeding `rel_threshold` (default 0.5%) are explicitly flagged rather than silently resolved.
    """
    # Map (fiscal_period, metric_key) -> list of (source_id, source_name, Decimal value)
    observations: Dict[Tuple[str, str], List[Tuple[str, str, Decimal]]] = {}

    for doc in documents:
        for metric_key, value in doc.extracted_metrics.items():
            observations.setdefault((doc.fiscal_period, metric_key), []).append(
                (doc.document_id, doc.source_name, value)
            )

    for st in statements:
        stmt_metrics = {
            "revenue_gbp_m": st.revenue_m,
            "operating_profit_gbp_m": st.operating_profit_m,
            "adjusted_operating_profit_gbp_m": st.adjusted_operating_profit_m,
            "net_debt_gbp_m": round_gbp(st.total_debt_m - st.cash_and_equivalents_m),
        }
        for metric_key, value in stmt_metrics.items():
            # Avoid duplicating against the exact same source_id if already present
            bucket = observations.setdefault((st.fiscal_period, metric_key), [])
            if not any(src_id == st.source_id for src_id, _, _ in bucket):
                bucket.append((st.statement_id, f"Financial Statement ({st.accounting_standard})", value))

    conflicts: List[SourceConflict] = []
    counter = 0
    for (period, metric_key), obs_list in sorted(observations.items()):
        if len(obs_list) < 2:
            continue
        # Compare all distinct source pairs deterministically
        for i in range(len(obs_list)):
            for j in range(i + 1, len(obs_list)):
                src_a, name_a, val_a = obs_list[i]
                src_b, name_b, val_b = obs_list[j]
                if src_a == src_b:
                    continue
                denom = max(abs(val_a), abs(val_b), Decimal("0.0001"))
                rel_diff = abs(val_a - val_b) / denom
                if rel_diff > rel_threshold:
                    counter += 1
                    diff_abs = round_gbp(abs(val_a - val_b))
                    diff_pct = round_pct(rel_diff * _HUNDRED)
                    severity = (
                        ConflictSeverity.HIGH
                        if rel_diff >= Decimal("0.05")
                        else ConflictSeverity.MEDIUM
                    )
                    conflicts.append(
                        SourceConflict(
                            conflict_id=f"CONF-{period}-{metric_key}-{counter:02d}",
                            metric_or_topic=metric_key,
                            fiscal_period=period,
                            severity=severity,
                            source_a_id=src_a,
                            source_a_name=name_a,
                            source_a_value=str(val_a),
                            source_b_id=src_b,
                            source_b_name=name_b,
                            source_b_value=str(val_b),
                            variance_description=(
                                f"Discrepancy of {diff_abs} ({diff_pct}%) between {src_a} ({val_a}) "
                                f"and {src_b} ({val_b}) for {period} {metric_key}. "
                                "Flagged without silent resolution."
                            ),
                        )
                    )
    return conflicts


def check_data_freshness(
    as_of_utc: datetime,
    statements: Sequence[FinancialStatement],
    market_snapshot: Optional[MarketSnapshot],
    documents: Sequence[SourceDocument],
    config: ResearchConfig,
) -> List[str]:
    """Check for stale statements, stale market snapshots, or missing financial statements."""
    warnings: List[str] = []
    fresh = config.data_freshness

    if not statements:
        warnings.append(
            "NO_STRUCTURED_FINANCIAL_STATEMENTS: No point-in-time financial statements available; "
            "deterministic ratios omitted rather than fabricated."
        )
    else:
        latest_stmt = max(statements, key=lambda s: s.published_at_utc)
        age_days = (as_of_utc - latest_stmt.published_at_utc).days
        if age_days > fresh.max_financial_statement_age_days:
            warnings.append(
                f"STALE_FINANCIAL_STATEMENT: Latest statement {latest_stmt.statement_id} is {age_days} days old "
                f"(limit {fresh.max_financial_statement_age_days} days)."
            )

    if market_snapshot is None:
        warnings.append("MISSING_MARKET_SNAPSHOT: No point-in-time market price snapshot available.")
    else:
        snap_age_days = (as_of_utc - market_snapshot.as_of_utc).days
        if snap_age_days > fresh.max_market_snapshot_age_days:
            warnings.append(
                f"STALE_MARKET_SNAPSHOT: Latest snapshot {market_snapshot.snapshot_id} is {snap_age_days} days old "
                f"(limit {fresh.max_market_snapshot_age_days} days)."
            )

    if documents:
        latest_doc = max(documents, key=lambda d: d.published_at_utc)
        doc_age_days = (as_of_utc - latest_doc.published_at_utc).days
        if doc_age_days > fresh.max_announcement_age_days:
            warnings.append(
                f"STALE_ANNOUNCEMENTS: Most recent document {latest_doc.document_id} is {doc_age_days} days old "
                f"(limit {fresh.max_announcement_age_days} days)."
            )
    else:
        warnings.append("NO_VISIBLE_DOCUMENTS: Zero point-in-time announcements available for issuer.")

    return warnings
