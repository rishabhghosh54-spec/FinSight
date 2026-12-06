"""Investigation UI backed by the existing case and append-only audit service."""

import sqlite3

import pandas as pd
import streamlit as st

from finsight.audit import (
    TRANSITIONS, case_history, case_revision, change_case, create_case, get_case, list_cases, open_cases,
)

from dashboard.common import (
    ANALYTICS, CASES, PAGE_SIZE, csv_download, heading, json_download, navigate, page_offset, pager,
)

STATUSES = ["Open", "Under Review", "Resolved"]


def create_case_form(*, expanded=False):
    with st.expander("Open a case", expanded=expanded or bool(st.query_params.get("transaction"))):
        st.caption("Use a pseudonymous analyst identifier. Keep personal details and secrets out of case fields.")
        with st.form("create_case"):
            transaction = st.text_input("Transaction ID", value=st.query_params.get("transaction", ""))
            actor = st.text_input("Analyst ID")
            submit = st.form_submit_button("Create case", type="primary")
        if submit:
            if not transaction.strip() or not actor.strip():
                st.error("Enter a transaction ID and analyst ID.")
                return
            try:
                with open_cases(CASES) as db:
                    case_id = create_case(db, ANALYTICS, transaction.strip(), actor)
            except (ValueError, sqlite3.Error) as exc:
                st.error(str(exc))
            else:
                st.session_state["case_notice"] = ("success", f"Case #{case_id} opened.")
                navigate("investigation-centre", case=str(case_id))


def submit_case_action(case_id, revision, action, target, actor_key, value_key):
    actor = st.session_state.get(actor_key, "")
    value = target if action == "status" else st.session_state.get(value_key, "")
    try:
        with open_cases(CASES) as db:
            changed = change_case(db, case_id, action, value, actor, expected_revision=revision)
    except (ValueError, sqlite3.Error) as exc:
        notice = ("error", f"Case action rejected. {exc}")
    else:
        notice = ("success", "Case action recorded.") if changed else (
            "info", "No change. The case already has that value. No audit event was recorded."
        )
    st.session_state["case_notice"] = notice


def update_case(case, revision):
    with st.expander("Record a case action", expanded=True):
        actions = {"investigator": "Assign investigator", "note": "Add note", "disposition": "Record disposition"}
        target = TRANSITIONS.get(case["status"])
        if target:
            actions["status"] = f"Move to {target}"
        prefix = f"case_{case['id']}"
        action = st.selectbox("Action", list(actions), format_func=actions.__getitem__, key=f"{prefix}_action")
        form = f"{prefix}_{revision}_{action}"
        actor_key, value_key = f"{form}_actor", f"{form}_value"
        with st.form(form, clear_on_submit=True):
            st.text_input("Acting analyst ID", help="Use a pseudonymous identifier.", key=actor_key)
            if action == "status":
                st.write(f"{case['status']} → {target}")
            elif action == "investigator":
                st.text_input("Investigator ID", help="Use a pseudonymous identifier.", key=value_key)
            else:
                label = "Note" if action == "note" else "Analyst disposition"
                st.text_area(label, help="Keep personal details and secrets out of this field.", key=value_key)
            # The callback receives the revision and target of the rendered form, before rerendering.
            st.form_submit_button("Record action", on_click=submit_case_action,
                                  args=(case["id"], revision, action, target, actor_key, value_key))


def show_case(case, revision, events, offset):
    st.subheader(f"Case #{case['id']} · {case['status']}")
    st.text(f"Transaction ID · {case['trans_num']}")
    st.text(f"Investigator · {case['investigator'] or 'Unassigned'}")
    st.text(f"Disposition · {case['disposition'] or 'None recorded'}")
    st.caption(f"Created {case['created_utc']} · Updated {case['updated_utc']} · UTC")
    if st.button("Inspect linked transaction"):
        navigate("transaction-explorer", transaction=case["trans_num"])
    update_case(case, revision)
    st.subheader("Audit history")
    if events:
        displayed = events[:PAGE_SIZE]
        frame = pd.DataFrame(displayed, columns=["id", "event_utc", "actor", "action"])
        frame["old value"] = [next(iter((event["previous_state"] or {}).values()), None) for event in displayed]
        frame["new value"] = [next(iter(event["new_state"].values()), None) for event in displayed]
        st.dataframe(frame, hide_index=True)
        json_download({"case": case, "events": displayed}, "case-history.json", "Export case and displayed events (JSON)")
    else:
        st.caption("No audit events on this page.")
    pager("history", offset, offset + PAGE_SIZE if len(events) > PAGE_SIZE else None)


def render_cases():
    heading("Investigation Centre", "Triage transaction cases and review the recorded analyst actions.")
    if notice := st.session_state.pop("case_notice", None):
        level, message = notice
        {"success": st.success, "info": st.info, "error": st.error}[level](message)
    has_cases = False
    if CASES.exists():
        with open_cases(CASES, read_only=True) as db:
            has_cases = bool(list_cases(db, limit=1))
    if not has_cases:
        st.info(
            "Enter a transaction ID and analyst ID below to open the first case.",
            title="No investigation cases have been recorded",
        )
        create_case_form(expanded=True)
        return

    create_case_form()
    st.subheader("Case queue")
    status, identifier = st.columns(2)
    selected = status.selectbox("Case status", [None, *STATUSES], format_func=lambda value: value or "All statuses")
    incoming = st.query_params.get("case", "")
    case_id = identifier.text_input("Open case by ID", value=incoming)
    key = "cases"
    offset = page_offset(key, selected)
    with open_cases(CASES, read_only=True) as db:
        cases = list_cases(db, status=selected, limit=PAGE_SIZE + 1, offset=offset)
    if cases:
        frame = pd.DataFrame(cases[:PAGE_SIZE])
        st.dataframe(frame, hide_index=True)
        csv_download(frame, "cases.csv")
        selected_case = st.selectbox("Case to review", frame["id"].tolist(), index=None, key="cases_selection")
        if selected_case and st.button("Open selected case"):
            navigate("investigation-centre", case=str(selected_case))
    else:
        st.info("No cases match this page and status.")
    pager(key, offset, offset + PAGE_SIZE if len(cases) > PAGE_SIZE else None)

    if not case_id.strip():
        return
    if not case_id.isascii() or not case_id.isdecimal() or len(case_id) > 19 or not 0 < int(case_id) < 2**63:
        st.warning("Enter a valid positive case ID.")
        return
    case_id = int(case_id)
    history_offset = page_offset("history", case_id)
    with open_cases(CASES, read_only=True) as db:
        db.execute("BEGIN")
        case = get_case(db, case_id)
        if case:
            revision = case_revision(db, case_id)
            events = case_history(db, case_id, limit=PAGE_SIZE + 1, offset=history_offset)
    if not case:
        st.warning("No case was found for that ID.")
        return
    show_case(case, revision, events, history_offset)
