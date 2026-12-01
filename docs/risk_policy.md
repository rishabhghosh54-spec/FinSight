# FinSight behavioral risk policy

The score is a heuristic risk index for transaction triage. The default thresholds are illustrative and uncalibrated. The index carries no fraud probability and provides no proof of fraud.

## Default configuration

All seven rules are enabled in `illustrative-v2`. History gates use the strictly prior retained transaction count for the same card. These gates are separate from feature availability.

| Rule | Signal and required features | Default comparison | Prior count required | Points | Group |
| --- | --- | --- | ---: | ---: | --- |
| R01 | Amount-to-prior-mean ratio and a positive `prior_mean_amount` | `amount_to_prior_mean >= 5` | 5 | 25 | Spending |
| R02 | Upper-tail spending z-score using `amount`, `prior_mean_amount`, and `prior_amount_stddev` | `(amount - prior_mean_amount) / prior_amount_stddev >= 3` | 5 | 20 | Spending |
| R03 | Strictly prior one-hour count | `prior_count_1h >= 4` | 0 | 20 | Velocity |
| R04 | Strictly prior 24-hour count | `prior_count_24h >= 12` | 0 | 15 | Velocity |
| R05 | Merchant familiarity for an established card | `merchant_familiar == false` | 5 | 10 | Familiarity |
| R06 | Category familiarity for an established card | `category_familiar == false` | 5 | 10 | Familiarity |
| R07 | Distance between supplied cardholder and merchant coordinates | `cardholder_merchant_km >= 150` | 0 | 15 | Geography |

The existing numeric thresholds were retained. R02 uses an illustrative three-standard-deviation upper-tail threshold. Numeric rules accept `gt`, `gte`, `lt`, `lte`, or `eq`. Boolean rules accept `eq` with a boolean threshold. The JSON policy validates exactly one rule for each fixed signal. It supports configurable rule settings, band boundaries, and positive integer group caps that sum to 100.

## Score calculation

The group caps are **35 spending**, **30 velocity**, **20 familiarity**, and **15 geography**. The score is the sum across groups of the smaller of the cap and the group's requested total. An all-trigger transaction reaches 100 with the default configuration. Custom weights or disabled rules can lower the attainable maximum.

Allocate contributions in ascending rule ID order. Each triggered rule requests its configured points and receives the lesser of its request and the remaining cap for its group. With all seven triggered, R01 and R02 apply 25 and 10, and R03 and R04 apply 20 and 10. Every scored row's applied contributions sum exactly to its score. The cap activation metric counts rows where a cap reduced a contribution.

| Band | Score |
| --- | --- |
| Low | 0–29 |
| Medium | 30–59 |
| High | 60–79 |
| Critical | 80–100 |
| Unscored | Null score and band |

## Missing data and explanations

`triggered` and `not_triggered` indicate that the rule was evaluated. `disabled` takes precedence over feature and history checks. `insufficient_data` records a reason, including insufficient history, unavailable or non-finite numeric input, or invalid boolean input. R01 requires a strictly positive historical mean. R02 requires a strictly positive sample standard deviation and a finite result. Signed amounts keep their sign. R01 avoids treating division by a negative baseline as elevated spending, and the default R02 comparison measures movement above the signed baseline.

Unavailable and disabled rules request and apply zero points. Their weights are never redistributed. If every rule is unavailable or disabled, the score and band remain null. Cold start adds zero points on its own. Enabled familiarity rules must require at least one prior transaction. With the default policy, early familiarity and spending rules are unavailable, prior-window counts can be evaluated, and elevated coordinate separation can contribute when distance is available. Coordinate separation is a geographic signal based on supplied positions.

Each row includes `trans_num`, `risk_score`, `risk_band`, `uncapped_points`, `evaluated_rule_count`, and seven `rule_results`. Each result includes the rule ID, group, status, optional reason, requested points, applied points, and observed value as JSON text when evaluated. `uncapped_points` sums requests before group caps.

## Provenance and evaluation

Parquet metadata embeds the split, policy version, original policy JSON, and SHA-256 fingerprint of compact JSON with sorted object keys. Fingerprints ignore formatting and object key order and retain JSON array order. Explanations always follow ascending rule ID.

The default `illustrative-v2` fingerprint is `221d1c85f28464ce12b5b7ff123abe17d88c97331e94c0ab79620d75bfb4d64d`.

Scoring reads only feature Parquet and policy configuration. Keep fraud labels separate during policy development and scoring, and reserve them for evaluation. The prior test-band counts were excluded from policy choices. Future evaluation must join features, scores, and labels by `trans_num` within each split, validate one-to-one joins, and reconcile unmatched keys before computing metrics.

The [policy JSON](../config/risk_policy.json) is the source of truth for the current configuration.
