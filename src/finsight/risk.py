"""Deterministic, label-free scoring from an explicit behavioral risk policy."""

import hashlib
import json
import math
import operator
import sys
from dataclasses import dataclass
from types import MappingProxyType
from typing import Mapping

SIGNALS = {
    "R01": ("amount_to_prior_mean", "spending"),
    "R02": ("spending_z_score", "spending"),
    "R03": ("prior_count_1h", "velocity"),
    "R04": ("prior_count_24h", "velocity"),
    "R05": ("merchant_familiar", "familiarity"),
    "R06": ("category_familiar", "familiarity"),
    "R07": ("cardholder_merchant_km", "geography"),
}
GROUPS = ("spending", "velocity", "familiarity", "geography")
BOOLEAN_FEATURES = {"merchant_familiar", "category_familiar"}
COMPARISONS = {
    "gt": operator.gt, "gte": operator.ge, "lt": operator.lt, "lte": operator.le,
    "eq": operator.eq,
}


@dataclass(frozen=True)
class Rule:
    id: str
    description: str
    feature: str
    operator: str
    threshold: int | float | bool
    points: int
    min_prior_count: int
    enabled: bool

    @property
    def group(self) -> str:
        return SIGNALS[self.id][1]


@dataclass(frozen=True)
class Policy:
    version: str
    fingerprint: str
    medium_at: int
    high_at: int
    critical_at: int
    group_caps: Mapping[str, int]
    rules: tuple[Rule, ...]

    @property
    def columns(self) -> tuple[str, ...]:
        columns = {"trans_num", "prior_count"}
        for rule in self.rules:
            if not rule.enabled:
                continue
            if rule.id == "R02":
                columns.update(("amount", "prior_mean_amount", "prior_amount_stddev"))
            else:
                columns.add(rule.feature)
                if rule.id == "R01":
                    columns.add("prior_mean_amount")
        return ("trans_num", *sorted(columns - {"trans_num"}))

    def band(self, score: int) -> str:
        if score >= self.critical_at:
            return "critical"
        if score >= self.high_at:
            return "high"
        if score >= self.medium_at:
            return "medium"
        return "low"


def finite_number(value):
    return type(value) in (int, float) and abs(value) <= sys.float_info.max and math.isfinite(value)


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Policy contains a duplicate JSON key.")
        result[key] = value
    return result


def load_policy(source: str) -> Policy:
    """Parse and validate all configuration before any feature rows are scored."""
    config = json.loads(source, object_pairs_hook=unique_object)
    if not isinstance(config, dict) or config.keys() != {"version", "bands", "group_caps", "rules"}:
        raise ValueError("Policy requires version, bands, group_caps and rules.")
    version, bands, caps, rules = (config[key] for key in ("version", "bands", "group_caps", "rules"))
    if not isinstance(version, str) or not version.strip():
        raise ValueError("Policy version must be a nonempty string.")
    if not isinstance(bands, dict) or bands.keys() != {"medium_at", "high_at", "critical_at"}:
        raise ValueError("Bands require medium_at, high_at and critical_at.")
    medium, high, critical = (bands[key] for key in ("medium_at", "high_at", "critical_at"))
    if any(type(value) is not int for value in (medium, high, critical)) or not 0 < medium < high < critical <= 100:
        raise ValueError("Band boundaries must be increasing integers in 1–100.")
    if (not isinstance(caps, dict) or caps.keys() != set(GROUPS)
            or any(type(cap) is not int or cap <= 0 for cap in caps.values()) or sum(caps.values()) != 100):
        raise ValueError("The four group caps must be positive integers that sum to 100.")
    if not isinstance(rules, list) or len(rules) != len(SIGNALS):
        raise ValueError("Policy requires exactly the seven rules R01–R07.")
    parsed = []
    identifiers = set()
    for index, spec in enumerate(rules, start=1):
        if not isinstance(spec, dict) or spec.keys() != Rule.__dataclass_fields__.keys():
            raise ValueError(f"Rule {index} has missing or unknown fields.")
        rule = Rule(**spec)
        if not isinstance(rule.id, str) or rule.id not in SIGNALS or rule.id in identifiers:
            raise ValueError(f"Rule {index} requires a unique ID from R01–R07.")
        if not isinstance(rule.description, str) or not rule.description.strip():
            raise ValueError(f"Rule {index} requires a description.")
        if rule.feature != SIGNALS[rule.id][0] or not isinstance(rule.operator, str):
            raise ValueError(f"Rule {index} requires its assigned feature and a comparison operator.")
        if rule.feature in BOOLEAN_FEATURES:
            valid = rule.operator == "eq" and type(rule.threshold) is bool
        else:
            valid = rule.operator in COMPARISONS and finite_number(rule.threshold)
        if not valid:
            raise ValueError(f"Rule {index} has an unsupported feature, operator or threshold.")
        if type(rule.points) is not int or not 1 <= rule.points <= 100:
            raise ValueError(f"Rule {index} points must be an integer in 1–100.")
        if type(rule.min_prior_count) is not int or rule.min_prior_count < 0:
            raise ValueError(f"Rule {index} requires a nonnegative integer history gate.")
        if rule.enabled and rule.group == "familiarity" and rule.min_prior_count < 1:
            raise ValueError(f"Rule {index} requires prior history before assessing familiarity.")
        if type(rule.enabled) is not bool:
            raise ValueError(f"Rule {index} enabled must be a JSON boolean.")
        identifiers.add(rule.id)
        parsed.append(rule)
    encoded = json.dumps(config, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return Policy(version, hashlib.sha256(encoded).hexdigest(), medium, high, critical,
                  MappingProxyType(caps), tuple(sorted(parsed, key=lambda rule: rule.id)))


def rule_value(rule: Rule, features: Mapping):
    if rule.id == "R02":
        amount, mean, deviation = (features.get(name) for name in (
            "amount", "prior_mean_amount", "prior_amount_stddev",
        ))
        if not all(finite_number(value) for value in (amount, mean, deviation)):
            return None, "missing_or_non_finite"
        if deviation <= 0:
            return None, "nonpositive_standard_deviation"
        value = (amount - mean) / deviation
    else:
        value = features.get(rule.feature)
        if rule.id == "R01":
            mean = features.get("prior_mean_amount")
            if not finite_number(mean):
                return None, "missing_or_non_finite"
            if mean <= 0:
                return None, "nonpositive_historical_mean"
    if rule.feature in BOOLEAN_FEATURES:
        return (value, None) if type(value) is bool else (None, "missing_or_invalid_boolean")
    return (value, None) if finite_number(value) else (None, "missing_or_non_finite")


def score_transaction(policy: Policy, features: Mapping) -> dict:
    """Return score, band and the outcome of every configured rule."""
    prior = features["prior_count"]
    if type(prior) is not int or prior < 0:
        raise ValueError("prior_count must be a nonnegative integer.")
    outcomes = []
    requested_total = 0
    remaining = dict(policy.group_caps)
    evaluated = 0
    for rule in policy.rules:
        value = reason = None
        requested = 0
        if not rule.enabled:
            status = "disabled"
        elif prior < rule.min_prior_count:
            status, reason = "insufficient_data", "insufficient_history"
        else:
            value, reason = rule_value(rule, features)
            if reason:
                status = "insufficient_data"
            elif COMPARISONS[rule.operator](value, rule.threshold):
                requested = rule.points
                status = "triggered"
            else:
                status = "not_triggered"
            evaluated += reason is None
        group = rule.group
        applied = min(requested, remaining[group])
        remaining[group] -= applied
        requested_total += requested
        outcomes.append({
            "rule_id": rule.id, "group": group, "status": status, "reason": reason,
            "requested_points": requested, "applied_points": applied,
            "observed_value": json.dumps(value) if value is not None else None,
        })
    score = 100 - sum(remaining.values()) if evaluated else None
    return {
        "risk_score": score, "risk_band": policy.band(score) if score is not None else None,
        "uncapped_points": requested_total, "evaluated_rule_count": evaluated, "rule_results": outcomes,
    }
