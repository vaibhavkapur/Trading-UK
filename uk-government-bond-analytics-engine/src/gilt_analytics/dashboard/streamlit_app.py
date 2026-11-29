"""Optional Streamlit interactive portfolio sensitivity & curve scenario dashboard.

Run with:
    PYTHONPATH=src streamlit run src/gilt_analytics/dashboard/streamlit_app.py
"""

from __future__ import annotations

from gilt_analytics.curve.yield_curve import GBPYieldCurve
from gilt_analytics.portfolio.scenarios import ScenarioSpec
from gilt_analytics.service import GiltAnalyticsService


def main() -> None:
    try:
        import pandas as pd
        import streamlit as st
    except ImportError as exc:
        raise RuntimeError(
            "Streamlit dashboard requires optional dependencies: pip install -e '.[scientific,dashboard]'"
        ) from exc

    st.set_page_config(page_title="UK Gilt Analytics Engine", layout="wide")
    st.title("UK Government Bond Analytics Engine — Offline Scenario Dashboard")
    st.caption(
        "Synthetic DMO/BoE fixtures only · Conventional fixed-rate UK gilts (ACT/ACT ICMA, T+1 London, 7bd ex-div)"
    )

    service = GiltAnalyticsService()

    with st.sidebar:
        st.header("Curve & Stress Controls")
        interp = st.selectbox(
            "Curve Interpolation",
            options=["cubic_spline_zero", "linear_zero", "log_linear_df"],
            index=0,
        )
        curve_source = st.radio("Curve Source", options=["BoE Nominal Series", "Bootstrapped Gilts"])
        st.subheader("Custom Curve Shock (bps)")
        parallel_bps = st.slider("Parallel Shift (bps)", -100, 100, 25, step=5)
        kr_2y = st.slider("2Y Key-Rate (bps)", -50, 50, 0, step=5)
        kr_5y = st.slider("5Y Key-Rate (bps)", -50, 50, 0, step=5)
        kr_10y = st.slider("10Y Key-Rate (bps)", -50, 50, 0, step=5)
        kr_20y = st.slider("20Y Key-Rate (bps)", -50, 50, 0, step=5)
        kr_30y = st.slider("30Y Key-Rate (bps)", -50, 50, 0, step=5)

    if curve_source == "Bootstrapped Gilts":
        curve, _ = service.build_bootstrapped_curve(interpolation=interp)
    else:
        curve = GBPYieldCurve.from_boe_fixture(
            service.config.resolve_fixture("boe_yield_curve"),
            interpolation=interp,
        )

    custom_scenarios = [
        ScenarioSpec("PARALLEL_-25BP", "Headline -25bp rally", parallel_bps=-25.0),
        ScenarioSpec("PARALLEL_+25BP", "Headline +25bp sell-off", parallel_bps=+25.0),
        ScenarioSpec("CUSTOM_PARALLEL", f"Custom {parallel_bps:+.0f}bp parallel", parallel_bps=float(parallel_bps)),
        ScenarioSpec(
            "CUSTOM_KEY_RATE",
            "Custom key-rate twist",
            pillar_shifts_bps={
                2.0: float(kr_2y),
                5.0: float(kr_5y),
                10.0: float(kr_10y),
                20.0: float(kr_20y),
                30.0: float(kr_30y),
            },
        ),
    ]
    summary, outcomes, audit = service.run_portfolio_and_scenarios(curve=curve, scenarios=custom_scenarios)

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Dirty Market Value", f"£{summary.total_dirty_value_gbp:,.2f}")
    c2.metric("Portfolio DV01", f"£{summary.total_dv01_gbp:,.2f} / bp")
    c3.metric("Weighted Mod. Duration", f"{summary.weighted_modified_duration:.3f} yrs")
    c4.metric("Weighted YTM", f"{summary.weighted_ytm * 100:.3f}%")

    st.subheader("Portfolio Positions")
    pos_rows = [
        {
            "ISIN": pv.valuation.isin,
            "Gilt": pv.valuation.short_name,
            "Nominal (£)": float(pv.position.nominal_gbp),
            "Clean": float(pv.valuation.clean_price),
            "Accrued": float(pv.valuation.accrued_interest),
            "Dirty": float(pv.valuation.dirty_price),
            "YTM (%)": round(pv.valuation.yield_to_maturity * 100.0, 4),
            "ModDur": round(pv.valuation.modified_duration, 4),
            "Convexity": round(pv.valuation.convexity, 3),
            "DV01 (£)": float(pv.dv01_gbp),
            "Z-Spread (bp)": round(pv.valuation.z_spread_bps or 0.0, 2),
        }
        for pv in summary.positions
    ]
    st.dataframe(pd.DataFrame(pos_rows), use_container_width=True)

    col_left, col_right = st.columns(2)
    with col_left:
        st.subheader("Key-Rate DV01 Ladder (£ / bp)")
        kr_df = pd.DataFrame(
            [{"Pillar": k, "KRDV01 (£)": float(v)} for k, v in summary.key_rate_dv01_gbp.items()]
        ).set_index("Pillar")
        st.bar_chart(kr_df)

    with col_right:
        st.subheader("Scenario P&L (£)")
        sc_df = pd.DataFrame(
            [
                {
                    "Scenario": o.scenario_name,
                    "Full Reval P&L (£)": float(o.pnl_gbp),
                    "Taylor Approx (£)": float(o.taylor_approx_pnl_gbp),
                    "Residual (£)": float(o.unexplained_residual_gbp),
                }
                for o in outcomes
            ]
        )
        st.dataframe(sc_df, use_container_width=True)

    st.info(
        f"Audit Correlation ID: `{audit.correlation_id}` · Config v{audit.config_version} · "
        "Note: Index-linked UK gilts (RPI linkers) are intentionally excluded from conventional pricing."
    )


if __name__ == "__main__":
    main()
