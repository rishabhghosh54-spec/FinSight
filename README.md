# FinSight V1.0

**Explainable financial transaction risk intelligence and human-supervised investigations.**

[Live demo](https://finsight-rishabh.streamlit.app/) · [Release v1.0.0](https://github.com/rishabhghosh54-spec/FinSight/releases/tag/v1.0.0) · [Three-minute demo](docs/demo_walkthrough.md) · [Deployment status](docs/deployment.md)

Python · Streamlit · Plotly · pandas · SQLite · pytest

![Executive Overview showing verified full-data metrics](docs/images/overview-desktop.png)

Seven pages connect transaction screening, behavioral explanations, card analytics, case management, data quality and retrospective evaluation.

| Verified full-data snapshot | Combined |
| --- | ---: |
| Transactions | 1,852,394 |
| Card pseudonyms | 999 |
| Alerts at score ≥30 | 30,478 |
| Signed transaction volume | 129,785,332.01 source currency units |
| Signed flagged exposure | 23,632,724.27 source currency units |

Flagged exposure is not confirmed loss or recovered money. Sparkov is simulated; live-payment performance is unverified.

The final local V1.0 run reported **126 tests passed**, with **92.50% statement coverage for finsight** and **50.28% for dashboard**. All seven pages were visually inspected at desktop and mobile widths; this was not an exhaustive browser interaction or accessibility audit.

<details>
<summary>Actual mobile dashboard preview (390 × 844)</summary>

![Executive Overview mobile layout](docs/images/overview-mobile.png)

</details>

**[Open the public read-only demo](https://finsight-rishabh.streamlit.app/).** It uses the full verified Sparkov-derived snapshot. Case writes are disabled publicly; the complete investigation workflow runs locally. First startup after a rebuild may take several minutes to download and verify the 813 MB bundle. See [deployment details](docs/deployment.md).

FinSight is a financial transaction risk intelligence portfolio project. It ingests, validates, and profiles simulated Sparkov transactions and builds chronological card behavior features. The profiler checks file order, chronological split boundaries, and shared transaction IDs. The feature build preserves the original train and test memberships and writes separate feature and ground-truth files.

## Dataset source and limits

Use Kartik Shenoy’s Credit Card Transactions Fraud Detection Dataset, generated with Brandon Harris’s Sparkov simulator. Its fraud labels, prevalence, and transaction patterns reflect the simulator. The dataset can exercise ingestion and evaluation workflows, but its results cannot establish performance on live payment traffic. [Kaggle dataset](https://www.kaggle.com/datasets/kartik2112/fraud-detection) · [Sparkov generator](https://github.com/namebrandon/Sparkov_Data_Generation)

## Run locally

From the repository root in Command Prompt, create the Python 3.12 Conda environment once, or activate the existing `finsight` environment. Install the pinned development dependencies with pip:

```cmd
conda create --name finsight python=3.12
conda activate finsight
python -m pip install -r requirements.txt
```

The feature build uses SQLite from Python's standard library and PyArrow with Zstandard compression.

The feature pipeline uses pandas for CSV ingestion and PyArrow for Parquet output. NumPy supports validation and profiling. All three are pinned in `requirements.txt`, along with pytest and pytest-cov for verification. The verified environment also has psutil 7.2.2, an optional and intentionally unpinned dependency for reporting peak working set. The report stores null for this metric when psutil or the operating-system counter is unavailable.

```cmd
conda activate finsight
python --version
python scripts/smoke_test.py
python -m pytest -v -p no:cacheprovider
python -m pip check
python scripts/profile_dataset.py
git status --short --untracked-files=all
git check-ignore -v data/raw/fraudTrain.csv data/raw/fraudTest.csv
```

Download and extract the two CSVs from the Kaggle dataset linked above. Place them at `data/raw/fraudTrain.csv` and `data/raw/fraudTest.csv` before running the profiler. The smoke test and pytest suite can run without those files. To use different paths, a smaller batch size, or a different output directory, supply these options.

```cmd
python scripts/profile_dataset.py --train data/raw/fraudTrain.csv --test data/raw/fraudTest.csv --chunk-size 50000 --output-dir reports
```

## How profiling works

1. A streaming CSV check catches malformed quoting and incorrect record widths. Pandas then reads the file in batches of 100,000 rows by default. Reading fields as text preserves leading zeros and long identifiers. FinSight excludes the leading exported index from the profile.
2. Validation counts blank fields separately from invalid values. It checks the Sparkov schema, amounts, transaction timestamps and Unix seconds, customer and merchant coordinates, and fraud labels. Malformed files and incompatible schemas stop the run. Field-level issues are counted without changing records.
3. A temporary SQLite database stores distinct identifiers, merchants, and categories on disk. When an ID is already present in the same split, the profiler counts the later occurrence as a duplicate. SQLite joins give exact cross-split counts for transaction IDs and card identifiers. The combined card total subtracts the intersection from the sum of the two split totals. Card identifiers are not a customer count.
4. The profiler writes aggregate results to `reports/dataset_profile.json` and `reports/dataset_quality_report.md`. The JSON records SHA-256 fingerprints of the exact training and testing CSV files. The feature report records the same split-specific fingerprints so Data Quality Centre can reconcile provenance and row counts. FinSight prepares both profile outputs before replacing each file individually. Git ignores the default raw-data paths and the two generated report filenames.

Fraud percentage uses rows labeled `0` or `1` as the denominator. Amount statistics use finite values, including negatives, at binary64 precision. The mean is independent of batch size. Chronological checks use timezone-naive `trans_date_trans_time` values and compare consecutive valid timestamps in file order. The split check compares the maximum valid training timestamp with the minimum valid testing timestamp. Unix seconds are checked separately for integer format and range.

The structural check reads each CSV before pandas parses it, and the temporary database needs disk space proportional to the number of distinct values. Chronological results cover parseable timestamps. An unavailable metric appears as `null` in JSON.

## Verified local results

The full foundation run profiled 1,296,675 training records and 555,719 test records. Across both files there were 999 distinct card identifiers, with 908 shared, 75 training-only, and 16 testing-only. There were 9,651 fraud-labeled transactions among 1,852,394 valid labels (0.52100147%). Both splits had zero missing fields and zero invalid values for the foundation checks. With the feature engine included, all 41 tests passed and statement coverage was 96% for the `finsight` package. Dependency verification reported no broken requirements.

The training file has one backward step at data row 100,533 (CSV line 100,534). The displayed timestamp moves from 2019-02-28 23:59:40 to 2019-02-28 00:02:34, while `unix_time` advances 174 seconds across the 2012 leap-day boundary. The evidence is consistent with a calendar conversion issue, and the precise upstream transformation is unverified. The training and testing files have 21,852 and 10,959 adjacent equal-timestamp pairs, respectively. The chronological split is separated by 48 seconds and shares zero transaction IDs.

## Event clock

The feature build uses `unix_time` for ordering and durations. All 1,852,394 rows had parseable displayed timestamps and valid Unix seconds. The Unix clock had zero backward steps. Both clocks had 21,852 adjacent ties in training and 10,959 in testing. The test minimum exceeds the training maximum by 48 seconds under both clocks.

For offset comparisons, subtract Unix seconds from the displayed timestamp expressed as seconds on a timezone-naive epoch scale. All rows had a nonzero offset. Adjacent intervals agreed except for two training steps with differences of −86,400 and +86,400 seconds. At the known reversal, the displayed clock goes backward 86,226 seconds while Unix advances 174 seconds across the decoded leap-day boundary. The full distribution is below.

| Displayed minus Unix seconds | Train rows | Test rows |
| --- | ---: | ---: |
| 220,838,400 | 924,311 | 0 |
| 220,924,800 | 372,364 | 555,719 |

Sparkov's generator constructs a sampled date and time, then calls `datetime.timestamp()`. Its calendar sampling distinguishes leap years. The code establishes how upstream Sparkov emits timestamps. The Kaggle transformation and intended mapping from the decoded 2012–2013 dates to the displayed 2019–2020 dates remain unverified. The feature build preserves both clocks and derives no calendar features from Unix seconds. [Sparkov generator implementation](https://github.com/namebrandon/Sparkov_Data_Generation/blob/master/profile_weights.py)

The clock acceptance rule is a heuristic supported by this Sparkov audit. It requires complete Unix seconds that never move backward in source order, a nonnegative train/test gap, and displayed-clock agreement for a strict majority of adjacent intervals in each multi-row split. A singleton split requires agreement on the boundary gap. These checks corroborate the observed ordering but leave chronology unverified for arbitrary datasets.

## Build behavioral features

Generate a local private key once and reuse it to reproduce the card pseudonyms. This uses the verified Python 3.12.16 Conda environment with PyArrow 26.0.1. Keep the key in ignored local storage.

```cmd
if not exist .cache mkdir .cache
if not exist .cache\finsight-card.key python -c "import secrets; from pathlib import Path; Path('.cache/finsight-card.key').write_text(secrets.token_hex(32), encoding='ascii')"
set /p FINSIGHT_CARD_KEY=<.cache\finsight-card.key
python scripts/build_features.py
set "FINSIGHT_CARD_KEY="
```

Defaults are the two Sparkov files in `data/raw`, 100,000 rows per batch, and two prior transactions for the history threshold. Use `--train`, `--test`, `--chunk-size`, `--minimum-history`, `--output-dir`, and `--report-dir` to override them. The default feature and label Parquet files go to `data/processed` and the aggregate JSON report goes to `reports/feature_report.json`. Git ignores both locations. Run one build at a time for a given destination.

1. Read the required CSV columns in chunks after checking CSV structure. Audit both clocks across the complete files. Stage pseudonymized events and evaluation labels in separate SQLite tables. Duplicate transaction IDs or malformed CSVs stop the build. Missing transaction or card identifiers are reported as exclusions. Invalid or backward Unix timestamps, an overlapping canonical split, or inadequate displayed-clock corroboration stop feature generation and produce an audit.
2. Read the events in order by Unix timestamp, split, and source row. For a group of transactions at the same timestamp, score all events before adding them to history. Indexing and temporary staging use local disk. Per-card state holds incremental spending moments, two rolling timestamp queues, and merchant and category sets.
3. Write separate compressed Parquet files for features and evaluation labels. Reconcile input, output, and excluded row counts. The report records file sizes, missing and available values, cold-start counts, clock findings, runtime, and peak working set where the OS exposes it. A failed clock audit publishes only its report. Successful files are replaced individually after generation.

Each rolling window uses `[t − window, t)`, keeping the lower edge and excluding all events at the scoring timestamp. The first observed card timestamp has zero prior transactions and null unavailable amounts or elapsed-time baselines. The [feature dictionary](docs/feature_dictionary.md) specifies definitions, units, null behavior, and privacy limitations.

The testing pass simulates online scoring. It begins with strictly earlier training transactions and updates from previously observed test transaction attributes as time advances. This assumes those attributes are available before subsequent scoring. Test labels are written independently for final evaluation, and neither split's labels enter the scoring state. This evaluates a mixed stream of previously seen and first-observed cards. An unseen-card evaluation would use a different cohort.

Staging and indexing take up to O(N log N) time and O(N) disk for N transactions. Feature replay takes O(N) expected time with hash lookups and amortized queue operations. Its memory scales with batch size, the largest timestamp tie, the number of cards, distinct card–merchant and card–category pairs, and retained rolling-window timestamps. Binary64 spending statistics are approximate. The data is simulated, observed histories begin at the dataset boundary, and Haversine distance measures separation between supplied coordinates.

### Full local feature build

The 100,000-row batch build finished in 213.45 seconds. Windows reported a peak process working set of 373,944,320 bytes, measured before publication. The temporary SQLite database reached 629,444,608 bytes at the end of processing. No records were excluded.

| Measure | Train | Test |
| --- | ---: | ---: |
| Feature rows | 1,296,675 | 555,719 |
| Evaluation label rows | 1,296,675 | 555,719 |
| New-card rows | 983 | 16 |
| Insufficient-history rows | 1,966 | 32 |
| Null prior means, ratios, and elapsed times, per column | 983 | 16 |
| Null prior sample standard deviations | 1,966 | 32 |
| Feature file bytes | 98,076,598 | 41,936,724 |
| Evaluation label file bytes | 27,168,469 | 11,649,300 |

All other feature columns and all evaluation labels were populated on this run. Independent verification checked row counts, schemas, ordering, label alignment, strictly earlier history counts, both rolling windows, elapsed times, and cold-start flags across all 1,852,394 rows. Nine source-based reference cases also checked spending, familiarity, and distance. Every feature and label value matched a second full build with 50,000-row batches. The local aggregate report contains the full schema, per-column availability, and both clocks' validity and boundaries.

## Configurable behavioral risk scoring

Run from the repository root with the FinSight environment active and the feature Parquet files already present.

```cmd
python scripts\score_risk.py --split train
python scripts\score_risk.py --split test
python scripts\score_risk.py --split both
```

The CLI projects only transaction IDs, prior counts, and policy-selected behavioral features. Each scored split produces a Parquet file under `data/processed`. Use `--policy`, `--features-dir`, `--output-dir`, `--report-dir`, or `--batch-size` to override defaults. The `both` invocation also publishes `reports/risk_scoring_report.json` with the policy, per-split rule and band counts, cap activations, runtime, and file sizes.

The illustrative policy evaluates seven behavioral signals and caps correlated contributions by group. The four bands begin at 0, 30, 60, and 80. Rows with no available enabled rule have null scores and bands. Each explanation includes the requested and applied points, and the applied points reconcile to the score. The [risk policy documentation](docs/risk_policy.md) gives the complete configuration, allocation order, and evaluation restrictions.

The scorer rejects missing or duplicate transaction IDs and publishes only after row reconciliation. Future evaluation must use validated one-to-one `trans_num` joins within each split. Runtime grows with transaction count times rule count. The reader processes batches, with an additional set of transaction IDs for split-wide uniqueness checks.

## Evaluate the frozen policy

```cmd
python scripts\evaluate_risk.py
```

The evaluator verifies both score files against the frozen `illustrative-v2` policy before opening either label file. It replays every score, band, and explanation and uses validated one-to-one `trans_num` joins within each split. The primary operating point is score ≥30, with secondary points of ≥60 and ≥80. Baselines always predict legitimate or alert when the transaction amount is at least 200 source currency units. The amount threshold is illustrative.

By default, inputs come from `data/processed`. Use `--input-dir` or individual options such as `--test-scores` to override their locations. `--output-dir` defaults to `reports`. The command writes `evaluation_report.json`, `financial_impact_report.json`, and `evaluation_summary.md`. These aggregate artifacts contain classification and ranking results, input hashes, and hypothetical financial scenarios. The [evaluation methodology](docs/evaluation_methodology.md) defines metrics, cost assumptions, and holdout restrictions.

The full evaluation reconciled 1,296,675 training rows and 555,719 held-out testing rows. Every row had a score and a matched binary label. The run took 92.81 seconds before report publication and measured a Windows peak process working set of 859,299,840 bytes. All 79 tests passed, including all 64 prior regression tests, with 95% statement coverage across the package.

| Split and method | Precision | Recall | F1 | Alerts | Fraud amount capture |
| --- | ---: | ---: | ---: | ---: | ---: |
| Training, FinSight ≥30 | 15.51% | 47.18% | 0.2335 | 22,826 | 73.89% |
| Training, amount ≥200 | 9.21% | 75.99% | 0.1643 | 61,930 | 98.86% |
| Held-out testing, FinSight ≥30 | 12.49% | 44.57% | 0.1952 | 7,652 | 73.34% |
| Held-out testing, amount ≥200 | 6.35% | 75.10% | 0.1172 | 25,353 | 98.66% |

The amount-only baseline captured more fraud transactions and a larger share of fraud-labeled amount in both splits. FinSight at ≥30 produced fewer alerts and higher precision and F1. On held-out testing, it missed 1,189 of 2,145 fraud transactions. At ≥60 it detected 4 fraud transactions across 18 alerts, and ≥80 produced zero alerts. Held-out ROC-AUC was 0.7839, average precision was 0.0768, and trapezoidal PR-AUC was 0.0815.

At ≥30, the held-out policy flagged 831,181.52 source currency units in fraudulent transactions. The predeclared reference scenario estimated 296,124.61 source units of modeled net benefit relative to no alerts. This estimate depends on the assumed cost and recovery rates. Sparkov is simulated, and the evaluation establishes neither realized losses prevented nor performance on real banking transactions.

## Local analytics and investigations

```cmd
python scripts\build_analytics_db.py
```

The backend verifies feature and score SHA-256 hashes against the existing evaluation report and builds a read-only SQLite analytics snapshot for bounded transaction searches, rule explanations, and card-level analytics. Operational screening uses scores and transaction attributes. The existing evaluation and financial impact reports provide retrospective aggregate metrics through a separate accessor.

Investigation cases use a separate SQLite file. Creation, assignment, notes, dispositions, and status changes append persistent audit events in the same transaction as the case update. See the [analytics database](docs/analytics_database.md) and [investigation workflow](docs/investigation_workflow.md) documentation for query and privacy details. This backend powers the local dashboard described below.

The verified local build loaded 1,852,394 transactions and 999 distinct card pseudonyms into a 2,129,776,640-byte snapshot in 637.90 seconds. The median warm high-risk page query took 0.460 ms. Triggered-rule and whole-database aggregate queries were slower, as recorded in the analytics documentation. All 86 tests passed with 92% package statement coverage. Case workflow verification used synthetic fixtures.

Publish the Executive Overview from the existing snapshot with `python scripts\build_overview.py`. Dashboard callers can use `finsight.overview.load_overview` for combined or per-split KPIs and displayed-month trends. The reader rejects stale summaries after a snapshot refresh. Detailed searches retain their indexed, paginated SQL interfaces.

The verified overview read dropped from 65.00 seconds for the isolated SQL diagnostic to 1.42 ms median for the precomputed summary. Generation and independent reconciliation took 175.65 seconds for a 16,780-byte artifact. The snapshot was reused. All 88 tests passed with 92% package statement coverage.

The backend verification at that stage covered all three published overview scopes and aggregate reports under local FinSight Python 3.12.16. Analytics refresh rejects SQLite sidecars, and case stores guard existing audit IDs against replacement. The current full-suite result is recorded in the verification section below.

## Run the dashboard

FinSight V1.0 includes seven local pages: Executive Overview, Transaction Explorer, Risk Monitor, Investigation Centre, Customer Analytics, Data Quality Centre, and Risk Engine Evaluation. The dashboard reads the generated analytics snapshot and reports; it does not fetch or include transaction datasets. Build the local artifacts using the pipeline commands above before launching. The app expects:

- `data/processed/analytics.sqlite` and `data/processed/analytics.overview.json`
- `reports/dataset_profile.json`, `reports/feature_report.json`, `reports/evaluation_report.json`, and `reports/financial_impact_report.json`

Run from the repository root with the `finsight` environment active:

```cmd
python -m streamlit run dashboard/app.py
```

Open `http://127.0.0.1:8501`. The Executive Overview reads the verified precomputed summary. Transaction Explorer and Risk Monitor provide bounded searches, filters, paginated tables, and exports. Customer Analytics presents pseudonymous card summaries and timelines. Investigation Centre reads `data/processed/cases.sqlite` through read-only connections. A submitted action opens a write connection and installs the append-only audit guard if an older case store needs it. Stale forms are rejected. Repeating an existing assignment or disposition leaves the case and audit history unchanged. Set `FINSIGHT_CASE_DATABASE` to use a separate local case store.

Data Quality Centre requires a profile and a completed feature report for the same training and testing CSVs. If either report predates provenance or the reports disagree, rerun `python scripts/profile_dataset.py` and the [feature build](#build-behavioral-features) on the same inputs. When refreshing reports for an existing snapshot, build features into a separate directory and confirm the feature and label files match the SHA-256 values in the existing evaluation report before reusing its score files. Risk Engine Evaluation requires the two reports produced by one `python scripts/evaluate_risk.py` invocation. To refresh legacy evaluation reports, run the evaluator against the matching feature, score, and label files. After generating a fresh analytics snapshot, rerun `python scripts/build_overview.py` before opening the dashboard. The dashboard withholds metrics and downloads until each report pair passes its checks.

Use Transaction Explorer or the Risk Monitor queue to inspect a transaction and open its card analytics or investigation form. Transaction CSV exports cover the displayed page and retain full transaction IDs. Overview and evaluation exports include the selected aggregate scope. Amounts are shown in source currency units. Flagged exposure reports the signed amount on policy alerts. The Risk Engine Evaluation page shows retrospective performance and hypothetical financial scenarios based on simulated labels; these do not establish live-payment performance or realized losses. The app is a local portfolio demonstration, not a production payment-screening service.

## Current verification

Run the complete backend and dashboard regression suite with:

```cmd
python -m pytest -v -p no:cacheprovider --cov=finsight --cov=dashboard --cov-report=term-missing
python -m coverage report --include="src/finsight/*"
python -m coverage report --include="dashboard/*"
```

The suite includes backend and dashboard regressions. Coverage output lists files in `src/finsight/` and `dashboard/` separately. On Windows, supply `--basetemp` with a fresh writable temporary directory if pytest cannot access its default location. Raw and processed datasets, generated reports, local SQLite stores, credentials, caches, and the two local review dumps stay outside the release source.

## Repository layout

| Path | Purpose |
| --- | --- |
| `src/finsight/` | Shared paths, CSV ingestion, validation, profiling, preprocessing, and feature state |
| `scripts/`, `tests/` | Smoke test, profiling and feature build commands, and pytest checks |
| `data/raw/`, `data/processed/` | Local source and derived datasets |
| `notebooks/` | Local exploration |
| `dashboard/` | Seven-page Streamlit application and shared presentation |
| `config/`, `docs/`, `reports/` | Configuration, documentation, and local report outputs |
