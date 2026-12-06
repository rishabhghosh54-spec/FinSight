# Public deployment

The public entry point is `cloud_app.py`. The complete local application remains `dashboard/app.py`.

## Hosting configuration

- Service: Streamlit Community Cloud, free tier.
- Repository: `rishabhghosh54-spec/FinSight`
- Branch: `main`
- Main file: `cloud_app.py`
- Python: 3.12
- No application secrets or paid services are required.

A live URL will be added only after a successful hosted startup and browser verification.

## Verified data bundle

The public demo uses the full verified Sparkov-derived analytics snapshot and matching overview and report pairs. It does not substitute a sample while showing full-data totals.

Release asset: `finsight-v1-public-data.zip` on `v1.0.0`.

- Compressed size: 812,809,031 bytes.
- SHA-256: `44452ed087eb27cb9775155b61b294ffc9d9e69c17afbb1875e5cbeef17bb1ea`.
- Snapshot size: 2,129,776,640 bytes.
- Includes the analytics snapshot, overview JSON and four provenance-matched reports.
- Excludes raw CSVs, card pseudonymization keys, credentials and actual investigation case records.

The owner explicitly approved public distribution of this bundle. Transaction-level pseudonymous simulated data is downloadable; this is not an aggregate-only release.

The first cold start downloads approximately 813 MB and needs at least 4.4 GB free disk during installation. The installer streams the archive, verifies its pinned hash, permits only six expected data members plus a manifest, verifies each member, and checks snapshot/overview provenance. It rebinds filesystem identity after relocation without changing computed metrics. A completed installation is reused within the running instance.

## Public and local behavior

All seven routes remain available. Public transaction, customer, risk, quality and evaluation views are read-only. The public Investigation Centre explains the local workflow and can link back to selected transaction evidence, but case creation and updates are disabled. Local case management and its regression tests remain intact.

Do not treat the public demo as a production service or a durable case store. No authentication or tenant isolation is supplied by this wrapper.

## Verification and limits

Four new archive-integrity tests passed. The full bundle was installed locally, the full-data overview rendered, a second rerun rendered, and the public investigation view had no submit controls. A full scratch suite run produced 127 passes and three hard-link setup failures caused by the restricted environment's `os.link` permission; the preceding local release run reported 126 passes before these four tests were added. Hosted resource use and actual downloads still require verification.

The release tag continues to identify the original verified V1.0 source commit. Cloud preparation is a later commit on main.

Streamlit's published limits are approximate and may change. Database disk size is not runtime RAM consumption. Local query success does not establish hosted concurrency or cold-start performance.

Official references:
- https://docs.streamlit.io/deploy/streamlit-community-cloud/manage-your-app
- https://docs.streamlit.io/deploy/streamlit-community-cloud/deploy-your-app/deploy
- https://docs.streamlit.io/develop/concepts/configuration/serving-static-files
