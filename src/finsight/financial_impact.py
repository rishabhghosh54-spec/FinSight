"""Measure flagged amounts and model hypothetical incremental costs."""

import json
from dataclasses import dataclass

import numpy as np

from .evaluation import ratio
from .risk import finite_number, unique_object


@dataclass(frozen=True)
class CostScenario:
    investigation_cost_per_alert: float
    additional_false_positive_cost: float
    fraud_loss_fraction: float
    flagged_recovery_fraction: float


def load_cost_scenarios(text):
    """Validate named scenario inputs before any labels are loaded."""
    raw = json.loads(text, object_pairs_hook=unique_object)
    if not isinstance(raw, dict) or not raw:
        raise ValueError("Cost configuration must contain named scenarios.")
    scenarios = {}
    for name, spec in raw.items():
        if not name.strip() or not isinstance(spec, dict) or spec.keys() != CostScenario.__dataclass_fields__.keys():
            raise ValueError("Each cost scenario requires a name and all four assumptions.")
        if any(not finite_number(value) or value < 0 for value in spec.values()):
            raise ValueError("Cost assumptions must be finite nonnegative numbers.")
        if spec["fraud_loss_fraction"] > 1 or spec["flagged_recovery_fraction"] > 1:
            raise ValueError("Financial model fractions must be within [0, 1].")
        scenarios[name] = CostScenario(**spec)
    return scenarios


def financial_impact(labels, amounts, alerts, scenarios):
    """Aggregate amounts in source units; model costs with no outcome claims."""
    fraud = labels == 1
    finite = np.isfinite(amounts)
    eligible = finite & (amounts >= 0)
    flagged_fraud = float(amounts[eligible & fraud & alerts].sum(dtype=np.float64))
    missed_fraud = float(amounts[eligible & fraud & ~alerts].sum(dtype=np.float64))
    total = flagged_fraud + missed_fraud
    alert_count = int(alerts.sum())
    tp = int((fraud & alerts).sum())
    fp = alert_count - tp
    result = {
        "total_fraud_labeled_amount": total,
        "fraud_labeled_amount_flagged": flagged_fraud,
        "fraud_labeled_amount_missed": missed_fraud,
        "fraud_amount_capture_percentage": ratio(100 * flagged_fraud, total),
        "legitimate_amount_flagged": float(amounts[eligible & ~fraud & alerts].sum(dtype=np.float64)),
        "alerts_requiring_investigation": alert_count,
        "alerts_per_detected_fraud": ratio(alert_count, tp),
        "amounts_excluded": {
            "negative": int((finite & (amounts < 0)).sum()),
            "missing_or_non_finite": int((~finite).sum()),
            "fraud_rows": int((fraud & ~eligible).sum()),
            "alerted_rows": int((alerts & ~eligible).sum()),
        },
        "scenarios": {},
    }
    for name, scenario in scenarios.items():
        reference_loss = total * scenario.fraud_loss_fraction
        recovery = flagged_fraud * scenario.fraud_loss_fraction * scenario.flagged_recovery_fraction
        missed_loss = missed_fraud * scenario.fraud_loss_fraction
        flagged_residual = flagged_fraud * scenario.fraud_loss_fraction * (1 - scenario.flagged_recovery_fraction)
        investigation_cost = alert_count * scenario.investigation_cost_per_alert
        false_positive_cost = fp * scenario.additional_false_positive_cost
        result["scenarios"][name] = {
            "no_alert_modeled_fraud_loss": reference_loss,
            "modeled_recovery_or_prevention": recovery,
            "modeled_missed_fraud_loss": missed_loss,
            "modeled_flagged_residual_loss": flagged_residual,
            "investigation_cost": investigation_cost,
            "additional_false_positive_cost": false_positive_cost,
            "total_modeled_cost": missed_loss + flagged_residual + investigation_cost + false_positive_cost,
            "net_modeled_benefit_vs_no_alert": recovery - investigation_cost - false_positive_cost,
        }
    return result
