# Local Career Dashboard

## Purpose

The local browser UI turns the career-intelligence backbone into a guided public-source search and human-review workspace. It helps a user preview approved company sources, understand the review backlog, inspect opportunity details, review shortlist priority, and interpret weekly source health without requiring candidate IDs, CLI flags, or repository-path knowledge.

The UI is read-only during ordinary navigation. Find Jobs and Add Official Job expose narrow, explicitly confirmed queue-intake boundaries, Review Inbox exposes separate explicitly confirmed boundaries for feedback and queue lifecycle decisions, and Pursuits exposes a separate confirmed local tracking boundary after acceptance.

## Install And Launch

The core package and CLI do not require Streamlit:

```bash
python -m pip install -e .
```

Install the optional UI dependency and launch from the repository root:

```bash
python -m pip install -e ".[ui]"
python -m career_intel.ui --root .
```

The launcher forces the server address to `127.0.0.1`, runs headless, preserves cross-site request protections, and disables Streamlit usage telemetry. The dashboard is local only and is not a cloud-hosting design.

## Views

### Overview

Overview summarizes lifecycle backlog, inbox relevance bands, the latest valid weekly source-health record, change counts, and concise next-review guidance. Missing queue or weekly history produces an explicit empty state.

### Find Jobs

Find Jobs provides a dry-run-only interface to the existing structured public-source scanner. It lists only companies that pass the same automation-ready registry validation, source-policy checks, and implemented-adapter gates used by the CLI.

The page does not contact a provider during navigation or configuration. When validated ignored last-good results exist, it loads and reanalyzes them against the current queue and current public-safe configuration so the workspace opens immediately. A provider request begins only after the user selects at least one company, acknowledges that the search will contact public sources, and presses **Refresh public jobs**. Company selection, maximum jobs per company, request timeout, and the approved-source registry are grouped under **Advanced scan settings**. Those values remain bounded by the presentation service and existing adapter options.

The live preview checks no more than four independent company sources concurrently. Adapter discovery is the only concurrent phase. Queue-known checks, duplicate ownership, candidate disposition, and final result assembly run afterward in deterministic registry-priority order, so network completion order cannot change which source owns a duplicate. The preview preserves source failure isolation, GET-only transport, response-size limits, timeout limits, redirect checks, and provider host allowlists. It does not add intra-provider retries or concurrent Greenhouse detail requests. Registry priority is scan order only; it is not employer quality, compensation quality, culture quality, opportunity fit, or a recommendation ranking.

Each successful live source atomically replaces one validated normalized last-good file under ignored `data/discovery/last_good/`. A provider failure may use that source's preserved last-good result, but the UI labels it **Cached**, retains the live error, and treats coverage as incomplete. An invalid cache is isolated to its source. Cache-only page load never contacts an adapter, and every cached candidate is rechecked against the current Review Inbox and accepted captures before its disposition is shown. Last-good files contain normalized public candidates, not raw response bodies, and are separate from the weekly change-detection baselines under `data/discovery/cache/`.

The active preview also remains in Streamlit session memory. The opportunity workspace appears before source diagnostics and provides:

- progress for every selected company
- fetched and normalized counts
- potential-new records that are not currently represented locally
- already-known records matched through local queue/raw-capture duplicate keys or another identity already encountered in the same preview
- a default **Local + Remote** location view (labelled with your region's name once set), plus Remote only, Local only, Local + Remote + unclear, and All locations
- minimum posted annual ceiling, known-annual-pay, fit-band, maximum-required-evidence-gap, and title/company/skill filters
- a compact decision table with title, company, location, work model, annual pay, fit, required review, listing confidence, and source
- bounded public posting details, safe source links, warnings, and controlled errors for the selected opportunity
- the existing explainable discovery-fit score, band, and concise reasons
- a separate listing-confidence level, public evidence, source date when available, and controlled posting-language warnings
- raw posted compensation plus conservative annual and hourly normalized ranges, bonus/equity indicators, and ambiguity warnings
- explicit required/preferred statements with conservative public-safe resume anchors, evidence states, and cautions

Explicit remote work and locations in your configured region are eligible in the default view. Clearly non-local on-site/hybrid locations are excluded until **All locations** is selected. Blank, unknown, nationwide, broad state-only, and multi-location values remain unclear instead of being treated as local. Until a region is configured, every on-site location is unclear and the default view includes them. Location text containing the word remote is not enough: the normalized work model must explicitly be remote.

Potential-new records are ordered by the existing discovery-relevance model, then stable company, title, and candidate-ID tie-breakers. That **Best fit** quick view remains the default. The other focused views are **Highest annual pay**, **Highest pay + fewer evidence gaps**, and **Fewest required-evidence gaps**. Unknown annual pay stays unknown and is excluded only by an explicit positive pay threshold or known-pay filter. Missing qualification analysis or zero extracted required statements also stays unknown and is excluded when a maximum evidence-gap filter is active. Find Jobs does not introduce another fit model or change final opportunity scoring.

Source diagnostics follow the opportunity and save workspace. **Success** means complete coverage for the bounded preview. **Partial** means the source responded but reached a result, page, or other coverage limit; absence from that run does not imply closure. **Cached** means a validated local last-good result is visible and may be stale. **Failed** means the source did not return usable live or cached results. One source failure does not hide usable jobs from other sources.

Listing confidence describes the evidence that an official public posting is current, identifiable, and actionable. Positive evidence includes an approved structured source or approved employer-owned career page, stable provider job identity, verified job-specific link, available public description, and recent explicit provider date. The evaluator conservatively flags contingent contract/task-order award, pending funding, customer approval, evergreen recruitment, future opportunity, general application/talent community, candidate pipeline, future-dated, aging, and older-posting signals. A safe careers-board fallback remains available for navigation but is not mislabeled as a verified job-specific link.

Fit and listing confidence stay independent. A contingent role can be an excellent technical fit while remaining low-confidence/actionability until the award, funding, or approval is verified. Listing confidence is not employer quality, culture quality, likelihood of interview, probability of hire, or a promise that the employer will fill the role. A missing provider date is a prompt to verify the posting, not proof that it is fake.

Qualification evidence is independent from both. It maps only explicit public requirements to a validated public-safe evidence catalog. **Evidence found** is a lead for human review, not proof that every clause is satisfied. Partial evidence, clearance/current-status checks, scoped years, and missing configured evidence remain visible. The matrix never changes a fit score, salary order, listing confidence, queue decision, or resume.

Nothing is selected automatically. After inspecting the filtered results, the user may select visible potential-new jobs and pass a second explicit confirmation before saving. The save service persists the exact full candidates from the completed in-memory preview; it does not rerun a provider request or reconstruct records from bounded presentation fields. It rechecks the current queue immediately before writing, skips newly known records, preserves duplicate protections, and reports each saved, skipped, or failed result. The completed preview stays available in session memory.

Saving adds selected jobs only to the ignored local Review Inbox. It does not apply, accept, score, promote, generate reports, write feedback, change a weekly baseline, or persist raw provider responses. Closing or reloading the browser may discard selections and other session-only UI state; validated last-good source results remain available for the next cache-only page load.

### Add Official Job

Add Official Job makes an employer or official ATS posting usable even when its company has no approved adapter. It accepts:

- one job-specific official HTTPS URL
- explicit company and title
- bounded, nonempty pasted public job text
- optional public location and compensation text

The page never opens, fetches, follows, validates live, or scrapes the supplied URL. It rejects URL credentials, fragments, custom ports, IP and local hostnames, unsafe paths, general careers/search pages, and known aggregator hosts such as LinkedIn, Indeed, ClearanceJobs, Glassdoor, ZipRecruiter, and Google Jobs. Tracking parameters are removed before the URL becomes the canonical identity.

Pasted content is size-bounded and normalized to plain text. Script and style content is discarded, including encoded markup, before the text enters the existing candidate model. The user must confirm that both the URL and pasted content are public. Recruiter messages, private notes, internal material, CUI, export-controlled details, classified information, and non-public customer information do not belong in this form.

The normalized candidate uses deterministic URL-based identity, `manual_input` source type, `manual_public` policy, and explicit no-network provenance. The in-memory preview reuses the existing discovery-fit and listing-confidence services. A manually supplied official URL counts as a job-specific link for review, but it is not promoted to adapter-verified structured-source evidence and normally remains `needs_verification` until a human checks the live page and date.

Saving uses the same second confirmation and exact-preview persistence service as Find Jobs. Before writing, the workflow rechecks candidate ID, canonical URL, and source identity against the current Review Inbox and promoted captures. An already-known official URL cannot overwrite a terminal status, human notes, feedback, or other saved fields.

### Review Inbox

Review Inbox presents one opportunity at a time by title, company, and location. The internal candidate ID is passed to the domain layer by the UI and never needs to be copied or typed.

Review has two independent forms:

1. **Shortlist feedback** records Good match, Maybe, or Not relevant; Personal career, ChatterGuru, or Both; controlled reason tags; and an optional private note. Saving feedback does not change queue lifecycle state.
2. **Queue decision** explicitly accepts and promotes, defers, rejects, marks duplicate, or requeues where the existing transition table permits it. A queue decision does not create or alter feedback.

Every form requires both a submit button and a confirmation checkbox. Lifecycle decisions also require a human-written reason. A page loaded before another local change is rejected as stale instead of overwriting newer state.

Duplicate targets are selected by human-readable opportunity labels from existing queue records. Self-reference, missing targets, invalid transitions, malformed records, and stale selections fail without changing the candidate.

**Accept & promote** is the repository's existing combined operation. The form requires an explicit conflict-review outcome and opportunity type, then uses the established promotion validation, duplicate blocking, collision protection, and ignored local Markdown output. It does not tailor a resume, contact a recruiter, or apply.

### Pursuits

Pursuits tracks only opportunities already accepted and promoted through Review Inbox. Starting a pursuit rechecks accepted state, candidate identity, and normalized canonical URL at submission time. It then creates one minimal ignored JSON record under `data/pursuits/records/` after an explicit confirmation.

The page lists active pursuits with overdue due dates first, upcoming due dates second, and undated next actions last. Company, title, and candidate ID provide deterministic tie-breakers. Active, all, and exact-stage filters are available, along with one selected-pursuit update form.

Supported stages are Preparing, Applied, Screening, Interviewing, Offer, and Closed. Active stages require a blank outcome; closing requires Accepted, Rejected, Withdrawn, Declined, Role closed, or Other. Closed pursuits are read-only. Updates use the page's exact `updated_at` revision, so a stale browser session cannot overwrite a newer local change.

The pursuit record contains only stable identity, title, company, canonical public URL, stage/outcome, next action/due date, and timestamps. It excludes the full posting, résumé content, private notes, contacts, and attachments. Individual malformed records are isolated as warnings, while invalid pursuit state blocks mutations until reviewed. The store rejects unsafe paths, symlinks, oversized files, invalid schemas and dates, and duplicate IDs or URLs, and preserves the prior valid record if atomic replacement fails.

Opening or filtering Pursuits makes no network request and writes nothing. Starting or updating a pursuit does not open the source, submit an application, contact anyone, send email, create calendar events or reminders, generate a résumé, or change discovery scoring.

### Opportunities

Opportunities provides company, queue-status, relevance-band, work-model, location, and opportunity-lane filters with deterministic sorting. Relevance remains the default; salary-first choices use posted annual ceiling, midpoint, floor, or hourly ceiling. Additional review choices order by required-evidence gaps or by annual ceiling with required-evidence tie-breakers. Annual and hourly values are never converted into each other, missing compensation remains unknown rather than zero, and absent extracted requirements remain unknown rather than fully evidenced. Selection uses a human-readable title, company, and location label. The internal candidate ID appears only under technical details.

The detail view includes only public opportunity content, conservative posted-compensation analysis, qualification-evidence review, and derived relevance signals. It does not expose candidate human notes, feedback notes, or private source material. Bonus and equity indicators record language presence only and do not estimate total compensation. Qualification anchors are not an automated qualified/unqualified decision. See `compensation_normalization.md` and `qualification_evidence_review.md`.

### Weekly Changes

Weekly Changes loads the newest valid structured run record under `data/discovery/logs/`. It shows run mode, source health, coverage, baseline state, change totals, and saved public observations. It does not parse generated Markdown reports.

Weekly records created before observation persistence was added can still show totals and source health. Their observation table displays a controlled compatibility message instead of recomputing classifications.

### Help

Help explains discovery, the review inbox, feedback versus queue decisions, accept-and-promote behavior, relevance versus final scoring, dry-run and write behavior, weekly baselines, and each conservative change classification in plain language.

## Architecture

```text
python -m career_intel.ui
    -> localhost-only Streamlit launcher
    -> Streamlit rendering layer
    -> framework-independent dashboard presentation service
    -> dry-run-only discovery preview service
    -> read-only targeted-workspace filter service
    -> no-network official-job intake service
    -> confirmed exact-preview save service
    -> explicitly confirmed review-action service
    -> explicitly confirmed local pursuit service
    -> existing scanner, adapters, queue, feedback, relevance, promotion, and weekly-state functions
```

`src/career_intel/dashboard.py` is the framework-independent presentation layer. It loads each local data family once per dashboard render, applies deterministic presentation ordering, and returns privacy-shaped view models. Those models do not contain candidate human notes or feedback notes.

`src/career_intel/review_actions.py` is the framework-independent mutation boundary. It validates confirmation, controlled values, human reasons, candidate revision, transition availability, and duplicate targets before delegating to existing domain methods. It never infers feedback from a lifecycle choice or a lifecycle choice from feedback.

`src/career_intel/discovery_preview.py` is the framework-independent execution boundary for Find Jobs. It validates confirmation for network refreshes, exact approved-source selection, bounded options, dry-run results, safe public URLs, and bounded public previews. Live refreshes call `DiscoveryScanner.scan_all(..., write=False)` with bounded source concurrency, last-good updates, and provider-failure fallback. Cache-only loads call `DiscoveryScanner.load_last_good(...)` and make no provider request. Both paths return immutable presentation models plus a non-rendered exact candidate snapshot held only in session memory; neither invokes the CLI.

`src/career_intel/discovery_last_good.py` validates and atomically replaces ignored per-source normalized preview files. It binds every file to the approved company, provider, and source identifier; rejects malformed, oversized, mismatched, duplicate, or symlinked state; and never reads or writes weekly change-detection baselines.

`src/career_intel/discovery_workspace.py` is the framework-independent, read-only Find Jobs filter layer. It classifies explicit remote, local, unclear, and clearly distant locations; applies disposition, pay, fit-band, qualification-gap, and text filters; and delegates ordering to the existing preview sort implementation. It does not mutate candidates, make network requests, or reinterpret unknown pay or evidence as zero.

`src/career_intel/official_job_intake.py` is the framework-independent no-network boundary for Add Official Job. It validates and canonicalizes the supplied official URL, normalizes bounded public fields and content, creates stable manual-public provenance, checks existing duplicate state, and delegates only read-only analysis to the shared preview service. It never imports or calls an adapter transport.

`src/career_intel/listing_confidence.py` is a framework-independent, read-only evidence evaluator. It derives controlled confidence categories and warnings from normalized public fields without changing provider payloads, relevance weights, queue state, or final scoring. Preview ranking delegates fit to `triage_discovery_candidate(...)` and keeps analysis failures isolated so a successfully fetched posting remains visible with an unavailable analysis state.

`src/career_intel/compensation.py` is a framework-independent, read-only posted-compensation normalizer. It prefers explicit public compensation text, otherwise inspects bounded compensation-context excerpts, keeps annual and hourly units separate, rejects currency conversion and unsupported periods, and exposes immutable derived values and warnings. It does not alter the candidate or scoring configuration.

`src/career_intel/qualification_evidence.py` is a framework-independent, read-only requirement extractor and evidence mapper. It separates explicit required and preferred statements, validates `config/qualification_evidence.yaml`, returns immutable public-safe anchors and cautions, and keeps clearance/current-status and quantified-scope claims conservative. It never parses private resume variants or declares a candidate qualified.

`src/career_intel/discovery_preview_save.py` is the framework-independent queue-intake boundary. It requires a second confirmation, accepts only exact potential-new IDs from the current preview, reuses the scanner's duplicate index to recheck current state, clones the full candidate payload, and delegates each local write to the existing `DiscoveryQueue`. It executes no scanner, adapter, transport, report, feedback, promotion, or weekly-state operation.

`src/career_intel/pursuits.py` is the framework-independent post-acceptance tracking boundary. It rechecks accepted state and duplicate identity before creation, validates the exact minimal schema, applies optimistic concurrency, orders due work deterministically, and atomically replaces ignored local records. It imports no adapter or provider transport and performs no network access.

`src/career_intel/ui/pursuits.py` is the focused Pursuits renderer. It loads only pursuit state and accepted queue candidates, shows malformed-record warnings without hiding valid records, and delegates every mutation to the pursuit store.

`src/career_intel/ui/app.py` routes the eight views. It resolves navigation before loading page-specific data, so Find Jobs, Add Official Job, Pursuits, and Help do not load the complete dashboard model. It does not invoke the CLI, call provider adapters directly, reproduce relevance scoring or source policy, or implement weekly change classification.

Streamlit is imported only by the optional launcher and renderer. Core modules and CLI commands remain importable without it installed. Launching without the UI extra produces a short installation message rather than an import traceback.

## Local Data Sources

The dashboard reads ignored local state produced by the existing workflows:

- review candidates under `data/discovery/`
- normalized per-source Find Jobs previews under `data/discovery/last_good/`
- feedback sidecars under `data/discovery/feedback/`, limited in presentation models to judgment, opportunity lane, and controlled reason tags
- weekly run records under `data/discovery/logs/`
- minimal pursuit records under `data/pursuits/records/`
- committed relevance, preference, and company-source configuration

Use the established CLI discovery workflow to create this state or the Review Inbox to make supported human-review changes. Do not edit internal JSON records manually.

Missing state is treated as an empty workspace. Malformed queue, feedback, or weekly state is reported as a controlled message and is not silently ignored. A malformed historical weekly record does not prevent another valid record from being displayed.

## Read And Mutation Boundary

Opening, browser reloading, filtering, selecting, and navigating the dashboard do not make provider requests and do not create or modify:

- discovery queue files or lifecycle states
- feedback sidecars
- weekly snapshots or run records
- raw opportunity captures
- generated reports
- configuration files

One explicitly confirmed **Refresh public jobs** action may make bounded GET-only requests to the selected approved public providers, with at most four independent company sources in flight. It always runs the scanner with `write=False`; it may atomically replace ignored normalized files under `data/discovery/last_good/`, but it does not create queue records, feedback, weekly snapshots, run records, raw captures, reports, or configuration. Preview results also remain in browser-session memory.

One explicitly confirmed **Preview official job** action may validate and analyze only the user-supplied URL and pasted public text. It makes no network request and writes nothing. Its exact normalized candidate remains in browser-session memory.

One separately submitted and confirmed **Save selected jobs** action may add only the chosen potential-new candidates from that completed in-memory preview to `data/discovery/inbox/`. It makes no network request, rechecks duplicate state, never overwrites an existing candidate, and reports partial failures. It does not modify feedback, baselines, logs, reports, raw captures, accepted captures, or configuration.

Only an explicitly submitted and confirmed Review Inbox form may additionally write:

- one feedback sidecar through the existing atomic feedback upsert; or
- one queue lifecycle decision through the existing queue methods; or
- for **Accept & promote**, one validated ignored local Markdown capture plus the accepted queue state

Only an explicitly confirmed Pursuits action may additionally create or atomically update one minimal record under `data/pursuits/records/`. Creation rechecks accepted status and duplicate identity. Updates require the exact prior `updated_at` value. Neither action reads a provider, changes queue state, or contacts anyone.

Feedback preserves an existing private note when the note box is left blank. Presentation models never contain candidate human notes or feedback notes. Queue actions preserve unrelated candidate fields and unknown future JSON fields.

The UI provides no provider write scan, weekly write mode, baseline advancement, stale marking, scored-report generation, settings editing, resume tailoring/upload, recruiter contact, application submission, pursuit deletion, or pursuit reopening.

## Privacy And IP Boundary

The dashboard makes no network request during ordinary navigation or cache-only page load. Find Jobs may contact only already approved public provider contracts after explicit user confirmation, through bounded transports and exact host/path allowlists. The SuccessFactors contract includes GET-only parsing of server-rendered public search and job pages on three reviewed employer-owned hosts. Add Official Job never contacts its supplied URL. Neither path transmits local opportunity records, feedback, notes, reports, resumes, or private profile data. Review actions and last-good preview updates write only inside the ignored local repository workflow paths. The UI has no cloud hosting, authentication, external analytics, notifications, scheduling, LLM, embedding, private-source, general-purpose crawling, or application-automation integration.

Only fake public-safe data belongs in automated tests or screenshots. Never commit real queue records, pursuit records, feedback, weekly state, reports, resumes, private notes, fetched postings, credentials, proprietary information, employer-private material, CUI, ITAR/EAR-controlled details, classified information, or sensitive correspondence.

## Validation

Run the core suite without requiring Streamlit:

```bash
python -m pytest --basetemp=.pytest_tmp
git diff --check
python -m career_intel.cli sources validate
python -m career_intel.cli sources coverage
```

Then install the optional extra and launch against an empty or fake public-safe workspace. Confirm that the server listens only on `127.0.0.1`, all eight views render, and a before/after filesystem comparison shows:

- navigation alone changes no workflow state
- one confirmed fake-provider discovery preview reports progress but changes no workflow state
- fake preview rows preserve separate fit and listing-confidence fields and keep exact candidate payloads unchanged
- one confirmed preview save writes only explicitly selected exact candidates to the Review Inbox and performs no provider request
- one confirmed feedback action changes only its feedback sidecar
- one confirmed non-promotion decision changes only its candidate lifecycle record
- one confirmed Accept & promote action writes only its accepted candidate record and ignored local Markdown capture
- Pursuits navigation performs no network request or mutation
- one confirmed pursuit creation or update writes only its minimal ignored pursuit record
