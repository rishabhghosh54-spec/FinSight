"""Executive metrics and screening trends from the validated overview artifact."""

from html import escape

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from finsight.database import BANDS
from finsight.overview import load_overview

from dashboard.common import ALERT, ANALYTICS, TEAL, csv_download, json_download, navigate, number

SCOPE_LABELS = {"combined": "Combined (train + test)", "train": "Train", "test": "Test"}
MEASURES = {"Transactions": "transactions", "Alerts": "alerts"}
SCREENING_AMBER = "#F2B84B"


def render_overview():
    with st.container(key="executive_overview", gap="small"):
        with st.container(key="overview_header", gap="xsmall"):
            with st.container(horizontal=True, horizontal_alignment="distribute",
                              vertical_alignment="center", gap="xsmall"):
                with st.container(horizontal=True, vertical_alignment="center", width="content", gap="small"):
                    st.title("Executive Overview", anchor=False, width="content")
                    with st.container(key="overview_scope_control", width="content", horizontal=True,
                                      vertical_alignment="center", wrap=False, gap="xsmall"):
                        st.html('<span class="fs-scope-label" aria-hidden="true">Dataset scope</span>',
                                width="content")
                        selected = st.selectbox(
                            "Dataset scope", list(SCOPE_LABELS), format_func=SCOPE_LABELS.__getitem__,
                            key="overview_scope", width=187, label_visibility="collapsed",
                        )
                with st.container(key="overview_actions", horizontal=True, width="content", gap="xsmall"):
                    if st.button("Explore transactions", key="overview_explore"):
                        navigate("transaction-explorer", scope=selected)
                    if st.button("Review alerts", key="overview_risk_monitor", type="primary"):
                        navigate("risk-monitor", scope=selected)

            data = load_overview(ANALYTICS, scope=selected)
            months = pd.DataFrame(data["monthly_trends"])
            dates = pd.to_datetime(months["displayed_month"], format="%Y-%m") if not months.empty else pd.Series(
                dtype="datetime64[ns]",
            )
            displayed = (
                f"Displayed dates: {dates.iloc[0]:%B %Y}–{dates.iloc[-1]:%B %Y}"
                if not dates.empty else "Displayed dates unavailable"
            )
            st.html(
                f'<div class="fs-overview-context"><span>{displayed}</span>'
                '<span>Sparkov · Simulated US data · USD</span></div>'
            )

        render_metrics(data)
        render_charts(data, months, dates)

        with st.container(key="overview_exports", horizontal=True, gap="xsmall"):
            if not months.empty:
                csv_download(months, "overview-monthly.csv", "Export monthly metrics (CSV)")
            json_download({"scope": selected, "alert_threshold": ALERT, **data}, "executive-overview.json",
                          "Export overview (JSON)")


def money(amount, *, millions=False):
    if amount is None:
        return "Unavailable"
    sign = "-" if amount < 0 else ""
    magnitude = abs(amount)
    if millions:
        return f"{sign}${magnitude / 1_000_000:,.2f}M"
    return f"{sign}${magnitude:,.2f}"


def render_metrics(data):
    def exact_amount(amount):
        return f'<small>{money(amount)}</small>' if amount is not None else ""

    volume = data["total_amount"]
    exposure = data["signed_amount_flagged"]
    rate = data["alert_percentage"]
    alert_rate = f"{number(rate, 2)}%" if rate is not None else "Unavailable"
    st.html(f"""
        <dl class="fs-overview-kpis" aria-label="Primary metrics">
            <div>
                <dt>Transactions</dt>
                <dd><strong class="fs-kpi-teal">{number(data["transactions"])}</strong></dd>
            </div>
            <div>
                <dt>Signed transaction volume</dt>
                <dd><strong>{money(volume, millions=True)}</strong>{exact_amount(volume)}</dd>
            </div>
            <div>
                <dt>Alerts at score ≥{ALERT}</dt>
                <dd><strong class="fs-kpi-amber">{number(data["alerts"])}</strong>
                    <small>Alert rate {alert_rate}</small></dd>
            </div>
            <div>
                <dt>Signed flagged exposure</dt>
                <dd><strong>{money(exposure, millions=True)}</strong>{exact_amount(exposure)}
                    <small class="fs-exposure-note">Screening exposure only. This figure does not represent
                        confirmed loss or recovered money.</small></dd>
            </div>
        </dl>
        <dl class="fs-overview-secondary" aria-label="Secondary metrics">
            <div><dt>Card pseudonyms</dt><dd>{number(data["cards"])}</dd></div>
            <div><dt>Average transaction amount</dt><dd>{money(data["average_amount"])}</dd></div>
        </dl>
    """)


def render_charts(data, months, dates):
    with st.container(key="overview_charts"):
        trends, bands = st.columns([2, 1], gap="small")

    with trends, st.container(key="overview_activity", height="stretch", gap="xsmall"):
        with st.container(horizontal=True, horizontal_alignment="distribute", gap="xsmall"):
            period = (
                f'<p>{dates.iloc[0]:%b %Y}–{dates.iloc[-1]:%b %Y} · {len(dates)} monthly periods</p>'
                if not dates.empty else ""
            )
            st.html(f'<div class="fs-overview-panel-title"><h2>Monthly activity</h2>{period}</div>',
                    width="content")
            measure = st.segmented_control(
                "Monthly activity measure", list(MEASURES), default="Transactions", required=True,
                key="overview_measure", label_visibility="collapsed",
            )
        if months.empty:
            st.info("No displayed-month activity is available.")
        else:
            render_activity_chart(months, dates, measure)

    with bands, st.container(key="overview_risk", height="stretch", gap="xsmall"):
        st.html('<div class="fs-overview-panel-title"><h2>Risk distribution</h2>'
                '<p>Transaction count by risk band</p></div>')
        rows = "".join(
            f'<tr><th scope="row"><span class="fs-band-marker fs-band-{band}" aria-hidden="true"></span>'
            f'{escape(band.title())}</th><td>{number(data["risk_bands"][band])}</td></tr>'
            for band in BANDS
        )
        st.html(f"""
            <table class="fs-overview-risk-table" aria-label="Exact transaction counts by risk band">
                <thead><tr><th scope="col">Risk band</th><th scope="col">Transactions</th></tr></thead>
                <tbody>{rows}</tbody>
            </table>
            <p class="fs-overview-threshold">Operational screening · Score ≥{ALERT}</p>
        """)


def render_activity_chart(months, dates, measure):
    counts = months[MEASURES[measure]].tolist()
    color, bar_color = (
        (TEAL, "rgba(85,223,196,0.72)") if measure == "Transactions"
        else (SCREENING_AMBER, "rgba(242,184,75,0.72)")
    )
    label = "Monthly transaction count" if measure == "Transactions" else "Monthly alert count"
    st.html(
        f'<div class="fs-chart-meta"><span><i style="background:{color}" aria-hidden="true"></i>{label}</span>'
        f'<span>Count ({measure})</span></div>'
    )
    tick_count = min(len(dates), 6)
    positions = [round(i * (len(dates) - 1) / max(1, tick_count - 1)) for i in range(tick_count)]
    figure = go.Figure(go.Bar(
        x=dates.tolist(), y=counts,
        marker_color=[bar_color] * (len(counts) - 1) + [color],
        hovertemplate=f"%{{x|%B %Y}}<br>{measure}: %{{y:,.0f}}<extra></extra>",
    ))
    figure.add_annotation(x=dates.iloc[-1], y=counts[-1], yshift=10, text=number(counts[-1]),
                          showarrow=False, font=dict(color=color, size=11))
    figure.update_layout(
        template="plotly_dark", paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
        font=dict(family="Inter, Segoe UI, sans-serif", color="#B9C8D9", size=12),
        height=290, margin=dict(l=54, r=29, t=12, b=34), bargap=0.38, dragmode=False,
        hoverlabel=dict(bgcolor="#142237", font_color="#F1F5F9"),
    )
    figure.update_xaxes(
        tickmode="array", tickvals=dates.iloc[positions].tolist(), tickformat="%b %Y",
        tickangle=0, ticklabelstandoff=5, showgrid=False, fixedrange=True, automargin=True,
    )
    figure.update_yaxes(
        range=[0, max(counts) * 1.13 or 1], tickformat=",.0f", nticks=5, gridcolor="#26364D",
        zerolinecolor="#38516F", automargin=True, fixedrange=True,
    )
    st.plotly_chart(figure, key="overview_trend", theme=None, config={"displayModeBar": False},
                    alt=f"{label} by displayed month. Hover over a bar for the exact count.")
