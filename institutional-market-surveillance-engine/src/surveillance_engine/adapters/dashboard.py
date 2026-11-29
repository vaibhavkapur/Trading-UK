"""Optional Streamlit reviewer queue dashboard.

Run after generating the demo store:
    streamlit run src/surveillance_engine/adapters/dashboard.py -- --db artifacts/demo/surveillance_store.sqlite3
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

from surveillance_engine.adapters.api import SurveillanceServiceFacade
from surveillance_engine.domain.models import INDICATOR_DISCLAIMER, ReviewDisposition


def render_dashboard(db_path: Path, config_path: Path) -> None:
    try:
        import streamlit as st
    except ImportError:
        print(
            "Streamlit is not installed. Install optional dependencies with `pip install -e '.[ui]'`.",
            file=sys.stderr,
        )
        return

    st.set_page_config(page_title="Market Surveillance Reviewer Queue", layout="wide")
    st.title("Institutional Market Surveillance Engine — Reviewer Queue")
    st.warning(INDICATOR_DISCLAIMER)

    facade = SurveillanceServiceFacade(db_path=db_path, config_path=config_path)
    queue = facade.list_queue()
    st.subheader(f"Prioritized Reviewer Queue ({len(queue)} cases)")
    st.dataframe(queue, use_container_width=True)

    if not queue:
        st.info("No cases found in repository. Run `./scripts/run_demo.sh` first.")
        return

    selected_id = st.selectbox("Select case to inspect", [row["case_id"] for row in queue])
    case_data = facade.get_case(selected_id)
    if case_data:
        st.json(case_data["alert"])
        st.subheader("Immutable Evidence Timeline")
        st.dataframe(case_data["evidence_timeline"], use_container_width=True)
        st.subheader("Market Context Timeline")
        st.dataframe(case_data["market_context_timeline"], use_container_width=True)

        with st.form("disposition_form"):
            reviewer_id = st.text_input("Reviewer ID", value="REV-UK-01")
            disp = st.selectbox(
                "Disposition",
                [d.value for d in ReviewDisposition if d != ReviewDisposition.UNREVIEWED],
            )
            rationale = st.text_area(
                "Review Rationale (indicator assessment; never automated misconduct determination)",
                value="Reviewed timeline and market context.",
            )
            if st.form_submit_button("Record Disposition"):
                res = facade.submit_disposition(
                    case_id=selected_id,
                    reviewer_id=reviewer_id,
                    disposition=disp,
                    rationale=rationale,
                )
                st.success(f"Recorded disposition: {res['disposition']} ({res['action']['action_id']})")


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Streamlit surveillance reviewer queue")
    parser.add_argument("--db", type=Path, default=Path("artifacts/demo/surveillance_store.sqlite3"))
    parser.add_argument("--config", type=Path, default=Path("configs/surveillance_config_v1.json"))
    return parser.parse_known_args()[0]


if __name__ == "__main__":
    args = _parse_args()
    render_dashboard(args.db, args.config)
