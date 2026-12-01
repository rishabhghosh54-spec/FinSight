"""Bounded operational screening and retrospective transaction context."""

import json
from dataclasses import dataclass
from datetime import datetime

from .database import BANDS, SUMMARY_COLUMNS
from .evaluation import frozen_policy
from .risk import SIGNALS

SUMMARY = ", ".join("t." + name for name in SUMMARY_COLUMNS)
SORT_FIELDS = {
    "event": "unix_time", "displayed": "trans_date_trans_time",
    "amount": "amount", "score": "risk_score",
}


@dataclass(frozen=True)
class Filters:
    displayed_from: str | None = None
    displayed_before: str | None = None
    split: str | None = None
    risk_band: str | None = None
    min_score: int | None = None
    max_score: int | None = None
    merchant: str | None = None
    category: str | None = None
    triggered_rule: str | None = None
    card_id: str | None = None


def displayed_boundary(value):
    boundary = datetime.fromisoformat(value)
    if boundary.tzinfo is not None or boundary.microsecond:
        raise ValueError("Displayed date bounds require naive timestamps at second precision.")
    return boundary.isoformat(" ", timespec="seconds")


def where(filters):
    """Return SQL composed only from fixed fragments plus bound values."""
    clauses, params = [], []
    start = displayed_boundary(filters.displayed_from) if filters.displayed_from else None
    end = displayed_boundary(filters.displayed_before) if filters.displayed_before else None
    if start is not None and end is not None and start >= end:
        raise ValueError("Displayed date bounds must be increasing.")
    if filters.split is not None and filters.split not in ("train", "test"):
        raise ValueError("Unsupported split.")
    if filters.risk_band is not None and filters.risk_band not in (*BANDS, "unscored"):
        raise ValueError("Unsupported risk band.")
    if any(score is not None and (type(score) is not int or not 0 <= score <= 100)
           for score in (filters.min_score, filters.max_score)):
        raise ValueError("Score bounds must be integers in 0–100.")
    if filters.min_score is not None and filters.max_score is not None and filters.min_score > filters.max_score:
        raise ValueError("Score bounds must be increasing.")
    for expression, value in (
        ("t.trans_date_trans_time >= ?", start), ("t.trans_date_trans_time < ?", end),
        ("t.split = ?", filters.split), ("t.risk_score >= ?", filters.min_score),
        ("t.risk_score <= ?", filters.max_score), ("t.merchant = ?", filters.merchant),
        ("t.category = ?", filters.category), ("t.card_id = ?", filters.card_id),
    ):
        if value is not None:
            clauses.append(expression)
            params.append(value)
    if filters.risk_band == "unscored":
        clauses.append("t.risk_band IS NULL")
    elif filters.risk_band is not None:
        clauses.append("t.risk_band = ?")
        params.append(filters.risk_band)
    if filters.triggered_rule is not None:
        if filters.triggered_rule not in SIGNALS:
            raise ValueError("Unsupported risk rule.")
        clauses.append("t.trans_num IN (SELECT trans_num FROM triggered_rules WHERE rule_id = ?)")
        params.append(filters.triggered_rule)
    return (" WHERE " + " AND ".join(clauses) if clauses else ""), params


def page_bounds(limit, offset=0):
    if type(limit) is not int or not 1 <= limit <= 500 or type(offset) is not int or not 0 <= offset <= 2**63 - 1:
        raise ValueError("Use a page size of 1–500 and a nonnegative SQLite integer offset.")


def search_transactions(db, filters=Filters(), *, sort="event", descending=True, limit=50, offset=0):
    page_bounds(limit, offset)
    if sort not in SORT_FIELDS or type(descending) is not bool:
        raise ValueError("Unsupported sorting option.")
    condition, params = where(filters)
    direction = "DESC" if descending else "ASC"
    rows = db.execute(
        f"SELECT {SUMMARY} FROM transactions t{condition} "
        f"ORDER BY t.{SORT_FIELDS[sort]} {direction}, t.trans_num LIMIT ? OFFSET ?",
        (*params, limit + 1, offset),
    ).fetchall()
    return {"rows": [dict(row) for row in rows[:limit]],
            "next_offset": offset + limit if len(rows) > limit else None}


def transaction_details(db, trans_num):
    row = db.execute("SELECT * FROM transactions WHERE trans_num = ?", (trans_num,)).fetchone()
    if row is None:
        return None
    result = dict(row)
    policy = frozen_policy(db.execute("SELECT value FROM provenance WHERE key='policy_json'").fetchone()[0])
    outcomes = json.loads(result.pop("rule_outcomes"))
    result["policy_version"] = policy.version
    result["policy_sha256"] = policy.fingerprint
    result["rule_results"] = []
    for rule, (status, reason, requested, applied, observed) in zip(policy.rules, outcomes, strict=True):
        result["rule_results"].append({
            "rule_id": rule.id, "group": rule.group, "description": rule.description,
            "feature": rule.feature, "operator": rule.operator, "threshold": rule.threshold,
            "minimum_prior_count": rule.min_prior_count, "available": status in ("triggered", "not_triggered"),
            "status": status, "reason": reason, "requested_points": requested, "applied_points": applied,
            "observed_value": json.loads(observed) if observed is not None else None,
        })
    return result


def card_context(db, trans_num, *, limit=25):
    """Return strictly prior history and a separately labelled retrospective window."""
    page_bounds(limit)
    subject = db.execute("SELECT card_id, unix_time FROM transactions WHERE trans_num = ?", (trans_num,)).fetchone()
    if subject is None:
        return None
    card, time = subject
    prior = db.execute(
        f"SELECT {SUMMARY} FROM transactions t WHERE t.card_id=? AND t.unix_time<? "
        "ORDER BY t.unix_time DESC, t.trans_num LIMIT ?", (card, time, limit),
    )
    earlier = [dict(row) for row in prior]
    new_context = db.execute(
        f"SELECT {SUMMARY} FROM transactions t WHERE t.card_id=? AND t.unix_time>=? AND t.trans_num<>? "
        "ORDER BY t.unix_time ASC, t.trans_num LIMIT ?", (card, time, trans_num, limit),
    )
    return {"strictly_prior": earlier, "retrospective_same_time_or_later": [dict(row) for row in new_context]}
