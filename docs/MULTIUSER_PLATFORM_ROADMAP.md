# Career Intel for Everyone: Epics & Vertical Slices Roadmap

**Companion documents:**
- [Product Requirements Document](PRODUCT_REQUIREMENTS_MULTIUSER.md)
- [Optional AI & Two-Tier Distribution Study](FRONTIER_AI_AND_DISTRIBUTION_STUDY.md)

**Goal:** Turn `chatterguru-career-intel` from a single-user local tool into a free, user-controlled job-hunting tool that **anyone** can set up in minutes. It ships as:
- a private in-browser experience on **chatterguru.com**;
- a **downloadable desktop app**;
- a public code repository.

Together they are Chatterguru's **showcase of building useful tools with AI**.

**How the work runs** (same rules as the other Chatterguru repos):
- The owner dispatches slices. About **3 slices are active** at once, each one PR.
- A different agent or session reviews each PR at its exact head SHA and records the review in the PR body.
- The owner merges.
- Every PR keeps the full suite green (920 passed and 4 skipped at `e800d03`) and adds its own tests.
- No slice adds owner data to the product (FR-0).

---

## Dependency Map

```mermaid
flowchart TD
    E0["Epic 0: Owner/Product Separation & Trust"] --> E1["Epic 1: Multi-User Workspace"]
    E0 --> E6["Epic 6: Showcase, Web Tier & Desktop App"]
    E1 --> E2["Epic 2: Onboarding & Criteria Discovery"]
    E1 --> E3["Epic 3: Company Explorer & Public Job Index"]
    E2 --> E4["Epic 4: Optional AI (BYOK & Local)"]
    E3 --> E4
    E1 --> E5["Epic 5: Career Document Studio"]
    E4 --> E5
    E2 --> E6
    E3 --> E6
    E3 --> E7["Epic 7: Job-Seeker Signals"]
    E7 --> E6
```

---

## Epic 0: Owner/Product Separation & Trust (prerequisite) — Tracking: #124

**Objective:** Nothing personal to the founder can reach a public artifact, and the legal and trust basics exist before anything ships.

| Slice | Issue / Status | Title | Scope & Deliverables | Acceptance / Verification Gate |
|---|---|---|---|---|
| **E0.1** | Done (PR #111) | **Fake demo workspace** | Add one complete fake workspace (`examples/demo_workspace/`): profile, evidence, resume and a small fake job set. Move tests that read the owner's real `config/` or `PROFILE.md` onto it. | The suite passes with the owner's `PROFILE.md`, `resumes/source/` and personal config values absent. |
| **E0.2** | #112 | **Private owner workspace** | Move `PROFILE.md`, `resumes/source/*` and the personal values in `config/*.yaml` to a private owner workspace (an ignored folder or a separate private repo), loaded by path. Replace the hard-coded name in `resume_docx_export.py`. | The owner's app shows the same ranked output as before (hash compare). A repo-wide search finds no owner name, home towns or pay baseline in tracked product files. |
| **E0.3** | #113 | **Private-data release gate** | Add `tools/check_public_safe.py`. It scans a build input against a private-string list kept outside the repo and fails on any match. Every release path (public repo export, web index, desktop bundle) calls it. | Tests with a fake private list: a planted string fails the gate; the clean demo passes. |
| **E0.4** | #114 | **Trust pack & owner decisions** | A privacy notice, terms of use, and a "not career, legal or financial advice" note. Record each job-board provider's public terms. The owner picks the public name (after a trademark check) and the licence. Seed the new **public product repository** from a gated snapshot; this repo's history holds the founder's resume, so it stays private. | Owner sign-off recorded in the PR body. The public repo's first commit passes E0.3. |

---

## Epic 1: Multi-User Workspace — Tracking: #125

**Objective:** Remove the hard-coded personal, regional (DMV) and defense-domain assumptions from the engine, so any user's profile pack works the same way.

| Slice | Issue / Status | Title | Scope & Deliverables | Acceptance / Verification Gate |
|---|---|---|---|---|
| **E1.1** | #115 | **Workspace profile schema & loader** | A versioned `WorkspaceProfile` contract (`profile.yaml`: display name, optional business name, target role families, domains, geography, pay floors and targets, enabled lanes). A legacy adapter loads the old `PROFILE.md` + `config/*.yaml` layout. | Unit tests for the schema, validation errors and the legacy fallback. |
| **E1.2a** | #116 | **Geography model & regional presets** | Config-driven `home_zones`, `regional_metros`, target states, remote/hybrid/relocation rules. DMV becomes one regional preset with no personal home towns. | Tests for three geographies (e.g., Austin, Seattle, remote-only US) plus the DMV preset. |
| **E1.2b** | #117 | **Discovery filters use the profile** | `discovery_workspace.py`: `dmv_remote`/`dmv_only` become `local_remote`/`local_only`/`all`, with aliases for saved values. | Existing filter tests pass through the aliases; new tests cover a non-DMV profile. |
| **E1.2c** | #118 | **Commute & relevance scoring use the profile** | `career_preferences.py`, `discovery_relevance.py` and `score.py` read zones and domain terms from the profile; neutral defaults replace the defense keywords and personal pay baseline. | Ranked output for the demo workspace is stable; the old layout gives identical output through the legacy adapter. |
| **E1.3a** | #119 | **Generalized lanes** | The `chatterguru` lane becomes a configurable consulting lane with a display name and old-id aliases, across `dashboard.py`, `discovery.py`, `discovery_feedback.py` and `review_actions.py`. `remote_or_dmv` becomes `remote_or_local`. | Saved decisions with old ids still load; new ids round-trip. |
| **E1.3b** | #120 | **Workspace switcher** | A sidebar switcher between isolated workspaces under a user-chosen folder; the setup wizard shows when none exists. | AppTest: switching between two fake workspaces leaks no state and writes nothing. |
| **E1.4** | Tracked in #125 (Wave 3) | **Portable bundle import/export** *(moved to Wave 3)* | Deterministic `.careerbundle.zip` (profile, evidence, watchlist, drafts, pursuits; never secrets) with ZIP-slip, size and symlink checks. Uses the same profile format as the web tier's browser storage. | A round-trip test, plus security tests rejecting traversal, symlinks and oversized archives. |

---

## Epic 2: Onboarding & Criteria Discovery — Tracking: #126

**Objective:** A new user goes from nothing to a calibrated setup in under 5 minutes, and gets help *working out* their criteria, not just typing keywords.

| Slice | Issue / Status | Title | Scope & Deliverables | Acceptance / Verification Gate |
|---|---|---|---|---|
| **E2.1** | #121 | **Starter domain packs** | 4–5 public-safe starter packs (*Software & Data*, *Aerospace / RF / Hardware*, *Healthcare / Clinical*, *Operations & Business*, *Blank*) built on the E0.1 demo format. | Schema validation for every pack; AppTest: each pack loads offline in under 1 s. |
| **E2.2** | #122 | **Criteria & lifestyle setup wizard** | Steps: goals and seniority → location, commute, travel → pay floor and target → dealbreakers → optional consulting lane. It writes validated config atomically after a preview and confirmation. | AppTest: completing the wizard produces a valid workspace that immediately ranks the demo jobs. |
| **E2.3** | Tracked in #126 (Wave 2) | **Resume import → evidence catalog** | Paste or drop `.md`, `.txt`, `.docx` or `.pdf` (text). A rule-based extractor drafts sections, skills and evidence entries, and the user checks each one before saving. Optional AI-assisted extraction (E4.1) is offered, since real resumes vary too much for rules alone. | Tests: no network on the rule-based path, the approval gate, malformed and oversized files. |
| **E2.4** | Tracked in #126 (Wave 2) | **"Why did this rank here?" in plain language** | Tradeoff explanations from the rule-based breakdown, plus one-click feedback that suggests a criteria change. Every change needs confirmation. | Tests: explanations match the breakdown; nothing changes without confirmation. |
| **E2.5** | #123 | **Plain-language & accessibility pass** | Replace developer jargon. Move the repeated safety disclaimers into Help. Add first-run empty states. Check phone widths and WCAG 2.2 AA basics (contrast, keyboard, labels). | Screenshots at 1440 / 768 / 390 px; an accessibility checklist in the PR; AppTest copy assertions updated. |

---

## Epic 3: Company Explorer & Public Job Index — Tracking: #127

**Objective:** Users find well-matched employers well beyond the famous names. Visitors get instant results without anyone running scans on their behalf.

| Slice | Title | Scope & Deliverables | Acceptance / Verification Gate |
|---|---|---|---|
| **E3.1** | **Multi-industry company directory** | Modular directory packs (e.g., `directories/aerospace_defense.yaml`, `climate_energy`, `robotics_autonomy`, `healthtech`, `fintech_saas`, `national_labs_research`), tagged with mission, size band, remote posture, hub metros and verified job-board endpoints. A named upkeep owner in the directory README. | Validation of every pack: safe URLs, no aggregator domains, valid schema. |
| **E3.2** | **Directory health check** | A scheduled check re-verifies every careers URL and job board and writes a source health report; stale entries are flagged, never silently dropped. | Mocked-HTTP tests for live, moved, dead and policy-blocked sources. |
| **E3.3** | **Shared public job index** | One scheduled refresh (at most daily) scans the directory's public boards and publishes a read-only index of postings: no user data, rate-limited per provider, and run only for providers whose terms (E0.4) allow it. It runs on the owner's machine or in CI once billing is fixed, and passes the E0.3 gate before publishing. | Tests: index schema, deterministic output for fixed fixtures, per-provider caps, and a refusal to publish when the gate fails. |
| **E3.4** | **Discover Companies view** | Filter by industry, mission, size, hub or remote, and job-board readiness against the active profile; add to the watchlist with confirmation. | AppTest: no network on browse/filter; deterministic matching; confirmed add only. |
| **E3.5** | **"Add any company" detector** | The user gives an official careers URL. After confirmation, a bounded check follows redirects, identifies supported job boards and drafts a registry entry for approval. | Mocked tests per job-board type; SSRF, private-IP and aggregator rejection; no auto-approval. |
| **E3.6** | **More job-board adapters** | SmartRecruiters first, then Recruitee or BambooHR public boards, under the existing coverage and rate-limit contract. | Fixture tests with page caps and malformed payloads. |

---

## Epic 4: Optional AI (Bring Your Own Key & Local Models) — Tracking: #128

**Objective:** Optional, privacy-first AI that helps with criteria, fit, discovery and drafting, while guaranteeing the claim types listed in FR-4.4 are never fabricated and offline fallback always works. In v1, cloud AI is in the **desktop app only** (see the study).

| Slice | Title | Scope & Deliverables | Acceptance / Verification Gate |
|---|---|---|---|
| **E4.1** | **Provider layer, keys & outbound preview** | `ai_provider.py`: `none` (default), the user's own key for OpenAI / Anthropic / Gemini, and `ollama` (local). Model names come from config. Keys live in the OS keyring or the session only. Every call shows an **"exactly what will be sent" preview**, sends only approved structured evidence, and has token/cost caps. | Mocked tests: `none` makes no network calls; raw resume text and private notes are never in a payload; keys never reach YAML, logs or bundles. |
| **E4.2** | **Criteria coach** | Optional Q&A that turns *"I'm burned out on lab work and want remote technical leadership in climate or space"* into target titles, transferable skills, dealbreakers and a reviewable `profile.yaml` diff. | Mock-model tests: strict JSON schema; a mandatory diff approval before saving. |
| **E4.3** | **Fit & company discovery assist** | Optional notes on adjacent fit, plus suggested companies and titles badged `AI suggestion: verify official source`, routed through E3.5 before scanning. | Tests: AI commentary stays separate from scores, pay and listing confidence. |
| **E4.4** | **Grounded drafting & claim verifier** | An AI polishing pass that cites only `source_id` evidence entries, followed by a rule-based verifier over the guaranteed claim types (FR-4.4). Qualitative sentences go through a sentence-by-sentence human review. | Adversarial tests: injected numbers, degrees, certifications, clearances, titles and employer names are flagged every time; reworded claims are routed to review. |

---

## Epic 5: Career Document Studio — Tracking: #129

**Objective:** Grow Resume Studio into an evidence-grounded generator for every document a job seeker needs.

| Slice | Title | Scope & Deliverables | Acceptance / Verification Gate |
|---|---|---|---|
| **E5.1** | **Cover letter studio** | Posting-specific letters grounded in the top verified matches and the user's positioning, producing Markdown, a manifest and DOCX; optional AI polish via E4.4. | Traceability tests; no invented metrics; confirmation before writing. |
| **E5.2** | **Full CV builder** | CV sections (publications, presentations, patents, grants, teaching, advisory, full chronology) without 2-page warnings. | Section ordering and full preservation; clean multi-page DOCX. |
| **E5.3** | **Style presets & PDF export** | 3 ATS-friendly presets in the DOCX builder, plus a pure-Python PDF renderer (e.g., fpdf2 or reportlab) driven by the same document model. | Fixture tests per preset; a test that the PDF and DOCX text content match. |
| **E5.4** | **Interview prep & referral briefs** | Per pursuit: matched strengths, gaps to prepare for, questions to ask, pay talking points, and a short referral note. Copy-only Markdown, never sent. | Deterministic output; no network or email side effects; escaping tests. |

---

## Epic 6: Showcase, Web Tier & Desktop App — Tracking: #130

**Objective:** Put Career Intel in front of chatterguru.com visitors as a useful tool *and* as a showcase of building with AI.

| Slice | Title | Scope & Deliverables | Acceptance / Verification Gate |
|---|---|---|---|
| **E6.1** | **Showcase page** (`chatterguru-website`) | A `career-intel.html` page that follows the site's rules (each fact has one home; no data from this private repo):<br>• what it does, with screenshots from the demo workspace;<br>• **how it was built with AI**: agents in small reviewed slices, tests, safety gates and owner approval, with real counts (PRs, tests);<br>• privacy design;<br>• links to the web tier, downloads and the public repo.<br>Can ship early with screenshots only. | The website's own checks pass (`verify_site_app.py`, mobile layout); no broken links; the E0.3 gate passes on the page. |
| **E6.2** | **Career Intel Lite (in-browser web tier)** | A static page on chatterguru.com, plus the E3.3 public job index (same-origin JSON), plus a small in-browser matcher. It covers criteria setup, filter and rank, and company exploration. The profile stays in browser storage with bundle export/import (E1.4). No backend; nothing about the visitor reaches Chatterguru. | Browser tests: zero requests other than same-origin static files; ranking matches the Python engine on shared fixtures; works at phone widths. |
| **E6.3** | **Windows desktop app** | A PyInstaller `--onedir` build in a standard installer or ZIP. It launches the local UI on `127.0.0.1` at a free port, keeps data in `%LOCALAPPDATA%`, shuts down cleanly and is **code-signed**. Builds run locally until GitHub Actions billing is fixed, then in CI. | A clean-machine smoke test (no Python): launch, setup wizard, demo, DOCX export. Published SHA-256 checksums. |
| **E6.4** | **macOS & Linux releases** | A notarized macOS `.app`/`.dmg` (needs an Apple Developer membership) and a Linux AppImage; release manifests; download cards on the showcase page. | Release checklist across all three systems. |
| **E6.5** | **Hosted full app** *(deferred)* | Run the Streamlit app in a container only if Lite proves too limited. It needs per-session temp workspaces, a session-scoped dashboard cache (`_cached_dashboard` holds 2 entries across *all* sessions today), rate limits, and an explicit notice that keys and text pass through the server in memory. | Session isolation and cleanup tests. |

---

## Epic 7: Job-Seeker Signals — Tracking: #131

**Objective:** Features a job seeker notices on day one, and that aggregators have no reason to offer.

| Slice | Title | Scope & Deliverables | Acceptance / Verification Gate |
|---|---|---|---|
| **E7.1** | **Ghost-job & freshness flags** | Flag reposted, long-open and unchanged recurring postings, using listing confidence, dedupe and first-seen dates, with a plain-language reason. | Fixture tests for each flag; no flag without a recorded reason. |
| **E7.2** | **New since last visit & saved searches** | Saved keyword/filter sets and a "new since your last visit" view, built on discovery_weekly and keyword search. | AppTest: saved searches round-trip; counts match the underlying data. |
| **E7.3** | **Pay transparency view** | Posted ranges, normalized as written, against the user's floor and target; unposted pay is shown as unknown, never estimated. | Tests across hourly, annual and missing ranges. |

---

## Delivery Waves

| Wave | Slices | Milestone |
|---|---|---|
| **Wave 0: Safe foundations** | E0.1 → E0.2 → E0.3, then E0.4 | Owner data is out of the product; releases are gated; the public repo exists. Early showcase option: E6.1 with screenshots only. |
| **Wave 1: Works for anyone, locally** | E2.1 → E1.1 → E1.2a/b/c → E1.3a/b → E2.2 → E2.5 | Anyone can launch it, pick a starter pack or finish the 5-minute wizard, and use the Workbench, Companies and Resume Studio, with no founder- or DMV-specific behavior. |
| **Wave 2: Stand out** | E3.1 → E3.2 → E3.3 → E3.4, E7.1, E2.3, E4.1, E5.1 | Users discover unfamiliar companies from a fresh public index, see ghost-job flags, import their resume, optionally use their own AI key or a local model, and draft resumes and cover letters. |
| **Wave 3: Launch on chatterguru.com** | E6.1 (full) → E6.2 → E1.4 → E6.3, then E7.2, E7.3, E4.2–E4.4, E5.2–E5.4, E3.5, E3.6, E6.4 | The showcase page, the in-browser Lite tool and a signed Windows download, with bundle continuity between web and desktop. |
