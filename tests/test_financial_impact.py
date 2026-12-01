import numpy as np
import pytest

from finsight.financial_impact import CostScenario, financial_impact, load_cost_scenarios


def test_amount_capture_and_modeled_cost_reconcile():
    truth = np.array([1, 1, 0, 1, 0])
    amounts = np.array([100, 300, 20, -5, np.nan])
    alerts = np.array([True, False, True, True, False])
    result = financial_impact(truth, amounts, alerts, {"example": CostScenario(3, 2, 0.8, 0.5)})
    assert result["total_fraud_labeled_amount"] == 400
    assert result["fraud_labeled_amount_flagged"] == 100
    assert result["fraud_labeled_amount_missed"] == 300
    assert result["fraud_amount_capture_percentage"] == 25
    assert result["legitimate_amount_flagged"] == 20
    assert result["alerts_requiring_investigation"] == 3
    assert result["alerts_per_detected_fraud"] == 1.5
    assert result["amounts_excluded"] == {"negative": 1, "missing_or_non_finite": 1, "fraud_rows": 1, "alerted_rows": 1}
    scenario = result["scenarios"]["example"]
    assert scenario["modeled_recovery_or_prevention"] == 40
    assert scenario["modeled_missed_fraud_loss"] == 240
    assert scenario["modeled_flagged_residual_loss"] == 40
    assert scenario["investigation_cost"] == 9
    assert scenario["additional_false_positive_cost"] == 2
    assert scenario["total_modeled_cost"] == 291
    assert scenario["net_modeled_benefit_vs_no_alert"] == 320 - 291


def test_zero_fraud_amount_and_invalid_cost_fraction():
    result = financial_impact(np.array([0]), np.array([20.0]), np.array([True]), {})
    assert result["fraud_amount_capture_percentage"] is result["alerts_per_detected_fraud"] is None
    with pytest.raises(ValueError, match="fractions"):
        load_cost_scenarios(
            '{"test":{"investigation_cost_per_alert":1,"additional_false_positive_cost":0,'
            '"fraud_loss_fraction":1.1,"flagged_recovery_fraction":0.5}}'
        )
