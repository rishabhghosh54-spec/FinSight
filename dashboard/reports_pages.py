"""Data integrity checks and isolated retrospective policy evaluation."""

import json
import re
from pathlib import Path

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

from finsight.customer_analytics import retrospective_report
from finsight.report_provenance import EVALUATION_FORMAT, RAW_FORMAT, SPLITS, has_digests

from dashboard.common import (
    BLUE, REPORTS, SCOPES, TEAL, chart, compact_money, csv_download, heading, json_download, number, scope_picker,
    summary_metrics,
)

QUALITY_CHECKS = {
    "chronological_order_violation": "Displayed clock reversals",
    "duplicate_transaction_id": "Duplicate transaction IDs",
    "invalid_amount": "Invalid amounts",
    "negative_amount": "Negative amounts",
    "invalid_lat": "Invalid customer latitudes",
    "invalid_long": "Invalid customer longitudes",
    "invalid_merch_lat": "Invalid merchant latitudes",
    "invalid_merch_long": "Invalid merchant longitudes",
    "invalid_transaction_timestamp": "Invalid displayed timestamps",
    "invalid_unix_time": "Invalid Unix timestamps",
}
QUALITY_REBUILD = "Rerun profile_dataset.py and build_features.py on the same train/test CSV pair."
EVALUATION_REBUILD = "Rerun evaluate_risk.py to regenerate both reports from one evaluation build."


def load_quality_reports(directory):
    reports = {}
    for filename in ("dataset_profile.json", "feature_report.json"):
        path = Path(directory) / filename
        try:
            reports[filename] = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise ValueError(f"Required report is missing: {filename}.") from exc
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"Required report cannot be read: {filename}.") from exc
        if not isinstance(reports[filename], dict):
            raise ValueError(f"Required report has an invalid format: {filename}.")
    profile, features = reports["dataset_profile.json"], reports["feature_report.json"]
    lineage = profile.get("provenance")
    if (
        not isinstance(lineage, dict) or lineage.get("format") != RAW_FORMAT
        or not has_digests(lineage.get("raw_sha256"), SPLITS) or lineage != features.get("provenance")
    ):
        raise ValueError("The data quality reports have missing or mismatched raw CSV provenance.")
    if features.get("canonical_clock") != "unix_time" or features.get("blocker") is not None:
        raise ValueError("The feature report does not describe a completed feature build.")
    try:
        if set(features["splits"]) != set(SPLITS):
            raise ValueError("Data quality report split scopes do not match.")
        for split in SPLITS:
            build = features["splits"][split]
            profiled = profile[split]["total_transactions"]
            ingested, output, rejected = (build[key] for key in ("input_rows", "output_rows", "rejected_rows"))
            if (
                any(type(count) is not int or count < 0 for count in (profiled, ingested, output, rejected))
                or profiled != ingested or ingested != output + rejected
            ):
                raise ValueError(f"Data quality report row counts do not reconcile for {split}.")
    except (KeyError, TypeError) as exc:
        raise ValueError("The data quality reports are missing required split or row counts.") from exc
    return profile, features


def load_evaluation_reports(directory):
    evaluation = retrospective_report(directory, "evaluation")
    financial = retrospective_report(directory, "financial")
    lineage = evaluation.get("provenance")
    if (
        not isinstance(lineage, dict) or lineage.get("format") != EVALUATION_FORMAT
        or not isinstance(lineage.get("build_id"), str) or not re.fullmatch(r"[0-9a-f]{32}", lineage["build_id"])
        or lineage != financial.get("provenance")
    ):
        raise ValueError("The evaluation and financial reports have missing or mismatched build provenance.")
    config = lineage.get("configuration_sha256")
    if not has_digests(config, ("policy_file", "cost_file")) or config != evaluation.get("configuration_sha256"):
        raise ValueError("The evaluation report configuration fingerprints do not match its provenance.")
    try:
        if any(set(report["splits"]) != set(SPLITS) for report in (lineage, evaluation, financial)):
            raise ValueError("The evaluation and financial report split scopes do not match.")
        for split in SPLITS:
            result, impact, source = (report["splits"][split] for report in (evaluation, financial, lineage))
            digests = source["input_sha256"]
            if not has_digests(digests, ("features", "scores", "labels")) or digests != result["input_sha256"]:
                raise ValueError(f"The evaluation input fingerprints do not match for {split}.")
            rows = source["rows"]
            if type(rows) is not int or rows < 0 or rows != result["integrity"]["rows"]:
                raise ValueError(f"The evaluation report row counts do not match for {split}.")
            methods = result["classification"]
            if methods.keys() != impact.keys() or any(
                metrics["alert_count"] != impact[method]["alerts_requiring_investigation"]
                for method, metrics in methods.items()
            ):
                raise ValueError(f"The evaluation and financial report operating points do not reconcile for {split}.")
    except (AttributeError, KeyError, TypeError) as exc:
        raise ValueError("The evaluation or financial report is missing required split or operating point data.") from exc
    return evaluation, financial


def require_fields(section, *fields):
    if not isinstance(section, dict) or not set(fields).issubset(section):
        raise ValueError(f"Missing required report fields ({', '.join(fields)}).")


def check_quality_contents(profile, features):
    require_fields(profile.get("train_test_comparison"), "shared_transaction_ids")
    require_fields(features.get("boundary_gap_seconds"), "unix_time")
    schema = features.get("feature_output_schema")
    if not isinstance(schema, dict) or not schema:
        raise ValueError("Missing feature output schema.")
    for split in SPLITS:
        raw, build = profile[split], features["splits"][split]
        require_fields(raw, "duplicate_transaction_ids", "earliest_timestamp", "latest_timestamp", "quality_issues")
        require_fields(raw["quality_issues"])
        for clock in ("trans_date_trans_time", "unix_time"):
            require_fields(build.get(clock), "valid", "invalid", "backward_steps", "equal_steps")
        for field in ("available_values", "missing_values"):
            require_fields(build.get(field), *schema)
            if any(type(build[field][name]) is not int or build[field][name] < 0 for name in schema):
                raise ValueError(f"Invalid feature availability counts for {split}.")


def evaluation_methods(configuration):
    require_fields(configuration, "primary_score_threshold", "secondary_score_thresholds", "amount_only_threshold")
    secondary = configuration["secondary_score_thresholds"]
    if not isinstance(secondary, list):
        raise ValueError("Invalid secondary score thresholds.")
    methods = {
        f"score_ge_{value}": f"FinSight score ≥{value}"
        for value in [configuration["primary_score_threshold"], *secondary]
    }
    amount = configuration["amount_only_threshold"]
    methods[f"amount_ge_{amount}"] = f"Amount ≥{amount}"
    methods["always_legitimate"] = "Always legitimate"
    return methods


def check_evaluation_contents(evaluation, financial, methods):
    require_fields(evaluation, "limitations")
    require_fields(financial, "amount_policy", "units", "cost_scenarios")
    scenarios = financial["cost_scenarios"]
    require_fields(scenarios, "reference")
    for assumptions in scenarios.values():
        require_fields(assumptions)
    for split in SPLITS:
        result, impact = evaluation["splits"][split], financial["splits"][split]
        if result["classification"].keys() != methods.keys():
            raise ValueError(f"The configured operating points do not match the results for {split}.")
        ranking = result.get("ranking")
        require_fields(ranking, "roc_auc", "average_precision", "pr_auc_trapezoidal", "roc_curve",
                       "precision_recall_curve", "scored_count", "excluded_unscored_count")
        for key, axes in [("roc_curve", ("false_positive_rate", "true_positive_rate")),
                          ("precision_recall_curve", ("recall", "precision"))]:
            if ranking[key] is not None:
                require_fields(ranking[key], *axes)
        for method, metrics in result["classification"].items():
            require_fields(metrics, "precision", "recall", "f1", "confusion_matrix")
            require_fields(metrics["confusion_matrix"], "tn", "fp", "fn", "tp")
            amount = impact[method]
            require_fields(amount, "fraud_labeled_amount_flagged", "fraud_labeled_amount_missed", "scenarios")
            require_fields(amount["scenarios"], *scenarios)
            for scenario in scenarios:
                require_fields(amount["scenarios"][scenario], "net_modeled_benefit_vs_no_alert")


def render_quality():
    heading("Data Quality Centre", "Review source checks, clock integrity, and feature availability.")
    try:
        profile, features = load_quality_reports(REPORTS)
        check_quality_contents(profile, features)
    except ValueError as exc:
        st.error(f"Data Quality Centre unavailable. {exc} {QUALITY_REBUILD}")
        return
    scope = scope_picker("quality_scope", combined=False, index=1)
    raw = profile[scope]
    build = features["splits"][scope]
    summary_metrics([
        ("Profiled transactions", number(raw["total_transactions"])),
        ("Duplicate IDs", number(raw["duplicate_transaction_ids"])),
        ("Feature rows", number(build["output_rows"])),
        ("Excluded feature rows", number(build["rejected_rows"])),
    ])
    left, right = st.columns(2)
    with left, st.container(border=True):
        st.subheader("Source validation")
        checks = pd.DataFrame([{"Check": title, "Issue count": number(raw["quality_issues"].get(field))}
                               for field, title in QUALITY_CHECKS.items()])
        st.dataframe(checks, hide_index=True)
        csv_download(checks, "quality-source-checks.csv", "Export source checks (CSV)")
        st.caption(f"Displayed coverage · {raw['earliest_timestamp']} through {raw['latest_timestamp']}.")
    with right, st.container(border=True):
        st.subheader("Clock reconciliation")
        clocks = pd.DataFrame([
            {"Clock": label, "Valid": build[field]["valid"], "Invalid": build[field]["invalid"],
             "Backward steps": build[field]["backward_steps"], "Adjacent ties": build[field]["equal_steps"]}
            for field, label in [("trans_date_trans_time", "Displayed"), ("unix_time", "Unix seconds")]
        ])
        st.dataframe(clocks, hide_index=True)
        comparison = profile["train_test_comparison"]
        st.write(f"Train–test gap · {features['boundary_gap_seconds']['unix_time']} seconds on the canonical event clock.")
        st.write(f"Shared transaction IDs across splits · {number(comparison['shared_transaction_ids'])}")
        st.caption("Displayed timestamps drive calendar filters. Canonical Unix seconds order behavioral history.")
    with st.container(border=True):
        st.subheader("Feature availability")
        availability = pd.DataFrame([
            {"Feature": field, "Available": build["available_values"][field], "Missing": build["missing_values"][field]}
            for field in features["feature_output_schema"]
        ])
        affected = availability.loc[availability["Missing"] > 0].sort_values("Missing")
        if not affected.empty:
            chart(px.bar(affected, x="Missing", y="Feature", orientation="h"),
                  key="quality_availability", height=250)
        st.dataframe(availability, hide_index=True)
        csv_download(availability, "quality-feature-availability.csv", "Export feature availability (CSV)")
        st.caption("Prior-history features can be unavailable at the start of an observed card history.")


def percentage(value):
    return "Unavailable" if value is None else f"{value:.2%}"


def render_evaluation():
    heading("Risk Engine Evaluation", "Retrospective performance against simulated Sparkov ground truth.")
    try:
        evaluation, financial = load_evaluation_reports(REPORTS)
        methods = evaluation_methods(evaluation.get("configuration"))
        check_evaluation_contents(evaluation, financial, methods)
    except (OSError, ValueError) as exc:
        detail = f"Required report is missing or unreadable: {Path(exc.filename).name}." if (
            isinstance(exc, OSError) and exc.filename
        ) else str(exc)
        st.error(f"Risk Engine Evaluation unavailable. {detail} {EVALUATION_REBUILD}")
        return
    st.caption(f"Frozen policy · {evaluation['policy']['version']} · Primary score cutoff ≥"
               f"{evaluation['configuration']['primary_score_threshold']}")
    st.info("The simulator provides the ground truth. Performance on live payment traffic remains unverified.")
    scope_column, method_column, scenario_column = st.columns(3)
    with scope_column:
        scope = scope_picker("evaluation_scope", combined=False)
    results = evaluation["splits"][scope]
    impact = financial["splits"][scope]
    method = method_column.selectbox("Operating point or baseline", list(methods), format_func=methods.__getitem__)
    scenarios = financial["cost_scenarios"]
    scenario = scenario_column.selectbox("Financial scenario", list(scenarios),
                                        index=list(scenarios).index("reference"), format_func=str.title)
    selected = results["classification"][method]
    matrix = selected["confusion_matrix"]
    summary_metrics([
        ("Precision", percentage(selected["precision"])),
        ("Recall", percentage(selected["recall"])),
        ("F1", number(selected["f1"], 4)),
        ("Alerts", number(selected["alert_count"])),
    ])
    confusion, comparisons = st.columns([1, 2])
    with confusion, st.container(border=True):
        st.subheader("Confusion matrix")
        chart(go.Figure(go.Heatmap(
            z=[[matrix["tn"], matrix["fp"]], [matrix["fn"], matrix["tp"]]],
            x=["No alert", "Alert"], y=["Legitimate", "Fraud"], texttemplate="%{z:,}",
            colorscale=[[0, "#1a2b43"], [1, "#238a87"]], showscale=False,
        )).update_yaxes(title="Simulated label", autorange="reversed"), key="evaluation_confusion", height=250)
    with comparisons, st.container(border=True):
        st.subheader("Operating point comparison")
        comparison = pd.DataFrame([
            {"Method": methods[key], "Precision": values["precision"], "Recall": values["recall"],
             "F1": values["f1"], "Alerts": values["alert_count"], "True positives": values["confusion_matrix"]["tp"],
             "False negatives": values["confusion_matrix"]["fn"]}
            for key, values in results["classification"].items()
        ])
        st.dataframe(comparison, hide_index=True, column_config={
            "Precision": st.column_config.NumberColumn(format="percent"),
            "Recall": st.column_config.NumberColumn(format="percent"),
            "F1": st.column_config.NumberColumn(format="%.4f"),
        })
        csv_download(comparison, "evaluation-operating-points.csv", "Export operating points (CSV)")

    st.subheader("FinSight score ranking")
    ranking = results["ranking"]
    summary_metrics([
        ("ROC-AUC", number(ranking["roc_auc"], 4)),
        ("Average precision", number(ranking["average_precision"], 4)),
        ("Trapezoidal PR-AUC", number(ranking["pr_auc_trapezoidal"], 4)),
    ])
    roc, precision_recall = st.columns(2)
    with roc, st.container(border=True):
        st.subheader("ROC curve")
        evaluation_curve(ranking["roc_curve"], "false_positive_rate", "true_positive_rate", "roc", TEAL)
    with precision_recall, st.container(border=True):
        st.subheader("Precision–recall curve")
        evaluation_curve(ranking["precision_recall_curve"], "recall", "precision", "pr", BLUE)
    st.caption(f"Scored rows · {number(ranking['scored_count'])} · Unscored rows excluded from ranking · "
               f"{number(ranking['excluded_unscored_count'])}")

    st.subheader("Financial scenario")
    amount = impact[method]
    model = amount["scenarios"][scenario]
    summary_metrics([
        ("Fraud-labeled amount flagged", compact_money(amount["fraud_labeled_amount_flagged"])),
        ("Fraud-labeled amount missed", compact_money(amount["fraud_labeled_amount_missed"])),
        ("Modeled net benefit vs no alerts", compact_money(model["net_modeled_benefit_vs_no_alert"])),
    ])
    st.caption("Amounts are in source currency units. Modeled benefit is hypothetical and depends on the assumptions below.")
    with st.expander(f"{scenario.title()} scenario assumptions and modeled costs"):
        st.dataframe(pd.DataFrame([scenarios[scenario]]), hide_index=True)
        st.dataframe(pd.DataFrame([model]), hide_index=True)
        st.caption(financial["amount_policy"])
    json_download({
        "scope": SCOPES[scope], "policy": evaluation["policy"], "method": method, "selected_scenario": scenario,
        "provenance": evaluation["provenance"],
        "classification": selected, "ranking": ranking, "financial": amount,
        "units": financial["units"], "scenario_assumptions": scenarios, "limitations": evaluation["limitations"],
    }, "risk-engine-evaluation.json", "Export selected aggregate evaluation (JSON)")


def evaluation_curve(data, x, y, key, color):
    if not data or not data[x]:
        st.info("This curve is unavailable for the selected split.")
        return
    figure = go.Figure(go.Scatter(x=data[x], y=data[y], mode="lines", line=dict(color=color, width=2.5)))
    figure.update_xaxes(title=x.replace("_", " ").capitalize(), range=[0, 1])
    figure.update_yaxes(title=y.replace("_", " ").capitalize(), range=[0, 1])
    chart(figure, key=f"evaluation_{key}", height=270)
