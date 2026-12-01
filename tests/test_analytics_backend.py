import csv
import hashlib
import json
import sqlite3

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from finsight.audit import case_history, change_case, create_case, get_case, list_cases, open_cases
from finsight.customer_analytics import card_summary, card_timeline, operational_overview, retrospective_report
from finsight.database import FEATURES, build_analytics, open_analytics
from finsight.evaluation import POLICY_SHA256, POLICY_VERSION
from finsight.investigation import Filters, card_context, search_transactions, transaction_details
from finsight.overview import build_overview, load_overview, overview_path
from finsight.paths import CONFIG_DIR
from scripts.score_risk import score_split

POLICY = CONFIG_DIR / "risk_policy.json"
CARD = "a" * 64


def fixture_row(key, time, amount):
    return {
        "trans_num": key, "card_id": CARD, "trans_date_trans_time": f"2019-01-01 00:00:{time:02d}",
        "unix_time": time, "amount": amount, "prior_count": 12, "prior_mean_amount": 20.0,
        "prior_amount_stddev": 10.0, "amount_to_prior_mean": amount / 20, "prior_count_1h": 4,
        "prior_count_24h": 12, "seconds_since_prior": 5, "merchant_familiar": False,
        "category_familiar": False, "cardholder_merchant_km": 150.0, "new_card": False,
        "insufficient_history": False,
    }


def write_manifest(path, sources):
    report = {
        "policy": {"version": POLICY_VERSION, "sha256": POLICY_SHA256},
        "splits": {
            split: {"input_sha256": {role: hashlib.sha256(inputs[role].read_bytes()).hexdigest()
                                     for role in ("features", "scores")}}
            for split, inputs in sources.items()
        },
    }
    path.write_text(json.dumps(report), encoding="utf-8")


@pytest.fixture
def snapshot(tmp_path):
    train = [fixture_row("a", 1, 20.0), fixture_row("b", 2, 200.0), fixture_row("c", 2, 50.0)]
    sources = {}
    for split, rows in (("train", train), ("test", [fixture_row("d", 3, 300.0)])):
        feature = tmp_path / f"{split}_features.parquet"
        pq.write_table(pa.Table.from_pylist(rows), feature)
        scores, _ = score_split(split, tmp_path, tmp_path, POLICY, 1)
        # Force score and raw order to differ from feature order.
        table = pq.read_table(scores)
        pq.write_table(table.take(pa.array(list(reversed(range(len(rows)))), type=pa.int64())), scores)
        raw = tmp_path / f"{split}.csv"
        with raw.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(("trans_num", "merchant", "category", "unused"))
            for row in reversed(rows):
                writer.writerow((row["trans_num"], "Shop" if row["trans_num"] != "c" else "Other", "food", "ignored"))
        sources[split] = {"features": feature, "scores": scores, "raw": raw}
    manifest = tmp_path / "evaluation_report.json"
    write_manifest(manifest, sources)
    return tmp_path / "analytics.sqlite", sources, manifest, POLICY, tmp_path / "cases.sqlite"


def test_built_snapshot_queries_explanations_and_card_metrics(snapshot):
    output, _, manifest, _, _ = snapshot
    summary = build_analytics(*snapshot, batch_size=1)
    assert (summary["rows"], summary["cards"]) == (4, 1)
    assert "tx_card_event" in summary["indexes"]
    with open_analytics(output) as db:
        first = search_transactions(db, Filters(merchant="Shop", triggered_rule="R02"), limit=1)
        second = search_transactions(db, Filters(merchant="Shop", triggered_rule="R02"), limit=1,
                                     offset=first["next_offset"])
        assert [first["rows"][0]["trans_num"], second["rows"][0]["trans_num"]] == ["d", "b"]
        assert search_transactions(db, Filters(merchant="' OR 1=1 --"))["rows"] == []
        assert search_transactions(db, Filters(split="train", displayed_from="2019-01-01T00:00:02",
                                               displayed_before="2019-01-01T00:00:03", min_score=80))["rows"][0]["trans_num"] == "b"
        with pytest.raises(ValueError, match="sorting"):
            search_transactions(db, sort="unix_time; DROP TABLE transactions")
        txn = transaction_details(db, "b")
        assert txn["risk_score"] == 100
        assert sum(rule["applied_points"] for rule in txn["rule_results"]) == 100
        assert txn["rule_results"][1]["observed_value"] == 18
        assert txn["rule_results"][1]["threshold"] == 3
        assert set(FEATURES) <= txn.keys() and "is_fraud" not in txn
        assert transaction_details(db, "missing") is None
        context = card_context(db, "b")
        assert [row["trans_num"] for row in context["strictly_prior"]] == ["a"]
        assert [row["trans_num"] for row in context["retrospective_same_time_or_later"]] == ["c", "d"]
        card = card_summary(db, CARD, split="train", limit=2)
        assert (card["transactions"], card["total_amount"], card["average_amount"]) == (3, 270, 90)
        assert card["merchant_distribution"][0]["transactions"] == 2
        assert card["mean_prior_hour_count"] == 4
        assert len(card_timeline(db, CARD, limit=2)["rows"]) == 2
        assert operational_overview(db)["transactions"] == 4
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            db.execute("DELETE FROM transactions")
    assert retrospective_report(manifest.parent, "evaluation")["policy"]["sha256"] == POLICY_SHA256


def test_cases_audit_rollback_and_refresh_persistence(snapshot):
    output, sources, manifest, policy, case_path = snapshot
    build_analytics(*snapshot)
    with open_cases(case_path) as db:
        case = create_case(db, output, "b", "synthetic-actor")
        with pytest.raises(ValueError, match="already"):
            create_case(db, output, "b", "synthetic-actor")
        with pytest.raises(ValueError, match="transition"):
            change_case(db, case, "status", "Resolved", "synthetic-actor")
        change_case(db, case, "status", "Under Review", "synthetic-actor")
        db.executescript("""
            CREATE TEMP TRIGGER fail_event BEFORE INSERT ON case_events
            BEGIN SELECT RAISE(ABORT, 'fixture failure'); END;
        """)
        with pytest.raises(sqlite3.IntegrityError, match="fixture failure"):
            change_case(db, case, "investigator", "synthetic-investigator", "synthetic-actor")
        assert get_case(db, case)["investigator"] is None
        assert len(case_history(db, case)) == 2
        db.execute("DROP TRIGGER fail_event")
        change_case(db, case, "investigator", "synthetic-investigator", "synthetic-actor")
        change_case(db, case, "note", "Synthetic review", "synthetic-actor")
        change_case(db, case, "disposition", "Synthetic closure", "synthetic-actor")
        change_case(db, case, "status", "Resolved", "synthetic-actor")
        history = case_history(db, case)
        assert [row["action"] for row in history] == [
            "case_created", "status_changed", "investigator_assigned", "note_added",
            "disposition_changed", "status_changed",
        ]
        assert history[-1]["previous_state"] == {"status": "Under Review"}
        assert all(row["event_utc"].endswith("Z") for row in history)
        with pytest.raises(sqlite3.IntegrityError, match="append only"):
            db.execute("DELETE FROM case_events")
        db.rollback()
    build_analytics(*snapshot)
    with open_cases(case_path) as db:
        assert list_cases(db, status="Resolved")[0]["id"] == case
        assert case_history(db, case) == history
    with pytest.raises(ValueError, match="protected"):
        build_analytics(case_path, sources, manifest, policy, case_path)
    with pytest.raises(ValueError, match="protected"):
        build_analytics(sources["train"]["features"], sources, manifest, policy, case_path)


@pytest.mark.parametrize(("problem", "message"), [
    ("digest", "SHA-256"), ("schema", "feature column"), ("duplicate", "duplicated"),
    ("missing", "unmatched"), ("policy", "frozen policy"),
])
def test_rejects_bad_analytics_inputs_without_replacing_snapshot(snapshot, problem, message):
    output, sources, manifest, _, _ = snapshot
    build_analytics(*snapshot)
    original = output.read_bytes()
    feature = sources["train"]["features"]
    scores = sources["train"]["scores"]
    if problem == "digest":
        with feature.open("ab") as stream:
            stream.write(b"altered")
    elif problem == "schema":
        pq.write_table(pq.read_table(feature).drop(["card_id"]), feature)
    elif problem == "duplicate":
        pq.write_table(pq.read_table(feature).take(pa.array([0, 0, 2])), feature)
    elif problem == "missing":
        pq.write_table(pq.read_table(scores).slice(0, 2), scores)
        # Preserve row counts to exercise keyed reconciliation rather than count rejection.
        table = pq.read_table(scores)
        row = table.slice(0, 1).set_column(0, "trans_num", pa.array(["unknown"]))
        pq.write_table(pa.concat_tables([table, row]), scores)
    else:
        table = pq.read_table(scores)
        pq.write_table(table.replace_schema_metadata({**table.schema.metadata, b"policy_sha256": b"invalid"}), scores)
    if problem != "digest":
        write_manifest(manifest, sources)
    with pytest.raises(ValueError, match=message):
        build_analytics(*snapshot)
    assert output.read_bytes() == original


def test_overview_aggregates_distinct_cards_and_binds_to_raw_and_policy(snapshot):
    output, sources, _, _, _ = snapshot
    build_analytics(*snapshot)
    raw = {split: inputs["raw"] for split, inputs in sources.items()}
    result = build_overview(output, raw_paths=raw)
    combined = load_overview(output)
    train = load_overview(output, scope="train")
    test = load_overview(output, scope="test")
    assert (combined["transactions"], combined["cards"], combined["total_amount"]) == (4, 1, 570)
    assert (train["transactions"], test["transactions"], train["cards"], test["cards"]) == (3, 1, 1, 1)
    assert (combined["average_amount"], combined["alerts"], combined["alert_percentage"]) == (142.5, 4, 100)
    assert combined["risk_bands"]["critical"] == 3
    assert combined["rule_counts"]["R02"] == {"activated": 3, "available": 4, "unavailable": 0}
    assert combined["monthly_trends"][0]["displayed_month"] == "2019-01"
    assert combined["monthly_trends"][0]["total_amount"] == 570
    hashes = {split: hashlib.sha256(path.read_bytes()).hexdigest() for split, path in raw.items()}
    assert result["raw_projection"] == {"current_csv_sha256": hashes, "recorded_at_projection_sha256": hashes}
    assert result["provenance"]["policy_sha256"] == POLICY_SHA256


def test_overview_rejects_stale_metadata_and_snapshot_after_refresh(snapshot):
    output, sources, _, _, _ = snapshot
    build_analytics(*snapshot)
    raw = {split: inputs["raw"] for split, inputs in sources.items()}
    build_overview(output, raw_paths=raw)
    path = overview_path(output)
    original = path.read_text(encoding="utf-8")
    content = json.loads(original)
    content["provenance"]["policy_sha256"] = "mismatch"
    path.write_text(json.dumps(content), encoding="utf-8")
    with pytest.raises(ValueError, match="provenance"):
        load_overview(output)
    path.write_text(original, encoding="utf-8")
    build_analytics(*snapshot)
    with pytest.raises(ValueError, match="Stale"):
        load_overview(output)
    build_overview(output, raw_paths=raw)
    assert load_overview(output)["transactions"] == 4


def assert_replacement_blocked(db, case, original):
    db.execute("PRAGMA recursive_triggers=OFF")
    for command in ("INSERT OR REPLACE", "REPLACE"):
        with pytest.raises(sqlite3.IntegrityError, match="append only"), db:
            db.execute(
                f"{command} INTO case_events(id,case_id,action,new_state,actor,event_utc) "
                "VALUES (?,?,?,?,?,?)",
                (original["id"], case, "replacement", "{}", "replacement", original["event_utc"]),
            )
        assert case_history(db, case)[0] == original


def test_new_case_store_blocks_replacement_and_allows_generated_ids(snapshot):
    output, _, _, _, case_path = snapshot
    build_analytics(*snapshot)
    with open_cases(case_path) as db:
        case = create_case(db, output, "a", "synthetic-actor")
        original = case_history(db, case)[0]
        assert_replacement_blocked(db, case, original)
        change_case(db, case, "note", "Synthetic note", "synthetic-actor")
        first, second = case_history(db, case)
        assert first == original and second["id"] > first["id"]


def test_legacy_case_store_migrates_in_place_without_losing_history(snapshot):
    output, _, _, _, case_path = snapshot
    build_analytics(*snapshot)
    with open_cases(case_path) as db:
        case = create_case(db, output, "a", "synthetic-actor")
        change_case(db, case, "note", "Legacy synthetic note", "synthetic-actor")
        original = case_history(db, case)
        state = get_case(db, case)
        db.execute("DROP TRIGGER events_no_replace")
    with open_cases(case_path) as db:
        assert get_case(db, case) == state
        assert case_history(db, case) == original
        assert_replacement_blocked(db, case, original[0])
        change_case(db, case, "note", "Post-migration note", "synthetic-actor")
    with open_cases(case_path) as db:
        assert case_history(db, case)[:2] == original
        assert case_history(db, case)[2]["new_state"] == {"note": "Post-migration note"}


@pytest.mark.parametrize("suffix", ["-wal", "-journal", "-shm"])
def test_existing_sidecars_block_refresh_and_overview_without_modification(snapshot, suffix):
    output, sources, _, _, _ = snapshot
    build_analytics(*snapshot)
    build_overview(output, raw_paths={split: inputs["raw"] for split, inputs in sources.items()})
    original = output.read_bytes()
    sidecar = output.with_name(output.name + suffix)
    sidecar.write_bytes(b"synthetic sidecar")
    with pytest.raises(ValueError, match="Close connections"):
        build_analytics(*snapshot)
    with pytest.raises(ValueError, match="Close connections"):
        load_overview(output)
    assert output.read_bytes() == original
    assert sidecar.read_bytes() == b"synthetic sidecar"


def test_late_sidecar_blocks_publication_and_clean_refresh_succeeds(snapshot, monkeypatch):
    from finsight import database

    output, _, _, _, _ = snapshot
    build_analytics(*snapshot)
    stamp = output.stat().st_mtime_ns
    original = output.read_bytes()
    sidecar = output.with_name(output.name + "-wal")
    load = database.load_split

    def load_with_late_sidecar(db, split, *args):
        result = load(db, split, *args)
        if split == "test":
            sidecar.write_bytes(b"late synthetic sidecar")
        return result

    with monkeypatch.context() as patch:
        patch.setattr(database, "load_split", load_with_late_sidecar)
        with pytest.raises(ValueError, match="Close connections"):
            build_analytics(*snapshot)
    assert output.read_bytes() == original and output.stat().st_mtime_ns == stamp
    assert sidecar.read_bytes() == b"late synthetic sidecar"
    sidecar.unlink()
    assert build_analytics(*snapshot)["rows"] == 4
    assert not sidecar.exists()
