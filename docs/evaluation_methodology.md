# Frozen risk evaluation methodology

FinSight evaluates the original chronological Sparkov train and test splits separately. Training results are descriptive. Testing is held-out evaluation of the fixed policy and the online feature replay, where earlier observed test transaction attributes can inform later features. Sparkov is simulated. These results do not establish performance on real banking transactions or on a wholly unseen-card cohort.

## Frozen configuration and integrity

The policy is `illustrative-v2` with SHA-256 fingerprint `221d1c85f28464ce12b5b7ff123abe17d88c97331e94c0ab79620d75bfb4d64d`. The evaluation reads the [existing scoring policy](risk_policy.md), verifies its embedded version, split, fingerprint, and policy JSON in each score file, and replays every score, band, and rule explanation with the frozen scoring function. Both split replays must pass before either label file is opened. Feature and score rows align by unique `trans_num`, and the later label join uses the same key within each split. Null, duplicate, or unmatched keys, shared train/test transaction IDs, and invalid binary labels stop publication.

The evaluation and financial reports share an evaluation build ID, configuration hashes, and per-split feature, score, and label SHA-256 hashes and row counts. The policy fingerprint hashes canonical policy JSON. File hashes identify exact input bytes. The dashboard checks both reports' provenance, split scopes, and alert counts at each operating point before showing or exporting results. Regenerate both reports with one invocation of `evaluate_risk.py` if either report predates shared provenance or if the reports come from different builds.

The predeclared primary operating point is score **≥30**. Secondary points are **≥60** and **≥80**. The illustrative amount-only baseline alerts at a finite current amount **≥200 source currency units**. The always-legitimate baseline emits zero alerts. Thresholds are fixed operational comparisons. Keep the test labels separate from policy development and reserve a new, untouched holdout for any future evaluation of a tuned policy.

## Classification and ranking

The confusion matrix counts detected fraud (TP), legitimate alerts (FP), missed fraud (FN), and correctly unflagged legitimate transactions (TN). An alert creates one unit of investigation workload. Operational metrics include every row. An unscored FinSight row receives no alert, so a fraudulent unscored row contributes a false negative. The report shows legitimate and fraudulent unscored counts separately. The amount baseline treats a missing or non-finite amount as no alert.

Precision is TP divided by alerts. Recall is TP divided by fraud labels. F1 is the harmonic combination of precision and recall, computed as `2TP / (2TP + FP + FN)`. Accuracy is the fraction of correct classifications. Specificity is the legitimate fraction correctly unflagged. False-positive and false-negative rates divide false alerts and missed fraud by their respective actual class counts. Balanced accuracy averages recall and specificity. Alert percentage is the proportion of all records sent to investigation. Lift divides precision by fraud prevalence. Zero denominators produce JSON null. Class imbalance can make accuracy high even if a policy detects little fraud.

Ranking uses the discrete 0–100 score, with ties preserved and unscored rows excluded and counted. ROC-AUC describes how often higher scores rank a fraudulent transaction above a legitimate one, with half credit for ties. The ROC curve plots recall against false-positive rate. The precision-recall curve plots precision against recall and is particularly informative when fraud is rare. Average precision weights precision by recall increments. Trapezoidal PR-AUC linearly interpolates between adjacent curve points before integrating. The two measures can differ materially. A single-class or empty scored subset yields null curves and ranking metrics. The initial ROC threshold is represented by null for positive infinity. Scores have no probability calibration.

## Financial assumptions

Amounts remain in source currency units. Finite nonnegative amounts enter monetary totals. Negative, missing, and non-finite amounts are counted as exclusions from those totals and retain their transactions in classification and investigation workload. Monetary sums use binary64 arithmetic. Fraud amount capture is the share of eligible fraud-labeled amount flagged. Flagged amount measures exposure associated with alerts. Actual recovery and prevented loss are unobserved.

| Scenario | Cost per alert | Extra cost per false alert | Fraud loss fraction | Recovery fraction on flagged modeled loss |
| --- | ---: | ---: | ---: | ---: |
| Favorable | 1 | 0 | 1.00 | 0.75 |
| Reference | 3 | 2 | 0.80 | 0.50 |
| Conservative | 5 | 5 | 0.50 | 0.25 |

The [default assumptions](../config/evaluation_costs.json) were set before held-out labels were accessed. The no-alert reference loss is total fraud-labeled amount times the assumed loss fraction. Modeled recovery equals flagged fraud-labeled amount times the loss and recovery fractions. Missed modeled loss and residual flagged loss are separate amounts. Total modeled cost adds these two losses, one investigation cost per alert, and only the incremental cost for a false alert. Net modeled benefit versus no alerts is modeled recovery less the two alert-related costs. These scenarios illustrate sensitivity to assumptions and provide no evidence of real savings.
