"""Audit Sparkov clocks and stage validated, pseudonymized transaction data."""

import hashlib
import hmac
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from math import isfinite

from .ingestion import DatasetError, read_csv_chunks
from .validation import COORDINATE_LIMITS

DISPLAY = "trans_date_trans_time"
COLUMNS = (
    "trans_num", "cc_num", DISPLAY, "unix_time", "amt", "merchant", "category",
    *COORDINATE_LIMITS, "is_fraud",
)
EPOCH = datetime(1970, 1, 1)
DISPLAY_PATTERN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}")
INTEGER_PATTERN = re.compile(r"[+-]?[0-9]{1,18}")


def displayed_seconds(value):
    if DISPLAY_PATTERN.fullmatch(value):
        try:
            return int((datetime.fromisoformat(value) - EPOCH).total_seconds())
        except ValueError:
            pass
    return None


def epoch_seconds(value):
    if INTEGER_PATTERN.fullmatch(value):
        seconds = int(value)
        if -62_135_596_800 <= seconds <= 253_402_300_799:
            return seconds
    return None


def number(value):
    try:
        parsed = float(value)
        if isfinite(parsed) and "_" not in value:
            return parsed
    except ValueError:
        pass
    return None


def coordinate(value, limit):
    parsed = number(value)
    if parsed is not None and abs(parsed) <= limit:
        if abs(parsed) != limit or Decimal(value).copy_abs() <= limit:
            return parsed
    return None


@dataclass
class Clock:
    valid: int = 0
    minimum: int | None = None
    maximum: int | None = None
    previous: int | None = None
    steps: Counter = field(default_factory=Counter)

    def observe(self, value):
        if value is None:
            self.previous = None
            return None
        self.valid += 1
        if self.minimum is None or value < self.minimum:
            self.minimum = value
        if self.maximum is None or value > self.maximum:
            self.maximum = value
        step = None if self.previous is None else value - self.previous
        if step is not None:
            self.steps["backward"] += step < 0
            self.steps["equal"] += step == 0
        self.previous = value
        return step

    def summary(self, rows):
        return {
            "valid": self.valid, "invalid": rows - self.valid,
            "minimum_seconds": self.minimum, "maximum_seconds": self.maximum,
            "minimum_decoded": decode(self.minimum), "maximum_decoded": decode(self.maximum),
            "backward_steps": self.steps["backward"], "equal_steps": self.steps["equal"],
        }


def decode(seconds):
    return None if seconds is None else (EPOCH + timedelta(seconds=seconds)).isoformat(" ")


def initialize(connection):
    connection.executescript("""
        CREATE TABLE events (
            split INTEGER, source_row INTEGER, trans_num TEXT PRIMARY KEY, card_id TEXT,
            displayed TEXT, event_time INTEGER, amount REAL, merchant TEXT, category TEXT,
            lat REAL, long REAL, merch_lat REAL, merch_long REAL
        );
        CREATE TABLE labels (
            split INTEGER, source_row INTEGER, trans_num TEXT, is_fraud INTEGER,
            PRIMARY KEY (split, source_row)
        ) WITHOUT ROWID;
    """)


def stage_split(connection: sqlite3.Connection, path, split, chunk_size, key):
    """Stage only the required columns, keeping labels out of event queries."""
    display_clock, epoch_clock = Clock(), Clock()
    offsets, step_differences, issues, excluded = Counter(), Counter(), Counter(), Counter()
    pseudonyms = {}
    rows = rejected = 0
    for chunk in read_csv_chunks(path, chunk_size, columns=COLUMNS):
        events, labels = [], []
        for txn, card, displayed, epoch, amount, merchant, category, lat, lon, mlat, mlon, label in (
            chunk.itertuples(index=False, name=None)
        ):
            rows += 1
            display, event_time = displayed_seconds(displayed), epoch_seconds(epoch)
            display_step = display_clock.observe(display)
            epoch_step = epoch_clock.observe(event_time)
            if display is not None and event_time is not None:
                offsets[display - event_time] += 1
            if display_step is not None and epoch_step is not None:
                step_differences[display_step - epoch_step] += 1

            reasons = []
            if event_time is None:
                reasons.append("invalid_unix_time")
            if not txn.strip():
                reasons.append("missing_transaction_id")
            if not card.strip():
                reasons.append("missing_card_id")
            if reasons:
                rejected += 1
                excluded.update(reasons)
                continue

            if card not in pseudonyms:
                pseudonyms[card] = hmac.new(key, card.encode("utf-8"), hashlib.sha256).hexdigest()
            parsed_amount = number(amount)
            coords = tuple(coordinate(value, limit) for value, limit in zip(
                (lat, lon, mlat, mlon), COORDINATE_LIMITS.values(), strict=True,
            ))
            truth = int(label) if label in ("0", "1") else None
            issues["unavailable_amount"] += parsed_amount is None
            issues["unavailable_coordinates"] += None in coords
            issues["unavailable_merchant"] += not merchant.strip()
            issues["unavailable_category"] += not category.strip()
            issues["unavailable_label"] += truth is None
            events.append((
                split, rows, txn, pseudonyms[card], displayed, event_time, parsed_amount,
                merchant if merchant.strip() else None, category if category.strip() else None, *coords,
            ))
            labels.append((split, rows, txn, truth))
        try:
            with connection:
                connection.executemany("INSERT INTO events VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", events)
                connection.executemany("INSERT INTO labels VALUES (?,?,?,?)", labels)
        except sqlite3.IntegrityError:
            raise DatasetError("Duplicate transaction identifiers within or across splits.") from None
    return {
        "input_rows": rows, "rejected_rows": rejected, "rejection_reasons": dict(excluded),
        "unavailable_input_values": dict(issues),
        DISPLAY: display_clock.summary(rows), "unix_time": epoch_clock.summary(rows),
        "display_minus_unix_seconds": dict(sorted(offsets.items())),
        "unequal_clock_values": sum(count for offset, count in offsets.items() if offset),
        "display_step_minus_unix_step_seconds": dict(sorted(step_differences.items())),
        "unequal_clock_steps": sum(count for diff, count in step_differences.items() if diff),
    }


def audit_boundaries(train, test):
    boundaries = {}
    for name in (DISPLAY, "unix_time"):
        end, start = train[name]["maximum_seconds"], test[name]["minimum_seconds"]
        boundaries[name] = None if end is None or start is None else start - end
    return boundaries


def clock_blocker(train, test, boundaries):
    """Require a complete, ordered canonical clock and an ordered split."""
    for split in (train, test):
        epoch = split["unix_time"]
        if epoch["invalid"] or epoch["backward_steps"] or not epoch["valid"]:
            return "Unix seconds are incomplete or move backward in source order."
    if boundaries["unix_time"] is None or boundaries["unix_time"] < 0:
        return "The canonical training and testing ranges overlap."
    for split in (train, test):
        steps = split["display_step_minus_unix_step_seconds"]
        if split["input_rows"] > 1 and steps.get(0, 0) * 2 <= split["input_rows"] - 1:
            return "The displayed clock does not corroborate most adjacent Unix intervals in a split."
    if min(train["input_rows"], test["input_rows"]) == 1:
        if boundaries[DISPLAY] != boundaries["unix_time"]:
            return "The displayed clock does not corroborate the Unix boundary for a singleton split."
    return None
