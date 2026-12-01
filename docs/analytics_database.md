# FinSight local analytics database

Build the snapshot from the existing derived inputs in the verified FinSight environment.

```cmd
python scripts\build_analytics_db.py
```

The default destination is `data/processed/analytics.sqlite`. The command accepts `--database`, `--case-database`, `--input-dir`, `--evaluation-report`, `--policy`, `--train-raw`, `--test-raw`, and `--batch-size`. Use `--skip-merchant-projection` when source merchant and category display fields are unavailable. The corresponding filters then have no values to match.

## Schema and provenance

| Table | Key and relationship | Contents |
| --- | --- | --- |
| `transactions` | Unique `trans_num` | Split, pseudonymous card ID, both source clocks, signed amount, behavioral features, risk score and band, merchant and category, and ordered rule outcomes |
| `triggered_rules` | Composite primary key `(rule_id, trans_num)` with a transaction foreign key | Sparse index of triggered rules, including those whose applied points were reduced by caps |
| `provenance` | Unique metadata key | Frozen policy JSON, version, fingerprint, and the four feature and score SHA-256 hashes |

Each score file must match the recorded evaluation SHA-256, split, and frozen policy metadata. Feature hashes must also match. Each split loads through a one-to-one transaction-key join independent of Parquet row ordering. The transaction primary key also rejects cross-split duplicates. The builder verifies score bands and reconciles ordered requested and applied points against rule weights and group caps. A compact JSON array stores all outcomes in policy order. The sparse table keeps triggered-rule filtering independent of JSON scans.

The merchant and category projection selects only the transaction key and those two fields for the snapshot and validates its keys against the features. SHA-256 establishes that feature and score bytes match the recorded evaluation manifest, which is a trusted local input. The optional raw projection has key-level validation and falls outside that manifest. Operational tables carry no fraud labels, raw card numbers, cardholder names, addresses, dates of birth, or HMAC key. Pseudonyms, transaction IDs, timing, and merchant values remain linkable and belong in local, access-controlled storage.

The builder writes a staged SQLite file with parameterized batch inserts, foreign keys, and explicit batch transactions. It builds indexes, analyzes query statistics, reconciles counts, and runs SQLite's quick integrity check before replacing the prior snapshot. Protected directories, source aliases, and existing databases with a foreign application ID are rejected. The separate case store keeps its own path and application ID. Readers open the analytics file read-only. Close active analytics connections before refreshing the file on Windows.

The builder and overview reader reject snapshots with `-wal`, `-journal`, or `-shm` sidecars. The builder checks before staging and again immediately before publication. On rejection, close connections and let SQLite finish recovery on the original snapshot, then retry. The builder leaves the original snapshot and sidecars intact. Active writers and concurrent refreshes are unsupported.

## Queries and metric separation

- `search_transactions` supports displayed calendar dates as a half-open range, split, score bounds, band, merchant, category, triggered rule, and card. It returns at most 500 rows per call, with an offset for the next page. Sorting uses an allowlist and stable transaction-key ties. The transaction key and indexes on canonical event time, displayed time, split, card, band, score, merchant, and category support common filters.
- `transaction_details` combines frozen rule metadata with actual observed values, availability, reasons, and applied points. `card_context` uses canonical Unix seconds for strictly prior history and labels same-time or later records as retrospective. The original displayed clock supplies the UI-facing date filter. Decoded Unix dates and case timestamps have different meanings.
- `card_summary` calculates signed spending, amount availability, span and observed frequency, historical velocity features, cold-start statistics, top merchant/category distributions, risk-band distribution, and alerts. Frequency divides transaction intervals by the observed span in days and is null for a zero span. Card counts refer to pseudonymous cards. `card_timeline` and the high-risk list return bounded pages.
- `finsight.overview.load_overview` serves the Executive Overview and frequently used operational KPIs. It defaults to the combined scope and accepts `scope="train"` and `scope="test"`. These are screening signals. `retrospective_report` reads the existing evaluation, financial impact, and data quality aggregates separately for the planned dashboard. Evaluation remains a retrospective use of simulated labels.

Offset pagination can become slower at deep offsets. Rare combinations of filters or amount sorting can require SQLite to sort or scan. Card aggregates describe the selected retrospective window and never feed the frozen scorer.

## Publish and use the overview

```cmd
python scripts\build_overview.py
```

This command derives `data/processed/analytics.overview.json` from the published SQLite snapshot. It leaves the snapshot and separate case store read-only during aggregation. Re-run the command after any successful analytics refresh. The detailed search, explanation, card timeline, and case functions keep their existing interfaces. The original `operational_overview(db)` remains available for diagnostics and performs database scans.

The artifact contains counts, distinct card counts, signed total and average amounts, risk bands, rule activation and availability, and alerts at score ≥30. Combined distinct cards are counted across the union of both splits. Monthly trends use the supplied displayed calendar timestamps. The existing reversal and decoded Unix calendar limitations still apply. Amount averages use available amounts as their denominator. Unscored transactions stay in the total and do not trigger alerts. Rule availability is counted from stored evaluated outcomes.

The generator streams the snapshot, then reconciles counts and monetary totals by split and month, risk bands, distinct cards, and rule statuses against independent SQLite queries. Amounts use binary64 sums and are compared within a documented numeric tolerance in code. The reader checks small SQLite provenance metadata and file identity before returning a precomputed scope. Snapshot replacement, write journals, and provenance mismatches invalidate the artifact. This is a local freshness check rather than protection against someone with write access to both artifacts.

The artifact records SHA-256 hashes of the currently supplied raw CSV files. The existing snapshot predates raw hash recording, so current hashes cannot establish what bytes were used during its original merchant projection or earlier evaluation. Future analytics builds record raw hashes from the same open streams used for merchant and category projection. The evaluator's recorded feature and score hashes remain separate.

The isolated diagnostic overview took **65.00 seconds** end to end after the component timings. Risk-band grouping alone took **59.20 seconds** and used the split index plus a temporary grouping B-tree. The totals query took **3.55 seconds** and scanned transactions with a temporary distinct-card B-tree. The rule activation scan took **0.08 seconds**. The old read path did not parse explanations.

Generating and validating the new summary took **175.65 seconds** before publication. The artifact is **16,780 bytes**. The first read after publication took **1.84 ms**. Nine subsequent combined-scope reads had a **1.42 ms median** and a **2.70 ms maximum**, including provenance validation and excluding interpreter startup. The published SQLite file stayed at **2,129,776,640 bytes**. The full test suite passed **88 tests** with **92%** package and overview-module statement coverage.

## Verified full build

SQLite 3.54.1 on the local Windows workstation loaded 1,852,394 transactions across 999 distinct card pseudonyms. The train and test counts were 1,296,675 and 555,719. The published snapshot occupied 2,129,776,640 bytes and took 637.90 seconds to build and verify before benchmarking. The full suite passed 86 tests, including 79 existing cases, with 92% statement coverage for `src/finsight`.

| Query | Warm median latency |
| --- | ---: |
| Transaction ID with all explanations | 0.392 ms |
| Most recent 50 high-band transactions | 0.460 ms |
| Most recent 50 transactions triggering R02 | 505.724 ms |
| Prior and retrospective card context | 0.340 ms |
| Retrospective card summary | 267.416 ms |

Each query used one connection, one warm-up, and nine measured calls. The first whole-database overview took 76.14 seconds during this run, with separate validation work overlapping. This scan is a significant latency limit for dashboard integration. Results are workstation measurements and vary with filesystem caching, query mix, and card history size.

## Local artifact accessibility

The local Windows FinSight Python 3.12.16 environment opened the published snapshot with application ID `0x46494e41`, schema version `1`, and the frozen `illustrative-v2` fingerprint. It read the overview for all three scopes, the amount column of one training feature row group, and the evaluation, financial impact, and data quality aggregate reports. No Windows permission changes were needed.

| Scope | Transactions | Distinct cards | Alerts at ≥30 | First read | Median of next ten |
| --- | ---: | ---: | ---: | ---: | ---: |
| Train | 1,296,675 | 983 | 22,826 | 3.420 ms | 3.567 ms |
| Test | 555,719 | 924 | 7,652 | 4.323 ms | 3.645 ms |
| Combined | 1,852,394 | 999 | 30,478 | 2.989 ms | 4.048 ms |

Both published artifact SHA-256 hashes matched before and after these checks. The full regression suite passed 94 tests with 92% package statement coverage.
