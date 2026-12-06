"""Exercise CLI pipeline components on small Sparkov-like CSVs."""

import csv
import hashlib
import json
import os
from datetime import datetime, timedelta

import pyarrow.parquet as pq
import pytest

from finsight.ingestion import DatasetError
from finsight.preprocessing import COLUMNS, displayed_seconds, epoch_seconds
from finsight.report_provenance import raw_input_provenance
from scripts.build_features import build_features, main


def make_csv(path, records):
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow((*COLUMNS, "first", "street", "dob"))
        for txn, seconds, amount, label in records:
            display = datetime(2019, 1, 1) + timedelta(seconds=int(seconds) if str(seconds).isdigit() else 60)
            writer.writerow((txn, "000123", display.isoformat(" "), seconds, amount,
                             "m", "c", "0", "0", "0", "190", label, "private", "private", "private"))
    return path


def test_chunk_independence_labels_and_split_boundary_tie(tmp_path, monkeypatch, capsys):
    train = make_csv(tmp_path / "train.csv", [("01", 0, 10, 0), ("02", 10, 20, 0), ("03", 10, 30, 0)])
    test = make_csv(tmp_path / "test.csv", [("04", 10, 40, 0), ("05", 20, "NaN", 0), ("06", 30, "Inf", 0)])
    first = tmp_path / "first"
    second = tmp_path / "second"
    monkeypatch.setenv("FINSIGHT_CARD_KEY", "fixture-key")
    monkeypatch.setattr("sys.argv", [
        "build_features.py", "--train", str(train), "--test", str(test),
        "--chunk-size", "1", "--output-dir", str(first), "--report-dir", str(first),
    ])
    assert main() == 0
    assert "Built 3 training and 3 testing" in capsys.readouterr().out
    make_csv(test, [("04", 10, 40, 1), ("05", 20, "NaN", "invalid"), ("06", 30, "Inf", 1)])
    report = build_features(train, test, second, second, 10, 2, b"fixture-key")
    first_report = json.loads((first / "feature_report.json").read_text(encoding="utf-8"))
    assert first_report["provenance"]["raw_sha256"]["test"] != report["provenance"]["raw_sha256"]["test"]
    assert report["provenance"]["raw_sha256"]["test"] == hashlib.sha256(test.read_bytes()).hexdigest()
    for split in ("train", "test"):
        assert pq.read_table(first / f"{split}_features.parquet").equals(
            pq.read_table(second / f"{split}_features.parquet")
        )
    train_rows = pq.read_table(first / "train_features.parquet").to_pylist()
    test_rows = pq.read_table(first / "test_features.parquet").to_pylist()
    assert [row["prior_count"] for row in train_rows] == [0, 1, 1]
    assert [row["prior_count"] for row in test_rows] == [1, 4, 5]
    assert test_rows[0]["prior_mean_amount"] == 10
    assert test_rows[1]["prior_mean_amount"] == test_rows[2]["prior_mean_amount"] == 25
    assert [row["trans_num"] for row in train_rows] == ["01", "02", "03"]
    assert len({row["card_id"] for row in train_rows + test_rows}) == 1
    assert train_rows[0]["card_id"] != "000123"
    assert not {"is_fraud", "first", "street", "dob", "cc_num"} & train_rows[0].keys()
    assert test_rows[1]["amount"] is None and test_rows[2]["amount"] is None
    assert test_rows[1]["cardholder_merchant_km"] is None
    assert pq.read_table(second / "test_labels.parquet")["is_fraud"].to_pylist() == [1, None, 1]
    assert report["splits"]["test"]["missing_values"]["amount"] == 2


def test_invalid_clock_blocks_publication_and_reports_rejections(tmp_path):
    train = make_csv(tmp_path / "train.csv", [("01", 0, 1, 0), ("02", "0.5", 1, 0)])
    test = make_csv(tmp_path / "test.csv", [("03", 1, 1, 0), ("04", 2, 1, 0)])
    with pytest.raises(DatasetError, match="incomplete"):
        build_features(train, test, tmp_path, tmp_path, 1, 2, b"key")
    assert not list(tmp_path.glob("*.parquet"))
    report = json.loads((tmp_path / "feature_report.json").read_text())
    assert report["canonical_clock"] is None
    assert report["splits"]["train"]["rejection_reasons"] == {"invalid_unix_time": 1}
    assert displayed_seconds("2019-02-29 00:00:00") is None
    assert epoch_seconds("253402300800") is None


def test_changed_source_cannot_be_reported_with_an_earlier_fingerprint(tmp_path):
    train, test = tmp_path / "train.csv", tmp_path / "test.csv"
    train.write_text("original train contents", encoding="utf-8")
    test.write_text("original test contents", encoding="utf-8")
    with pytest.raises(DatasetError, match="test CSV changed during report generation"):
        with raw_input_provenance(train, test):
            test.write_text("different test data", encoding="utf-8")


def test_output_cannot_alias_raw_input(tmp_path):
    train = make_csv(tmp_path / "train.csv", [("01", 0, 1, 0)])
    test = make_csv(tmp_path / "test.csv", [("02", 1, 1, 0)])
    expected = train.read_bytes()
    os.link(train, tmp_path / "train_features.parquet")
    with pytest.raises(DatasetError, match="overwrite"):
        build_features(train, test, tmp_path, tmp_path, 1, 2, b"key")
    assert train.read_bytes() == expected
