# FinSight: three-minute demonstration

This walkthrough uses real computed results from the simulated Sparkov dataset. It is a presentation guide, not a claim that every interaction has been browser-tested.

## Before presenting

Follow the README pipeline and launch commands. Use a fresh disposable case store; never demonstrate against actual case records. In Windows Command Prompt, choose a new, unused file path:

```cmd
set "FINSIGHT_CASE_DATABASE=%TEMP%\finsight-recruiter-demo-cases.sqlite"
python -m streamlit run dashboard/app.py
```

If that demo file already exists, choose another name. Do not delete or overwrite an existing store. Clear the environment variable after stopping the demo with `set "FINSIGHT_CASE_DATABASE="`.

## 0:00–0:35 — What the system does

Open Executive Overview, Combined scope. Explain: “FinSight turns transaction behavior into explainable screening alerts and a human investigation workflow.” Show 1,852,394 transactions and 30,478 alerts. Explain that exposure means signed transaction amounts on alerts, not financial losses prevented.

## 0:35–1:15 — From alert to evidence

Choose Review alerts. In Risk Monitor, inspect a flagged transaction. Show its rule explanations and the contribution to its risk score. The score is an illustrative rules score, not a fraud probability. Show that full transaction identifiers remain available in details and exports.

## 1:15–1:40 — Behavioral context

Open the transaction's card analytics. Explain prior-history features and the card timeline. A card pseudonym is not necessarily one unique customer. Current calendar filters use displayed timestamps, while behavioral ordering uses canonical Unix time.

## 1:40–2:15 — Human review

In the disposable case store, open a case from the selected transaction. Assign a pseudonymous investigator, add an evidence note, then explicitly move Open → Under Review → Resolved. Show the appended audit history. Explain that stale forms are rejected rather than silently applying a different action.

## 2:15–2:40 — Data integrity

Open Data Quality Centre. Show matching profiled and feature counts, zero exclusions, and clock reconciliation. Explain that report pairs must share input provenance; incompatible pairs are withheld.

## 2:40–3:00 — Honest evaluation

Open Risk Engine Evaluation, held-out testing, score ≥30. Show precision 12.49%, recall 44.57%, and 7,652 alerts. Explain the tradeoff: the amount-only baseline has greater recall, while FinSight has fewer alerts and higher precision and F1 at this operating point. Scenario benefits are hypothetical.

## Interview discussion

Be ready to explain chronological leakage prevention, label separation, one-to-one evaluation joins, bounded SQLite queries, optimistic case concurrency, provenance checks, test coverage limits and the difference between a portfolio application and production SaaS.

Screenshots in the README are captures of the actual local application, not generated design mockups. A recording is not included.
