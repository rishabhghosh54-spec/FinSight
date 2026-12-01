"""Build and open the local, read-only operational analytics snapshot."""

import csv
import hashlib
import json
import math
import os
import sqlite3
from collections import Counter
from contextlib import closing, contextmanager
from io import TextIOWrapper
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

import pyarrow as pa

from .evaluation import POLICY_SHA256, POLICY_VERSION, check_metadata, frozen_policy, hashed_parquet
from .paths import CONFIG_DIR, RAW_DATA_DIR, REPORTS_DIR

ANALYTICS_ID = 0x46494E41
CASE_ID = 0x46494E43
SCHEMA_VERSION = 1
FEATURES = {
    "trans_num": "TEXT PRIMARY KEY NOT NULL", "card_id": "TEXT NOT NULL",
    "trans_date_trans_time": "TEXT NOT NULL", "unix_time": "INTEGER NOT NULL", "amount": "REAL",
    "prior_count": "INTEGER NOT NULL", "prior_mean_amount": "REAL", "prior_amount_stddev": "REAL",
    "amount_to_prior_mean": "REAL", "prior_count_1h": "INTEGER NOT NULL",
    "prior_count_24h": "INTEGER NOT NULL", "seconds_since_prior": "INTEGER",
    "merchant_familiar": "INTEGER", "category_familiar": "INTEGER",
    "cardholder_merchant_km": "REAL", "new_card": "INTEGER NOT NULL",
    "insufficient_history": "INTEGER NOT NULL",
}
BOOLEAN = {"merchant_familiar", "category_familiar", "new_card", "insufficient_history"}
BANDS = ("low", "medium", "high", "critical")
STATUSES = {"triggered", "not_triggered", "disabled", "insufficient_data"}
SUMMARY_COLUMNS = ("trans_num", "split", "card_id", "trans_date_trans_time", "unix_time",
                   "amount", "risk_score", "risk_band", "merchant", "category")
INDEXES = """
CREATE INDEX tx_event ON transactions(unix_time DESC, trans_num);
CREATE INDEX tx_displayed ON transactions(trans_date_trans_time, trans_num);
CREATE INDEX tx_split_event ON transactions(split, unix_time DESC, trans_num);
CREATE INDEX tx_card_event ON transactions(card_id, unix_time DESC, trans_num);
CREATE INDEX tx_band_event ON transactions(risk_band, unix_time DESC, trans_num);
CREATE INDEX tx_score ON transactions(risk_score, trans_num);
CREATE INDEX tx_merchant_event ON transactions(merchant, unix_time DESC, trans_num);
CREATE INDEX tx_category_event ON transactions(category, unix_time DESC, trans_num);
CREATE INDEX rule_transaction ON triggered_rules(trans_num);
"""


def initialize(db):
    columns = ", ".join(f"{name} {kind}" for name, kind in FEATURES.items())
    db.executescript(f"""
        PRAGMA application_id={ANALYTICS_ID};
        PRAGMA user_version={SCHEMA_VERSION};
        PRAGMA foreign_keys=ON;
        CREATE TABLE provenance (key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID;
        CREATE TABLE transactions (
            {columns}, split TEXT NOT NULL CHECK (split IN ('train', 'test')),
            merchant TEXT, category TEXT, risk_score INTEGER CHECK (risk_score BETWEEN 0 AND 100),
            risk_band TEXT CHECK (risk_band IN ('low', 'medium', 'high', 'critical')),
            rule_outcomes TEXT NOT NULL CHECK (json_valid(rule_outcomes)),
            CHECK ((risk_score IS NULL) = (risk_band IS NULL))
        ) WITHOUT ROWID;
        CREATE TABLE triggered_rules (
            rule_id TEXT NOT NULL, trans_num TEXT NOT NULL REFERENCES transactions(trans_num),
            PRIMARY KEY (rule_id, trans_num)
        ) WITHOUT ROWID;
    """)


@contextmanager
def open_analytics(path):
    """Open a verified analytics schema with read-only SQLite access."""
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if (db.execute("PRAGMA application_id").fetchone()[0] != ANALYTICS_ID
                or db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION):
            raise ValueError("Unsupported analytics database.")
        db.row_factory = sqlite3.Row
        yield db


def validate_snapshot_sidecars(path):
    snapshot = Path(path).resolve()
    conflicts = [
        sidecar.name for suffix in ("-wal", "-journal", "-shm")
        if (sidecar := snapshot.with_name(snapshot.name + suffix)).exists() or sidecar.is_symlink()
    ]
    if conflicts:
        raise ValueError(
            f"SQLite sidecars exist ({', '.join(conflicts)}). Close connections and let SQLite "
            "finish recovery on the original snapshot before retrying."
        )


def protect_destination(output, protected):
    resolved = output.resolve()
    if any(resolved.is_relative_to(directory.resolve()) for directory in (RAW_DATA_DIR, CONFIG_DIR, REPORTS_DIR)):
        raise ValueError("Analytics destination overlaps a protected directory.")
    if output.is_symlink() or any(
        resolved == path.resolve() or (output.exists() and path.exists() and output.samefile(path))
        for path in protected
    ):
        raise ValueError("Analytics destination aliases a protected input.")
    validate_snapshot_sidecars(output)
    if output.exists():
        try:
            with open_analytics(output):
                pass
        except (ValueError, sqlite3.Error):
            raise ValueError("Only an existing FinSight analytics snapshot may be replaced.") from None


def evaluation_manifest(path):
    report = json.loads(path.read_text(encoding="utf-8"))
    if report.get("policy") != {"version": POLICY_VERSION, "sha256": POLICY_SHA256}:
        raise ValueError("Evaluation provenance does not identify the frozen policy.")
    try:
        manifest = {
            split: {role: report["splits"][split]["input_sha256"][role] for role in ("features", "scores")}
            for split in ("train", "test")
        }
    except (KeyError, TypeError):
        raise ValueError("Evaluation report is missing the feature or score SHA-256 provenance.") from None
    if any(not isinstance(value, str) or len(value) != 64 or any(c not in "0123456789abcdef" for c in value)
           for entries in manifest.values() for value in entries.values()):
        raise ValueError("Evaluation report contains invalid SHA-256 provenance.")
    return manifest


def check_feature_schema(schema):
    for name, declaration in FEATURES.items():
        if schema.names.count(name) != 1:
            raise ValueError(f"Invalid analytics feature column {name}.")
        kind = schema.field(name).type
        check = (pa.types.is_boolean if name in BOOLEAN else
                 pa.types.is_integer if declaration.startswith("INTEGER") else
                 pa.types.is_floating if declaration.startswith("REAL") else pa.types.is_string)
        if not check(kind):
            raise ValueError(f"Invalid analytics feature type for {name}.")


def merchant_projection(path, positions):
    """Read a minimal raw projection and require complete one-to-one keys."""
    result = [None] * len(positions)
    names = ("trans_num", "merchant", "category")
    with path.open("rb") as source, TextIOWrapper(source, encoding="utf-8-sig", newline="") as stream:
        before = os.fstat(source.fileno())
        digest = hashlib.file_digest(source, "sha256").hexdigest()
        source.seek(0)
        reader = csv.reader(stream, strict=True)
        header = next(reader, [])
        if any(header.count(name) != 1 for name in names):
            raise ValueError("Raw merchant projection requires trans_num, merchant and category.")
        key_col, merchant_col, category_col = map(header.index, names)
        merchants, categories = {}, {}
        for row in reader:
            if not row:
                continue
            if len(row) != len(header):
                raise ValueError("Malformed raw merchant projection row.")
            key = row[key_col]
            pos = positions.get(key)
            if pos is None or result[pos] is not None:
                raise ValueError("Raw merchant projection has duplicate or unmatched keys.")
            merchant, category = row[merchant_col], row[category_col]
            result[pos] = (
                merchants.setdefault(merchant, merchant) if merchant.strip() else None,
                categories.setdefault(category, category) if category.strip() else None,
            )
        after = os.fstat(source.fileno())
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise ValueError("Raw merchant projection input changed during reading.")
    if any(item is None for item in result):
        raise ValueError("Raw merchant projection is missing feature keys.")
    return result, digest


def encode_outcomes(outcomes, policy, score, uncapped, evaluated):
    """Store ordered structured outcomes; the policy supplies rule metadata."""
    if not isinstance(outcomes, list) or len(outcomes) != len(policy.rules):
        raise ValueError("Score is missing a complete set of rule outcomes.")
    packed = []
    triggered = []
    remaining = dict(policy.group_caps)
    for rule, outcome in zip(policy.rules, outcomes, strict=True):
        status = outcome["status"]
        active = status == "triggered"
        requested = rule.points if active else 0
        applied = min(requested, remaining[rule.group])
        if (outcome["rule_id"] != rule.id or outcome["group"] != rule.group
                or status not in STATUSES or (status == "disabled") != (not rule.enabled)
                or outcome["requested_points"] != requested or outcome["applied_points"] != applied):
            raise ValueError("Invalid rule outcome in analytics input.")
        remaining[rule.group] -= applied
        if active:
            triggered.append(rule.id)
        packed.append([status, outcome["reason"], requested, applied, outcome["observed_value"]])
    available = sum(item[0] in ("triggered", "not_triggered") for item in packed)
    if (available != evaluated or uncapped != sum(item[2] for item in packed)
            or score != (100 - sum(remaining.values()) if available else None)):
        raise ValueError("Score and applied rule contributions do not reconcile.")
    return json.dumps(packed, separators=(",", ":"), allow_nan=False), triggered


def load_split(db, split, paths, expected, policy, batch_size):
    with hashed_parquet(paths["features"], expected_sha256=expected["features"],
                        description=f"{split} feature") as (file, _):
        check_feature_schema(file.schema_arrow)
        features = file.read(columns=list(FEATURES))
    positions = {}
    for index, key in enumerate(features["trans_num"].to_pylist()):
        if not key or not key.strip() or key in positions:
            raise ValueError(f"{split} feature keys are missing or duplicated.")
        positions[key] = index
    if not positions:
        raise ValueError(f"{split} features contain no transactions.")
    seen = bytearray(len(positions))
    dimensions, raw_digest = merchant_projection(paths["raw"], positions) if paths.get("raw") else (None, None)
    count = Counter()
    score_columns = ["trans_num", "risk_score", "risk_band", "uncapped_points", "evaluated_rule_count", "rule_results"]
    fields = (*FEATURES, "split", "merchant", "category", "risk_score", "risk_band", "rule_outcomes")
    statement = f"INSERT INTO transactions ({','.join(fields)}) VALUES ({','.join('?' for _ in fields)})"
    with hashed_parquet(paths["scores"], expected_sha256=expected["scores"],
                        description=f"{split} score") as (file, _):
        check_metadata(file.schema_arrow.metadata, split, policy)
        if any(file.schema_arrow.names.count(name) != 1 for name in score_columns):
            raise ValueError("Invalid analytics score schema.")
        if file.metadata.num_rows != len(positions):
            raise ValueError(f"{split} feature and score row counts differ.")
        for batch in file.iter_batches(batch_size=batch_size, columns=score_columns):
            scores = batch.to_pylist()
            indices = []
            for record in scores:
                index = positions.get(record["trans_num"])
                if index is None or seen[index]:
                    raise ValueError(f"{split} score keys are missing, unmatched or duplicated.")
                seen[index] = 1
                indices.append(index)
            records = features.take(pa.array(indices, type=pa.int64())).to_pylist()
            rows, activated = [], []
            for index, feature, result in zip(indices, records, scores, strict=True):
                score, band = result["risk_score"], result["risk_band"]
                if (score is not None and (type(score) is not int or not 0 <= score <= 100)
                        or band != (policy.band(score) if score is not None else None)):
                    raise ValueError("Invalid risk score or band.")
                if (not feature["card_id"] or len(feature["card_id"]) != 64
                        or any(c not in "0123456789abcdef" for c in feature["card_id"])):
                    raise ValueError("Analytics requires HMAC-style pseudonymous card identifiers.")
                if any(isinstance(value, float) and not math.isfinite(value) for value in feature.values()):
                    raise ValueError("Analytics features must use null for non-finite values.")
                packed, triggered = encode_outcomes(result["rule_results"], policy, score,
                                                    result["uncapped_points"], result["evaluated_rule_count"])
                dimensions_row = dimensions[index] if dimensions is not None else (None, None)
                rows.append((*[feature[name] for name in FEATURES], split, *dimensions_row, score, band, packed))
                activated.extend((rule, feature["trans_num"]) for rule in triggered)
                count[band or "unscored"] += 1
            with db:
                db.executemany(statement, rows)
                db.executemany("INSERT INTO triggered_rules VALUES (?, ?)", activated)
    if not all(seen):
        raise ValueError(f"{split} features have unmatched score keys.")
    return {"rows": len(positions), "risk_bands": dict(count), "merchant_projection": dimensions is not None,
            "raw_projection_sha256": raw_digest}


def build_analytics(output, sources, manifest_path, policy_path, case_path, batch_size=10_000):
    """Publish a validated standalone snapshot without touching case history."""
    if type(batch_size) is not int or batch_size < 1:
        raise ValueError("Batch size must be a positive integer.")
    started = perf_counter()
    protected = [manifest_path, policy_path, case_path, *(path for split in sources.values() for path in split.values() if path)]
    protect_destination(output, protected)
    manifest = evaluation_manifest(manifest_path)
    policy_text = policy_path.read_text(encoding="utf-8")
    policy = frozen_policy(policy_text)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".analytics-", dir=output.parent) as work:
        staged = Path(work) / "analytics.sqlite"
        with closing(sqlite3.connect(staged)) as db:
            db.execute("PRAGMA cache_size=-262144")
            initialize(db)
            splits = {
                split: load_split(db, split, sources[split], manifest[split], policy, batch_size)
                for split in ("train", "test")
            }
            with db:
                entries = {"policy_json": policy_text, "policy_sha256": policy.fingerprint,
                           "policy_version": policy.version, "input_sha256": json.dumps(manifest),
                           "raw_projection_sha256": json.dumps({
                               split: info["raw_projection_sha256"] for split, info in splits.items()
                               if info["raw_projection_sha256"] is not None
                           })}
                db.executemany("INSERT INTO provenance VALUES (?, ?)", entries.items())
            db.executescript(INDEXES + "ANALYZE;")
            counts = db.execute("SELECT COUNT(*), COUNT(DISTINCT card_id) FROM transactions").fetchone()
            if counts[0] != sum(item["rows"] for item in splits.values()):
                raise ValueError("Stored transaction count does not reconcile.")
            if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("Analytics SQLite integrity check failed.")
            indexes = [row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='index' AND sql IS NOT NULL ORDER BY name")]
        protect_destination(output, protected)
        validate_snapshot_sidecars(output)
        os.replace(staged, output)
    return {"rows": counts[0], "cards": counts[1], "splits": splits, "indexes": indexes,
            "policy_sha256": policy.fingerprint, "database_bytes": output.stat().st_size,
            "build_seconds": perf_counter() - started}
