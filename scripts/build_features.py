"""Build chronological Sparkov feature and evaluation-label Parquet files."""

import argparse
import json
import os
import sqlite3
import sys
from collections import Counter
from contextlib import ExitStack, closing
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import pyarrow as pa
import pyarrow.parquet as pq

from finsight.features import score_events
from finsight.ingestion import DEFAULT_CHUNK_SIZE, DatasetError
from finsight.paths import PROCESSED_DATA_DIR, RAW_DATA_DIR, REPORTS_DIR
from finsight.preprocessing import audit_boundaries, clock_blocker, initialize, stage_split
from finsight.report_provenance import SPLITS, raw_input_provenance

FEATURE_SCHEMA = pa.schema([
    ("source_row", pa.int64()), ("trans_num", pa.string()), ("card_id", pa.string()),
    ("trans_date_trans_time", pa.string()), ("unix_time", pa.int64()), ("amount", pa.float64()),
    ("prior_count", pa.int64()), ("prior_mean_amount", pa.float64()),
    ("prior_amount_stddev", pa.float64()), ("amount_to_prior_mean", pa.float64()),
    ("prior_count_1h", pa.int64()), ("prior_count_24h", pa.int64()),
    ("seconds_since_prior", pa.int64()), ("merchant_familiar", pa.bool_()),
    ("category_familiar", pa.bool_()), ("cardholder_merchant_km", pa.float64()),
    ("new_card", pa.bool_()), ("insufficient_history", pa.bool_()),
])
LABEL_SCHEMA = pa.schema([
    ("source_row", pa.int64()), ("trans_num", pa.string()), ("is_fraud", pa.int8()),
])
ARTIFACTS = tuple(f"{split}_{kind}.parquet" for split in SPLITS for kind in ("features", "labels"))
LIMITATIONS = [
    "Sparkov is simulated. Decoded Unix dates do not establish the intended calendar.",
    "Distance uses supplied coordinates and is not an observation of physical movement.",
    "Pseudonymous histories remain linkable. Protect the data and the HMAC key.",
    "Online replay assumes earlier transaction attributes are available at scoring time.",
    "Output files are replaced individually after successful generation.",
]


def check_destinations(sources, outputs):
    for output in outputs:
        resolved = output.resolve()
        if resolved.is_relative_to(RAW_DATA_DIR.resolve()):
            raise DatasetError("Derived outputs must be outside the raw dataset directory.")
        for source in sources:
            if resolved == source.resolve() or (
                output.exists() and source.exists() and output.samefile(source)
            ):
                raise DatasetError("An output would overwrite a source dataset.")


def write_batch(writer, rows, schema):
    columns = [
        pa.array(values, type=field.type)
        for field, values in zip(schema, zip(*rows, strict=True), strict=True)
    ]
    table = pa.Table.from_arrays(columns, schema=schema)
    writer.write_table(table)
    return table


def summarize_batch(table, stats):
    stats["output_rows"] += len(table)
    for name, column in zip(table.column_names, table.columns, strict=True):
        stats["missing"][name] += column.null_count
    for name in ("new_card", "insufficient_history"):
        stats["cold_start"][name] += sum(chunk.true_count for chunk in table[name].chunks)


def write_outputs(db, directory, audits, chunk_size, minimum_history):
    db.execute("CREATE INDEX chronological ON events (event_time, split, source_row)")
    buffers = [[], []]
    stats = [
        {"output_rows": 0, "missing": Counter(), "cold_start": Counter()} for _ in SPLITS
    ]
    with ExitStack() as stack:
        writers = [
            stack.enter_context(pq.ParquetWriter(
                directory / f"{split}_features.parquet", FEATURE_SCHEMA, compression="zstd",
            ))
            for split in SPLITS
        ]
        events = db.execute("SELECT * FROM events ORDER BY event_time, split, source_row")
        for index, row in score_events(events, minimum_history):
            buffer = buffers[index]
            buffer.append(row)
            if len(buffer) == chunk_size:
                summarize_batch(write_batch(writers[index], buffer, FEATURE_SCHEMA), stats[index])
                buffer.clear()
        for index, (writer, buffer) in enumerate(zip(writers, buffers, strict=True)):
            if buffer:
                summarize_batch(write_batch(writer, buffer, FEATURE_SCHEMA), stats[index])

    for index, name in enumerate(SPLITS):
        split_stats = stats[index]
        rows = split_stats["output_rows"]
        label_rows = missing_labels = 0
        with pq.ParquetWriter(directory / f"{name}_labels.parquet", LABEL_SCHEMA, compression="zstd") as writer:
            labels = db.execute(
                "SELECT source_row, trans_num, is_fraud FROM labels WHERE split=? ORDER BY source_row",
                (index,),
            )
            while batch := labels.fetchmany(chunk_size):
                table = write_batch(writer, batch, LABEL_SCHEMA)
                label_rows += len(table)
                missing_labels += table["is_fraud"].null_count
        audit = audits[name]
        if rows != label_rows or rows + audit["rejected_rows"] != audit["input_rows"]:
            raise DatasetError("Input, feature and label row counts do not reconcile.")
        audit.update(
            output_rows=rows, label_rows=label_rows, missing_labels=missing_labels,
            missing_values={name: split_stats["missing"][name] for name in FEATURE_SCHEMA.names},
            available_values={name: rows - split_stats["missing"][name] for name in FEATURE_SCHEMA.names},
            cold_start={name: split_stats["cold_start"][name] for name in ("new_card", "insufficient_history")},
        )


def peak_memory():
    """Read the high-water working set on Windows when psutil is available."""
    try:
        import psutil
    except ImportError:
        return None
    return getattr(psutil.Process().memory_info(), "peak_wset", None)


def build_features(train, test, output_dir, report_dir, chunk_size, minimum_history, key):
    if chunk_size < 1 or minimum_history < 1 or not key:
        raise ValueError("Specify a positive chunk size, a positive history threshold and a key.")
    started = perf_counter()
    sources = (Path(train), Path(test))
    output_dir, report_dir = Path(output_dir), Path(report_dir)
    report_path = report_dir / "feature_report.json"
    destinations = [output_dir / name for name in ARTIFACTS]
    check_destinations(sources, [*destinations, report_path])
    output_dir.mkdir(parents=True, exist_ok=True)
    report_dir.mkdir(parents=True, exist_ok=True)
    with (
        TemporaryDirectory(prefix=".build-", dir=output_dir) as work,
        TemporaryDirectory(prefix=".build-", dir=report_dir) as report_work,
    ):
        directory = Path(work)
        with closing(sqlite3.connect(directory / "events.sqlite")) as db:
            initialize(db)
            with raw_input_provenance(*sources) as provenance:
                audits = {
                    name: stage_split(db, path, index, chunk_size, key)
                    for index, (name, path) in enumerate(zip(SPLITS, sources, strict=True))
                }
            boundaries = audit_boundaries(audits["train"], audits["test"])
            blocker = clock_blocker(audits["train"], audits["test"], boundaries)
            report = {
                "splits": audits, "boundary_gap_seconds": boundaries, "provenance": provenance,
                "canonical_clock": None if blocker else "unix_time",
                "blocker": blocker, "minimum_history": minimum_history, "chunk_size": chunk_size,
                "limitations": LIMITATIONS,
            }
            if not blocker:
                write_outputs(db, directory, audits, chunk_size, minimum_history)
                report.update(
                    feature_output_schema={f.name: str(f.type) for f in FEATURE_SCHEMA},
                    label_output_schema={f.name: str(f.type) for f in LABEL_SCHEMA},
                    output_bytes={name: (directory / name).stat().st_size for name in ARTIFACTS},
                    staging_database_bytes=(directory / "events.sqlite").stat().st_size,
                )
        report.update(duration_seconds=perf_counter() - started, peak_working_set_bytes=peak_memory())
        staged_report = Path(report_work) / report_path.name
        staged_report.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        if not blocker:
            for destination in destinations:
                os.replace(directory / destination.name, destination)
        os.replace(staged_report, report_path)
    if blocker:
        raise DatasetError(blocker)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--train", type=Path, default=RAW_DATA_DIR / "fraudTrain.csv")
    parser.add_argument("--test", type=Path, default=RAW_DATA_DIR / "fraudTest.csv")
    parser.add_argument("--output-dir", type=Path, default=PROCESSED_DATA_DIR)
    parser.add_argument("--report-dir", type=Path, default=REPORTS_DIR)
    parser.add_argument("--chunk-size", type=int, default=DEFAULT_CHUNK_SIZE)
    parser.add_argument("--minimum-history", type=int, default=2)
    args = parser.parse_args()
    key = os.environ.get("FINSIGHT_CARD_KEY")
    if not key:
        parser.error("set the private FINSIGHT_CARD_KEY environment variable")
    try:
        report = build_features(**vars(args), key=key.encode("utf-8"))
    except (DatasetError, ValueError, OSError, sqlite3.Error) as exc:
        print(f"Feature build failed: {exc}", file=sys.stderr)
        return 1
    train, test = (report["splits"][split]["output_rows"] for split in SPLITS)
    print(f"Built {train:,} training and {test:,} testing feature rows.")
    print(f"Aggregate report written to {args.report_dir / 'feature_report.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
