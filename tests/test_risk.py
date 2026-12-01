import json
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from finsight.paths import CONFIG_DIR
from finsight.risk import load_policy, score_transaction
from scripts.score_risk import score_split


def policy_text():
    return (CONFIG_DIR / "risk_policy.json").read_text(encoding="utf-8")


def features(**changes):
    values = dict(prior_count=12, amount=100.0, prior_mean_amount=20.0, prior_amount_stddev=20.0,
                  amount_to_prior_mean=5.0, prior_count_1h=4,
                  prior_count_24h=12, merchant_familiar=False, category_familiar=False,
                  cardholder_merchant_km=150.0)
    return values | changes


def test_default_boundaries_and_explanation():
    policy = load_policy(policy_text())
    result = score_transaction(policy, features())
    assert (result["risk_score"], result["risk_band"], result["evaluated_rule_count"]) == (100, "critical", 7)
    assert [rule["rule_id"] for rule in result["rule_results"]] == [f"R{i:02d}" for i in range(1, 8)]
    assert [rule["requested_points"] for rule in result["rule_results"]] == [25, 20, 20, 15, 10, 10, 15]
    assert [rule["applied_points"] for rule in result["rule_results"]] == [25, 10, 20, 10, 10, 10, 15]
    assert sum(rule["applied_points"] for rule in result["rule_results"]) == result["risk_score"]
    assert all(rule["status"] == "triggered" for rule in result["rule_results"])
    result = score_transaction(policy, features(
        prior_count=1, amount_to_prior_mean=float("inf"), prior_count_24h=4,
        cardholder_merchant_km=None,
    ))
    assert (result["risk_score"], result["risk_band"]) == (20, "low")
    assert [rule["status"] for rule in result["rule_results"]] == [
        "insufficient_data", "insufficient_data", "triggered", "not_triggered",
        "insufficient_data", "insufficient_data", "insufficient_data",
    ]
    result = score_transaction(policy, features(prior_count=0, prior_count_1h=0, prior_count_24h=0))
    assert (result["risk_score"], result["risk_band"]) == (15, "low")


def test_cap_and_unscored_distinct_from_zero():
    config = json.loads(policy_text())
    for rule in config["rules"][2:]:
        rule["enabled"] = False
    policy = load_policy(json.dumps(config))
    result = score_transaction(policy, features())
    assert (result["risk_score"], result["uncapped_points"]) == (35, 45)
    result = score_transaction(policy, features(prior_count=0))
    assert result["risk_score"] is result["risk_band"] is None
    result = score_transaction(policy, features(amount=10.0, amount_to_prior_mean=0.5))
    assert (result["risk_score"], result["risk_band"]) == (0, "low")


@pytest.mark.parametrize(("score", "band"), [
    (0, "low"), (29, "low"), (30, "medium"), (59, "medium"), (60, "high"),
    (79, "high"), (80, "critical"), (100, "critical"),
])
def test_all_band_boundaries(score, band):
    assert load_policy(policy_text()).band(score) == band


def test_signed_amounts_and_unavailable_spending_baselines():
    policy = load_policy(policy_text())
    negative = score_transaction(policy, features(amount=-100.0, prior_mean_amount=-20.0))
    assert negative["rule_results"][0]["reason"] == "nonpositive_historical_mean"
    assert negative["rule_results"][1]["status"] == "not_triggered"
    missing = score_transaction(policy, features(prior_amount_stddev=0, amount_to_prior_mean=float("nan")))
    assert missing["rule_results"][0]["reason"] == "missing_or_non_finite"
    assert missing["rule_results"][1]["reason"] == "nonpositive_standard_deviation"
    unavailable = score_transaction(policy, {"prior_count": 5})
    assert unavailable["risk_score"] is unavailable["risk_band"] is None
    assert all(rule["status"] == "insufficient_data" for rule in unavailable["rule_results"])


def test_all_disabled_and_order_deterministic():
    config = json.loads(policy_text())
    row = features()
    expected = score_transaction(load_policy(policy_text()), row)
    config["rules"].reverse()
    assert score_transaction(load_policy(json.dumps(config)), row) == expected
    for rule in config["rules"]:
        rule["enabled"] = False
    result = score_transaction(load_policy(json.dumps(config)), {"prior_count": 0})
    assert result["risk_score"] is result["risk_band"] is None
    assert all(rule["status"] == "disabled" and rule["applied_points"] == 0 for rule in result["rule_results"])


@pytest.mark.parametrize("change", [
    {"feature": "is_fraud"}, {"operator": "eval"}, {"points": True},
    {"threshold": float("nan")}, {"min_prior_count": -1}, {"id": "R03"}, {"enabled": 1},
])
def test_policy_rejects_invalid_rules(change):
    config = json.loads(policy_text())
    config["rules"][0].update(change)
    with pytest.raises(ValueError):
        load_policy(json.dumps(config))


def test_policy_fingerprint_ignores_formatting():
    assert load_policy(policy_text()).fingerprint == load_policy(json.dumps(json.loads(policy_text()))).fingerprint
    with pytest.raises(ValueError, match="duplicate JSON key"):
        load_policy('{"version": "one", "version": "two"}')


def test_policy_rejects_inconsistent_caps():
    config = json.loads(policy_text())
    config["group_caps"]["spending"] += 1
    with pytest.raises(ValueError, match="sum to 100"):
        load_policy(json.dumps(config))


def test_policy_rejects_familiarity_without_prior_history():
    config = json.loads(policy_text())
    config["rules"][4]["min_prior_count"] = 0
    with pytest.raises(ValueError, match="prior history"):
        load_policy(json.dumps(config))


def test_parquet_scoring_labels_untouched_and_duplicate_rollback(tmp_path):
    source = tmp_path / "test_features.parquet"
    records = [
        {"trans_num": "002", **features()},
        {"trans_num": "001", **features(prior_count=0, prior_count_1h=0, prior_count_24h=0)},
    ]
    pq.write_table(pa.Table.from_pylist(records), source)
    # A label read would fail. Feature scoring only needs the projected feature file.
    (tmp_path / "test_labels.parquet").write_bytes(b"not parquet")
    path = CONFIG_DIR / "risk_policy.json"
    first, counts = score_split("test", tmp_path, tmp_path, path, 1)
    records[0]["is_fraud"] = 1
    records[1]["is_fraud"] = 0
    pq.write_table(pa.Table.from_pylist(records), source)
    second, _ = score_split("test", tmp_path, tmp_path / "second", path, 10)
    result = pq.read_table(first)
    assert counts["risk_band_counts"] == {"critical": 1, "high": 0, "medium": 0, "low": 1}
    assert counts["group_cap_activation_counts"] == {"spending": 1, "velocity": 1, "familiarity": 0, "geography": 0}
    assert json.loads(json.dumps(counts)) == counts
    assert result.equals(pq.read_table(second), check_metadata=True)
    assert result["trans_num"].to_pylist() == ["002", "001"]
    assert result.schema.metadata[b"split"] == b"test"
    original = first.read_bytes()
    pq.write_table(pa.Table.from_pylist([records[0], records[0]]), source)
    with pytest.raises(ValueError, match="duplicate transaction IDs"):
        score_split("test", tmp_path, tmp_path, path, 1)
    assert first.read_bytes() == original
