"""Compute exact dataset counts and compare the train/test split."""

import sqlite3
from collections import Counter
from contextlib import closing
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory

from .ingestion import DEFAULT_CHUNK_SIZE, DatasetError, read_csv_chunks
from .validation import missing_mask, validate_chunk

IDENTIFIER_COLUMNS = {
    "transactions": "trans_num",
    "cards": "cc_num",
    "merchants": "merchant",
    "categories": "category",
}


def _profile(connection, split, path, chunk_size):
    for table in IDENTIFIER_COLUMNS:
        connection.execute(
            f"CREATE TABLE {split}_{table} (value TEXT PRIMARY KEY) WITHOUT ROWID"
        )

    rows = legitimate = fraudulent = duplicates = 0
    amount_count = amount_sum = ordering_violations = timestamp_ties = 0
    missing = Counter()
    issues = Counter()
    minimum = maximum = earliest = latest = previous_timestamp = None
    columns = None

    with closing(read_csv_chunks(path, chunk_size)) as chunks:
        for chunk in chunks:
            columns = sorted(chunk.columns)
            result = validate_chunk(chunk)
            rows += len(chunk)
            legitimate += result.legitimate_count
            fraudulent += result.fraudulent_count
            missing.update(result.missing)
            issues.update(result.issues)

            with connection:
                for table, column in IDENTIFIER_COLUMNS.items():
                    values = chunk[column][~missing_mask(chunk[column])]
                    changes_before = connection.total_changes
                    connection.executemany(
                        f"INSERT OR IGNORE INTO {split}_{table} VALUES (?)",
                        ((value,) for value in values),
                    )
                    if table == "transactions":
                        duplicates += len(values) - (connection.total_changes - changes_before)

            if not result.amounts.empty:
                low, high = float(result.amounts.min()), float(result.amounts.max())
                minimum = low if minimum is None else min(minimum, low)
                maximum = high if maximum is None else max(maximum, high)
                amount_count += len(result.amounts)
                # All binary64 values are integer multiples of 2**-1074.
                # Sum in those units so chunking and cancellation cannot change the mean.
                for amount in result.amounts:
                    numerator, denominator = float(amount).as_integer_ratio()
                    amount_sum += numerator << (1075 - denominator.bit_length())

            timestamps = result.timestamps
            if not timestamps.empty:
                low, high = timestamps.min(), timestamps.max()
                earliest = low if earliest is None else min(earliest, low)
                latest = high if latest is None else max(latest, high)
                shifted = timestamps.shift()
                ordering_violations += int(timestamps.lt(shifted).sum())
                timestamp_ties += int(timestamps.eq(shifted).sum())
                if previous_timestamp is not None:
                    ordering_violations += int(timestamps.iloc[0] < previous_timestamp)
                    timestamp_ties += int(timestamps.iloc[0] == previous_timestamp)
                previous_timestamp = timestamps.iloc[-1]

    unique = {
        table: connection.execute(f"SELECT COUNT(*) FROM {split}_{table}").fetchone()[0]
        for table in IDENTIFIER_COLUMNS
    }
    issues["duplicate_transaction_id"] = duplicates
    issues["chronological_order_violation"] = ordering_violations
    return {
        "total_transactions": rows,
        "unique_card_ids": unique["cards"],
        "unique_merchants": unique["merchants"],
        "unique_categories": unique["categories"],
        "unique_transaction_ids": unique["transactions"],
        "legitimate_transactions": legitimate,
        "fraudulent_transactions": fraudulent,
        "fraud_percentage": 100 * fraudulent / (legitimate + fraudulent)
        if legitimate + fraudulent else None,
        "missing_by_column": dict(sorted(missing.items())),
        "duplicate_transaction_ids": duplicates,
        "finite_amount_count": amount_count,
        "minimum_amount": minimum,
        "maximum_amount": maximum,
        "mean_amount": float(Fraction(amount_sum, amount_count << 1074))
        if amount_count else None,
        "earliest_timestamp": earliest.isoformat(sep=" ") if earliest is not None else None,
        "latest_timestamp": latest.isoformat(sep=" ") if latest is not None else None,
        "chronological_order_violations": ordering_violations,
        "adjacent_equal_timestamps": timestamp_ties,
        "quality_issues": dict(sorted(issues.items())),
    }, columns


def profile_datasets(
    train_path: str | Path, test_path: str | Path, chunk_size: int = DEFAULT_CHUNK_SIZE,
) -> dict:
    """Profile both files separately and count shared IDs without retaining them."""
    with TemporaryDirectory(prefix="finsight-") as directory:
        with closing(sqlite3.connect(Path(directory) / "profile.sqlite3")) as connection:
            train, train_columns = _profile(connection, "train", train_path, chunk_size)
            test, test_columns = _profile(connection, "test", test_path, chunk_size)
            if train_columns != test_columns:
                raise DatasetError("Train/test schemas differ after excluding the export index.")
            shared = connection.execute(
                "SELECT COUNT(*) FROM train_transactions INNER JOIN test_transactions USING (value)"
            ).fetchone()[0]
            shared_cards = connection.execute(
                "SELECT COUNT(*) FROM train_cards INNER JOIN test_cards USING (value)"
            ).fetchone()[0]

    train_end = train["latest_timestamp"]
    test_start = test["earliest_timestamp"]
    if train_end is None or test_start is None:
        boundary = "unavailable"
    elif train_end < test_start:
        boundary = "ordered"
    elif train_end == test_start:
        boundary = "equal"
    else:
        boundary = "overlap"
    legitimate = train["legitimate_transactions"] + test["legitimate_transactions"]
    fraudulent = train["fraudulent_transactions"] + test["fraudulent_transactions"]
    return {
        "train": train,
        "test": test,
        "combined": {
            "total_transactions": train["total_transactions"] + test["total_transactions"],
            "unique_card_ids": train["unique_card_ids"] + test["unique_card_ids"] - shared_cards,
            "shared_card_ids": shared_cards,
            "training_only_card_ids": train["unique_card_ids"] - shared_cards,
            "testing_only_card_ids": test["unique_card_ids"] - shared_cards,
            "legitimate_transactions": legitimate,
            "fraudulent_transactions": fraudulent,
            "fraud_percentage": 100 * fraudulent / (legitimate + fraudulent)
            if legitimate + fraudulent else None,
        },
        "train_test_comparison": {
            "training_latest_timestamp": train_end,
            "testing_earliest_timestamp": test_start,
            "chronological_boundary": boundary,
            "shared_transaction_ids": shared,
        },
    }
