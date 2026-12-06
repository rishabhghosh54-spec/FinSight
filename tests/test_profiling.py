import csv
import hashlib
import json
import subprocess
import sys
from functools import partial
from tempfile import TemporaryDirectory

import pytest

from finsight import profiling
from finsight.ingestion import DatasetError
from finsight.paths import PROJECT_ROOT
from finsight.profiling import profile_datasets
from finsight.validation import REQUIRED_COLUMNS


def _write(path, entries, columns=REQUIRED_COLUMNS, cards=None):
    base = dict.fromkeys(REQUIRED_COLUMNS, "synthetic")
    base.update(
        cc_num="00001", category="grocery", merchant="Market", lat="0",
        long="0", merch_lat="0", merch_long="0", unix_time="1577836800",
    )
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for transaction, day, amount, label in entries:
            timestamp = f"2020-01-{day:02} 00:00:00" if day else ""
            writer.writerow(dict(
                base, trans_num=transaction, trans_date_trans_time=timestamp,
                amt=amount, is_fraud=label, cc_num=(cards or {}).get(transaction, "00001"),
            ))
    return path


def test_chunk_independent_profiles_and_cross_chunk_duplicates(tmp_path):
    train = _write(tmp_path / "train.csv", [
        ("001", 3, "0.1", "0"), ("002", None, "invalid", " "),
        ("001", 2, "0.2", "1"), ("", 2, "-0.1", "2"),
    ])
    test = _write(tmp_path / "test.csv", [
        ("001", 2, "3.5", "1"), ("001", 4, "0", "0"),
    ])

    report = profile_datasets(train, test, chunk_size=1)

    assert report == profile_datasets(train, test, chunk_size=2)
    assert report == profile_datasets(train, test, chunk_size=100)
    profile = report["train"]
    assert profile["total_transactions"] == 4
    assert profile["unique_card_ids"] == profile["unique_merchants"] == profile["unique_categories"] == 1
    assert profile["legitimate_transactions"] == profile["fraudulent_transactions"] == 1
    assert profile["fraud_percentage"] == 50.0
    assert profile["unique_transaction_ids"] == 2
    assert profile["duplicate_transaction_ids"] == 1
    assert profile["chronological_order_violations"] == 1
    assert profile["adjacent_equal_timestamps"] == 1
    assert profile["missing_by_column"]["trans_num"] == 1
    assert profile["missing_by_column"]["trans_date_trans_time"] == 1
    assert profile["missing_by_column"]["is_fraud"] == 1
    assert profile["quality_issues"]["invalid_fraud_label"] == 1
    assert profile["quality_issues"]["invalid_amount"] == 1
    assert profile["minimum_amount"] == -0.1
    assert profile["maximum_amount"] == 0.2
    assert profile["mean_amount"] == pytest.approx(0.2 / 3)
    assert report["train_test_comparison"] == {
        "training_latest_timestamp": "2020-01-03 00:00:00",
        "testing_earliest_timestamp": "2020-01-02 00:00:00",
        "chronological_boundary": "overlap",
        "shared_transaction_ids": 1,
    }


@pytest.mark.parametrize("test_day, expected", [(2, "ordered"), (1, "equal"), (None, "unavailable")])
def test_chronological_boundary(tmp_path, test_day, expected):
    train = _write(tmp_path / "train.csv", [("001", 1, "1e308", "0"), ("002", 1, "1e308", "0")])
    test = _write(tmp_path / "test.csv", [("1", test_day, "", "")], REQUIRED_COLUMNS[::-1])
    report = profile_datasets(train, test, chunk_size=1)

    assert report["train"]["mean_amount"] == 1e308
    assert report["test"]["mean_amount"] is None
    assert report["test"]["fraud_percentage"] is None
    assert report["train_test_comparison"]["chronological_boundary"] == expected
    assert report["train_test_comparison"]["shared_transaction_ids"] == 0


def test_inconsistent_schemas(tmp_path):
    train = _write(tmp_path / "train.csv", [("a", 1, "1", "0")])
    test = _write(tmp_path / "test.csv", [("b", 2, "1", "0")], (*REQUIRED_COLUMNS, "extra"))
    with pytest.raises(DatasetError, match="schemas differ"):
        profile_datasets(train, test)


@pytest.mark.parametrize("empty_test", [False, True])
def test_temporary_database_cleanup(tmp_path, monkeypatch, empty_test):
    monkeypatch.setattr(profiling, "TemporaryDirectory", partial(TemporaryDirectory, dir=tmp_path))
    train = _write(tmp_path / "train.csv", [("a", 1, "1", "0")])
    test = _write(tmp_path / "test.csv", [] if empty_test else [("b", 2, "1", "0")])
    if empty_test:
        with pytest.raises(DatasetError, match="Empty dataset"):
            profile_datasets(train, test)
    else:
        profile_datasets(train, test)
    assert sorted(path.name for path in tmp_path.iterdir()) == ["test.csv", "train.csv"]


def test_cli_combined_metrics_and_source_protection(tmp_path):
    train = _write(tmp_path / "train.csv", [("a", 1, "1", "0"), ("b", 1, "2", "2")],
                   cards={"a": "00001", "b": "1"})
    test = _write(tmp_path / "test.csv", [("c", 2, "1", "1"), ("d", 2, "1", "0")],
                  cards={"c": "00001", "d": "00002"})
    script = PROJECT_ROOT / "scripts" / "profile_dataset.py"
    args = [sys.executable, str(script), "--train", str(train), "--test", str(test),
            "--chunk-size", "1", "--output-dir", str(tmp_path)]
    completed = subprocess.run(args, capture_output=True, text=True, check=True)
    assert "2 training and 2 testing" in completed.stdout
    output = tmp_path / "dataset_profile.json"
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["provenance"]["raw_sha256"] == {
        "train": hashlib.sha256(train.read_bytes()).hexdigest(),
        "test": hashlib.sha256(test.read_bytes()).hexdigest(),
    }
    assert report["combined"] == {
        "total_transactions": 4, "unique_card_ids": 3, "shared_card_ids": 1,
        "training_only_card_ids": 1, "testing_only_card_ids": 1,
        "legitimate_transactions": 2, "fraudulent_transactions": 1,
        "fraud_percentage": 100 / 3,
    }
    assert not list(tmp_path.glob(".profile-*"))
    assert "Combined aggregates" in (tmp_path / "dataset_quality_report.md").read_text(encoding="utf-8")
    original = output.read_bytes()
    args[3] = str(output)
    refused = subprocess.run(args, capture_output=True, text=True, check=False)
    assert refused.returncode == 1
    assert "overwrite a source dataset" in refused.stderr
    assert output.read_bytes() == original
