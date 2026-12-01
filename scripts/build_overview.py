"""Publish and measure a compact operational overview for an existing snapshot."""

import argparse
import json
import sqlite3
import statistics
import sys
from pathlib import Path
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from finsight.overview import DEFAULT_DATABASE, RAW_FILES, build_overview, load_overview, overview_path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=DEFAULT_DATABASE)
    parser.add_argument("--summary", type=Path)
    parser.add_argument("--train-raw", type=Path, default=RAW_FILES["train"])
    parser.add_argument("--test-raw", type=Path, default=RAW_FILES["test"])
    args = parser.parse_args()
    path = args.summary or overview_path(args.database)
    try:
        result = build_overview(args.database, summary_path=path,
                                raw_paths={"train": args.train_raw, "test": args.test_raw})
        retrieval = []
        for _ in range(10):
            start = perf_counter()
            load_overview(args.database, summary_path=path)
            retrieval.append((perf_counter() - start) * 1000)
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(f"Overview generation failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps({
        "summary": str(path), "aggregation_seconds": result["aggregation_seconds"],
        "summary_bytes": path.stat().st_size, "transactions": result["scope_summaries"]["combined"]["transactions"],
        "first_retrieval_ms": retrieval[0], "warm_median_retrieval_ms": statistics.median(retrieval[1:]),
        "warm_max_retrieval_ms": max(retrieval[1:]), "raw_projection": result["raw_projection"],
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
