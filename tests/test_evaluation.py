import json
import os

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from finsight.evaluation import (
    alert_decisions, classification_metrics, frozen_policy, join_labels,
    ranking_metrics, verify_split,
)
from finsight.paths import CONFIG_DIR
from scripts.evaluate_risk import evaluate_datasets
from scripts.score_risk import score_split

POLICY = CONFIG_DIR / "risk_policy.json"
COSTS = CONFIG_DIR / "evaluation_costs.json"


def test_operating_metrics_and_baselines_at_boundaries():
    truth = np.array([1, 1, 0, 0, 1, 0, 0])
    scores = np.array([30, 29, 59, 60, 80, 79, np.nan])
    amounts = np.array([200, 199.99, 300, 5, np.nan, -10, 250])
    alerts = alert_decisions(scores, amounts)
    assert [np.flatnonzero(alerts[key]).tolist() for key in alerts] == [
        [0, 2, 3, 4, 5], [3, 4, 5], [4], [0, 2, 6], [],
    ]
    result = classification_metrics(truth, alerts["score_ge_30"])
    assert result["confusion_matrix"] == {"tn": 1, "fp": 3, "fn": 1, "tp": 2}
    assert result["precision"] == pytest.approx(2 / 5)
    assert result["recall"] == pytest.approx(2 / 3)
    assert result["f1"] == pytest.approx(1 / 2)
    assert result["specificity"] == pytest.approx(1 / 4)
    assert result["lift"] == pytest.approx((2 / 5) / (3 / 7))
    baseline = classification_metrics(truth, alerts["always_legitimate"])
    assert baseline["precision"] is None
    assert baseline["recall"] == baseline["f1"] == 0


def test_ranking_excludes_unscored_and_handles_single_class():
    truth = np.array([0, 1, 0, 1])
    ranked = ranking_metrics(truth, np.array([20, 70, 60, np.nan]))
    assert ranked["roc_auc"] == ranked["average_precision"] == ranked["pr_auc_trapezoidal"] == 1
    assert ranked["excluded_unscored_count"] == 1
    assert ranked["roc_curve"]["thresholds"][0] is None
    single = ranking_metrics(np.ones(2), np.array([1, 2]))
    assert all(single[name] is None for name in ("roc_auc", "average_precision", "pr_auc_trapezoidal", "roc_curve"))
    result = classification_metrics(np.zeros(2), np.zeros(2))
    assert all(result[name] is None for name in ("precision", "recall", "f1", "balanced_accuracy"))


def change_row(path, column, values):
    table = pq.read_table(path)
    field = table.schema.field(column)
    pq.write_table(table.set_column(table.schema.get_field_index(column), field, pa.array(values, type=field.type)), path)


@pytest.fixture
def datasets(tmp_path):
    paths = {}
    for split in ("train", "test"):
        keys = [f"{split}-a", f"{split}-b"]
        features = tmp_path / f"{split}_features.parquet"
        labels = tmp_path / f"{split}_labels.parquet"
        pq.write_table(pa.Table.from_pydict({
            "trans_num": keys, "prior_count": [12, 0], "amount": [200.0, 1.0],
            "amount_to_prior_mean": [5.0, None], "prior_mean_amount": [40.0, None],
            "prior_amount_stddev": [30.0, None], "prior_count_1h": [4, None],
            "prior_count_24h": [12, None], "merchant_familiar": [False, None],
            "category_familiar": [False, None], "cardholder_merchant_km": [150.0, None],
        }), features)
        scores, _ = score_split(split, tmp_path, tmp_path, POLICY, 1)
        score_table = pq.read_table(scores)
        pq.write_table(score_table.take(pa.array([1, 0])), scores)
        pq.write_table(pa.table({"trans_num": keys[::-1], "is_fraud": [0, 1]}), labels)
        paths[split] = {"features": features, "scores": scores, "labels": labels}
    return paths


def test_pipeline_joins_by_key_and_publishes_aggregate_reports(datasets, tmp_path):
    evaluation, impact = evaluate_datasets(datasets, POLICY, COSTS, tmp_path, 1)
    for result in evaluation["splits"].values():
        assert result["classification"]["score_ge_30"]["confusion_matrix"] == {"tn": 1, "fp": 0, "fn": 0, "tp": 1}
        assert result["unscored"] == {"count": 1, "legitimate": 1, "fraud": 0}
        assert all(len(digest) == 64 for digest in result["input_sha256"].values())
    assert impact["splits"]["test"]["amount_ge_200"]["fraud_amount_capture_percentage"] == 100
    saved = json.loads((tmp_path / "evaluation_report.json").read_text(encoding="utf-8"))
    assert saved["splits"]["test"]["integrity"]["unmatched_keys"] == 0
    assert (tmp_path / "financial_impact_report.json").is_file()
    saved_impact = json.loads((tmp_path / "financial_impact_report.json").read_text(encoding="utf-8"))
    assert saved["provenance"] == saved_impact["provenance"]
    assert saved["provenance"]["splits"]["test"]["input_sha256"] == saved["splits"]["test"]["input_sha256"]
    assert "Held-out testing" in (tmp_path / "evaluation_summary.md").read_text(encoding="utf-8")


@pytest.mark.parametrize(("role", "column", "values", "error"), [
    ("features", "trans_num", ["test-a", "test-a"], "duplicate"),
    ("scores", "trans_num", ["test-b", "test-b"], "duplicate"),
    ("scores", "trans_num", ["test-b", "other"], "unmatched"),
    ("scores", "risk_score", [None, 101], "frozen replay"),
    ("labels", "trans_num", ["test-b", "test-b"], "duplicate"),
    ("labels", "trans_num", ["test-b", "other"], "unmatched"),
    ("labels", "is_fraud", [0, None], "non-null integers"),
])
def test_rejects_invalid_alignment(datasets, role, column, values, error):
    paths = datasets["test"]
    change_row(paths[role], column, values)
    policy = frozen_policy(POLICY.read_text(encoding="utf-8"))
    with pytest.raises(ValueError, match=error):
        verified = verify_split(paths["features"], paths["scores"], "test", policy, 1)
        join_labels(verified, paths["labels"], "test", 1)


def test_bad_held_out_score_metadata_rejected_before_either_label_read(datasets, tmp_path, monkeypatch):
    scores = datasets["test"]["scores"]
    table = pq.read_table(scores)
    pq.write_table(table.replace_schema_metadata({**table.schema.metadata, b"policy_sha256": b"wrong"}), scores)
    monkeypatch.setattr("scripts.evaluate_risk.join_labels", lambda *args: pytest.fail("labels accessed before verification"))
    with pytest.raises(ValueError, match="frozen policy"):
        evaluate_datasets(datasets, POLICY, COSTS, tmp_path, 1)
    assert not (tmp_path / "evaluation_report.json").exists()


def test_protects_inputs_from_report_alias(datasets, tmp_path):
    source = datasets["train"]["features"]
    os.link(source, tmp_path / "evaluation_report.json")
    original = source.read_bytes()
    with pytest.raises(ValueError, match="overwrite"):
        evaluate_datasets(datasets, POLICY, COSTS, tmp_path, 1)
    assert source.read_bytes() == original


def test_rejects_label_alias_to_score_input_before_replay(datasets, tmp_path, monkeypatch):
    alias = tmp_path / "label-alias.parquet"
    os.link(datasets["test"]["scores"], alias)
    datasets["test"]["labels"] = alias
    monkeypatch.setattr("scripts.evaluate_risk.verify_split", lambda *args: pytest.fail("input read before alias check"))
    with pytest.raises(ValueError, match="distinct files"):
        evaluate_datasets(datasets, POLICY, COSTS, tmp_path, 1)
