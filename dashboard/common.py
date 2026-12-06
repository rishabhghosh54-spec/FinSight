"""Shared dashboard presentation and bounded result controls."""

import json
import os
from datetime import date, timedelta
from html import escape
from pathlib import Path

import pandas as pd
import streamlit as st

from finsight.evaluation import SCORE_THRESHOLDS
from finsight.overview import DEFAULT_DATABASE
from finsight.paths import PROCESSED_DATA_DIR, REPORTS_DIR

ANALYTICS = DEFAULT_DATABASE
CASES = Path(os.environ.get("FINSIGHT_CASE_DATABASE", PROCESSED_DATA_DIR / "cases.sqlite"))
REPORTS = REPORTS_DIR
ALERT, HIGH, CRITICAL = SCORE_THRESHOLDS
PAGE_SIZE = 25
TEAL = "#55DFC4"
BLUE = "#80aaff"
AMBER = "#ffcc7c"
PALETTE = [TEAL, BLUE, AMBER, "#fb8da0", "#9daec6"]
PLOTLY_DEFAULTS = {
    "#636efa": TEAL, "#ef553b": BLUE, "#00cc96": AMBER, "#ab63fa": "#fb8da0",
    "#ffa15a": "#9daec6",
    **{
        f"#0000{index:02d}": PALETTE[(index - 1) % len(PALETTE)]
        for index in range(1, 11)
    },
}
SCOPES = {"combined": "All transactions", "train": "Training", "test": "Held-out testing"}
TRANSACTION_COLUMNS = {
    "amount": "Amount (source units)", "risk_score": "Risk score", "risk_band": "Risk band",
    "trans_num": "Transaction ID", "trans_date_trans_time": "Displayed timestamp",
    "card_id": "Card ID", "merchant": "Merchant", "category": "Category", "split": "Split",
}


def heading(title, description):
    st.html(f'<div class="fs-heading"><h1>{escape(title)}</h1><p>{escape(description)}</p></div>')


def scope_picker(key, *, combined=True, index=0, from_query=False):
    options = list(SCOPES) if combined else ["test", "train"]
    if from_query:
        requested = st.query_params.get("scope")
        if requested in options:
            index = options.index(requested)
            key = f"{key}_{requested}"
    return st.selectbox("Dataset scope", options, index=index, format_func=SCOPES.__getitem__, key=key)


def summary_metrics(items):
    for column, (label, value) in zip(st.columns(len(items)), items, strict=True):
        column.metric(label, value)


def compact_money(value):
    if value is None:
        return "Unavailable"
    sign = "-" if value < 0 else ""
    magnitude = abs(value)
    for threshold, suffix in ((1_000_000_000, "B"), (1_000_000, "M"), (1_000, "K")):
        if magnitude >= threshold:
            return f"{sign}${magnitude / threshold:,.1f}{suffix}"
    return f"{sign}${magnitude:,.2f}"


def number(value, digits=0):
    return "Unavailable" if value is None else f"{value:,.{digits}f}"


def chart(figure, *, key, height=300, alt=None):
    has_legend = any(trace.showlegend is not False and trace.name for trace in figure.data)
    for trace in figure.data:
        marker = getattr(trace, "marker", None)
        color = marker.color if marker is not None else None
        if isinstance(color, str) and color.lower() in PLOTLY_DEFAULTS:
            marker.color = PLOTLY_DEFAULTS[color.lower()]
    figure.update_layout(
        template="plotly_dark", paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
        font=dict(family="Inter, Segoe UI, sans-serif", color="#c7d6eb", size=12),
        colorway=PALETTE, height=height, margin=dict(l=12, r=16, t=18, b=96 if has_legend else 24),
        legend=dict(orientation="h", x=0, y=-0.4, yanchor="top"), hoverlabel=dict(bgcolor="#17283e"),
    )
    figure.update_xaxes(gridcolor="#23334a", zerolinecolor="#324561", automargin=True)
    figure.update_yaxes(gridcolor="#23334a", zerolinecolor="#324561", automargin=True)
    st.plotly_chart(figure, key=key, theme=None, config={"displaylogo": False}, alt=alt)


def csv_download(frame, filename, label="Export displayed rows (CSV)"):
    # Keep spreadsheet applications from executing formulas in text fields.
    safe = frame.copy()
    for column in safe.select_dtypes(include=["object", "string"]).columns:
        safe[column] = safe[column].map(
            lambda value: "'" + value if isinstance(value, str)
            and (value.startswith(("\t", "\r", "\n")) or value.lstrip().startswith(("=", "+", "-", "@")))
            else value
        )
    st.download_button(label, safe.to_csv(index=False).encode("utf-8"), filename, "text/csv",
                       key=filename, on_click="ignore")


def json_download(payload, filename, label):
    st.download_button(label, json.dumps(payload, ensure_ascii=False, indent=2), filename,
                       "application/json", key=filename, on_click="ignore")


def transaction_table(rows):
    frame = pd.DataFrame(rows, columns=list(TRANSACTION_COLUMNS))
    frame["risk_band"] = frame["risk_band"].fillna("unscored")
    st.dataframe(frame, hide_index=True, column_config={
        **TRANSACTION_COLUMNS,
        "trans_num": st.column_config.TextColumn("Transaction ID", width=180),
        "amount": st.column_config.NumberColumn("Amount (source units)", format="%,.2f"),
        "risk_score": st.column_config.NumberColumn("Risk score", format="%d"),
    }, alt="Transactions matching the current search.")
    return frame


def transaction_page(result, key):
    if not result["rows"]:
        st.info("No transactions match this view.")
        return
    frame = transaction_table(result["rows"])
    csv_download(frame, f"{key}-transactions.csv")
    selected = st.selectbox("Transaction to inspect", frame["trans_num"].tolist(), index=None,
                            placeholder="Select a transaction from this page", key=f"{key}_selection")
    if selected and st.button("Inspect transaction", key=f"{key}_inspect"):
        navigate("transaction-explorer", transaction=selected)


def navigate(route, **params):
    st.switch_page(st.session_state["routes"][route], query_params=params)


def page_offset(key, signature):
    state = st.session_state
    signature_key = f"{key}_signature"
    offset_key = f"{key}_offset"
    if signature_key not in state or state[signature_key] != signature:
        state[signature_key] = signature
        state[offset_key] = 0
        state.pop(f"{key}_selection", None)
    return state[offset_key]


def pager(key, offset, next_offset):
    def move(new_offset):
        st.session_state[f"{key}_offset"] = new_offset
        st.session_state.pop(f"{key}_selection", None)

    previous, label, following = st.columns([1, 2, 1])
    previous.button("Previous", key=f"{key}_previous", disabled=offset == 0,
                    on_click=move, args=(max(0, offset - PAGE_SIZE),))
    label.caption(f"Page {offset // PAGE_SIZE + 1} · up to {PAGE_SIZE} records")
    following.button("Next", key=f"{key}_next", disabled=next_offset is None,
                     on_click=move, args=(next_offset,))


def date_bounds(start: date | None, end: date | None):
    if start and end and start > end:
        raise ValueError("The start date must be on or before the end date.")
    return start.isoformat() if start else None, (
        (end + timedelta(days=1)).isoformat() if end else None
    )
