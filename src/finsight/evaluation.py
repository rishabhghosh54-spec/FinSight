"""Validate frozen score artifacts and evaluate predeclared alert rules."""

import hashlib
import os
from contextlib import contextmanager
from dataclasses import dataclass

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
from sklearn.metrics import auc, average_precision_score, confusion_matrix
from sklearn.metrics import precision_recall_curve, roc_auc_score, roc_curve

from .risk import BOOLEAN_FEATURES, load_policy, score_transaction

POLICY_VERSION = "illustrative-v2"
POLICY_SHA256 = "221d1c85f28464ce12b5b7ff123abe17d88c97331e94c0ab79620d75bfb4d64d"
SCORE_THRESHOLDS = (30, 60, 80)
BASELINE_AMOUNT = 200
SCORE_FIELDS = (
    "risk_score", "risk_band", "uncapped_points", "evaluated_rule_count", "rule_results",
)


@dataclass
class VerifiedScores:
    positions: dict[str, int]
    amounts: np.ndarray
    scores: np.ndarray
    hashes: dict[str, str]


@contextmanager
def hashed_parquet(path, *, expected_sha256=None, description="Parquet input"):
    """Hash and read the same open input, checking for concurrent changes."""
    with path.open("rb") as stream:
        before = os.fstat(stream.fileno())
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if expected_sha256 is not None and digest != expected_sha256:
            raise ValueError(f"{description} SHA-256 does not match evaluation provenance.")
        stream.seek(0)
        with pq.ParquetFile(stream) as parquet:
            yield parquet, digest
            after = os.fstat(stream.fileno())
            if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                raise ValueError("An evaluation input changed while it was being read.")


def frozen_policy(text):
    policy = load_policy(text)
    if (policy.version, policy.fingerprint) != (POLICY_VERSION, POLICY_SHA256):
        raise ValueError("Policy does not match the frozen version and fingerprint.")
    return policy


def check_metadata(metadata, split, policy):
    metadata = metadata or {}
    if (metadata.get(b"split") != split.encode()
            or metadata.get(b"policy_version") != policy.version.encode()
            or metadata.get(b"policy_sha256") != policy.fingerprint.encode()
            or b"policy_json" not in metadata):
        raise ValueError(f"{split} score metadata does not match the frozen policy and split.")
    if frozen_policy(metadata[b"policy_json"].decode("utf-8")).fingerprint != policy.fingerprint:
        raise ValueError(f"{split} embedded policy does not match the frozen policy.")


def require_column(schema, name, type_check):
    if schema.names.count(name) != 1 or not type_check(schema.field(name).type):
        raise ValueError(f"Invalid or missing input column {name}.")


def align_keys(keys, positions, seen, dataset):
    """Resolve a batch to feature positions and reject non-bijective keys."""
    indices = []
    for key in keys:
        if not key or not key.strip():
            raise ValueError(f"{dataset} contains a missing transaction ID.")
        if key not in positions:
            raise ValueError(f"{dataset} contains an unmatched transaction ID.")
        index = positions[key]
        if seen[index]:
            raise ValueError(f"{dataset} contains a duplicate transaction ID.")
        seen[index] = True
        indices.append(index)
    return indices


def verify_split(feature_path, score_path, split, policy, batch_size=10_000):
    """Replay all explanations and scores by transaction key, without labels."""
    with hashed_parquet(feature_path) as (feature_file, feature_hash):
        schema = feature_file.schema_arrow
        for column in policy.columns:
            if column == "trans_num":
                check = pa.types.is_string
            elif column in BOOLEAN_FEATURES:
                check = pa.types.is_boolean
            elif column.startswith("prior_count"):
                check = pa.types.is_integer
            else:
                check = pa.types.is_floating
            require_column(schema, column, check)
        features = feature_file.read(columns=list(policy.columns))
    positions = {}
    for index, key in enumerate(features["trans_num"].to_pylist()):
        if not key or not key.strip() or key in positions:
            raise ValueError(f"{split} features contain missing or duplicate transaction IDs.")
        positions[key] = index
    if not positions:
        raise ValueError(f"{split} features contain no transactions.")
    amounts = features["amount"].to_numpy()
    values = np.full(len(positions), np.nan)
    seen = np.zeros(len(positions), dtype=bool)
    with hashed_parquet(score_path) as (scored, score_hash):
        check_metadata(scored.schema_arrow.metadata, split, policy)
        for column, check in (
            ("trans_num", pa.types.is_string), ("risk_score", pa.types.is_integer),
            ("risk_band", pa.types.is_string), ("uncapped_points", pa.types.is_integer),
            ("evaluated_rule_count", pa.types.is_integer), ("rule_results", pa.types.is_list),
        ):
            require_column(scored.schema_arrow, column, check)
        if scored.metadata.num_rows != len(positions):
            raise ValueError(f"{split} feature and score row counts differ.")
        for batch in scored.iter_batches(batch_size=batch_size, columns=["trans_num", *SCORE_FIELDS]):
            keys = batch["trans_num"].to_pylist()
            indices = align_keys(keys, positions, seen, f"{split} scores")
            inputs = features.take(pa.array(indices, type=pa.int64())).to_pylist()
            for index, feature, actual in zip(indices, inputs, batch.to_pylist(), strict=True):
                actual.pop("trans_num")
                expected = score_transaction(policy, feature)
                if actual != expected:
                    raise ValueError(f"{split} score, band or explanation differs from frozen replay.")
                if actual["risk_score"] is not None:
                    values[index] = actual["risk_score"]
    if not seen.all():
        raise ValueError(f"{split} features have unmatched score keys.")
    return VerifiedScores(positions, amounts, values, {"features": feature_hash, "scores": score_hash})


def join_labels(verified, path, split, batch_size=10_000):
    """Align valid binary labels to verified feature positions by transaction key."""
    labels = np.empty(len(verified.positions), dtype=np.int8)
    seen = np.zeros(len(labels), dtype=bool)
    with hashed_parquet(path) as (parquet, digest):
        require_column(parquet.schema_arrow, "trans_num", pa.types.is_string)
        require_column(parquet.schema_arrow, "is_fraud", pa.types.is_integer)
        if parquet.metadata.num_rows != len(labels):
            raise ValueError(f"{split} feature and label row counts differ.")
        for batch in parquet.iter_batches(batch_size=batch_size, columns=["trans_num", "is_fraud"]):
            indices = align_keys(batch["trans_num"].to_pylist(), verified.positions, seen, f"{split} labels")
            truth = batch["is_fraud"].to_numpy(zero_copy_only=False)
            if not np.isin(truth, (0, 1)).all():
                raise ValueError(f"{split} labels must be non-null integers in {{0, 1}}.")
            labels[indices] = truth
    if not seen.all():
        raise ValueError(f"{split} features have unmatched label keys.")
    return labels, digest


def ratio(numerator, denominator):
    return float(numerator / denominator) if denominator else None


def alert_decisions(scores, amounts):
    """Predeclared classifiers. Unscored or missing amounts do not alert."""
    return {
        **{f"score_ge_{point}": np.isfinite(scores) & (scores >= point) for point in SCORE_THRESHOLDS},
        "amount_ge_200": np.isfinite(amounts) & (amounts >= BASELINE_AMOUNT),
        "always_legitimate": np.zeros(len(scores), dtype=bool),
    }


def classification_metrics(labels, alerts):
    tn, fp, fn, tp = map(int, confusion_matrix(labels, alerts, labels=[0, 1]).ravel())
    count = tp + fp + tn + fn
    alert_count = tp + fp
    precision = ratio(tp, alert_count)
    recall = ratio(tp, tp + fn)
    specificity = ratio(tn, tn + fp)
    prevalence = ratio(tp + fn, count)
    return {
        "confusion_matrix": {"tn": tn, "fp": fp, "fn": fn, "tp": tp},
        "precision": precision, "recall": recall,
        "f1": ratio(2 * tp, 2 * tp + fp + fn),
        "accuracy": ratio(tp + tn, count),
        "specificity": specificity, "false_positive_rate": ratio(fp, fp + tn),
        "false_negative_rate": ratio(fn, fn + tp),
        "balanced_accuracy": (recall + specificity) / 2 if recall is not None and specificity is not None else None,
        "alert_count": alert_count, "alert_percentage": ratio(100 * alert_count, count),
        "investigation_workload": alert_count, "fraud_prevalence": prevalence,
        "lift": ratio(precision, prevalence) if precision is not None else None,
    }


def ranking_metrics(labels, scores):
    scored = np.isfinite(scores)
    truth, values = labels[scored], scores[scored]
    result = {
        "scored_count": int(scored.sum()), "excluded_unscored_count": int((~scored).sum()),
        "scored_class_counts": {"legitimate": int((truth == 0).sum()), "fraud": int((truth == 1).sum())},
        "roc_auc": None, "average_precision": None, "pr_auc_trapezoidal": None,
        "roc_curve": None, "precision_recall_curve": None,
    }
    if np.unique(truth).size < 2:
        return result
    precision, recall, thresholds = precision_recall_curve(truth, values)
    fpr, tpr, roc_thresholds = roc_curve(truth, values, drop_intermediate=False)
    result.update(
        roc_auc=float(roc_auc_score(truth, values)),
        average_precision=float(average_precision_score(truth, values)),
        pr_auc_trapezoidal=float(auc(recall, precision)),
        precision_recall_curve={"precision": precision.tolist(), "recall": recall.tolist(),
                                "thresholds": thresholds.tolist()},
        roc_curve={"false_positive_rate": fpr.tolist(), "true_positive_rate": tpr.tolist(),
                   "thresholds": [float(value) if np.isfinite(value) else None for value in roc_thresholds]},
    )
    return result
