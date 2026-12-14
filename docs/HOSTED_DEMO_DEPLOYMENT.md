# Hosted Full Workbench Deployment Guide (Slice E6.5)

Deploy the **full Python/Streamlit Career Intel Workbench** as a live web app linked from `chatterguru.com/career-intel.html` with per-session isolated temporary workspaces, session-scoped dashboard caching, rate limits, and an explicit hosted privacy notice.

## Privacy & Safety Prerequisite (FR-0.2 / FR-0.3)
Never deploy this private repository directly if it contains personal files (`PROFILE.md`, `resumes/source/`, personal `config/*.yaml`). First export a clean, E0.3-verified snapshot to a clean deployment repository:

```bash
python tools/export_public_snapshot.py \
  --destination ../career-intel-public-snapshot \
  --private-list /path/to/private_terms.txt \
  --confirm
```

## Option A: Streamlit Community Cloud (Free, ~2 Minutes)
1. Push the clean E0.3-verified snapshot repository to GitHub.
2. Go to [share.streamlit.io](https://share.streamlit.io/) and click **Create app**.
3. Select the clean repository, branch `main`, and Main file path **`streamlit_app.py`**.
4. Click **Deploy** — Streamlit installs `requirements.txt` and launches the full Workbench with isolated per-session starter workspaces.

## Option B: Render (Always-On Container via `Dockerfile` + `render.yaml`)
1. Push the clean E0.3-verified snapshot repository to GitHub.
2. In Render, click **New + → Blueprint** and select the repository (`render.yaml` + `Dockerfile` are preconfigured).
3. Render builds the container and serves the live Workbench over HTTPS.

## Local Hosted-Mode Preview (Before Deploying)
Test the exact hosted session-isolated experience locally:

```bash
streamlit run streamlit_app.py --server.address 127.0.0.1 --server.port 8501
```

Every browser session receives an isolated temporary directory on the server seeded strictly from `examples/starter_packs/` (never reading repository-root personal files). Session directories are removed when a visitor clicks **Reset Demo Session**, after 1 hour of inactivity while the server is running (via request-time checks and a background sweeper), or on server restart. Live public job scans are rate-limited both per session (15/hr) and server-wide (60/hr), with per-session caps of 4 workspaces and 25 MiB of storage.
