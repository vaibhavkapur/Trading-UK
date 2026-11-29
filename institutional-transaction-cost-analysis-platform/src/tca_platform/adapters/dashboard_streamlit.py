"""Optional Streamlit interactive dashboard reading reproducible JSON reports or SQLite runs.

Run with:
    streamlit run src/tca_platform/adapters/dashboard_streamlit.py -- --report artifacts/demo/tca_report.json
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys


def main() -> None:
    try:
        import streamlit as st  # type: ignore
    except ImportError:
        print(
            "Optional dependency 'streamlit' is not installed. "
            "Install with: pip install -e '.[dashboard]' or open the offline HTML dashboard at artifacts/demo/dashboard.html",
            file=sys.stderr,
        )
        raise SystemExit(1)

    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--report", default="artifacts/demo/tca_report.json")
    args, _ = parser.parse_known_args()

    st.set_page_config(page_title="Institutional TCA Platform", layout="wide")
    st.title("Institutional Transaction Cost Analysis (TCA) Platform")

    report_path = Path(args.report)
    if not report_path.exists():
        st.warning(f"Report not found at `{report_path}`. Run `./scripts/run_demo.sh` first.")
        return

    data = json.loads(report_path.read_text(encoding="utf-8"))
    meta = data["metadata"]
    st.caption(
        f"Run `{meta['run_id']}` | Correlation `{meta['correlation_id']}` | "
        f"Config `{meta['config_version']}` (`{meta['config_fingerprint']}`) | "
        f"Reporting CCY `{meta['reporting_currency']}`"
    )

    if data.get("schedule_comparison"):
        sc = data["schedule_comparison"]
        st.subheader("Schedule Comparison (Basis Points)")
        c1, c2 = st.columns(2)
        for col, key in ((c1, "schedule_a"), (c2, "schedule_b")):
            sched = sc[key]
            col.metric(
                label=sched["bucket_value"],
                value=f"{sched['weighted_total_is_bps']} bps",
                delta=f"Fill Rate {sched['avg_fill_rate_pct']}%",
            )
            col.json(
                {
                    "delay_bps": sched["weighted_delay_bps"],
                    "execution_bps": sched["weighted_execution_bps"],
                    "fees_bps": sched["weighted_fees_bps"],
                    "opportunity_bps": sched["weighted_opportunity_bps"],
                    "vwap_slippage_bps": sched["weighted_vwap_slippage_bps"],
                }
            )

    st.subheader("Venue Execution Attribution")
    st.dataframe(data.get("venue_attribution", []), use_container_width=True)

    st.subheader("Parent Orders")
    schedules = sorted({p["schedule_id"] for p in data.get("parent_results", [])})
    selected = st.multiselect("Filter by Schedule", schedules, default=schedules)
    filtered = [p for p in data.get("parent_results", []) if p["schedule_id"] in selected]
    flat = [
        {
            "parent_order_id": p["parent_order_id"],
            "schedule_id": p["schedule_id"],
            "instrument": p["instrument"],
            "side": p["side"],
            "currency": p["currency"],
            "fill_rate_pct": p["fill_rate_pct"],
            "delay_bps": p["implementation_shortfall"]["delay_cost_bps"],
            "exec_bps": p["implementation_shortfall"]["execution_cost_bps"],
            "fees_bps": p["implementation_shortfall"]["explicit_fees_bps"],
            "opp_bps": p["implementation_shortfall"]["opportunity_cost_bps"],
            "total_is_bps": p["implementation_shortfall"]["total_is_bps"],
            "vwap_slip_bps": p["vwap_slippage_bps"],
            "status": p["status"],
        }
        for p in filtered
    ]
    st.dataframe(flat, use_container_width=True)


if __name__ == "__main__":
    main()
