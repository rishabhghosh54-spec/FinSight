"""Public, read-only full-data demonstration. Local app remains dashboard/app.py."""

import sys
import logging
import tempfile
from pathlib import Path

import streamlit as st

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))
st.set_page_config(page_title="FinSight public demo", page_icon=":material/monitoring:", layout="wide")

from cloud_bootstrap import install_bundle

BUNDLE_URL = "https://github.com/rishabhghosh54-spec/FinSight/releases/download/v1.0.0/finsight-v1-public-data.zip"
BUNDLE_SHA256 = "44452ed087eb27cb9775155b61b294ffc9d9e69c17afbb1875e5cbeef17bb1ea"


@st.cache_resource(show_spinner="Preparing verified full-data demo. First startup downloads 813 MB; this may take several minutes.")
def prepare():
    return install_bundle(BUNDLE_URL, BUNDLE_SHA256, Path(tempfile.gettempdir()) / "finsight-public")


try:
    runtime = prepare()
except Exception as exc:
    logging.getLogger(__name__).exception("Public demo initialization failed")
    st.error("The verified public data bundle could not be prepared. Please retry later or run the documented local application.")
    st.caption(f"Initialization diagnostic: {type(exc).__name__}")
    if st.button("Retry verified data initialization"):
        st.rerun()
    st.stop()

# Set paths before importing dashboard and analytics modules. Every public view
# uses the same verified full snapshot and its paired reports.
from finsight import paths
paths.PROCESSED_DATA_DIR = runtime / "processed"
paths.REPORTS_DIR = runtime / "reports"
from finsight import overview
overview.DEFAULT_DATABASE = paths.PROCESSED_DATA_DIR / "analytics.sqlite"

from dashboard import cases_page
from dashboard.common import heading, navigate


def read_only_investigation():
    import streamlit as st
    from dashboard.common import heading, navigate
    heading("Investigation Centre", "Public demonstration: review the workflow without writing case records.")
    st.info("Case creation and updates are disabled on this public site. Run locally with an isolated case store to exercise the complete audit workflow.")
    transaction = st.query_params.get("transaction")
    if transaction:
        st.text(f"Selected transaction: {transaction}")
        if st.button("Return to transaction evidence"):
            navigate("transaction-explorer", transaction=transaction)
    st.markdown("1. Inspect the transaction and triggered-rule evidence.\n2. Open a local case and assign an investigator.\n3. Record an evidence note and explicitly move Open → Under Review → Resolved.\n4. Review append-only audit events. Stale submissions are rejected.")
    st.link_button("Local demo walkthrough", "https://github.com/rishabhghosh54-spec/FinSight/blob/main/docs/demo_walkthrough.md")


cases_page.render_cases = read_only_investigation
st.caption("Public read-only demo · Full verified Sparkov snapshot · Simulated data · Case writes disabled")

from dashboard.app import main
main()
