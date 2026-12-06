"""Operational transaction screening, drill-down, and pseudonymous card analytics."""

from datetime import date, timedelta

import pandas as pd
import plotly.express as px
import streamlit as st

from finsight.customer_analytics import card_summary, card_timeline
from finsight.database import BANDS, open_analytics
from finsight.investigation import Filters, card_context, search_transactions, transaction_details
from finsight.overview import load_overview
from finsight.risk import SIGNALS

from dashboard.common import (
    ALERT, ANALYTICS, CRITICAL, HIGH, PAGE_SIZE, chart, compact_money, csv_download, date_bounds, heading,
    json_download, navigate, number, page_offset, pager, scope_picker, summary_metrics,
    transaction_page, transaction_table,
)


def display_dates():
    lower, upper = st.columns(2)
    return date_bounds(
        lower.date_input("Displayed date from", value=None, min_value=date.min, max_value=date.max),
        upper.date_input("Displayed date through", value=None, min_value=date.min,
                         max_value=date.max - timedelta(days=1)),
    )


def transaction_detail(db, transaction):
    detail = transaction_details(db, transaction)
    if detail is None:
        st.warning("Transaction ID was not found in this analytics snapshot.")
        return
    with st.container(border=True):
        st.subheader("Transaction detail")
        st.code(detail["trans_num"], language=None)
        st.caption(f"{detail['trans_date_trans_time']} · Displayed timestamp · {detail['split'].title()}")
        summary_metrics([
            ("Amount (source units)", number(detail["amount"], 2)),
            ("Risk score", number(detail["risk_score"])),
            ("Risk band", (detail["risk_band"] or "unscored").title()),
            ("Strictly prior card events", number(detail["prior_count"])),
        ])
        st.text(f"Merchant · {detail['merchant'] or 'Unavailable'}")
        st.text(f"Category · {detail['category'] or 'Unavailable'}")
        st.text(f"Card ID · {detail['card_id']}")
        customer, case = st.columns(2)
        if customer.button("View card analytics", key="transaction_card"):
            navigate("customer-analytics", card=detail["card_id"])
        if case.button("Investigate transaction", key="transaction_case", type="primary"):
            navigate("investigation-centre", transaction=transaction)
        st.subheader("Frozen rule outcomes")
        st.caption(f"Policy {detail['policy_version']} · Applied points reflect group caps.")
        rules = pd.DataFrame(detail["rule_results"])
        # Observed values include booleans and numbers. Arrow columns require one type.
        rules["observed_value"] = rules["observed_value"].map(lambda value: None if value is None else str(value))
        rules["threshold"] = rules["threshold"].map(str)
        st.dataframe(rules, hide_index=True, column_order=[
            "rule_id", "description", "status", "observed_value", "threshold", "requested_points",
            "applied_points", "available", "reason", "feature", "operator", "group", "minimum_prior_count",
        ])
        json_download(detail, "transaction-detail.json", "Export transaction and rule outcomes (JSON)")
        with st.expander("Card context · up to 25 events per window"):
            context = card_context(db, transaction, limit=PAGE_SIZE)
            st.write("Strictly prior events by canonical event time")
            if context["strictly_prior"]:
                transaction_table(context["strictly_prior"])
            else:
                st.caption("No earlier events are available for this card.")
            st.write("Same-time or later events · retrospective context")
            if context["retrospective_same_time_or_later"]:
                transaction_table(context["retrospective_same_time_or_later"])
            else:
                st.caption("No same-time or later events are available for this card.")


def render_transactions():
    heading("Transaction Explorer", "Find transactions and inspect the behavior signals behind each stored score.")
    transaction = st.query_params.get("transaction", "")
    with st.form("exact_transaction"):
        identifier = st.text_input("Exact transaction ID", value=transaction, placeholder="Enter a transaction ID")
        lookup = st.form_submit_button("Look up transaction")
    if lookup:
        if identifier.strip():
            st.query_params["transaction"] = identifier.strip()
        else:
            st.query_params.pop("transaction", None)
        st.rerun()

    with open_analytics(ANALYTICS) as db:
        if transaction:
            transaction_detail(db, transaction)
        st.subheader("Search transactions")
        with st.expander("Filters and sorting", expanded=False):
            scope, band, rule = st.columns(3)
            with scope:
                selected = scope_picker("explorer_scope", from_query=True)
            risk_band = band.selectbox("Risk band", [None, *BANDS, "unscored"],
                                       format_func=lambda value: value.title() if value else "All bands")
            triggered = rule.selectbox("Triggered rule", [None, *SIGNALS],
                                       format_func=lambda value: value or "Any rule")
            start, before = display_dates()
            merchant, category, card = st.columns(3)
            merchant_name = merchant.text_input("Exact merchant")
            category_name = category.text_input("Exact category")
            card_id = card.text_input("Exact card ID")
            use_scores = st.checkbox("Limit to a score range", disabled=risk_band == "unscored")
            scores = st.slider("Score range", 0, 100, (0, 100), disabled=not use_scores or risk_band == "unscored")
            sort_names = {"event": "Canonical event order", "displayed": "Displayed timestamp",
                          "amount": "Amount", "score": "Risk score"}
            sort, direction = st.columns(2)
            selected_sort = sort.selectbox("Sort by", list(sort_names), format_func=sort_names.__getitem__)
            descending = direction.selectbox("Direction", ["Descending", "Ascending"]) == "Descending"
        score_bounds = scores if use_scores and risk_band != "unscored" else (None, None)
        filters = Filters(
            displayed_from=start, displayed_before=before, split=None if selected == "combined" else selected,
            risk_band=risk_band, min_score=score_bounds[0], max_score=score_bounds[1],
            merchant=merchant_name.strip() or None, category=category_name.strip() or None,
            triggered_rule=triggered, card_id=card_id.strip() or None,
        )
        key = "explorer"
        offset = page_offset(key, (filters, selected_sort, descending))
        result = search_transactions(db, filters, sort=selected_sort, descending=descending,
                                     limit=PAGE_SIZE, offset=offset)
    transaction_page(result, key)
    pager(key, offset, result["next_offset"])


def render_risk():
    heading("Risk Monitor", "Monitor alert volume, rule activations, and the flagged transaction queue.")
    scope = scope_picker("monitor_scope", from_query=True)
    data = load_overview(ANALYTICS, scope=scope)
    summary_metrics([
        (f"Policy alerts ≥{ALERT}", number(data["alerts"])),
        ("High band", number(data["risk_bands"]["high"])),
        ("Critical band", number(data["risk_bands"]["critical"])),
        ("Flagged exposure", compact_money(data["signed_amount_flagged"])),
    ])
    st.caption("Flagged exposure uses signed source currency units on alerts. Rule activations can overlap.")
    with st.container(border=True):
        st.subheader("Rule activations")
        rules = pd.DataFrame([{"Rule": rule, "Activated": counts["activated"], "Available": counts["available"],
                               "Unavailable": counts["unavailable"], "Feature": SIGNALS[rule][0]}
                              for rule, counts in data["rule_counts"].items()])
        chart(px.bar(rules, x="Rule", y="Activated", hover_data=["Feature", "Available", "Unavailable"]),
              key="rule_activations", height=270)
        st.dataframe(rules, hide_index=True)
        csv_download(rules, "risk-rule-activations.csv", "Export rule metrics (CSV)")
    st.subheader("Alert queue")
    st.caption("Highest scores first.")
    threshold, signal = st.columns(2)
    minimum = threshold.selectbox("Queue score cutoff", [ALERT, HIGH, CRITICAL],
                                  format_func=lambda value: f"Score ≥{value}")
    rule = signal.selectbox("Queue triggered rule", [None, *SIGNALS], format_func=lambda value: value or "Any rule")
    filters = Filters(split=None if scope == "combined" else scope, min_score=minimum, triggered_rule=rule)
    key = "risk"
    offset = page_offset(key, filters)
    with open_analytics(ANALYTICS) as db:
        result = search_transactions(db, filters, sort="score", limit=PAGE_SIZE, offset=offset)
    transaction_page(result, key)
    pager(key, offset, result["next_offset"])


def render_customer():
    heading("Customer Analytics", "Explore observed behavior by pseudonymous card ID.")
    st.caption("One person may have multiple cards. The summary covers the selected retrospective window.")
    with st.form("card_lookup"):
        card = st.text_input("Pseudonymous card ID", value=st.query_params.get("card", ""))
        with st.expander("Dataset and date filters"):
            selected = scope_picker("card_scope")
            start, before = display_dates()
        if st.form_submit_button("Load card analytics"):
            st.session_state["card_search"] = (card.strip(), selected, start, before, st.query_params.get("card", ""))
    incoming = st.query_params.get("card", "")
    card, selected, start, before, source = st.session_state.get(
        "card_search", (incoming, "combined", None, None, incoming)
    )
    if source != incoming:
        card, selected, start, before = incoming, "combined", None, None
        st.session_state.pop("card_search", None)
    if not card:
        st.info("Enter a card ID or open card analytics from a transaction.")
        return
    st.text(f"Card ID · {card}")
    through = date.fromisoformat(before) - timedelta(days=1) if before else "latest"
    st.caption(f"{selected.title()} scope · {start or 'Earliest'} through {through} displayed date")
    filters = dict(split=None if selected == "combined" else selected, displayed_from=start, displayed_before=before)
    key = "card"
    offset = page_offset(key, (card, selected, start, before))
    with open_analytics(ANALYTICS) as db:
        stats = card_summary(db, card, **filters)
        if not stats["transactions"]:
            st.info("No transactions were found for this card and date range.")
            return
        timeline = card_timeline(db, card, limit=PAGE_SIZE, offset=offset, **filters)
    summary_metrics([
        ("Transactions", number(stats["transactions"])),
        ("Signed spend (source units)", compact_money(stats["total_amount"])),
        ("Average amount (source units)", compact_money(stats["average_amount"])),
        (f"Alerts at ≥{ALERT}", number(stats["alerts"])),
    ])
    summary_metrics([
        ("Transactions / observed day", number(stats["transactions_per_observed_day"], 2)),
        ("Peak strictly prior 24h count", number(stats["max_prior_day_count"])),
        ("Insufficient-history rows", number(stats["insufficient_history_rows"])),
    ])
    for column, (field, title) in zip(st.columns(3), [
        ("category", "Top categories"), ("merchant", "Top merchants"), ("risk_band", "Risk bands"),
    ], strict=True):
        with column, st.container(border=True):
            st.subheader(title)
            rows = pd.DataFrame(stats[f"{field}_distribution"]).head(8).iloc[::-1]
            rows["value"] = rows["value"].fillna("Unscored" if field == "risk_band" else "Unavailable")
            figure = px.bar(rows, x="transactions", y="value", orientation="h",
                            labels={"transactions": "Transactions", "value": ""})
            values = rows["value"].astype(str).tolist()
            figure.update_yaxes(
                tickmode="array", tickvals=values,
                ticktext=[value if len(value) <= 22 else value[:19] + "…" for value in values],
                tickfont=dict(size=10), automargin=True,
            )
            chart(figure, key=f"card_{field}", height=280)
    json_download(stats, "card-summary.json", "Export card summary (JSON)")
    with st.expander(f"High-risk transactions · score ≥{HIGH}"):
        transaction_page(stats["high_risk"], "card-high-risk")
        st.caption("Up to 20 recent results in the selected window.")
    st.subheader("Card timeline")
    st.caption("Newest canonical events first. The chart and export cover this page.")
    points = pd.DataFrame(timeline["rows"])
    if not points.empty:
        points["risk_band"] = points["risk_band"].fillna("unscored")
        figure = px.scatter(points, x="trans_date_trans_time", y="amount", color="risk_band",
                            hover_data=["risk_score"], labels={"trans_date_trans_time": "Displayed timestamp",
                                                               "amount": "Amount (source units)", "risk_band": "Band"})
        figure.update_yaxes(tickformat="$~s")
        chart(figure, key="card_timeline", height=260)
    transaction_page(timeline, key)
    pager(key, offset, timeline["next_offset"])
