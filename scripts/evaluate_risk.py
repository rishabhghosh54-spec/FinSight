"""Evaluate frozen FinSight scores and publish aggregate evaluation reports."""

import argparse
import hashlib
import json
import os
import sys
from dataclasses import asdict
from itertools import combinations
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import numpy as np

from finsight.evaluation import (
    BASELINE_AMOUNT, SCORE_THRESHOLDS, alert_decisions, classification_metrics,
    frozen_policy, join_labels, ranking_metrics, verify_split,
)
from finsight.financial_impact import financial_impact, load_cost_scenarios
from finsight.paths import CONFIG_DIR, PROCESSED_DATA_DIR, RAW_DATA_DIR, REPORTS_DIR
from finsight.report_provenance import EVALUATION_FORMAT, SPLITS

ROLES = ("features", "scores", "labels")
OUTPUTS = ("evaluation_report.json", "financial_impact_report.json", "evaluation_summary.md")
LIMITATIONS = [
    "Sparkov is simulated. These results do not establish performance on real banking transactions.",
    "Training metrics are descriptive. Held-out results are a one-time assessment of the fixed policy.",
    "The score is a heuristic ranking index. It has no probability calibration.",
    "Financial scenarios model hypothetical costs and recovery in source currency units.",
]


def check_outputs(destinations, inputs):
    resolved = [path.resolve() for path in destinations]
    if len(resolved) != len(set(resolved)):
        raise ValueError("Evaluation report destinations must be distinct.")
    for output in destinations:
        if output.resolve().is_relative_to(RAW_DATA_DIR.resolve()) or any(
            output.resolve() == source.resolve()
            or (output.exists() and source.exists() and output.samefile(source))
            for source in inputs
        ):
            raise ValueError("An evaluation report would overwrite a protected input.")


def peak_working_set():
    try:
        import psutil
    except ImportError:
        return None
    return getattr(psutil.Process().memory_info(), "peak_wset", None)


def display(value, digits=4):
    return "undefined" if value is None else f"{value:,.{digits}f}"


def render_summary(evaluation, impact):
    policy = evaluation["policy"]
    lines = [
        "# Frozen risk policy evaluation", "",
        f"Policy `{policy['version']}` with SHA-256 fingerprint `{policy['sha256']}`.",
        "The primary alert threshold is score ≥30. Secondary thresholds are ≥60 and ≥80. "
        "The illustrative amount-only threshold is 200 source currency units.", "",
    ]
    for split, result in evaluation["splits"].items():
        counts = result["integrity"]
        ranking = result["ranking"]
        lines += [
            "## Training (descriptive)" if split == "train" else "## Held-out testing", "",
            f"{counts['rows']:,} matched rows, {counts['fraud']:,} fraud labels, "
            f"and {result['unscored']['count']:,} unscored rows.", "",
            f"ROC-AUC {display(ranking['roc_auc'])}, average precision {display(ranking['average_precision'])}, "
            f"trapezoidal PR-AUC {display(ranking['pr_auc_trapezoidal'])}.", "",
            "| Method | TN | FP | FN | TP | Precision | Recall | F1 | Alerts | Fraud amount capture (%) |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
        for name, metrics in result["classification"].items():
            amounts = impact["splits"][split][name]
            matrix = metrics["confusion_matrix"]
            cells = [name, *(f"{matrix[key]:,}" for key in ("tn", "fp", "fn", "tp")),
                     *(display(metrics[key]) for key in ("precision", "recall", "f1")),
                     f"{metrics['alert_count']:,}", display(amounts["fraud_amount_capture_percentage"], 2)]
            lines.append("| " + " | ".join(cells) + " |")
        lines += ["", "| Method | Fraud amount flagged | Fraud amount missed | Legitimate amount flagged |",
                  "| --- | ---: | ---: | ---: |"]
        for name, amounts in impact["splits"][split].items():
            lines.append(f"| {name} | {display(amounts['fraud_labeled_amount_flagged'], 2)} | "
                         f"{display(amounts['fraud_labeled_amount_missed'], 2)} | "
                         f"{display(amounts['legitimate_amount_flagged'], 2)} |")
        scenarios = impact["splits"][split]["score_ge_30"]["scenarios"]
        lines += ["", "Modeled net benefit versus no alerts at the primary threshold, in source units.", "",
                  *[f"- {name} — {display(result['net_modeled_benefit_vs_no_alert'], 2)}"
                    for name, result in scenarios.items()], ""]
    lines += ["## Interpretation", "", *[f"- {item}" for item in evaluation["limitations"]], "",
              "The JSON reports include complete metrics, ranking curves, input hashes, and cost scenarios.", ""]
    return "\n".join(lines)


def evaluate_datasets(paths, policy_path, cost_path, output_dir, batch_size):
    started = perf_counter()
    destinations = [output_dir / name for name in OUTPUTS]
    inputs = [policy_path, cost_path, *(path for split in paths.values() for path in split.values())]
    for first, second in combinations(inputs, 2):
        if first.resolve() == second.resolve() or (first.exists() and second.exists() and first.samefile(second)):
            raise ValueError("Evaluation input roles must use distinct files.")
    check_outputs(destinations, inputs)
    if type(batch_size) is not int or batch_size < 1:
        raise ValueError("Batch size must be a positive integer.")
    policy_bytes, cost_bytes = policy_path.read_bytes(), cost_path.read_bytes()
    policy = frozen_policy(policy_bytes.decode("utf-8"))
    scenarios = load_cost_scenarios(cost_bytes.decode("utf-8"))
    assumptions = {name: asdict(scenario) for name, scenario in scenarios.items()}
    verification = {}
    for split in SPLITS:
        sources = paths[split]
        verification[split] = verify_split(sources["features"], sources["scores"], split, policy, batch_size)
        print(f"Verified frozen score replay for {split}.", flush=True)
    if any(key in verification["train"].positions for key in verification["test"].positions):
        raise ValueError("Training and testing share transaction IDs.")

    evaluation = {
        "policy": {"version": policy.version, "sha256": policy.fingerprint},
        "configuration": {
            "primary_score_threshold": SCORE_THRESHOLDS[0], "secondary_score_thresholds": SCORE_THRESHOLDS[1:],
            "amount_only_threshold": BASELINE_AMOUNT, "always_legitimate_alerts": False,
            "unscored_operational_treatment": "no FinSight alert",
            "unscored_ranking_treatment": "exclude and report counts",
            "amount_only_baseline": "illustrative fixed threshold",
            "undefined_metric": None, "batch_size": batch_size,
        },
        "configuration_sha256": {"policy_file": hashlib.sha256(policy_bytes).hexdigest(),
                                 "cost_file": hashlib.sha256(cost_bytes).hexdigest()},
        "cross_split_shared_transaction_ids": 0, "splits": {}, "limitations": LIMITATIONS,
    }
    impact = {
        "policy": evaluation["policy"], "cost_scenarios": assumptions, "units": "source currency units",
        "amount_policy": "Exclude negative and unavailable amounts from monetary totals only.",
        "interpretation": "Flagged amount measures exposure. Modeled recovery is hypothetical.",
        "splits": {},
    }
    for split in SPLITS:
        verified = verification.pop(split)
        labels, label_hash = join_labels(verified, paths[split]["labels"], split, batch_size)
        unscored = labels[~np.isfinite(verified.scores)]
        decisions = alert_decisions(verified.scores, verified.amounts)
        fraud = int(labels.sum())
        evaluation["splits"][split] = {
            "input_sha256": {**verified.hashes, "labels": label_hash},
            "integrity": {
                "rows": len(labels), "fraud": fraud, "legitimate": len(labels) - fraud,
                "keys": "non-null, unique and one-to-one across all three inputs",
                "reconciled_rows_by_input": dict.fromkeys(ROLES, len(labels)),
                "unmatched_keys": 0, "full_score_band_and_explanation_replay": True,
                "label_domain": [0, 1],
            },
            "unscored": {"count": len(unscored), "fraud": int(unscored.sum()),
                         "legitimate": int((unscored == 0).sum())},
            "classification": {name: classification_metrics(labels, alerts) for name, alerts in decisions.items()},
            "ranking": ranking_metrics(labels, verified.scores),
        }
        impact["splits"][split] = {
            name: financial_impact(labels, verified.amounts, alerts, scenarios) for name, alerts in decisions.items()
        }
    provenance = {
        "format": EVALUATION_FORMAT, "build_id": uuid4().hex,
        "configuration_sha256": evaluation["configuration_sha256"],
        "splits": {
            split: {"input_sha256": result["input_sha256"], "rows": result["integrity"]["rows"]}
            for split, result in evaluation["splits"].items()
        },
    }
    evaluation["provenance"] = impact["provenance"] = provenance
    evaluation["runtime_seconds_before_publication"] = perf_counter() - started
    evaluation["peak_working_set_bytes"] = peak_working_set()
    rendered = (
        json.dumps(evaluation, indent=2, allow_nan=False) + "\n",
        json.dumps(impact, indent=2, allow_nan=False) + "\n",
        render_summary(evaluation, impact),
    )
    output_dir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".evaluate-", dir=output_dir) as work:
        staging = Path(work)
        for name, content in zip(OUTPUTS, rendered, strict=True):
            (staging / name).write_text(content, encoding="utf-8")
        for output in destinations:
            os.replace(staging / output.name, output)
    return evaluation, impact


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", type=Path, default=PROCESSED_DATA_DIR)
    parser.add_argument("--output-dir", type=Path, default=REPORTS_DIR)
    parser.add_argument("--policy", type=Path, default=CONFIG_DIR / "risk_policy.json")
    parser.add_argument("--cost-config", type=Path, default=CONFIG_DIR / "evaluation_costs.json")
    parser.add_argument("--batch-size", type=int, default=10_000)
    for split in SPLITS:
        for role in ROLES:
            parser.add_argument(f"--{split}-{role}", type=Path)
    args = parser.parse_args()
    paths = {
        split: {role: getattr(args, f"{split}_{role}") or (
            args.input_dir / f"{split}_{'risk_scores' if role == 'scores' else role}.parquet"
        ) for role in ROLES}
        for split in SPLITS
    }
    try:
        evaluate_datasets(paths, args.policy, args.cost_config, args.output_dir, args.batch_size)
    except (OSError, ValueError, TypeError, UnicodeError) as exc:
        print(f"Evaluation failed: {exc}", file=sys.stderr)
        return 1
    print(f"Published aggregate evaluation reports in {args.output_dir}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
