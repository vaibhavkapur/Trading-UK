"""Optional Streamlit interactive search and data-lineage dashboard.

Run after installing optional UI extras (`pip install -e ".[ui]"`):
    PYTHONPATH=src streamlit run src/uk_equity_scanner/adapters/dashboard_streamlit.py
"""

from __future__ import annotations

from pathlib import Path

from uk_equity_scanner.adapters.csv_export import render_screening_csv
from uk_equity_scanner.adapters.fixture_loader import (
    LocalFixtureRepository,
    load_alert_rules,
    load_config,
)
from uk_equity_scanner.adapters.sqlite_store import JsonlAuditLogger, SQLiteScannerStore
from uk_equity_scanner.application.scanner_service import EquityScannerService
from uk_equity_scanner.domain.models import parse_utc_timestamp


def main() -> None:
    try:
        import streamlit as st  # type: ignore
    except ImportError as exc:  # pragma: no cover
        raise SystemExit(
            "Streamlit is not installed. Run `pip install -e '.[ui]'` or use the offline HTML dashboard."
        ) from exc

    st.set_page_config(page_title="UK Equity Market Scanner", layout="wide")
    st.title("UK Equity Market Scanner (Offline Synthetic Fixtures)")
    st.caption("Point-in-time fundamentals, quote freshness controls, and exact GBX/GBP normalization.")

    project_root = Path(__file__).resolve().parents[3]
    config = load_config(project_root / "configs" / "scanner_config_v1.json")
    rules = load_alert_rules(project_root / "configs" / "alert_rules.json")
    repo = LocalFixtureRepository(project_root / config.fixtures_dir)
    store = SQLiteScannerStore(project_root / "artifacts" / "ui_scanner.sqlite3")
    audit = JsonlAuditLogger(project_root / "artifacts" / "ui_audit.jsonl")
    service = EquityScannerService(repo, store, config, audit)

    with st.sidebar:
        st.header("Screen Controls")
        as_of_str = st.selectbox(
            "As-Of Timestamp (UTC)",
            ["2026-03-10T15:30:00Z", "2026-01-10T15:30:00Z"],
        )
        dsl = st.text_input(
            "Screening DSL",
            value="adv_value_gbp_20d >= 5000000 AND momentum_20d >= 0.04",
        )
        sort_by = st.selectbox(
            "Rank By",
            ["momentum_20d", "adv_value_gbp_20d", "market_cap_gbp", "pe_ratio", "dividend_yield_pct", "volatility_20d"],
        )
        sort_dir = st.radio("Direction", ["desc", "asc"], horizontal=True)

    result = service.screen(
        as_of=parse_utc_timestamp(as_of_str),
        dsl=dsl,
        sort_by=sort_by,
        sort_dir=sort_dir,
        persist_snapshot=True,
    )

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Active Universe", result.universe_active_count)
    c2.metric("Fresh Eligible", result.fresh_eligible_count)
    c3.metric("Matched", result.matched_count)
    c4.metric("Stale Excluded", result.excluded_stale_count)

    rows = [
        {
            "Ticker": r.instrument.ticker,
            "ISIN": r.instrument.isin,
            "MIC": r.instrument.mic,
            "Ccy": r.instrument.exchange_currency,
            "Native Px": str(r.metrics.price_native),
            "GBP Px": str(r.metrics.price_gbp),
            "Mkt Cap (£B)": round(float(r.metrics.market_cap_gbp) / 1e9, 2)
            if r.metrics.market_cap_gbp
            else None,
            "20d ADV (£M)": round(float(r.metrics.adv_value_gbp_20d) / 1e6, 2)
            if r.metrics.adv_value_gbp_20d
            else None,
            "20d Mom": r.metrics.momentum_20d,
            "20d Vol": r.metrics.volatility_20d,
            "P/E": r.metrics.pe_ratio,
            "Div %": r.metrics.dividend_yield_pct,
            "Quote Age (s)": r.lineage.quote_age_seconds,
            "PIT Filing": r.lineage.fundamental_filing_id or r.lineage.fundamental_status,
        }
        for r in result.results
    ]
    st.dataframe(rows, use_container_width=True)

    st.download_button(
        "Download CSV with Lineage Metadata",
        data=render_screening_csv(result),
        file_name=f"{result.snapshot_id}.csv",
        mime="text/csv",
    )

    if result.results:
        selected_ticker = st.selectbox(
            "Inspect Instrument Lineage",
            [r.instrument.ticker for r in result.results],
        )
        chosen = next(r for r in result.results if r.instrument.ticker == selected_ticker)
        st.json(chosen.lineage.to_dict())

    if st.button("Run Deduplicated Alert Scan"):
        summary = service.run_alert_scan(rules, as_of=parse_utc_timestamp(as_of_str))
        st.json(summary.to_dict())


if __name__ == "__main__":  # pragma: no cover
    main()
