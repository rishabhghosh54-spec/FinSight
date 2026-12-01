"""Build and retrieve bounded, snapshot-bound operational KPI summaries."""

import hashlib
import json
import math
import os
from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from .database import open_analytics, validate_snapshot_sidecars
from .evaluation import POLICY_SHA256, POLICY_VERSION, SCORE_THRESHOLDS
from .paths import CONFIG_DIR, PROCESSED_DATA_DIR, RAW_DATA_DIR, REPORTS_DIR
from .risk import SIGNALS

FORMAT = "finsight-overview-v1"
DEFAULT_DATABASE = PROCESSED_DATA_DIR / "analytics.sqlite"
RAW_FILES = {"train": RAW_DATA_DIR / "fraudTrain.csv", "test": RAW_DATA_DIR / "fraudTest.csv"}
SCOPES = ("train", "test", "combined")


def overview_path(database):
    return Path(database).with_suffix(".overview.json")


def snapshot_identity(database):
    path = Path(database).resolve()
    validate_snapshot_sidecars(path)
    stat = path.stat()
    return {key: getattr(stat, key) for key in ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")}


def provenance(db):
    data = dict(db.execute("SELECT key,value FROM provenance"))
    if (data.get("policy_version"), data.get("policy_sha256")) != (POLICY_VERSION, POLICY_SHA256):
        raise ValueError("Snapshot provenance does not identify the frozen policy.")
    digest = hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return {"metadata_sha256": digest, "policy_version": POLICY_VERSION, "policy_sha256": POLICY_SHA256,
            "input_sha256": json.loads(data["input_sha256"])}


def current_raw_hashes(paths):
    hashes = {}
    for split, path in paths.items():
        with Path(path).open("rb") as source:
            before = os.fstat(source.fileno())
            hashes[split] = hashlib.file_digest(source, "sha256").hexdigest()
            after = os.fstat(source.fileno())
            if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                raise ValueError("A supplied raw CSV changed during hashing.")
    return hashes


def totals():
    return {"transactions": 0, "amounts_available": 0, "total_amount": 0.0,
            "alerts": 0, "flagged_amounts_available": 0, "signed_amount_flagged": 0.0}


def accumulate(summary, amount, alert):
    summary["transactions"] += 1
    summary["alerts"] += alert
    if amount is not None:
        summary["amounts_available"] += 1
        summary["total_amount"] += amount
        if alert:
            summary["flagged_amounts_available"] += 1
            summary["signed_amount_flagged"] += amount


def finish_totals(summary):
    count = summary["amounts_available"]
    rows = summary["transactions"]
    summary["average_amount"] = summary["total_amount"] / count if count else None
    if not count:
        summary["total_amount"] = None
    if not summary["flagged_amounts_available"]:
        summary["signed_amount_flagged"] = None
    summary["alert_percentage"] = 100 * summary["alerts"] / rows if rows else None
    return summary


def compile_overview(db):
    """One projected streaming scan. Read rule statuses once during publication."""
    scopes = {scope: totals() for scope in SCOPES}
    cards = {scope: set() for scope in SCOPES}
    trends = {scope: defaultdict(totals) for scope in SCOPES}
    bands = {scope: dict.fromkeys(("low", "medium", "high", "critical", "unscored"), 0) for scope in SCOPES}
    rule_counts = {split: {rule: [0, 0] for rule in SIGNALS} for split in ("train", "test")}
    rows = db.execute("""
        SELECT split,card_id,amount,risk_band,risk_score,
               substr(trans_date_trans_time,1,7),rule_outcomes
        FROM transactions NOT INDEXED
    """)
    for split, card, amount, band, score, month, outcomes in rows:
        alert = score is not None and score >= SCORE_THRESHOLDS[0]
        for scope in (split, "combined"):
            accumulate(scopes[scope], amount, alert)
            accumulate(trends[scope][month], amount, alert)
            cards[scope].add(card)
            bands[scope][band or "unscored"] += 1
        for rule_id, outcome in zip(SIGNALS, json.loads(outcomes), strict=True):
            status = outcome[0]
            counts = rule_counts[split][rule_id]
            counts[0] += status == "triggered"
            counts[1] += status in ("triggered", "not_triggered")
    rules_combined = {
        rule: [train + test for train, test in zip(rule_counts["train"][rule], rule_counts["test"][rule], strict=True)]
        for rule in SIGNALS
    }
    rule_counts["combined"] = rules_combined
    return {
        scope: {
            **finish_totals(scopes[scope]), "cards": len(cards[scope]), "risk_bands": bands[scope],
            "rule_counts": {r: {"activated": a, "available": v, "unavailable": scopes[scope]["transactions"] - v}
                            for r, (a, v) in rule_counts[scope].items()},
            "monthly_trends": [{"displayed_month": month, **finish_totals(stats)}
                               for month, stats in sorted(trends[scope].items())],
        } for scope in SCOPES
    }


def sum_nullable(values):
    numbers = [value for value in values if value is not None]
    return math.fsum(numbers) if numbers else None


def check_values(summary, actual):
    for key, expected in actual.items():
        value = summary[key]
        if isinstance(expected, float):
            matches = value is not None and math.isclose(value, expected, rel_tol=1e-10, abs_tol=1e-6)
        else:
            matches = value == expected
        if not matches:
            raise ValueError(f"Overview reconciliation failed for {key}.")


def verify_overview(db, scopes):
    """Independently reconcile SQL totals, month and band counts, and rule index."""
    columns = """COUNT(*),COUNT(amount),SUM(amount),COUNT(CASE WHEN risk_score>=? THEN 1 END),
        COUNT(CASE WHEN risk_score>=? THEN amount END),SUM(CASE WHEN risk_score>=? THEN amount END)"""
    groups = db.execute(f"""
        SELECT split,substr(trans_date_trans_time,1,7) AS month,risk_band,{columns}
        FROM transactions NOT INDEXED GROUP BY split,month,risk_band
    """, (SCORE_THRESHOLDS[0],) * 3).fetchall()
    for scope, stats in scopes.items():
        selected = [row for row in groups if scope == "combined" or row[0] == scope]
        by_month = defaultdict(list)
        band_counts = dict.fromkeys(stats["risk_bands"], 0)
        for row in selected:
            by_month[row[1]].append(row)
            band_counts[row[2] or "unscored"] += row[3]

        def expected(rows):
            result = {
                key: sum_nullable(row[index] for row in rows)
                if key in ("total_amount", "signed_amount_flagged")
                else sum(row[index] for row in rows)
                for index, key in enumerate(totals(), start=3)
            }
            count = result["amounts_available"]
            n = result["transactions"]
            result["average_amount"] = result["total_amount"] / count if count else None
            result["alert_percentage"] = 100 * result["alerts"] / n if n else None
            return result

        check_values(stats, expected(selected))
        if stats["risk_bands"] != band_counts or {row["displayed_month"] for row in stats["monthly_trends"]} != set(by_month):
            raise ValueError("Overview monthly or risk-band groups do not reconcile.")
        for month in stats["monthly_trends"]:
            check_values(month, expected(by_month[month["displayed_month"]]))
        condition, params = (" WHERE split=?", (scope,)) if scope != "combined" else ("", ())
        access = " NOT INDEXED" if condition else ""
        distinct = db.execute(f"SELECT COUNT(DISTINCT card_id) FROM transactions{access}{condition}", params).fetchone()[0]
        check_values(stats, {"cards": distinct})
        for rule in stats["rule_counts"].values():
            if not 0 <= rule["activated"] <= rule["available"] <= stats["transactions"]:
                raise ValueError("Overview rule availability does not reconcile.")
    triggered = dict(db.execute("SELECT rule_id,COUNT(*) FROM triggered_rules GROUP BY rule_id"))
    for rule, counts in scopes["combined"]["rule_counts"].items():
        if counts["activated"] != triggered.get(rule, 0):
            raise ValueError("Overview rule counts do not reconcile with the triggered index.")
    rule_expressions = []
    for index in range(len(SIGNALS)):
        status = f"json_extract(rule_outcomes, '$[{index}][0]')"
        rule_expressions.extend((f"SUM({status} = 'triggered')",
                                 f"SUM({status} IN ('triggered', 'not_triggered'))"))
    for split in ("train", "test"):
        totals_by_rule = db.execute(
            f"SELECT {', '.join(rule_expressions)} FROM transactions NOT INDEXED WHERE split=?", (split,),
        ).fetchone()
        observed = scopes[split]["rule_counts"]
        for index, rule_id in enumerate(SIGNALS):
            check_values(observed[rule_id], {"activated": totals_by_rule[2 * index],
                                           "available": totals_by_rule[2 * index + 1]})


def build_overview(database=DEFAULT_DATABASE, *, summary_path=None, raw_paths=RAW_FILES):
    started = perf_counter()
    database = Path(database)
    output = Path(summary_path) if summary_path is not None else overview_path(database)
    resolved = output.resolve()
    if (output.suffix != ".json" or output.is_symlink()
            or any(resolved.is_relative_to(root.resolve()) for root in (RAW_DATA_DIR, CONFIG_DIR, REPORTS_DIR))
            or any(resolved == Path(path).resolve() or (output.exists() and Path(path).exists() and output.samefile(path))
                   for path in (database, *raw_paths.values()))):
        raise ValueError("Overview output overlaps a protected input or directory.")
    if output.exists():
        with output.open("rb") as existing:
            if not existing.read(256).startswith(b'{"format":"finsight-overview-v1",'):
                raise ValueError("Only a FinSight overview artifact may be replaced.")
    identity = snapshot_identity(database)
    with open_analytics(database) as db:
        db.execute("BEGIN")
        source = provenance(db)
        recorded = db.execute("SELECT value FROM provenance WHERE key='raw_projection_sha256'").fetchone()
        scopes = compile_overview(db)
        verify_overview(db, scopes)
    raw = {"current_csv_sha256": current_raw_hashes(raw_paths),
           "recorded_at_projection_sha256": json.loads(recorded[0]) if recorded else {}}
    if snapshot_identity(database) != identity:
        raise ValueError("Analytics snapshot changed during overview generation.")
    content = {"format": FORMAT, "snapshot": identity, "provenance": source, "raw_projection": raw,
               "scope_summaries": scopes, "calendar_granularity": "displayed_month",
               "alert_threshold": SCORE_THRESHOLDS[0], "aggregation_seconds": perf_counter() - started}
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".overview-", dir=output.parent) as work:
        staged = Path(work) / output.name
        staged.write_text(json.dumps(content, separators=(",", ":"), allow_nan=False) + "\n", encoding="utf-8")
        if snapshot_identity(database) != identity:
            raise ValueError("Analytics snapshot changed before overview publication.")
        os.replace(staged, output)
    return content


def load_overview(database=DEFAULT_DATABASE, *, scope="combined", summary_path=None):
    """Retrieve one precomputed scope without any transaction-table queries."""
    if scope not in SCOPES:
        raise ValueError("Overview scope must be train, test or combined.")
    database = Path(database)
    path = Path(summary_path) if summary_path is not None else overview_path(database)
    identity = snapshot_identity(database)
    content = json.loads(path.read_text(encoding="utf-8"))
    if content.get("format") != FORMAT or content.get("snapshot") != identity:
        raise ValueError("Stale overview summary. Regenerate it for the current analytics snapshot.")
    with open_analytics(database) as db:
        current = provenance(db)
    if content.get("provenance") != current or snapshot_identity(database) != identity:
        raise ValueError("Stale overview summary. Snapshot provenance has changed.")
    return content["scope_summaries"][scope]
