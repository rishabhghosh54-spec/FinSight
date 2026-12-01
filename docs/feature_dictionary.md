# Behavioral feature dictionary

Every row describes one retained transaction. For its card and Unix timestamp `t`, prior history consists of retained transactions with timestamps strictly less than `t`. Train and test retain their original membership. Parquet stores unavailable values as nulls.

| Column | Parquet type | Definition and units | Availability |
| --- | --- | --- | --- |
| `source_row` | int64 | One-based CSV data record number within the split | Always |
| `trans_num` | string | Source transaction identifier, including leading zeros | Always |
| `card_id` | string | Lowercase hex HMAC-SHA256 of the source card text with a shared private key | Always |
| `trans_date_trans_time` | string | Original displayed transaction timestamp | Preserved as supplied |
| `unix_time` | int64 | Source Unix seconds used for relative event ordering and elapsed seconds | Always |
| `amount` | double | Current signed amount in source currency units | Null when missing, invalid, or non-finite |
| `prior_count` | int64 | Count of all prior transactions for the card | Zero on first observed timestamp |
| `prior_mean_amount` | double | Sum of finite prior amounts divided by their count, in source currency units | Null until one finite prior amount |
| `prior_amount_stddev` | double | Sample standard deviation √(Σ(xᵢ − μ)² / (n − 1)) over finite prior amounts, in source currency units | Null with fewer than two finite prior amounts or if the result exceeds binary64 range. Constant amounts give zero |
| `amount_to_prior_mean` | double | Current amount divided by prior mean, dimensionless | Null for missing amount or mean, zero mean, or a non-finite result |
| `prior_count_1h` | int64 | Prior transactions in `[t − 3600, t)` | Zero when window is empty |
| `prior_count_24h` | int64 | Prior transactions in `[t − 86400, t)` | Zero when window is empty |
| `seconds_since_prior` | int64 | `t` minus latest strictly prior timestamp, in seconds | Null on first observed timestamp |
| `merchant_familiar` | bool | Whether the current merchant string appeared in prior card history | Null for missing current merchant. False for a known current merchant with no previous match |
| `category_familiar` | bool | Whether the current category string appeared in prior card history | Null for missing current category. False for a known current category with no previous match |
| `cardholder_merchant_km` | double | Haversine distance between supplied cardholder and merchant positions, in km | Null if any coordinate is missing, non-finite, or out of bounds. Identical coordinates give zero |
| `new_card` | bool | `prior_count == 0` | Always. Multiple first-timestamp transactions can qualify |
| `insufficient_history` | bool | `prior_count < minimum_history`, default threshold 2 | Always. Counts all prior transactions independently of amount availability |

The Haversine calculation converts latitude and longitude to radians and computes `a = sin²(Δlat/2) + cos(lat₁) cos(lat₂) sin²(Δlon/2)`. Distance is `2 × 6371.0088 × asin(√a)`, with `a` clamped to [0, 1]. Latitude and longitude bounds are inclusive at ±90° and ±180°. The result approximates distance on a sphere using the supplied positions. These positions do not establish anyone's location at transaction time.

Moments use Welford's incremental mean and squared-deviation update, with scaling to reduce overflow risk. Double precision still limits accuracy. Missing amounts contribute to event counts, timing, and familiarity but leave spending moments unchanged. Merchant and category matching uses exact source strings. History starts at the earliest available observation, so a new card flag can also indicate incomplete observation history.

Finite negative amounts retain their sign and contribute to the historical mean and sample standard deviation. The current amount and historical mean are both signed in the ratio, and a zero mean produces null. The Sparkov profile counted zero negative amounts in both splits, with a minimum amount of 1.0 in each.

## Evaluation labels

Each split has a separate label file with `source_row` (int64), `trans_num` (string), and `is_fraud` (int8). The label is null for values other than the documented 0 and 1. Future evaluation must join features, risk scores, and labels on `trans_num` within each split. Require non-null keys, validate each join as one-to-one, and reconcile unmatched keys before computing metrics. Row positions carry no join guarantee. Labels are held in a separate staging table and never passed to the scoring iterator.

## Merchant and category analytics

A future analytics projection can read only `trans_num`, `merchant`, and `category` from each source split with the existing projected CSV reader. Keep this projection access-controlled and join only to authorized rows by `trans_num` within the split. Publish aggregate results where practical, since transaction identifiers and merchant details can be linked with other data. The current feature outputs carry the familiarity flags.

## Identifier privacy

The same private HMAC key produces the same pseudonym for identical card text across both splits and reruns. Keep the key and Parquet files private. Card histories remain linkable, and transaction IDs, timestamps, or amounts can support re-identification with auxiliary data. Pseudonymization does not guarantee anonymity. If the key changes, rebuild both splits together.
