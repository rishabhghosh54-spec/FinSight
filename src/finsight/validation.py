"""Validate Sparkov fields without changing source values."""

from dataclasses import dataclass
from decimal import Decimal

import numpy as np
import pandas as pd

from .ingestion import DatasetError

REQUIRED_COLUMNS = (
    "trans_date_trans_time", "cc_num", "merchant", "category", "amt", "first",
    "last", "gender", "street", "city", "state", "zip", "lat", "long",
    "city_pop", "job", "dob", "trans_num", "unix_time", "merch_lat",
    "merch_long", "is_fraud",
)
COORDINATE_LIMITS = {"lat": 90, "long": 180, "merch_lat": 90, "merch_long": 180}


@dataclass
class ChunkValidation:
    missing: dict[str, int]
    issues: dict[str, int]
    amounts: pd.Series
    timestamps: pd.Series
    legitimate_count: int
    fraudulent_count: int


def validate_schema(columns) -> None:
    """Require the Sparkov fields while allowing additional source columns."""
    if len(columns) != len(set(columns)):
        raise DatasetError("Schema contains duplicate column names.")
    missing = sorted(set(REQUIRED_COLUMNS).difference(columns))
    if missing:
        raise DatasetError(f"Missing required columns: {', '.join(missing)}")


def missing_mask(values: pd.Series) -> pd.Series:
    return values.isna() | values.str.strip().eq("").fillna(False)


def _parse_number(value: str) -> float:
    try:
        return float(value) if "_" not in value else np.nan
    except ValueError:
        return np.nan


def validate_chunk(chunk: pd.DataFrame) -> ChunkValidation:
    """Return disjoint missing and invalid counts and parsed profiling fields."""
    validate_schema(chunk.columns)
    missing = {column: int(missing_mask(chunk[column]).sum()) for column in chunk}
    issues = {}

    amounts = chunk["amt"].fillna("").map(_parse_number)
    finite_amount = np.isfinite(amounts).fillna(False)
    issues["invalid_amount"] = int((~missing_mask(chunk["amt"]) & ~finite_amount).sum())
    negative_zero = amounts.eq(0) & np.signbit(amounts)
    negative_underflow = sum(
        any(int(digit) for digit in value.lower().partition("e")[0] if digit.isdecimal())
        for value in chunk.loc[negative_zero, "amt"]
    )
    issues["negative_amount"] = int((finite_amount & amounts.lt(0)).sum()) + negative_underflow

    timestamp_text = chunk["trans_date_trans_time"].str.strip()
    timestamp_shape = timestamp_text.str.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2} (?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]", na=False
    )
    timestamps = pd.to_datetime(
        timestamp_text.where(timestamp_shape & ~timestamp_text.str.startswith("0000-", na=False)),
        format="%Y-%m-%d %H:%M:%S", errors="coerce",
    )
    issues["invalid_transaction_timestamp"] = int(
        (~missing_mask(chunk["trans_date_trans_time"]) & timestamps.isna()).sum()
    )
    unix_text = chunk["unix_time"].str.strip()
    # A signed integer epoch in seconds within calendar years 1 through 9999.
    unix_seconds = unix_text.fillna("").map(_parse_number)
    valid_epoch = unix_text.str.fullmatch(r"[+-]?[0-9]+", na=False) & unix_seconds.between(
        -62_135_596_800, 253_402_300_799
    ).fillna(False)
    issues["invalid_unix_time"] = int((~missing_mask(chunk["unix_time"]) & ~valid_epoch).sum())

    for column, limit in COORDINATE_LIMITS.items():
        values = chunk[column].fillna("").map(_parse_number)
        in_range = values.between(-limit, limit).fillna(False)
        # Binary64 can round a decimal just outside the bound onto the bound.
        boundary = values.abs().eq(limit)
        in_range.loc[boundary] = chunk.loc[boundary, column].map(
            lambda value: Decimal(value).copy_abs() <= limit
        )
        issues[f"invalid_{column}"] = int((~missing_mask(chunk[column]) & ~in_range).sum())

    labels = chunk["is_fraud"].str.strip()
    issues["invalid_fraud_label"] = int(
        (~missing_mask(chunk["is_fraud"]) & ~labels.isin(["0", "1"])).sum()
    )
    return ChunkValidation(
        missing, issues, amounts[finite_amount].mask(amounts.eq(0), 0.0), timestamps.dropna(),
        int(labels.eq("0").sum()), int(labels.eq("1").sum()),
    )



