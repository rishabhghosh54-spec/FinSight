# Public deployment status

**Status: not deployed.** V1.0 is available as source and a verified local application. This document records deployment prerequisites, not a working cloud setup.

## Free hosting assessment — 6 December 2026

Streamlit Community Cloud is a candidate because it supports GitHub-based Streamlit applications without a hosting charge. Its published resource estimates include up to 2.7 GB memory and 50 GB storage, but the documentation labels those estimates February 2024 and says limits may change without notice. Check the actual workspace limits before deployment.

The local analytics snapshot is 2,129,776,640 bytes. File size on disk is not the same as runtime RAM consumption; it does not alone prove the app will or will not fit. Concurrent queries, imports, caches and cold starts still need measurement.

Official references:
- https://docs.streamlit.io/deploy/streamlit-community-cloud
- https://docs.streamlit.io/deploy/streamlit-community-cloud/manage-your-app
- https://docs.streamlit.io/deploy/streamlit-community-cloud/manage-your-account/workspace-settings
- https://docs.streamlit.io/deploy/streamlit-community-cloud/deploy-your-app/deploy
- https://docs.streamlit.io/develop/concepts/configuration/serving-static-files

## Current prerequisites

1. Complete the hosting account's sign-in and terms acceptance personally. The observed sign-in page requires agreement to service terms; this has not been accepted by the assistant.
2. Make a reviewed deployment artifact bundle available through a suitable permitted distribution route. The current Git repository intentionally excludes the analytics snapshot and generated reports. Deploying source alone will not produce a working dashboard.
3. Validate redistribution requirements for derived dataset artifacts. Never publish the card pseudonymization secret, raw personal fields, local credentials or actual case stores.
4. Keep all report fingerprints and build relationships consistent. If using a smaller demo cohort, rebuild its own consistent artifacts and clearly label its counts; do not pair sample detail data with unlabeled full-dataset totals.
5. Add a public-demo policy before exposing case writes. Without authentication, the existing case interface must not be treated as an access-controlled shared investigation service. Prefer a read-only demo or isolated per-session disposable cases.
6. Do not promise durable cases on hosted local disk. Streamlit documents that runtime-generated files may not persist. Persistence across sessions and redeployments requires separate design and verification.
7. Verify the hosted Python/dependency environment, artifact checksums, cold-start downloads, RAM usage, concurrent queries and all seven pages before sharing a public app URL.

## Boundaries

No cloud account was created, no terms were accepted, no generated dataset bundle or actual case database was uploaded, and no paid service was enabled as part of the release presentation work. The app source and scoring policy remain unchanged.
