"""Profile the local Sparkov train and test files and write aggregate reports."""

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

# Keep direct execution working from a checkout without package installation.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from finsight.ingestion import DEFAULT_CHUNK_SIZE, DatasetError
from finsight.paths import RAW_DATA_DIR, REPORTS_DIR
from finsight.profiling import profile_datasets
from finsight.report_provenance import raw_input_provenance


def _display(value):
    if value is None:
        return "Unavailable"
    if isinstance(value, int):
        return f"{value:,}"
    if isinstance(value, float):
        return format(value, ".12g")
    return value


def _table(title, train, test):
    # Escape Markdown syntax in optional CSV header names.
    lines = [f"| {title} | Train | Test |", "| --- | ---: | ---: |"]
    for key, value in train.items():
        label = key.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        label = label.replace("|", "&#124;").replace("`", "&#96;")
        label = label.replace("\r", " ").replace("\n", " ")
        lines.append(f"| `{label}` | {_display(value)} | {_display(test[key])} |")
    return lines


def render_markdown(report):
    train, test = report["train"], report["test"]
    comparison = report["train_test_comparison"]
    summary = {
        key: value for key, value in train.items() if not isinstance(value, dict)
    }
    lines = [
        "# Sparkov dataset quality report", "",
        "Sparkov is simulated financial transaction data. Fraud labels are ground truth "
        "for evaluation only.", "",
        "## Dataset profiles", "", *_table("Metric", summary, test), "",
        "Fraud percentage uses transactions with valid labels as its denominator. "
        "Amount statistics include all finite amounts, including flagged negatives.", "",
        "## Combined aggregates", "",
        "| Metric | Value |", "| --- | ---: |",
        *(f"| `{key}` | {_display(value)} |" for key, value in report["combined"].items()),
        "", "Card counts refer to identifiers.", "",
        "## Missing values by column", "",
        *_table("Column", train["missing_by_column"], test["missing_by_column"]), "",
        "## Data quality issues", "",
        *_table("Issue", train["quality_issues"], test["quality_issues"]), "",
        "Duplicate counts include every nonblank ID occurrence after its first. "
        "Ordering violations count backward steps between consecutive valid timestamps, "
        "including across chunks. Equal timestamps are allowed within a dataset.", "",
        "## Train/test comparison", "",
        f"- Latest training timestamp — {_display(comparison['training_latest_timestamp'])}",
        f"- Earliest testing timestamp — {_display(comparison['testing_earliest_timestamp'])}",
        f"- Chronological boundary — {comparison['chronological_boundary']}",
        f"- Distinct shared transaction IDs — {_display(comparison['shared_transaction_ids'])}",
        "",
    ]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--train", type=Path, default=RAW_DATA_DIR / "fraudTrain.csv")
    parser.add_argument("--test", type=Path, default=RAW_DATA_DIR / "fraudTest.csv")
    parser.add_argument("--chunk-size", type=int, default=DEFAULT_CHUNK_SIZE)
    parser.add_argument("--output-dir", type=Path, default=REPORTS_DIR)
    args = parser.parse_args()
    try:
        outputs = (
            args.output_dir / "dataset_profile.json",
            args.output_dir / "dataset_quality_report.md",
        )
        for output in outputs:
            for source in (args.train, args.test):
                if output.resolve() == source.resolve() or (
                    output.exists() and source.exists() and output.samefile(source)
                ):
                    raise DatasetError("Report output would overwrite a source dataset.")
        with raw_input_provenance(args.train, args.test) as provenance:
            report = profile_datasets(args.train, args.test, args.chunk_size)
        report["provenance"] = provenance
        args.output_dir.mkdir(parents=True, exist_ok=True)
        contents = (
            json.dumps(report, indent=2, allow_nan=False) + "\n",
            render_markdown(report),
        )
        with TemporaryDirectory(prefix=".profile-", dir=args.output_dir) as directory:
            for output, content in zip(outputs, contents, strict=True):
                (Path(directory) / output.name).write_text(content, encoding="utf-8")
            for output in outputs:
                os.replace(Path(directory) / output.name, output)
    except (DatasetError, ValueError, OSError, sqlite3.Error) as exc:
        print(f"Dataset profiling failed: {exc}", file=sys.stderr)
        return 1
    print(f"Profiled {report['train']['total_transactions']:,} training and "
          f"{report['test']['total_transactions']:,} testing transactions.")
    print(f"Reports written to {args.output_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
