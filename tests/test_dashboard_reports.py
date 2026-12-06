import json
from copy import deepcopy

import pytest
from streamlit.testing.v1 import AppTest

from dashboard import reports_pages
from dashboard.common import AMBER, BLUE, TEAL, chart, compact_money
from dashboard.reports_pages import load_evaluation_reports, load_quality_reports
from finsight.evaluation import POLICY_SHA256, POLICY_VERSION
from finsight.report_provenance import EVALUATION_FORMAT, RAW_FORMAT, SPLITS


def write_reports(directory, **reports):
    for name, report in reports.items():
        (directory / f"{name}.json").write_text(json.dumps(report), encoding="utf-8")


@pytest.fixture
def quality_reports():
    lineage = {"format": RAW_FORMAT, "raw_sha256": {"train": "a" * 64, "test": "b" * 64}}
    profile = {split: {"total_transactions": 5, "duplicate_transaction_ids": 0, "quality_issues": {},
                       "earliest_timestamp": "2019-01-01", "latest_timestamp": "2019-01-01"} for split in SPLITS}
    profile["provenance"] = lineage
    profile["train_test_comparison"] = {"shared_transaction_ids": 0}
    clock = {"valid": 5, "invalid": 0, "backward_steps": 0, "equal_steps": 0}
    features = {
        "provenance": deepcopy(lineage), "canonical_clock": "unix_time", "blocker": None,
        "boundary_gap_seconds": {"unix_time": 1}, "feature_output_schema": {"amount": "double"},
        "splits": {split: {"input_rows": 5, "output_rows": 4, "rejected_rows": 1,
                           "trans_date_trans_time": clock, "unix_time": clock,
                           "available_values": {"amount": 3}, "missing_values": {"amount": 1}} for split in SPLITS},
    }
    return profile, features


@pytest.fixture
def evaluation_reports():
    policy = {"sha256": POLICY_SHA256, "version": POLICY_VERSION}
    config = {"policy_file": "a" * 64, "cost_file": "b" * 64}
    lineage = {"format": EVALUATION_FORMAT, "build_id": "a" * 32, "configuration_sha256": config, "splits": {}}
    evaluation = {"policy": policy, "configuration_sha256": config, "provenance": lineage, "splits": {},
                  "configuration": {"primary_score_threshold": 30, "secondary_score_thresholds": [],
                                    "amount_only_threshold": 200}, "limitations": ["Synthetic data."]}
    financial = {"policy": policy, "splits": {}, "units": "source currency units", "amount_policy": "Synthetic",
                 "cost_scenarios": {"reference": {}, "conservative": {}}}
    for split, letter in zip(SPLITS, ("c", "d"), strict=True):
        digests = {role: letter * 64 for role in ("features", "scores", "labels")}
        lineage["splits"][split] = {"input_sha256": digests, "rows": 5}
        ranking = dict.fromkeys(("roc_auc", "average_precision", "pr_auc_trapezoidal", "roc_curve",
                                "precision_recall_curve"))
        ranking.update(scored_count=0, excluded_unscored_count=5)
        result = {"classification": {}, "input_sha256": digests, "integrity": {"rows": 5}, "ranking": ranking}
        evaluation["splits"][split] = result
        impact = financial["splits"][split] = {}
        for method, alerts in [("score_ge_30", 2), ("amount_ge_200", 2), ("always_legitimate", 0)]:
            result["classification"][method] = {"precision": None, "recall": None, "f1": None,
                "alert_count": alerts, "confusion_matrix": {"tn": 5 - alerts, "fp": alerts, "fn": 0, "tp": 0}}
            impact[method] = {"alerts_requiring_investigation": alerts, "fraud_labeled_amount_flagged": 0,
                              "fraud_labeled_amount_missed": 0, "scenarios": {
                                  scenario: {"net_modeled_benefit_vs_no_alert": -alerts}
                                  for scenario in financial["cost_scenarios"]
                              }}
    financial["provenance"] = deepcopy(lineage)
    return evaluation, financial


def test_chart_maps_streamlit_plotly_palette_to_brand(monkeypatch):
    import plotly.graph_objects as go

    figure = go.Figure([
        go.Bar(marker_color="#000001"),
        go.Bar(marker_color="#000002"),
        go.Bar(marker_color="#000003"),
    ])
    monkeypatch.setattr("dashboard.common.st.plotly_chart", lambda *args, **kwargs: None)

    chart(figure, key="palette")

    assert [trace.marker.color for trace in figure.data] == [TEAL, BLUE, AMBER]


def test_quality_report_loader_uses_existing_report_files(tmp_path, quality_reports):
    profile, features = quality_reports
    write_reports(tmp_path, dataset_profile=profile, feature_report=features)
    assert load_quality_reports(tmp_path) == (profile, features)


def test_quality_report_loader_explains_missing_and_unreadable_reports(tmp_path):
    (tmp_path / "dataset_profile.json").write_text("{", encoding="utf-8")

    with pytest.raises(ValueError, match="cannot be read: dataset_profile.json"):
        load_quality_reports(tmp_path)

    (tmp_path / "dataset_profile.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="is missing: feature_report.json"):
        load_quality_reports(tmp_path)


@pytest.mark.parametrize("mismatch", ["raw inputs", "missing lineage", "split", "counts", "incomplete build"])
def test_quality_reports_require_matching_lineage_and_scope(tmp_path, quality_reports, mismatch):
    profile, features = quality_reports
    if mismatch == "raw inputs":
        features["provenance"]["raw_sha256"]["train"] = "c" * 64
    elif mismatch == "missing lineage":
        del features["provenance"]
    elif mismatch == "split":
        del features["splits"]["test"]
    elif mismatch == "counts":
        features["splits"]["train"]["input_rows"] = 6
    else:
        features["blocker"] = "Failed clock audit"
    write_reports(tmp_path, dataset_profile=profile, feature_report=features)
    with pytest.raises(ValueError, match="provenance|scope|row counts|completed feature build"):
        load_quality_reports(tmp_path)


@pytest.mark.parametrize("mismatch", ["build", "inputs", "missing lineage", "split", "alerts"])
def test_evaluation_reports_require_matching_build_inputs_and_scope(tmp_path, evaluation_reports, mismatch):
    evaluation, financial = evaluation_reports
    write_reports(tmp_path, evaluation_report=evaluation, financial_impact_report=financial)
    assert load_evaluation_reports(tmp_path) == (evaluation, financial)
    if mismatch == "build":
        financial["provenance"]["build_id"] = "b" * 32
    elif mismatch == "inputs":
        financial["provenance"]["splits"]["test"]["input_sha256"]["labels"] = "a" * 64
    elif mismatch == "missing lineage":
        del financial["provenance"]
    elif mismatch == "split":
        del financial["splits"]["test"]
    else:
        financial["splits"]["test"]["score_ge_30"]["alerts_requiring_investigation"] = 1
    write_reports(tmp_path, financial_impact_report=financial)
    with pytest.raises(ValueError, match="provenance|scope|operating points"):
        load_evaluation_reports(tmp_path)


@pytest.mark.parametrize("page, command", [("quality", "profile_dataset.py"), ("evaluation", "evaluate_risk.py")])
def test_mixed_reports_show_rebuild_guidance_and_no_metrics_or_downloads(
    tmp_path, monkeypatch, quality_reports, evaluation_reports, page, command,
):
    if page == "quality":
        profile, features = quality_reports
        features["provenance"]["raw_sha256"]["train"] = "c" * 64
        write_reports(tmp_path, dataset_profile=profile, feature_report=features)
    else:
        evaluation, financial = evaluation_reports
        financial["provenance"]["build_id"] = "b" * 32
        write_reports(tmp_path, evaluation_report=evaluation, financial_impact_report=financial)
    monkeypatch.setattr(reports_pages, "REPORTS", tmp_path)
    app = AppTest.from_string(f"from dashboard.reports_pages import render_{page}\nrender_{page}()").run()
    assert not app.exception and not app.metric and not app.get("download_button")
    assert command in app.error[0].value


@pytest.mark.parametrize("page, command", [("quality", "profile_dataset.py"), ("evaluation", "evaluate_risk.py")])
def test_incomplete_report_pair_with_matching_provenance_withholds_metrics_and_exports(
    tmp_path, monkeypatch, quality_reports, evaluation_reports, page, command,
):
    if page == "quality":
        profile, features = quality_reports
        del features["splits"]["test"]["missing_values"]
        write_reports(tmp_path, dataset_profile=profile, feature_report=features)
    else:
        evaluation, financial = evaluation_reports
        del financial["splits"]["train"]["score_ge_30"]["scenarios"]["reference"]
        write_reports(tmp_path, evaluation_report=evaluation, financial_impact_report=financial)
    monkeypatch.setattr(reports_pages, "REPORTS", tmp_path)
    app = AppTest.from_string(f"from dashboard.reports_pages import render_{page}\nrender_{page}()").run()
    assert not app.exception and not app.metric and not app.get("download_button")
    assert command in app.error[0].value


def test_evaluation_export_records_selected_scope_method_and_scenario(tmp_path, monkeypatch, evaluation_reports):
    evaluation, financial = evaluation_reports
    write_reports(tmp_path, evaluation_report=evaluation, financial_impact_report=financial)
    monkeypatch.setattr(reports_pages, "REPORTS", tmp_path)
    exports = []
    monkeypatch.setattr(reports_pages, "json_download", lambda payload, *_: exports.append(payload))
    app = AppTest.from_string("from dashboard.reports_pages import render_evaluation\nrender_evaluation()",
                              default_timeout=15).run()
    app.selectbox(key="evaluation_scope").set_value("train").run()
    next(widget for widget in app.selectbox if widget.label == "Operating point or baseline").set_value("always_legitimate")
    next(widget for widget in app.selectbox if widget.label == "Financial scenario").set_value("conservative").run()
    assert not app.exception and not app.error
    export = exports[-1]
    assert (export["scope"], export["method"], export["selected_scenario"]) == (
        "Training", "always_legitimate", "conservative",
    )
    assert export["classification"] == evaluation["splits"]["train"]["classification"]["always_legitimate"]
    assert export["financial"] == financial["splits"]["train"]["always_legitimate"]


@pytest.mark.parametrize(("amount", "expected"), [
    (None, "Unavailable"),
    (825.5, "$825.50"),
    (12_345, "$12.3K"),
    (1_234_567, "$1.2M"),
    (-2_000, "-$2.0K"),
])
def test_compact_money_keeps_missing_values_explicit(amount, expected):
    assert compact_money(amount) == expected
