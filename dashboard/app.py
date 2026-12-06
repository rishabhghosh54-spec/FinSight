"""Launch with python -m streamlit run dashboard/app.py from the repository root."""

import sqlite3
import sys
from pathlib import Path

import streamlit as st

ROOT = Path(__file__).resolve().parents[1]
for directory in (ROOT, ROOT / "src"):
    if str(directory) not in sys.path:
        sys.path.insert(0, str(directory))

from dashboard.overview_page import render_overview


def main():
    from dashboard.cases_page import render_cases
    from dashboard.reports_pages import render_evaluation, render_quality
    from dashboard.screening_pages import render_customer, render_risk, render_transactions

    st.set_page_config(page_title="FinSight", page_icon=":material/monitoring:", layout="wide")
    st.html(ROOT / "dashboard" / "styles.css")
    with st.sidebar:
        st.html(
            '<div class="fs-brand"><span class="fs-mark" aria-hidden="true">F</span>'
            '<span>FinSight <span class="fs-version">V1.0</span></span></div>'
        )
    definitions = [
        ("executive-overview", "Executive Overview", "space_dashboard", render_overview),
        ("transaction-explorer", "Transaction Explorer", "search", render_transactions),
        ("risk-monitor", "Risk Monitor", "monitoring", render_risk),
        ("investigation-centre", "Investigation Centre", "folder_open", render_cases),
        ("customer-analytics", "Customer Analytics", "credit_card", render_customer),
        ("data-quality-centre", "Data Quality Centre", "fact_check", render_quality),
        ("risk-engine-evaluation", "Risk Engine Evaluation", "query_stats", render_evaluation),
    ]
    routes = {
        route: st.Page(render, title=title, icon=f":material/{icon}:", url_path=route, default=index == 0)
        for index, (route, title, icon, render) in enumerate(definitions)
    }
    st.session_state["routes"] = routes
    page = st.navigation({
        "Operations": [routes[route] for route, *_ in definitions[:5]],
        "Assurance": [routes[route] for route, *_ in definitions[5:]],
    })
    st.sidebar.caption("Local Sparkov transaction snapshot")
    try:
        page.run()
    except FileNotFoundError as exc:
        name = Path(exc.filename).name if exc.filename else "required artifact"
        st.error(f"Local artifact unavailable · {name}. Open the existing FinSight workspace artifacts.")
    except (ValueError, sqlite3.Error) as exc:
        st.error(f"Unable to load this view. {exc}")


if __name__ == "__main__":
    main()
