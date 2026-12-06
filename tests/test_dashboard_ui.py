import sqlite3
from contextlib import closing

import pytest
from streamlit.testing.v1 import AppTest

from dashboard import cases_page, common
from finsight.audit import case_history, change_case, create_case, get_case, open_cases
from finsight.database import ANALYTICS_ID, SCHEMA_VERSION


def test_transaction_table_prioritizes_risk_metrics_and_exports_full_ids(monkeypatch):
    transaction_id = "a" * 64
    row = {
        "trans_num": transaction_id,
        "trans_date_trans_time": "2020-12-31 23:59:59",
        "card_id": "card-pseudonym",
        "amount": 1234.5,
        "risk_score": 85,
        "risk_band": "critical",
        "merchant": "merchant",
        "category": "category",
        "split": "test",
    }
    displayed = {}
    exports = []

    def capture_dataframe(frame, **kwargs):
        displayed["frame"] = frame.copy()

    monkeypatch.setattr(common.st, "dataframe", capture_dataframe)
    monkeypatch.setattr(common.st, "download_button", lambda *args, **kwargs: exports.append(args[1]))

    frame = common.transaction_table([row])
    common.csv_download(frame, "transactions.csv")

    assert list(displayed["frame"].columns[:4]) == ["amount", "risk_score", "risk_band", "trans_num"]
    assert displayed["frame"].loc[0, "trans_num"] == transaction_id
    assert transaction_id.encode() in exports[0]


@pytest.mark.parametrize("existing_store", [False, True])
def test_empty_investigation_view_shows_case_creation_form(monkeypatch, tmp_path, existing_store):
    case_path = tmp_path / "cases.sqlite"
    if existing_store:
        with cases_page.open_cases(case_path):
            pass
    monkeypatch.setattr(cases_page, "CASES", case_path)

    app = AppTest.from_string(
        "from dashboard.cases_page import render_cases\nrender_cases()"
    ).run()

    assert not app.exception
    assert app.info[0].title == "No investigation cases have been recorded"
    assert "first case" in app.info[0].value
    assert {widget.label for widget in app.text_input} >= {"Transaction ID", "Analyst ID"}
    assert app.form_submit_button[0].label == "Create case"
    assert case_path.exists() is existing_store


@pytest.fixture
def investigation(monkeypatch, tmp_path):
    analytics = tmp_path / "analytics.sqlite"
    with closing(sqlite3.connect(analytics)) as db:
        db.executescript(f"""
            PRAGMA application_id={ANALYTICS_ID};
            PRAGMA user_version={SCHEMA_VERSION};
            CREATE TABLE transactions (trans_num TEXT PRIMARY KEY);
            INSERT INTO transactions VALUES ('synthetic');
        """)
    case_path = tmp_path / "cases.sqlite"
    with open_cases(case_path) as db:
        case_id = create_case(db, analytics, "synthetic", "case-creator")
    monkeypatch.setattr(cases_page, "CASES", case_path)
    app = AppTest.from_string("from dashboard.cases_page import render_cases\nrender_cases()", default_timeout=15)
    app.query_params["case"] = str(case_id)
    return app, case_path, case_id


def submit_action(app, actor="first-analyst"):
    next(widget for widget in app.text_input if widget.label == "Acting analyst ID").set_value(actor)
    next(button for button in app.form_submit_button if button.label == "Record action").click().run()


@pytest.mark.parametrize("concurrent_status", ["Under Review", "Resolved"])
def test_stale_status_form_is_rejected_without_changing_case_or_audit(investigation, concurrent_status):
    app, case_path, case_id = investigation
    app.run().selectbox(key=f"case_{case_id}_action").set_value("status").run()
    assert any(text.value == "Open → Under Review" for text in app.markdown)
    with open_cases(case_path) as db:
        assert change_case(db, case_id, "status", "Under Review", "second-analyst")
        if concurrent_status == "Resolved":
            assert change_case(db, case_id, "status", "Resolved", "second-analyst")
        before = get_case(db, case_id), case_history(db, case_id)

    submit_action(app)

    assert not app.exception and not app.success
    assert "changed since this form was displayed" in app.error[0].value
    with open_cases(case_path, read_only=True) as db:
        assert before == (get_case(db, case_id), case_history(db, case_id))


def test_unchanged_assignment_is_a_no_op_with_distinct_feedback(investigation):
    app, case_path, case_id = investigation
    app.run()
    next(widget for widget in app.text_input if widget.label == "Investigator ID").set_value("investigator")
    submit_action(app)
    assert app.success[0].value == "Case action recorded."
    with open_cases(case_path, read_only=True) as db:
        before = get_case(db, case_id), case_history(db, case_id)

    next(widget for widget in app.text_input if widget.label == "Investigator ID").set_value("investigator")
    submit_action(app)

    assert not app.exception and not app.error and not app.success
    assert "No audit event was recorded" in app.info[0].value
    with open_cases(case_path, read_only=True) as db:
        assert before == (get_case(db, case_id), case_history(db, case_id))


def test_assignment_form_rejects_concurrent_case_activity(investigation):
    app, case_path, case_id = investigation
    app.run()
    with open_cases(case_path) as db:
        assert change_case(db, case_id, "note", "Concurrent note", "second-analyst")
        before = get_case(db, case_id), case_history(db, case_id)

    next(widget for widget in app.text_input if widget.label == "Investigator ID").set_value("investigator")
    submit_action(app)

    assert not app.exception and not app.success
    assert "changed since this form was displayed" in app.error[0].value
    with open_cases(case_path, read_only=True) as db:
        assert before == (get_case(db, case_id), case_history(db, case_id))


def test_viewing_legacy_cases_defers_migration_until_a_write(investigation):
    app, case_path, case_id = investigation
    with open_cases(case_path) as db:
        db.execute("DROP TRIGGER events_no_replace")
    before = case_path.read_bytes()

    app.run()

    assert not app.exception
    assert case_path.read_bytes() == before
    with open_cases(case_path, read_only=True) as db:
        assert len(case_history(db, case_id)) == 1
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            db.execute("DELETE FROM cases")
    next(widget for widget in app.text_input if widget.label == "Investigator ID").set_value("investigator")
    submit_action(app)
    assert app.success[0].value == "Case action recorded."
    with open_cases(case_path, read_only=True) as db:
        assert db.execute("SELECT 1 FROM sqlite_schema WHERE name='events_no_replace'").fetchone()
        assert len(case_history(db, case_id)) == 2
