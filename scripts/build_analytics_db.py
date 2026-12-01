"""Build a verified SQLite analytics snapshot and measure representative queries."""

import argparse
import csv
import json
import sqlite3
import statistics
import sys
from pathlib import Path
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from finsight.customer_analytics import card_summary, operational_overview
from finsight.database import build_analytics, open_analytics
from finsight.investigation import Filters, card_context, search_transactions, transaction_details
from finsight.paths import CONFIG_DIR, PROCESSED_DATA_DIR, RAW_DATA_DIR, REPORTS_DIR


def benchmark(path):
    """Measure bounded results on one connection after one warm-up per query."""
    with open_analytics(path) as db:
        subject = db.execute(
            "SELECT trans_num,card_id FROM transactions WHERE risk_band='high' "
            "ORDER BY unix_time DESC,trans_num LIMIT 1"
        ).fetchone() or db.execute("SELECT trans_num,card_id FROM transactions LIMIT 1").fetchone()
        txn, card = subject
        queries = {
            "transaction_with_explanations": lambda: transaction_details(db, txn),
            "recent_high_risk_page_50": lambda: search_transactions(db, Filters(risk_band="high")),
            "triggered_r02_page_50": lambda: search_transactions(db, Filters(triggered_rule="R02")),
            "card_context": lambda: card_context(db, txn),
            "card_summary": lambda: card_summary(db, card),
        }
        timings = {}
        for name, query in queries.items():
            query()
            samples = []
            for _ in range(9):
                started = perf_counter()
                query()
                samples.append((perf_counter() - started) * 1000)
            timings[name] = {"median_ms": statistics.median(samples), "max_ms": max(samples)}
        started = perf_counter()
        overview = operational_overview(db)
        overview_ms = (perf_counter() - started) * 1000
        if sum(item["transactions"] for item in overview["risk_distribution"]) != overview["transactions"]:
            raise ValueError("Operational risk distribution does not reconcile.")
        return {"query_timings": timings, "overview_first_run_ms": overview_ms,
                "operational_alerts": overview["alerts"], "rule_activations": overview["rule_activations"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", type=Path, default=PROCESSED_DATA_DIR)
    parser.add_argument("--database", type=Path, default=PROCESSED_DATA_DIR / "analytics.sqlite")
    parser.add_argument("--case-database", type=Path, default=PROCESSED_DATA_DIR / "cases.sqlite")
    parser.add_argument("--evaluation-report", type=Path, default=REPORTS_DIR / "evaluation_report.json")
    parser.add_argument("--policy", type=Path, default=CONFIG_DIR / "risk_policy.json")
    parser.add_argument("--train-raw", type=Path, default=RAW_DATA_DIR / "fraudTrain.csv")
    parser.add_argument("--test-raw", type=Path, default=RAW_DATA_DIR / "fraudTest.csv")
    parser.add_argument("--skip-merchant-projection", action="store_true")
    parser.add_argument("--batch-size", type=int, default=10_000)
    args = parser.parse_args()
    sources = {
        split: {
            "features": args.input_dir / f"{split}_features.parquet",
            "scores": args.input_dir / f"{split}_risk_scores.parquet",
            "raw": None if args.skip_merchant_projection else getattr(args, f"{split}_raw"),
        } for split in ("train", "test")
    }
    try:
        result = build_analytics(args.database, sources, args.evaluation_report, args.policy,
                                 args.case_database, args.batch_size)
        result.update(benchmark(args.database))
    except (OSError, ValueError, sqlite3.Error, csv.Error) as exc:
        print(f"Analytics build failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
