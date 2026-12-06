# Transaction investigation and case history

Use the analytics snapshot to search by transaction ID or select a filtered result. Review the stored score, policy fingerprint, rule outcomes, amounts, and strictly prior history. The contextual window labels same-time and later transactions as retrospective. A risk alert is a triage signal. Analyst disposition records a decision and carries no evaluation label.

## Case service

`open_cases` initializes or opens a separate local SQLite file, conventionally `data/processed/cases.sqlite`. `create_case` checks that the transaction exists in the analytics snapshot. One case can be opened per transaction key. Cases remain retrievable by ID and through bounded, status-filtered lists even if a future snapshot drops their transaction. The transaction link is an application-level reference across database files.

The permitted status sequence is **Open → Under Review → Resolved**. A case can be assigned an investigator identifier and receive notes or analyst dispositions. Assignments and dispositions can be updated, and notes append to case history. A resolved case is terminal for status transitions. Use pseudonymous actor and investigator identifiers. Keep personal details, card numbers, and secrets out of analyst-entered notes.

## Audit and persistence

The `cases` table stores current state. The `case_events` table has a foreign key to `cases` and an index on case ID and event ID. Creation, assignment, status, note, and disposition events record a UTC timestamp, actor, action, and JSON prior and new state where applicable. Notes are stored in their audit events. Case and audit writes commit together, and a failure rolls both back. The dashboard binds each form to the last audit event ID it displayed and to the exact status transition shown. The action checks that revision inside `BEGIN IMMEDIATE` before making any changes. If another action moved the case on, the analyst must review the current case and submit again. Repeating the current assignment or disposition returns a no-op and writes no audit event.

SQLite triggers reject updates, deletes, and inserts that reuse an existing audit event ID. This covers `INSERT OR REPLACE` and `REPLACE INTO` even when recursive triggers are disabled. Ordinary appends continue to use generated IDs. Dashboard views use `open_cases(..., read_only=True)` and leave schema upgrades to the write connection opened for a submission. That connection installs the replacement guard in a valid legacy case store before processing the action. Existing cases, notes, and events remain in their tables. A database administrator can alter the file or schema. These triggers provide application-level integrity protection.

The automated synthetic workflow demonstrates case creation, review, assignment, a note, disposition, resolution, rollback after an injected audit failure, and persistence through an analytics rebuild. The full Sparkov build creates no case activity.

```python
from finsight.audit import case_history, change_case, create_case, open_cases

with open_cases(synthetic_case_path) as db:
    case_id = create_case(db, synthetic_analytics_path, synthetic_transaction_id, "analyst-01")
    change_case(db, case_id, "status", "Under Review", "analyst-01")
    change_case(db, case_id, "investigator", "investigator-01", "analyst-01")
    change_case(db, case_id, "note", "Synthetic review complete", "analyst-01")
    change_case(db, case_id, "disposition", "Synthetic closure", "analyst-01")
    change_case(db, case_id, "status", "Resolved", "analyst-01")
    events = case_history(db, case_id, limit=20)
```
