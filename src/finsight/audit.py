"""Local investigation cases and transactional application audit history."""

import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path

from .database import CASE_ID, open_analytics
from .investigation import page_bounds

TRANSITIONS = {"Open": "Under Review", "Under Review": "Resolved"}
PREVENT_EVENT_REPLACEMENT = """
    CREATE TRIGGER IF NOT EXISTS events_no_replace BEFORE INSERT ON case_events
    WHEN EXISTS (SELECT 1 FROM case_events WHERE id = NEW.id)
    BEGIN SELECT RAISE(ABORT, 'Audit events are append only'); END;
"""


@contextmanager
def open_cases(path, *, read_only=False):
    """Read a case store or open it for writes, initializing or upgrading as needed."""
    path = Path(path)
    existed = path.exists()
    if not read_only:
        path.parent.mkdir(parents=True, exist_ok=True)
    location = f"{path.resolve().as_uri()}?mode=ro" if read_only else path
    with closing(sqlite3.connect(location, uri=read_only)) as db:
        version = db.execute("PRAGMA application_id").fetchone()[0]
        if not read_only and version == 0 and not existed:
            db.executescript(f"""
                BEGIN IMMEDIATE;
                PRAGMA application_id={CASE_ID};
                PRAGMA user_version=1;
                CREATE TABLE IF NOT EXISTS cases (
                    id INTEGER PRIMARY KEY, trans_num TEXT NOT NULL UNIQUE,
                    status TEXT NOT NULL CHECK (status IN ('Open', 'Under Review', 'Resolved')),
                    investigator TEXT, disposition TEXT, created_utc TEXT NOT NULL, updated_utc TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS case_events (
                    id INTEGER PRIMARY KEY, case_id INTEGER NOT NULL REFERENCES cases(id),
                    action TEXT NOT NULL, previous_state TEXT, new_state TEXT NOT NULL,
                    actor TEXT NOT NULL, event_utc TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS case_events_order ON case_events(case_id, id);
                CREATE INDEX IF NOT EXISTS case_status_order ON cases(status, id DESC);
                CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON case_events
                BEGIN SELECT RAISE(ABORT, 'Audit events are append only'); END;
                CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON case_events
                BEGIN SELECT RAISE(ABORT, 'Audit events are append only'); END;
                {PREVENT_EVENT_REPLACEMENT}
                COMMIT;
            """)
        elif version != CASE_ID or db.execute("PRAGMA user_version").fetchone()[0] != 1:
            raise ValueError("Unsupported case database.")
        if not read_only and db.execute(
            "SELECT 1 FROM sqlite_schema WHERE type='trigger' AND name='events_no_replace' "
            "AND tbl_name='case_events'"
        ).fetchone() is None:
            db.execute(PREVENT_EVENT_REPLACEMENT)
        db.execute("PRAGMA foreign_keys=ON")
        db.row_factory = sqlite3.Row
        yield db


def required_text(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be nonempty text.")
    return value.strip()


def utc_now():
    return datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def add_event(db, case_id, action, previous, current, actor, stamp):
    db.execute(
        "INSERT INTO case_events(case_id, action, previous_state, new_state, actor, event_utc) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (case_id, action, json.dumps(previous) if previous is not None else None,
         json.dumps(current), actor, stamp),
    )


def create_case(db, analytics_path, trans_num, actor):
    actor = required_text(actor, "Actor")
    with open_analytics(analytics_path) as analytics:
        if analytics.execute("SELECT 1 FROM transactions WHERE trans_num=?", (trans_num,)).fetchone() is None:
            raise ValueError("Transaction is absent from the analytics snapshot.")
    with db:
        stamp = utc_now()
        cursor = db.execute(
            "INSERT INTO cases(trans_num,status,created_utc,updated_utc) VALUES (?,'Open',?,?) "
            "ON CONFLICT(trans_num) DO NOTHING", (trans_num, stamp, stamp),
        )
        if cursor.rowcount != 1:
            raise ValueError("A case already exists for the transaction.")
        case_id = cursor.lastrowid
        add_event(db, case_id, "case_created", None, {"status": "Open"}, actor, stamp)
    return case_id


def get_case(db, case_id):
    row = db.execute("SELECT * FROM cases WHERE id=?", (case_id,)).fetchone()
    return dict(row) if row else None


def case_revision(db, case_id):
    """Use the last append-only event as the revision of an existing case."""
    return db.execute("SELECT COALESCE(MAX(id), 0) FROM case_events WHERE case_id=?", (case_id,)).fetchone()[0]


def list_cases(db, *, status=None, limit=50, offset=0):
    page_bounds(limit, offset)
    if status is not None and status not in ("Open", "Under Review", "Resolved"):
        raise ValueError("Unsupported case status.")
    where = " WHERE status=?" if status is not None else ""
    args = (status,) if status is not None else ()
    return [dict(row) for row in db.execute(
        f"SELECT * FROM cases{where} ORDER BY id DESC LIMIT ? OFFSET ?", (*args, limit, offset),
    )]


CHANGES = {
    "status": "status_changed", "investigator": "investigator_assigned",
    "disposition": "disposition_changed", "note": "note_added",
}


def change_case(db, case_id, field, value, actor, *, expected_revision=None):
    """Apply an action and return True, or return False if the value is unchanged."""
    if field not in CHANGES:
        raise ValueError("Unsupported case action.")
    actor = required_text(actor, "Actor")
    value = required_text(value, field)
    with db:
        db.execute("BEGIN IMMEDIATE")
        case = get_case(db, case_id)
        if case is None:
            raise ValueError("Unknown case.")
        if expected_revision is not None and case_revision(db, case_id) != expected_revision:
            raise ValueError("Case changed since this form was displayed. Review the current case and submit again.")
        old = case.get(field)
        if field == "status" and TRANSITIONS.get(old) != value:
            raise ValueError("Invalid case status transition.")
        if field != "note" and old == value:
            return False
        stamp = utc_now()
        if field == "note":
            db.execute("UPDATE cases SET updated_utc=? WHERE id=?", (stamp, case_id))
        else:
            db.execute(f"UPDATE cases SET {field}=?, updated_utc=? WHERE id=?", (value, stamp, case_id))
        add_event(db, case_id, CHANGES[field], {field: old} if old is not None else None,
                  {field: value}, actor, stamp)
    return True


def case_history(db, case_id, *, limit=50, offset=0):
    page_bounds(limit, offset)
    events = []
    for row in db.execute(
        "SELECT * FROM case_events WHERE case_id=? ORDER BY id LIMIT ? OFFSET ?", (case_id, limit, offset),
    ):
        event = dict(row)
        for field in ("previous_state", "new_state"):
            if event[field] is not None:
                event[field] = json.loads(event[field])
        events.append(event)
    return events
