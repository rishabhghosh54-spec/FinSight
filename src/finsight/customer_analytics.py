"""Retrospective card-level summaries for bounded dashboard queries."""

import json
from pathlib import Path

from .evaluation import POLICY_SHA256, POLICY_VERSION, SCORE_THRESHOLDS
from .investigation import Filters, page_bounds, search_transactions, where


def card_summary(db, card_id, *, split=None, displayed_from=None, displayed_before=None, limit=20):
    page_bounds(limit)
    if not card_id:
        raise ValueError("A pseudonymous card ID is required.")
    filters = Filters(card_id=card_id, split=split, displayed_from=displayed_from, displayed_before=displayed_before)
    condition, params = where(filters)
    stats = dict(db.execute(f"""
        SELECT COUNT(*) AS transactions, COUNT(amount) AS amounts_available, SUM(amount) AS total_amount,
        AVG(amount) AS average_amount, MIN(amount) AS minimum_amount, MAX(amount) AS maximum_amount,
        MIN(unix_time) AS first_event, MAX(unix_time) AS last_event,
        AVG(prior_count_1h) AS mean_prior_hour_count, MAX(prior_count_1h) AS max_prior_hour_count,
        AVG(prior_count_24h) AS mean_prior_day_count, MAX(prior_count_24h) AS max_prior_day_count,
        AVG(seconds_since_prior) AS mean_observed_seconds_since_prior,
        COALESCE(SUM(new_card),0) AS new_card_rows, COALESCE(SUM(insufficient_history),0) AS insufficient_history_rows,
        COUNT(CASE WHEN risk_score >= ? THEN 1 END) AS alerts
        FROM transactions t{condition}
    """, (SCORE_THRESHOLDS[0], *params)).fetchone())
    span = stats["last_event"] - stats["first_event"] if stats["transactions"] else 0
    stats["transactions_per_observed_day"] = (stats["transactions"] - 1) * 86400 / span if span else None
    stats["view"] = "retrospective"
    for name in ("category", "merchant", "risk_band"):
        # All identifier substitutions come from this fixed tuple.
        stats[name + "_distribution"] = [dict(row) for row in db.execute(
            f"SELECT {name} AS value, COUNT(*) AS transactions, SUM(amount) AS total_amount "
            f"FROM transactions t{condition} GROUP BY {name} ORDER BY transactions DESC, value LIMIT ?",
            (*params, limit),
        )]
    stats["high_risk"] = search_transactions(
        db, Filters(card_id=card_id, split=split, displayed_from=displayed_from,
                    displayed_before=displayed_before, min_score=SCORE_THRESHOLDS[1]), limit=limit,
    )
    return stats


def card_timeline(db, card_id, *, split=None, displayed_from=None, displayed_before=None, limit=50, offset=0):
    if not card_id:
        raise ValueError("A pseudonymous card ID is required.")
    return search_transactions(
        db, Filters(card_id=card_id, split=split, displayed_from=displayed_from, displayed_before=displayed_before),
        limit=limit, offset=offset,
    )


def operational_overview(db):
    totals = dict(db.execute(
        "SELECT COUNT(*) AS transactions, COUNT(DISTINCT card_id) AS cards, "
        "COUNT(CASE WHEN risk_score>=? THEN 1 END) AS alerts, "
        "SUM(CASE WHEN risk_score>=? THEN amount END) AS signed_amount_flagged "
        "FROM transactions", (SCORE_THRESHOLDS[0], SCORE_THRESHOLDS[0]),
    ).fetchone())
    totals["risk_distribution"] = [dict(row) for row in db.execute(
        "SELECT split, risk_band, COUNT(*) AS transactions FROM transactions GROUP BY split, risk_band"
    )]
    totals["rule_activations"] = [dict(row) for row in db.execute(
        "SELECT rule_id, COUNT(*) AS activations FROM triggered_rules GROUP BY rule_id ORDER BY rule_id"
    )]
    return totals


def retrospective_report(directory, kind):
    """Access existing aggregate evaluation/financial/quality artifacts separately."""
    filenames = {"evaluation": "evaluation_report.json", "financial": "financial_impact_report.json",
                 "quality": "dataset_profile.json"}
    if kind not in filenames:
        raise ValueError("Unsupported retrospective report.")
    report = json.loads((Path(directory) / filenames[kind]).read_text(encoding="utf-8"))
    if not isinstance(report, dict):
        raise ValueError(f"Invalid report format: {filenames[kind]}.")
    if kind != "quality" and report.get("policy") != {"version": POLICY_VERSION, "sha256": POLICY_SHA256}:
        raise ValueError("Retrospective report does not identify the frozen policy.")
    return report
