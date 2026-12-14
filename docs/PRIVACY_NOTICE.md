# Privacy Notice — Career Intel (Public Release — FR-0.4)

> **Product:** Career Intel (Chatterguru Consulting LLC)
> **Status:** Approved for public release (`#114`, owner sign-off recorded 2026-12-13).
> **Privacy Contact:** [chatterguru.com/contact.html](https://www.chatterguru.com/contact.html)

## Plain-Language Summary
Career Intel is designed so **your personal data stays under your control**.

- **No account required.** There is no user registration, login, or tracking cookie.
- **No telemetry or analytics.** Neither the static web tier (*Career Intel Lite*) nor the local Desktop App sends usage telemetry, crash dumps, search queries, resumes, notes, or API keys to any developer-operated server.

## How Data Is Handled in Each Tier

### 1. Career Intel Lite (In-Browser Web Tier on `chatterguru.com`)
- Runs client-side in your browser. The page loads only its own static files (HTML, CSS, JavaScript, and demo/public-index JSON) from the same site, and its Content-Security-Policy limits its requests to that site.
- Two things are saved, and only in your browser's `localStorage`: the criteria profile you save or import, and your saved company watchlist. Search-box text and list filters are not saved.
- The page does not send your criteria or watchlist anywhere. Links to employer job pages open those sites only when you click them.
- **Export Profile JSON** downloads `career-intel-profile.json` with your criteria profile (not your watchlist), in the profile format the Desktop App's code reads. **Import Profile JSON** reads a file you pick, inside your browser.
- **Reset Local Data** removes the saved criteria profile and watchlist from `localStorage`, then saves the starter criteria in their place. To remove everything this site has stored, also clear the site's data in your browser settings.

### 2. Local Desktop App (Streamlit Workbench on `127.0.0.1`)
- Runs locally on `127.0.0.1` (loopback only) and stores workspaces in your operating system's local user-data folder (or the folder you choose via `CAREER_INTEL_WORKSPACE`).
- These features make **zero network calls**: onboarding wizard, ranking & plain-language ranking explainer, job-seeker signals (freshness/ghost-job flags & pay transparency), company directory browsing, offline resume import (`.md`, `.txt`, `.docx`, `.pdf`), Career Document Studio (tailored resume drafts, cover-letter drafting with DOCX export, full CV drafting with DOCX export, styled DOCX and pure-Python PDF export of reviewed resume drafts in `classic`, `modern`, and `executive` presets, interview prep & referral briefs), saved searches, and portable `.careerbundle.zip` import/export.
- **Files these features write** (each only after you confirm), all inside your workspace: tailored drafts under `resumes/tailored/` (for example `full-cv-*.md`, `.manifest.json`, `.docx`, and `.pdf`), saved searches in `data/discovery/saved_searches.json` with your last visit and the ids of items already seen in `data/discovery/visit_state.json`, and non-secret AI settings in `config/ai_provider.yaml`.
- **Careers-URL detector (in Discover Companies):** After you confirm, it makes HTTPS GET requests to the careers URL you enter to detect its job board, following at most 5 redirects (each one checked again against SSRF/private-IP and aggregator rules) and reading at most 256 KB of page HTML. It contacts only that site and the hosts it redirects to.
- **Official-source job discovery:** When you explicitly initiate a live scan, your machine connects directly to the official public employer career sites or public job-board endpoints you selected.
- **Portable bundles (`.careerbundle.zip`):** Bundles exclude secret stores and API keys by design and validate against ZIP-slip, symlinks, and size caps.

### 3. Hosted Demo Workbench (Optional Session-Isolated Streamlit Demo)
- When you use the optional hosted Streamlit demo (`streamlit_app.py`), your browser session receives an isolated temporary directory on the demo server seeded strictly from `examples/starter_packs/`.
- Any text, resume drafts, or criteria you enter during a hosted demo session pass through the hosted server in memory and temporary session storage for the duration of your session. Do not upload sensitive personal documents to a public hosted demo; use the local Desktop App for private job searches.
- Session directories are removed when you click **Reset Demo Session**, after 1 hour of inactivity while the server is running, or on server restart.
- Hosted mode enforces rate limits on live public job scans (15 scans/hour per session, 60 scans/hour server-wide), storage caps (4 workspaces, 25 MiB per session), and disables cloud BYOK AI provider selection so visitor API keys never touch the demo server.

### 4. AI Workbench and Provider Layer (Offline & Preview-Only in This Release)
This release includes the **AI Workbench** screen (`Provider & Privacy`, `Criteria Coach`, `Fit & Company Assist`, and deterministic `Claim Verifier`) and the underlying AI provider module, **but live provider calls (`invoke_ai_request`) are not wired to any UI screen yet, and no API key is collected**. Every workflow runs its offline rule-based engine, and **nothing in this release sends your data to an AI provider**.

The Criteria Coach screen lets you inspect an exact `"what will be sent"` outbound JSON preview (with SHA-256 digest and token/cost estimates) showing what *would* be sent once live provider dispatch is wired in a future release:
- **Criteria coach:** your free-text career goals word for word, plus your current target role families, domains, dealbreakers, and remote preference.
- **Fit assist:** the target role title and company plus your profile domains. Its company-suggestion step sends your target role families, domains, region label, and remote preference.
- **Claim verifier polish:** evidence text taken from your resume sources, plus the draft sentences to polish and the source ids they cite.

The workflows do not send anything themselves; they hand the payload to a function supplied by the calling code. The preview, approval, and firewall protections below apply only when that calling code routes the payload through the AI provider module. Without a connection, the criteria coach and claim verifier use their offline rule-based paths, and fit assist runs offline deterministic matching only.

What the provider module enforces in code, for when live dispatch is connected:
- The default provider is `none` unless a config file names another one. With `none`, no network call is made.
- Supported provider names are `openai`, `anthropic`, and `gemini` (cloud, desktop only) and `ollama` (local). Cloud endpoints must use HTTPS on that provider's official API host; an Ollama endpoint must be a loopback address (`127.0.0.1`, `localhost`, or `::1`). Cloud providers are refused for the web and hosted demo tiers.
- API keys are held in process memory only or in an operating-system keyring if the calling code supplies a keyring backend; this release does not connect a keyring or collect API keys in the UI. The config loader refuses YAML that contains secret-looking keys or values, and saved config never contains keys.
- Outbound payloads may contain only allowlisted fields. The module blocks forbidden keys (raw resumes, notes, contact fields, secrets), secret-shaped tokens, email addresses, US phone numbers, simple US street addresses, and raw-resume or private-note markers. It does **not** pattern-block pay figures or personal or company names.
- Before a request, it builds an exact preview of the payload JSON with its SHA-256, checks token and cost caps, and refuses to send unless the caller passes an approval that matches that SHA-256. Redirects are refused and error messages are redacted.
- Data sent to a cloud AI provider in a future release would be governed by that provider's privacy policy and terms.

## Planned, Not in This Release
- Live network dispatch (`invoke_ai_request`) from the AI Workbench UI, including API key entry, OS keyring storage, and per-request SHA-256 approval confirmation before sending to Ollama or a desktop BYOK cloud provider.
- A dedicated Desktop App button to import a Career Intel Lite `career-intel-profile.json` file directly (currently supported via `.careerbundle.zip` or placing `profile.yaml` in a workspace).

## Owner Review Sign-Off (`#114`)
- [x] Final public product name confirmed: **Career Intel** (Chatterguru Consulting LLC), privacy contact `https://www.chatterguru.com/contact.html` (2026-12-13).
- [x] Wording reviewed and aligned with `chatterguru.com` and the full Epic 8 / E6.5 release behavior (2026-12-13).
