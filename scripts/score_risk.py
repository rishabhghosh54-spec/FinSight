"""Score prebuilt behavioral feature splits without loading evaluation labels."""

import argparse
import json
import os
import sys
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from finsight.paths import CONFIG_DIR, PROCESSED_DATA_DIR, RAW_DATA_DIR, REPORTS_DIR
from finsight.risk import BOOLEAN_FEATURES, GROUPS, load_policy, score_transaction

OUTCOME = pa.struct([
    ("rule_id", pa.string()), ("group", pa.string()), ("status", pa.string()),
    ("reason", pa.string()), ("requested_points", pa.int64()), ("applied_points", pa.int64()),
    ("observed_value", pa.string()),
])
BANDS = ("low", "medium", "high", "critical")
STATUSES = ("triggered", "not_triggered", "disabled", "insufficient_data")
SCORE_SCHEMA = pa.schema([
    ("trans_num", pa.string()), ("risk_score", pa.int64()), ("risk_band", pa.string()),
    ("uncapped_points", pa.int64()), ("evaluated_rule_count", pa.int64()),
    ("rule_results", pa.list_(OUTCOME)),
])


def check_input_schema(schema, columns):
    for name in columns:
        if schema.names.count(name) != 1:
            raise ValueError(f"Feature input requires exactly one {name} column.")
        kind = schema.field(name).type
        if name == "trans_num":
            valid = pa.types.is_string(kind)
        elif name == "prior_count":
            valid = pa.types.is_integer(kind)
        elif name in BOOLEAN_FEATURES:
            valid = pa.types.is_boolean(kind)
        else:
            valid = pa.types.is_integer(kind) or pa.types.is_floating(kind)
        if not valid:
            raise ValueError(f"Feature input has an incompatible type for {name}.")


def verify_scores(path, features, split, policy, batch_size):
    """Reconcile written scores against feature keys and verify every explanation."""
    bands = Counter(dict.fromkeys((*BANDS, "unscored"), 0))
    rule_counts = {rule.id: Counter(dict.fromkeys(STATUSES, 0)) for rule in policy.rules}
    cap_counts = Counter(dict.fromkeys(GROUPS, 0))
    rows = 0
    with pq.ParquetFile(path) as scored:
        metadata = scored.schema_arrow.metadata or {}
        if (scored.metadata.num_rows != features.metadata.num_rows
                or metadata.get(b"split") != split.encode()
                or metadata.get(b"policy_sha256") != policy.fingerprint.encode()):
            raise ValueError("Written score metadata or row count does not reconcile.")
        feature_batches = features.iter_batches(batch_size=batch_size, columns=["trans_num"])
        for batch, keys in zip(scored.iter_batches(batch_size=batch_size), feature_batches, strict=True):
            length = batch.num_rows
            rows += length
            rules = batch["rule_results"]
            if not batch["trans_num"].equals(keys["trans_num"]) or not pc.all(
                pc.equal(pc.list_value_length(rules), len(policy.rules))
            ).as_py():
                raise ValueError("Written transaction keys or explanation lengths do not reconcile.")
            flat = pc.list_flatten(rules)
            values = {
                name: pc.struct_field(flat, name).to_numpy(zero_copy_only=False).reshape(length, len(policy.rules))
                for name in ("rule_id", "group", "status", "requested_points", "applied_points")
            }
            present = {
                name: pc.is_valid(pc.struct_field(flat, name)).to_numpy(zero_copy_only=False).reshape(length, len(policy.rules))
                for name in ("reason", "observed_value")
            }
            remaining = {group: np.full(length, limit) for group, limit in policy.group_caps.items()}
            requested_by_group = {group: np.zeros(length, dtype=np.int64) for group in GROUPS}
            evaluated = np.zeros(length, dtype=np.int64)
            for index, rule in enumerate(policy.rules):
                status = values["status"][:, index]
                counts = rule_counts[rule.id]
                for name in STATUSES:
                    counts[name] += int(np.count_nonzero(status == name))
                available = (status == "triggered") | (status == "not_triggered")
                requested = np.where(status == "triggered", rule.points, 0)
                expected = np.minimum(requested, remaining[rule.group])
                if (not np.isin(status, STATUSES).all()
                        or not ((status == "disabled") == (not rule.enabled)).all()
                        or not (values["rule_id"][:, index] == rule.id).all()
                        or not (values["group"][:, index] == rule.group).all()
                        or not (present["reason"][:, index] == (status == "insufficient_data")).all()
                        or not (present["observed_value"][:, index] == available).all()
                        or not np.array_equal(values["requested_points"][:, index], requested)
                        or not np.array_equal(values["applied_points"][:, index], expected)):
                    raise ValueError("A written rule explanation does not reconcile with its policy.")
                remaining[rule.group] -= expected
                requested_by_group[rule.group] += requested
                evaluated += available
            for group, requested in requested_by_group.items():
                cap_counts[group] += int(np.count_nonzero(requested > policy.group_caps[group]))
            score = 100 - sum(remaining.values())
            expected_band = np.select(
                [evaluated == 0, score >= policy.critical_at, score >= policy.high_at, score >= policy.medium_at],
                ["unscored", "critical", "high", "medium"], default="low",
            )
            if (not np.array_equal(batch["evaluated_rule_count"].to_numpy(), evaluated)
                    or not np.array_equal(batch["uncapped_points"].to_numpy(), sum(requested_by_group.values()))
                    or not np.array_equal(pc.fill_null(batch["risk_score"], -1).to_numpy(),
                                          np.where(evaluated > 0, score, -1))
                    or not np.array_equal(pc.fill_null(batch["risk_band"], "unscored").to_numpy(zero_copy_only=False),
                                          expected_band)):
                raise ValueError("Written scores or risk bands do not reconcile with rule contributions.")
            bands.update(expected_band.tolist())
    return {
        "rows": rows,
        "risk_band_counts": {band: bands[band] for band in BANDS},
        "unscored_count": bands["unscored"],
        "rules": {
            rule: {**counts, "available": counts["triggered"] + counts["not_triggered"]}
            for rule, counts in rule_counts.items()
        },
        "group_cap_activation_counts": dict(cap_counts),
    }


def score_split(split, features_dir, output_dir, policy_path, batch_size):
    started = perf_counter()
    if split not in ("train", "test") or type(batch_size) is not int or batch_size < 1:
        raise ValueError("Specify a supported split and positive integer batch size.")
    source = features_dir / f"{split}_features.parquet"
    output = output_dir / f"{split}_risk_scores.parquet"
    resolved = output.resolve()
    if resolved.is_relative_to(RAW_DATA_DIR.resolve()) or any(
        resolved == path.resolve() or (output.exists() and path.exists() and output.samefile(path))
        for path in (source, policy_path)
    ):
        raise ValueError("Score destination overlaps a protected input.")
    if source.resolve().name.endswith("_labels.parquet"):
        raise ValueError("Scoring requires a behavioral feature file.")

    policy_text = policy_path.read_text(encoding="utf-8")
    policy = load_policy(policy_text)
    schema = SCORE_SCHEMA.with_metadata({
        "split": split, "policy_version": policy.version,
        "policy_sha256": policy.fingerprint, "policy_json": policy_text,
    })
    seen = set()
    output_dir.mkdir(parents=True, exist_ok=True)
    with pq.ParquetFile(source) as features:
        check_input_schema(features.schema_arrow, policy.columns)
        with TemporaryDirectory(prefix=".risk-", dir=output_dir) as work:
            staged = Path(work) / output.name
            with pq.ParquetWriter(staged, schema, compression="zstd") as writer:
                for batch in features.iter_batches(batch_size=batch_size, columns=policy.columns):
                    rows = []
                    for record in batch.to_pylist():
                        txn = record["trans_num"]
                        if not txn or not txn.strip() or txn in seen:
                            raise ValueError("Feature input contains missing or duplicate transaction IDs.")
                        seen.add(txn)
                        score = score_transaction(policy, record)
                        rows.append({"trans_num": txn, **score})
                    writer.write_table(pa.Table.from_pylist(rows, schema=schema))
            if len(seen) != features.metadata.num_rows:
                raise ValueError("Feature and score row counts do not reconcile.")
            summary = verify_scores(staged, features, split, policy, batch_size)
            os.replace(staged, output)
    summary.update(runtime_seconds=perf_counter() - started,
                   output_bytes=output.stat().st_size, policy_sha256=policy.fingerprint)
    return output, summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=("train", "test", "both"), required=True)
    parser.add_argument("--features-dir", type=Path, default=PROCESSED_DATA_DIR)
    parser.add_argument("--output-dir", type=Path, default=PROCESSED_DATA_DIR)
    parser.add_argument("--report-dir", type=Path, default=REPORTS_DIR)
    parser.add_argument("--policy", type=Path, default=CONFIG_DIR / "risk_policy.json")
    parser.add_argument("--batch-size", type=int, default=25_000)
    args = parser.parse_args()
    try:
        started = perf_counter()
        splits = ("train", "test") if args.split == "both" else (args.split,)
        if args.split == "both":
            report_path = args.report_dir / "risk_scoring_report.json"
            if report_path.resolve().is_relative_to(RAW_DATA_DIR.resolve()) or report_path.resolve() == args.policy.resolve():
                raise ValueError("Report destination overlaps a protected input.")
        summaries = {}
        for split in splits:
            output, summary = score_split(split, args.features_dir, args.output_dir, args.policy, args.batch_size)
            summaries[split] = summary
            print(f"Scored {summary['rows']:,} {split} rows. Output: {output}")
        if args.split == "both":
            policy_text = args.policy.read_text(encoding="utf-8")
            policy = load_policy(policy_text)
            if any(summary["policy_sha256"] != policy.fingerprint for summary in summaries.values()):
                raise ValueError("Risk policy changed during the run.")
            report = {
                "policy_sha256": policy.fingerprint, "policy": json.loads(policy_text),
                "runtime_seconds": perf_counter() - started, "splits": summaries,
            }
            args.report_dir.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(prefix=".risk-", dir=args.report_dir) as work:
                staged_report = Path(work) / report_path.name
                staged_report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
                os.replace(staged_report, report_path)
            print(f"Aggregate report: {report_path}")
    except (OSError, ValueError) as exc:
        print(f"Risk scoring failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
