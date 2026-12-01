# FinSight V1.0

FinSight is a financial transaction risk intelligence portfolio project. The current implementation ingests, validates, and profiles the Sparkov dataset, which contains simulated financial transactions. Training and testing files are processed separately in their original order. The profiler checks the chronological split and counts shared transaction IDs. The `is_fraud` field is ground truth for evaluation only.

## Dataset source and limits

Use Kartik Shenoy’s Credit Card Transactions Fraud Detection Dataset, generated with Brandon Harris’s Sparkov simulator. Its fraud labels, prevalence, and transaction patterns reflect the simulator. The dataset can exercise ingestion and evaluation workflows, but its results cannot establish performance on live payment traffic. [Kaggle dataset](https://www.kaggle.com/datasets/kartik2112/fraud-detection) · [Sparkov generator](https://github.com/namebrandon/Sparkov_Data_Generation)

## Run locally

From the repository root in PowerShell, activate the existing Conda environment. The project supports Python 3.12.x, and `requirements.txt` records the development dependencies.

```powershell
conda activate finsight
python --version
python scripts/smoke_test.py
python -m pytest -v -p no:cacheprovider --cov=finsight --cov-report=term-missing
python -m pip check
python scripts/profile_dataset.py
git status --short --untracked-files=all
git check-ignore -v data/raw/fraudTrain.csv data/raw/fraudTest.csv
```

Place the local files at `data/raw/fraudTrain.csv` and `data/raw/fraudTest.csv` before running the profiler. The smoke test and pytest suite can run without those files. To use different paths, a smaller batch size, or a different output directory, supply these options.

```powershell
python scripts/profile_dataset.py --train data/raw/fraudTrain.csv --test data/raw/fraudTest.csv --chunk-size 50000 --output-dir reports
```

## How profiling works

1. A streaming CSV check catches malformed quoting and incorrect record widths. Pandas then reads the file in batches of 100,000 rows by default. Reading fields as text preserves leading zeros and long identifiers. FinSight excludes the leading exported index from the profile.
2. Validation counts blank fields separately from invalid values. It checks the Sparkov schema, amounts, transaction timestamps and Unix seconds, customer and merchant coordinates, and fraud labels. Malformed files and incompatible schemas stop the run. Field-level issues are counted without changing records.
3. A temporary SQLite database stores distinct identifiers, merchants, and categories on disk. When an ID is already present in the same split, the profiler counts the later occurrence as a duplicate. SQLite joins give exact cross-split counts for transaction IDs and card identifiers. The combined card total subtracts the intersection from the sum of the two split totals. Card identifiers are not a customer count.
4. The profiler writes aggregate results to `reports/dataset_profile.json` and `reports/dataset_quality_report.md`. The reports contain aggregate statistics. FinSight prepares both outputs before replacing each file individually. Git ignores the default raw-data paths and the two generated report filenames.

Fraud percentage uses rows labeled `0` or `1` as the denominator. Amount statistics use finite values, including negatives, at binary64 precision. The mean is independent of batch size. Chronological checks use timezone-naive `trans_date_trans_time` values and compare consecutive valid timestamps in file order. The split check compares the maximum valid training timestamp with the minimum valid testing timestamp. Unix seconds are checked separately for integer format and range.

The structural check reads each CSV before pandas parses it, and the temporary database needs disk space proportional to the number of distinct values. Chronological results cover parseable timestamps. An unavailable metric appears as `null` in JSON.

## Verified local results

The full run profiled 1,296,675 training records and 555,719 test records. Across both files there were 999 distinct card identifiers, with 908 shared, 75 training-only, and 16 testing-only. There were 9,651 fraud-labeled transactions among 1,852,394 valid labels (0.52100147%). Both splits had zero missing fields and zero invalid values for the implemented checks. The test suite passed all 27 cases and reported 98% statement coverage for the `finsight` package. Dependency verification reported no broken requirements.

The training file has one backward step at data row 100,533 (CSV line 100,534). The displayed timestamp moves from 2019-02-28 23:59:40 to 2019-02-28 00:02:34, while `unix_time` advances 174 seconds across the 2012 leap-day boundary. The evidence is consistent with a calendar conversion issue, and the precise upstream transformation is unverified. The training and testing files have 21,852 and 10,959 adjacent equal-timestamp pairs, respectively. The chronological split is separated by 48 seconds and shares zero transaction IDs.

For future feature engineering, establish which clock represents event time before ordering. Use a stable sort by validated event time and original source row position to make ties reproducible. For time-based history, use strictly earlier events unless a trusted event sequence establishes which same-second events were already available. The current profiler reads in source order and leaves the source files untouched.

## Repository layout

| Path | Purpose |
| --- | --- |
| `src/finsight/` | Shared paths, CSV ingestion, validation, and profiling |
| `scripts/`, `tests/` | Environment smoke test, profiling command, and pytest checks |
| `data/raw/`, `data/processed/` | Local source and derived datasets |
| `notebooks/`, `dashboard/` | Reserved for exploration and a future dashboard |
| `config/`, `docs/`, `reports/` | Configuration, documentation, and local report outputs |
