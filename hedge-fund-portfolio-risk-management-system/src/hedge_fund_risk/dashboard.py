"""Optional Streamlit UI adapter (separated from domain logic).

Run with: streamlit run src/hedge_fund_risk/dashboard.py
Requires optional dependency: pip install -e '.[dashboard]'
"""

from __future__ import annotations

from pathlib import Path

from .engine import run_daily_risk
from .report import render_markdown_report


def run_dashboard() -> None:  # pragma: no cover - optional UI transport
    try:
        import streamlit as st
    except ImportError as exc:
        raise RuntimeError(
            "Streamlit dashboard requires optional dependencies: pip install -e '.[dashboard]'"
        ) from exc

    root = Path(__file__).resolve().parents[2]
    st.set_page_config(page_title="Hedge Fund Portfolio Risk Dashboard", layout="wide")
    st.title("Hedge Fund Portfolio Risk Management System (Offline Prototype)")

    report = run_daily_risk(
        config_path=root / "configs" / "default_risk_config.json",
        positions_path=root / "fixtures" / "positions.json",
        market_path=root / "fixtures" / "market_snapshot.json",
        returns_path=root / "fixtures" / "historical_returns.csv",
        stress_path=root / "fixtures" / "stress_scenarios.json",
    )

    if report.exposure is not None:
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("GBP NAV", f"£{float(report.exposure.nav_gbp):,.0f}")
        c2.metric("Gross Leverage", f"{report.exposure.gross_leverage:.2f}x")
        c3.metric("Net Exposure", f"{report.exposure.net_leverage * 100:.1f}%")
        c4.metric("Active Escalations", str(len(report.breaches)))

    st.markdown(render_markdown_report(report))


if __name__ == "__main__":  # pragma: no cover
    run_dashboard()
