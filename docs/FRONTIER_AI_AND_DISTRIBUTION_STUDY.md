# Architecture Study: Optional AI & Two-Tier Web/Desktop Distribution

**Purpose:** Weigh the tradeoffs and set recommendations for the two hardest parts of Career Intel for Everyone:
1. Using AI models safely for criteria discovery, company exploration and document drafting, without compromising truth or privacy.
2. Delivering a **web experience on chatterguru.com** and a **downloadable desktop app**, as a free showcase of building useful tools with AI (see PRD §0).

Revised 2026-12-03 after review on PR #110. The main changes from the first draft:
- A static, backend-free web tier (Option D) replaces the hosted Streamlit container as the v1 recommendation.
- In v1, cloud AI with the user's own key is desktop-only.
- The claim verifier's guarantees are stated precisely.
- The costs of code signing and the CI dependency are called out.

---

## Part 1: Optional AI

### 1.1 Why AI helps here, and where it must stay bounded

Keyword search hits a ceiling for most users:
- A mid-career nurse, mechanical engineer or operations lead often **doesn't know the job-title vocabulary** of adjacent industries.
- Many users struggle to state weighted criteria up front. A **structured interview** surfaces the real dealbreakers and priorities.
- Finding **companies they've never heard of** means reasoning over mission areas, supply chains and regional hubs, not just matching names on a list.
- A good **cover letter or summary** has to turn real evidence into something written for a specific reader.

Naive AI wrappers fail job seekers in three ways:
1. **Fabrication:** inventing metrics, skills or credentials.
2. **Black-box scoring:** replacing clear pay, location and requirement facts with an arbitrary "87% match!".
3. **Privacy leakage:** sending raw resumes, pay history or private notes to third parties without consent.

### 1.2 Recommended architecture: rule-based core, optional AI copilot

The existing rule-based engine stays the **authoritative core**. AI is an optional, schema-constrained helper behind one `AIProvider` interface:

```mermaid
flowchart LR
    UI["Career Intel UI"] --> DET["Rule-based engine<br/>(always on, offline)"]
    UI -. opt-in per action .-> PREVIEW["Outbound preview<br/>(approved evidence only)<br/>& budget guard"]
    PREVIEW --> PROV["AIProvider interface<br/>(none | user's key | local model)"]
    PROV --> VERIFY["Schema check &<br/>grounded-claim verifier"]
    VERIFY --> HUMAN["Human approval diff<br/>(never auto-writes)"]
```

#### Outbound data rules (replace the "PII redactor" idea)
Removing personal data by pattern-matching misses things: names in email signatures, project codenames, addresses in odd formats. So the rules are:
- **Send only structured evidence entries the user has already approved**, never the raw resume or private notes.
- **Show exactly what will be sent** before every cloud call, and require a click per action.
- Cap tokens and cost per action; the user sets the limits.

#### Provider strategy

| Mode | Where | Privacy | Cost to Chatterguru |
|---|---|---|---|
| **`none` (default)** | Web and desktop | Fully local; no external calls | $0 |
| **Local model** (Ollama / local OpenAI-compatible endpoint) | Desktop | On-device | $0 |
| **User's own key** (OpenAI / Anthropic / Gemini) | **Desktop only in v1** | Direct from the user's machine to the provider; key in the OS keyring or the session only | $0 |
| ~~Hosted free-tier proxy~~ | Not planned | Would put visitor text through a Chatterguru server, with ongoing cost and abuse handling | Dropped for a free showcase |

Why cloud AI is not in the web tier: in any hosted app, the key and the text pass through the host's server. A static, backend-free web tier has nowhere safe to keep a key. Calling providers straight from the browser leaves the key in the page, and some providers block it. A later version may allow it with a clear warning; v1 does not.

#### The four AI workflows and their safety contracts

1. **Criteria coach (onboarding)**
   - *Input:* 4–6 conversational turns about what the user enjoys, dislikes, needs financially and wants next.
   - *Output:* a strictly typed JSON proposal for `profile.yaml`: target titles, adjacent domains, lifestyle and commute rules, pay thresholds, dealbreakers.
   - *Gate:* shown as an editable form diff; the user clicks **Apply criteria**.
2. **Resume-to-evidence extractor**
   - *Input:* resume text, after the user previews it. With a cloud provider, contact details are removed and the preview shows what is sent; a local model is preferred for this workflow.
   - *Output:* proposed capability entries, each with a verbatim quote from the source line it came from.
   - *Gate:* the user checks or edits every entry. Unsupported domains stay out.
3. **Company exploration assistant**
   - *Input:* structured criteria only (industries, mission interests, metro or remote, organization size). No personal data needed.
   - *Output:* 15–30 candidate companies with a rationale and the likely careers domain.
   - *Gate:* every entry is badged `AI suggestion: unverified` until it is checked against the directory or the "add any company" detector (E3.5), with user confirmation.
4. **Grounded document co-author**
   - *Input:* the posting's public requirements, plus numbered `source_id` evidence entries the user has approved.
   - *Output:* JSON that maps every sentence or bullet to its `[source_id]` citations.
   - *Gate:* the **grounded-claim verifier** (below).

#### Grounded-claim verifier: what it can and cannot promise

| Claim type | How it is checked | Guarantee |
|---|---|---|
| Numbers, percentages, dollar amounts, dates, durations | Normalize, then require a match in the cited sources | **Flagged if unsupported, every time** |
| Degrees, certifications, clearances, licences | Match against a controlled vocabulary and the cited sources | **Flagged if unsupported, every time** |
| Job titles, employer, product and program names (proper nouns) | Require a match in the cited sources or the posting header | **Flagged if unsupported, every time** |
| Reworded qualitative claims ("led a team of 12" → "led large teams"; "contributed to" → "drove") | Not reliably detectable by rules | **Human review sentence by sentence**, with the cited evidence shown next to each sentence |

One click falls back to the rule-based builder.

### 1.3 Model routing
- **Fast, low-cost tier:** resume parsing, synonym expansion, structured extraction.
- **Frontier reasoning tier:** criteria coaching, transferable-skill analysis, niche company brainstorming, cover letter drafting.
- Model names live in **configuration**, with the user's choice per tier. They change every few months, so neither code nor this doc fixes them.

---

## Part 2: Two-Tier Distribution

### 2.1 How chatterguru.com works today
`chatterguru-website` is a static GitHub Pages site (custom domain, PWA service worker, no backend). Its interactive showcases (`s3-studio.html`, `s3-learn.html`, `s3-mbse.html`) are static pages built from generated data, with their own verification tools. The site's content rules apply:
- each fact has one home;
- founder facts follow the approved list;
- nothing from this private repository's personal data appears.

Career Intel is a Python + Streamlit app that makes live job-board requests. Browsers block those requests from page scripts (CORS), and they belong to one user's search. So the web tier must not depend on per-visitor scans.

### 2.2 Tier 1: Web experience on chatterguru.com

| Option | How it works | Pros | Cons | Verdict |
|---|---|---|---|---|
| **D. Static "Career Intel Lite": page + public job index + in-browser matcher** | A scheduled refresh (E3.3) publishes a read-only public job index as same-origin JSON, built from the curated directory and checked by the release gate. The page runs the **existing pure-Python scoring engine in the browser through Pyodide** (engine only, no Streamlit) over that index. The profile lives in browser storage with `.careerbundle.zip` export/import. | No server, no sessions, no visitor data ever reaches Chatterguru; no CORS problem; instant results for first-time visitors; one engine, so web and desktop rankings match; near-zero cost on the existing hosting; fits the site's static-showcase pattern. | First load downloads the Python runtime (several MB, cached after the first visit); scheduled refresh needs the owner's machine or working CI; no live per-user scans, Resume Studio or AI (those stay in the desktop app). | **Recommended for v1** |
| **A. Hosted Streamlit container** (Cloud Run / Fly.io) | The full app in `--mode=hosted` with per-session temp workspaces. | Reuses the full UI immediately. | Visitor resumes and keys sit in server memory; per-visitor scans from one server address risk rate-limits, blocks and job-board terms issues; sticky websocket sessions; `_cached_dashboard` holds 2 entries across all sessions and would thrash; ongoing hosting and abuse handling. | **Deferred (E6.5)**; only if Lite proves too limited |
| **B. Full `stlite` (Streamlit in the browser)** | The whole Streamlit app in WebAssembly. | No server. | Much heavier cold start than the engine alone; Streamlit-in-browser limits; still no live scans. | Superseded by D |
| **C. Rewrite as a web app with an API and a user database** | Custom front end, multi-tenant backend. | Most UI control; accounts. | Large rebuild; a database of user data contradicts the privacy goal and adds compliance work. | **Out of scope** for a free showcase |

**Option D guardrails:**
- The public index holds **job postings only**. It is built under each provider's recorded terms (E0.4) with per-provider caps, and published only after the private-data gate (E0.3) passes.
- The page makes **no requests except to its own static files**; a browser test enforces this.
- A visible note says: *"Your profile stays in this browser. Export a bundle or download the desktop app to keep it."*

### 2.3 Tier 2: Desktop download

| Packaging option | User experience | Build complexity | Verdict |
|---|---|---|---|
| **A. PyInstaller `--onedir` in an installer or ZIP**, starting the bundled app on `127.0.0.1` and opening the system browser | Double-click → the local app opens in the browser. No Python or terminal. | Low: works with the current code. | **Recommended for v1 (E6.3)** |
| **B. PyWebview or Tauri native window** around the local Python app | Feels like a native window. | Medium: adds WebView2/Tauri tooling and signing work. | v2 upgrade |
| **C. `pipx` / `uv tool` install** | Fast for developers. | Minimal. | Secondary path, documented in the public repo |

**Desktop engineering details:**
- Bind to `127.0.0.1` on a **free port** (`socket.bind(("127.0.0.1", 0))`) so a busy port never breaks launch.
- Keep workspaces in `%LOCALAPPDATA%\Chatterguru\CareerIntel\workspaces\`, which avoids OneDrive sync locks. Users can pick another folder or export backups.
- Shut down cleanly when the launcher closes, leaving no stray Python processes.

**Packaging vs. signing (two separate steps):**
- **Packaging** is what makes the app standalone. PyInstaller copies Python itself, every library, and the app into one folder. An installer tool (e.g., Inno Setup) then wraps that folder in a normal `Setup.exe` with a Start-menu shortcut and an uninstaller. The user needs no Python, no libraries and no technical knowledge.
- **Signing** is a digital stamp added to the finished `.exe` (and the installer). It proves who published it and that nobody changed it after the build. It changes nothing about how the app runs.
- **Why it matters:** Windows and macOS check that stamp on any file downloaded from the internet.
  - **Unsigned on Windows:** a blue SmartScreen box says "Windows protected your PC" and shows "Unknown publisher". The user has to click "More info" and then "Run anyway". Antivirus is also more likely to flag an unsigned PyInstaller build.
  - **Unsigned on macOS:** the app is blocked outright unless the user overrides it in System Settings.
  - **Signed:** the prompt names *Chatterguru Consulting LLC* as the publisher, and the warnings fade as the download builds a reputation.
- For a showcase aimed at non-technical visitors, a scary warning on first launch undoes the point. Signing is cheap insurance.

**Signing and release costs (budget before launch):**
- **Windows:** use a signing service such as Azure Trusted Signing (about $10 a month; check its eligibility rules for the LLC) or an OV certificate. Once the product repo is public and open source, a free open-source signing programme (e.g., SignPath Foundation) may also qualify. Until signing is set up, a test release can ship unsigned with a short "More info → Run anyway" note on the download page.
- **macOS:** distribution outside the App Store needs an Apple Developer membership ($99 a year) for signing and notarization, or Gatekeeper blocks the app.
- **CI:** release automation assumes GitHub Actions, and Actions billing is currently blocked. Until it is fixed, builds run on the owner's machine with a written checklist. Every release publishes SHA-256 checksums.

---

## Part 3: Risks & Mitigations

| Risk | Mitigation |
|---|---|
| **The founder's personal data ships in a public artifact** (the resume, profile, pay baseline and home towns are tracked in this repo, and its history holds the resume) | Epic 0: move the data to a private owner workspace, add a release gate that scans for private strings stored outside the repo, and create a **new public product repo** from a gated snapshot. |
| **Breaking the founder's own workflow during the refactor** | Legacy adapter (E1.1); hash-compare the founder's ranked output before and after E0.2 and E1.2c; full suite green on every PR. |
| **Job-board abuse or terms issues** | No per-visitor scans; one scheduled, capped refresh per provider, only where recorded terms allow; short-lived caching of public postings only. |
| **A stale company directory erodes trust** | Scheduled health check (E3.2) with a visible source health report; a named upkeep owner. |
| **AI fabrication** | Default `provider=none`; only approved evidence is sent; the verifier guarantees the claim types in §1.2; human review of reworded claims; one-click fallback to the rule-based builder. |
| **AI key or text exposure** | Cloud AI is desktop-only in v1; keys stay in the OS keyring or the session; outbound preview before every call. |
| **Windows Defender or SmartScreen flags the download** | `--onedir` rather than `--onefile`, code signing, reproducible build notes and checksums. |
| **Showcase claims that can't be backed up** | The "how it was built" section quotes real, checkable counts (merged PRs, tests, review records) from the public repo, and is updated per release. |
