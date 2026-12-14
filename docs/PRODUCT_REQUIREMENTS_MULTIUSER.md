# Product Requirements Document: Career Intel for Everyone

**Status:** Active baseline for epic delivery (updated with GitHub Epic & Slice tracking after PR #111)
**Tracking:** [Epics & Vertical Slices Roadmap](MULTIUSER_PLATFORM_ROADMAP.md) — Epics #124 (Epic 0), #125 (Epic 1), #126 (Epic 2), #127 (Epic 3), #128 (Epic 4), #129 (Epic 5), #130 (Epic 6), #131 (Epic 7).
**Applies to:** `chatterguru-career-intel`. Working public name: *Chatterguru Career Intel*. "ChatterHunter" is an alternative, used only after a trademark check.
**Baseline:** `main` at `9ffb319` (E0.1 fake demo workspace complete via PR #111). Today this is a single-user local tool tuned to one person's search. It has:
- 18 configured company sources, collected through 7 adapters;
- the Opportunity Workbench, Review Inbox and Pursuit Tracker;
- Companies & Source Coverage;
- Resume Studio with DOCX export;
- calendar export.

---

## 0. Product Goal

Career Intel is **Chatterguru's showcase of building genuinely useful tools with AI**. It is offered free to visitors of chatterguru.com, and it has to show two things at once:

1. **The tool itself is useful.** A job seeker who has never heard of Chatterguru should leave with:
   - clearer criteria;
   - companies they did not know about;
   - an honest view of which postings fit them.
2. **The way it was built is credible.** The website tells how the tool was built: AI agents working in small reviewed slices, with tests, safety gates and a human owner who approves every merge. That story is part of the product.

The goal sets the scope:

**Out of scope:**
- accounts and billing;
- a server-side user database;
- paid AI proxies.

**In scope:**
- a fast, private web experience;
- a polished download;
- a public code repository a visitor can read.

### Success measures (no user tracking needed)

| Wave | Measure |
|---|---|
| Wave 0 | A release build passes the private-data gate; legal and trust notes are published. |
| Wave 1 | A new user goes from nothing to a ranked list in under 5 minutes on a fresh machine (timed by hand). |
| Wave 2 | The demo shows at least 30 companies that a typical user in each starter pack would not have named. |
| Wave 3 | Download counts on GitHub Releases, page views of the showcase page (the site's existing analytics, if any), stars and issues on the public repo. |

---

## 1. Vision & Core Philosophy

Most job hunting today goes through ad-driven aggregators. They optimize for recruiter spend, engagement and sponsored listings, not for whether a job fits the candidate. Users end up searching the handful of well-known companies they already know, and "Easy Apply" flattens their background.

**Career Intel is built on one principle: the user is in charge.**

1. **User-owned criteria, not algorithm feeds.** Users define, and can discover step by step, what matters to them:
   - role scope, domain and skills;
   - pay floor and target;
   - commute and remote preferences;
   - company stage and mission;
   - dealbreakers.
2. **Explore beyond known names.** Users find companies they have never heard of through official employer career sites, public job-board (ATS) listings, industry and mission groupings, and regional hubs. It never scrapes gated aggregators.
3. **Evidence-grounded, no fabrication.** Optional AI help clarifies criteria, organizes real evidence and drafts documents. Every claim must trace back to evidence the user has approved. The workflows that run without AI always remain fully supported.
4. **Try on the web, own it locally.** Anyone can use a private in-browser version on chatterguru.com, or download the full app, where resumes, notes, pursuits and AI keys never leave their machine.
5. **Honest about postings.** It flags stale, reposted or "ghost" postings and shows posted pay ranges as written. This is an advantage aggregators have no reason to offer.

---

## 2. Target User Personas

| Persona | Primary Need | Key Pain Point Today |
|---|---|---|
| **P1: Technical or domain specialist** (e.g., RF engineer, software architect, nurse practitioner, mechanical designer) | Set target roles, pay floors and location rules quickly; surface strong openings at niche employers. | Drowns in irrelevant aggregator results and only checks the same 5–10 familiar companies. |
| **P2: Career explorer or switcher** | Doesn't yet know the job titles or target companies; needs help finding criteria and mapping transferable skills. | Keyword search fails without the industry's jargon or the names of adjacent companies. |
| **P3: Fractional consultant or founder** | Tracks two lanes: employee roles, and consulting or contract leads, kept separate. | Generic trackers mix employee roles with business pursuits. |
| **P4: Academic, research or senior executive** | Needs full **CVs**, **tailored 2-page resumes**, **cover letters** and **referral briefs**. | Rebuilding tailored packages by hand for each role takes hours and risks inconsistent claims. |
| **P5: Privacy-conscious user** | Wants full control over career history, notes, pay targets and AI keys. | Won't upload resumes or career plans to job platforms that make money from candidate data. |

**v1 is US-first.** Pay conventions, work authorization and location rules differ abroad. Other regions come later and are called out explicitly when they do.

---

## 3. Functional Requirements

### FR-0: Owner/Product Separation & Public-Safe Release (prerequisite)
- **FR-0.1 No owner data in the product.** Today the repository tracks the founder's own workspace:
  - `PROFILE.md`;
  - `resumes/source/` (Markdown and DOCX);
  - personal values in `config/career_preferences.yaml`, `config/qualification_evidence.yaml` and `config/scoring.yaml`;
  - home-town `location_filters` in `config/company_career_sources.yaml`;
  - a hard-coded candidate name in `resume_docx_export.py`.

  All of it MUST move to a private owner workspace, either an ignored folder or a separate private repo. That workspace loads through the same profile loader as any user's. The product ships only fake demo data.
- **FR-0.2 Release gate.** Every release build (web index, desktop bundle, public repo export) MUST run a private-data scan against an owner-maintained list of private strings stored outside the repository, and fail on any match.
- **FR-0.3 Clean public repository.** Git history on this repository contains the founder's resume, so this repository MUST NOT be made public as is. The showcase uses a **new public product repository** seeded from a scanned snapshot. This repository stays private as the owner's working copy.
- **FR-0.4 Trust pack.**
  - A short privacy notice, terms of use, and a "not career, legal or financial advice" note.
  - Each job-board provider's public terms reviewed and recorded before any automated public refresh.
  - A software licence chosen for the public repository.

### FR-1: Zero-Hardcode User Workspace & Fast Onboarding
- **FR-1.1 Portable user profiles.** All personal, location, domain, pay and lane settings MUST live in a self-contained **user profile pack**, separate from `src/career_intel/`:
  - `workspace/profile.yaml`
  - `workspace/evidence.yaml`
  - `workspace/companies.yaml`
  - `workspace/master_resume.md`
- **FR-1.2 Starter packs & quick start.** A new user MUST reach a working workspace in under **5 minutes**. They can:
  - pick a starter template: *Software & Data*, *Aerospace / RF / Hardware*, *Healthcare / Clinical*, *Operations & Business*, or *Blank*;
  - load their own resume (`.md`, `.txt`, `.docx`, `.pdf`) on their own machine to seed a draft profile and evidence catalog, which they review before it is used; or
  - complete a guided **Criteria Discovery Interview** (a fixed questionnaire, optionally enhanced by AI).
- **FR-1.3 Multiple profiles & portable bundles.**
  - Users MAY keep several workspaces, e.g. *"Alex: Robotics"* and *"Demo"*.
  - They can export and import a portable `.careerbundle.zip`.
  - The web tier stores the same profile format in the browser, so a user can move between web and desktop.
- **FR-1.4 Generalized lanes & geography.**
  - The hard-coded `chatterguru` / `chatterguru_business` lanes become configurable lane definitions: a default `personal_career` lane plus an optional user-named consulting lane. Old identifiers keep working as aliases.
  - The hard-coded DMV-area home towns and tiers become user-defined **home metro and commute zones**, target states, and remote, hybrid and relocation rules. The DMV setup survives only as one regional preset, with no personal home towns in it.

### FR-2: Criteria Discovery & Beyond-Keyword Fit
- **FR-2.1 Criteria builder & tradeoff explorer.** Help users say what they are actually looking for:
  - must-have vs. nice-to-have skills and domains;
  - seniority and scope: individual contributor, staff or principal, people manager, or advisor;
  - pay floor, target and "no-brainer" levels: annual salary or hourly rate, with optional equity or bonus flags. No conversions are invented.
  - lifestyle: remote, hybrid days per week, maximum commute, travel, relocation;
  - mission, industry and company size, and explicit dealbreakers (e.g., on-call, travel percentage, contingent contracts).
- **FR-2.2 Two-layer matching.**
  - **Layer 1 (rule-based, offline, always on):** an explainable engine covering keywords and synonyms, structured requirements, pay, location and listing confidence.
  - **Layer 2 (optional AI fit assist):** when the user turns it on, it explains transferable skills. AI commentary stays separate from the rule-based facts, the listing confidence and pay.
- **FR-2.3 "Why did this rank here?"** Plain-language explanations, e.g. *"Meets pay target and remote preference; missing 1 preferred skill"*. They come straight from the rule-based breakdown.

### FR-3: Company Exploration ("Find Companies You've Never Heard Of")
- **FR-3.1 Company explorer.** Users browse employers by:
  - industry or mission;
  - hub metro or remote-first footprint;
  - organization type and size;
  - supported public job-board provider.
- **FR-3.2 Curated public company directory.**
  - Ship modular, public-safe **directory packs**, one per industry. Each entry has a verified official careers URL, job-board identifiers, industry tags and hub metros.
  - An automated **health check** re-verifies every URL and job board on a schedule and flags stale entries. A stale directory quietly destroys trust.
  - Upkeep across industries needs a named owner, recorded in the directory README.
- **FR-3.3 Shared public job index.**
  - One scheduled refresh, at most daily, scans the directory's public job boards and publishes a read-only **public job index**: job postings only, with no user data.
  - The web tier and first-run demo read this index, so visitors never trigger scans.
  - Per-user live scans stay a desktop feature.
- **FR-3.4 Add & verify a company.** A guided workflow finds an employer's official careers page or job board and checks its public-source policy status. The user explicitly confirms before it goes on their watchlist. Optional AI suggestions are allowed but must be verified the same way.
- **FR-3.5 Official-source guardrails.** The project's core safety rules still apply:
  - official employer career sites and documented public job-board endpoints only;
  - no logged-in LinkedIn or Indeed scraping;
  - explicit source health: `Success` / `Partial` / `Cached` / `Failed`;
  - no automated job applications or outreach.
- **FR-3.6 Supported providers.** Adapters exist today for Greenhouse, Lever, Ashby, Workday, iCIMS, SuccessFactors and one employer-specific portal. SmartRecruiters and others are planned (E3.6); they are not supported yet.

### FR-4: Optional AI (Bring Your Own Key, Local-First, Evidence-Grounded)
- **FR-4.1 Pluggable provider layer.** One internal interface supports:
  - `none`: offline, rules only. **This is the default**: zero cost, zero network.
  - Cloud models with the user's own API key, stored locally or for the session only, never committed. *Desktop app only in v1.* A hosted server would see the key and the text.
  - Local models (Ollama or a local OpenAI-compatible endpoint), fully on-device.
  - Model names live in configuration, never in code. They change every few months.
- **FR-4.2 Outbound data rules.** Removing personal data by pattern-matching is not enough, so before any cloud call:
  - **Send only structured evidence the user has approved, never the raw resume or private notes.**
  - **Always show an "exactly what will be sent" preview**, and require a click per action.
  - Apply token and cost caps per action.
- **FR-4.3 AI assistant workflows.**
  1. **Criteria coach:** turns fuzzy goals into an editable `profile.yaml` diff.
  2. **Evidence extractor:** turns a resume into candidate capability statements with verbatim source quotes, approved one by one.
  3. **Company & adjacent-role explorer:** suggests lesser-known companies and adjacent titles, badged `AI suggestion: verify official source`.
  4. **Document co-author:** writes only from approved evidence and flags unsupported requirements as `Verify / Do Not Fabricate`.
- **FR-4.4 Grounded-claim verifier.** Every AI-assisted draft passes a rule-based check:
  - It **guarantees** these claim types are traced to cited evidence, and flags any that are not: numbers, percentages, dollar amounts, dates, degrees, certifications, clearances, job titles, employer and product names.
  - Reworded qualitative claims (e.g., "led a team of 12" becoming "led large teams") **cannot be caught reliably** by rules. They go through a human sentence-by-sentence review.
  - Falling back to the rule-based builder takes one click.

### FR-5: Career Document Studio
Extend Resume Studio (#83) and the DOCX exporter (#84) to cover:
- **FR-5.1 Tailored resumes** (1–2 pages): evidence-traced Markdown, a manifest, ATS-friendly DOCX and PDF.
- **FR-5.2 Full CV:** publications, presentations, patents, grants, teaching and leadership, without 2-page pressure.
- **FR-5.3 Cover letters:** 3–4 paragraphs, grounded in the posting's top verified matches. No invented enthusiasm or metrics.
- **FR-5.4 Interview prep & referral briefs:** for each pursuit, matched strengths, gaps to prepare for, questions to ask, pay talking points, and a short referral note. These are copy-only and never sent automatically.
- **FR-5.5 Formats & styles:**
  - DOCX from the existing pure-Python builder, PDF and Markdown, with 3 style presets.
  - The PDF path uses a pure-Python renderer, because most users have neither Word nor LibreOffice. It is tested against the DOCX content so the two never disagree.

### FR-6: Job-Seeker Signal Features
- **FR-6.1 Ghost-job & freshness flags:** postings that are reposted, open for months, or recur unchanged get flagged. This uses the existing listing-confidence and dedupe logic.
- **FR-6.2 "New since your last visit" & saved searches:** builds on the weekly discovery and keyword search.
- **FR-6.3 Pay transparency view:** posted ranges, normalized as written, compared with the user's floor and target. No estimated pay for unposted ranges.

### FR-7: Two-Tier Distribution (Website + Download)
- **FR-7.1 Tier 1, web (chatterguru.com):**
  - A showcase page tells both stories: what the tool does, and **how it was built with AI**.
  - An in-browser **Career Intel Lite**: criteria setup, filtering and ranking over the shared public job index, and company exploration.
  - The profile lives only in the visitor's browser storage, with export and import. Nothing about the visitor reaches Chatterguru.
  - See the study's Option D.
- **FR-7.2 Tier 2, desktop download:**
  - A double-click app for Windows first, then macOS and Linux.
  - Runs the full local UI bound to `127.0.0.1`, with no Python setup.
  - Data lives in the operating system's user data folder.
  - Update notices are opt-in; it never updates itself silently.
  - Builds are code-signed (see the study for costs) and published with SHA-256 checksums.
- **FR-7.3 Public code:** the public product repository (FR-0.3) is linked from the showcase page.

---

## 4. Non-Functional Requirements

| ID | Category | Requirement |
|---|---|---|
| **NFR-1** | **Privacy** | Resumes, notes, pursuits and API keys MUST never be logged, sent as telemetry, committed, or received by any Chatterguru server. The web tier has no backend for user data. |
| **NFR-2** | **No fabrication; human in the loop** | No workflow may invent experience, degrees, clearances or metrics, apply to jobs, or contact employers. |
| **NFR-3** | **Offline-first, rule-based core** | Onboarding, scoring, company coverage, the review inbox, pursuits, the document studio and DOCX export MUST run locally with `provider=none` and give the same output on every run. |
| **NFR-4** | **Usable by non-technical people** | Plain language without developer jargon; safety notes collected in Help instead of repeated on every page; first-run empty states; usable from 1440 px down to phone widths; page switches under 1 s; WCAG 2.2 AA basics (contrast, keyboard use, labels). |
| **NFR-5** | **Windows / OneDrive reliability** | Every file change uses an atomic temp file, `fsync` and `os.replace`, with Windows reserved-name checks, symlink rejection, and no POSIX-only assumptions. |
| **NFR-6** | **Founder workspace compatibility** | The founder's existing workspace keeps working, but as a **private profile pack loaded from outside the product**, never as data inside it (FR-0.1). Existing tests move to fake fixtures. |
| **NFR-7** | **Public-safe releases** | Every published artifact passes the FR-0.2 private-data gate. |

---

## 5. Codebase Decoupling Inventory (current → multi-user)

An audit of `src/career_intel/` and tracked files on `main` (`e800d03`):

| Location | Current single-user coupling | Target |
|---|---|---|
| `PROFILE.md`, `resumes/source/*` | The founder's profile and master resume are tracked. | Move to the private owner workspace (FR-0.1). |
| `config/career_preferences.yaml`, `config/qualification_evidence.yaml`, `config/scoring.yaml` | Personal location, evidence and pay values. | Private owner workspace; the product ships fake starter packs. |
| `config/company_career_sources.yaml` | Home-town `location_filters` on two sources. | Generic regional filters taken from the active profile. |
| `career_preferences.py` | Hard-coded home towns and the `chatterguru_business` lane. | Configurable `home_zones`, `regional_metros`, `remote_preference` and lane id. |
| `discovery_workspace.py` | `dmv_remote`, `dmv_only`, `_OUTSIDE_DMV_STATE_NAMES`. | `local_remote`, `local_only` and `all`, derived from the profile's home region. |
| `discovery_relevance.py` | Hard-coded domain and DMV terms. | Loaded from the active profile's domains, role families and zones. |
| `dashboard.py`, `discovery.py`, `discovery_feedback.py`, `review_actions.py` | The `"chatterguru"` lane and the `"remote_or_dmv"` reason tag. | A configurable lane with a display name, `"remote_or_local"`, and aliases for old values. |
| `score.py` | Defense-specific default keywords and a personal pay baseline in `DEFAULT_CONFIG`. | Neutral defaults plus the active profile's `scoring.yaml`. |
| `resume_docx_export.py` | Hard-coded candidate name fallback. | Name read from the active profile; neutral fallback `"Candidate Name"`. |
| `ui/app.py` | One fixed workspace; `_cached_dashboard` keeps 2 entries. | Workspace switcher and a setup wizard when no profile exists. |
