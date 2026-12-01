import pandas as pd
import pytest

from finsight.ingestion import DatasetError
from finsight.validation import REQUIRED_COLUMNS, validate_chunk, validate_schema


def test_missing_columns():
    with pytest.raises(DatasetError, match="Missing required columns: amt"):
        validate_schema([column for column in REQUIRED_COLUMNS if column != "amt"])


def test_distinguishes_missing_invalid_and_negative_values():
    base = dict.fromkeys(REQUIRED_COLUMNS, "value")
    base.update(
        amt="12.50", trans_date_trans_time="2020-02-29 12:00:00",
        unix_time="1582977600", lat="90", long="-180", merch_lat="-90",
        merch_long="180", is_fraud="0",
    )
    rows = [
        base,
        dict(base, amt=" -1 ", is_fraud="1"),
        dict(base, amt="inf", trans_date_trans_time="2019-02-29 12:00:00",
             unix_time="1.1", lat="90.1", long="-181", merch_lat="NaN",
             merch_long="inf", is_fraud="2"),
        dict(base, amt="NaN", trans_date_trans_time="2020-02-29 24:00:00"),
        dict(base, amt="word", trans_date_trans_time="2020-2-29 01:00:00"),
        dict(base, amt="inf", trans_date_trans_time="2020-02-29 00:00:60"),
        dict(base, amt=" ", trans_date_trans_time="", unix_time=None, lat=" ",
             long=None, merch_lat="", merch_long=" ", is_fraud=" "),
    ]

    result = validate_chunk(pd.DataFrame(rows, dtype="string"))

    for column in ("amt", "trans_date_trans_time", "unix_time", "lat", "long",
                   "merch_lat", "merch_long", "is_fraud"):
        assert result.missing[column] == 1
    assert result.issues == {
        "invalid_amount": 4, "negative_amount": 1, "invalid_transaction_timestamp": 4,
        "invalid_unix_time": 1, "invalid_lat": 1, "invalid_long": 1,
        "invalid_merch_lat": 1, "invalid_merch_long": 1, "invalid_fraud_label": 1,
    }
    assert result.amounts.tolist() == [12.5, -1.0]
    assert len(result.timestamps) == 2
    assert (result.legitimate_count, result.fraudulent_count) == (4, 1)



def test_calendar_and_decimal_boundaries():
    row = dict.fromkeys(REQUIRED_COLUMNS, "")
    row.update(
        trans_date_trans_time="0000-01-01 00:00:00", amt="-1e-400",
        lat="90.000000000000001", long="-180.000000000000001",
        merch_lat="90.000000000000000", merch_long="-180",
    )
    result = validate_chunk(pd.DataFrame(
        [row, dict(row, trans_date_trans_time="0001-01-01 00:00:00", amt="-0e-400")],
        dtype="string",
    ))
    assert result.issues["invalid_transaction_timestamp"] == 1
    assert result.timestamps.iloc[0].year == 1
    assert result.issues["negative_amount"] == 1
    assert result.issues["invalid_amount"] == 0
    assert result.issues["invalid_lat"] == result.issues["invalid_long"] == 2
    assert result.issues["invalid_merch_lat"] == result.issues["invalid_merch_long"] == 0
