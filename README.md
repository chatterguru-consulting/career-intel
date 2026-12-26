# Career Intel

Find, score, summarize, and organize career and consulting opportunities in a private, user-controlled Python and Streamlit workbench built by Chatterguru Consulting LLC.

Career Intel runs as an in-browser static web tier (*Career Intel Lite*), a local desktop/Streamlit workbench (`127.0.0.1`), or a session-isolated hosted demo workbench, using transparent rule-based scoring and strictly human-in-the-loop document drafting.

## Focus

- Multi-user, configurable career workspaces (`profile.yaml` and starter domain packs)
- Optional consulting / business-development lane alongside W-2 roles
- Configurable regional, remote, hybrid, and relocation preferences
- Official public employer career pages and documented public job-board APIs only

## Public-Safe Boundary

Use only:

- Public job postings
- Public opportunity notices
- User-owned resume/profile summaries
- ChatterGuru-owned public-safe materials
- Generic career and capability descriptions

Do not ingest proprietary employer documents, CUI, ITAR/EAR-controlled material, classified information, employer code, screenshots, internal tools, or non-public customer information. See `IP_BOUNDARY.md`.

## Keep Personal Data Out of This Repository

This repository is public and holds product code only. Keep your own `PROFILE.md`, `config/`, `data/`, `resumes/` and `reports/` in a separate private folder, and point the app at it:

```powershell
$env:CAREER_INTEL_WORKSPACE = "<your private workspace folder>"
python -m career_intel.ui
```

`--root "<folder>"` does the same for a single run. Git ignores root-level copies of those paths here as a backstop. Where the layout and commands below mention `config/`, `data/`, `resumes/` or `reports/`, they mean paths inside your workspace.

### Remote civilian engineering shortlist

For early and mid-career mechanical design, CAD/CAE support, industrial engineering
and logistics, start in a **new private folder outside the checkout**. From the
repository root, run this PowerShell example in a Python environment with the CLI
installed. The copy refuses to overwrite an existing workspace.

```powershell
$env:CAREER_INTEL_WORKSPACE = Join-Path $HOME "career-private-engineering"
python -c "import os, shutil; shutil.copytree('examples/remote_engineering', os.environ['CAREER_INTEL_WORKSPACE'])"
python -m career_intel.cli discovery import tests/fixtures/fictional_cad_support.json
python -m career_intel.cli discovery shortlist
```

Skip the import for an empty inbox. The fictional CAD listing should show both
a domain match and its Canada-only restriction. Edit the private `profile.yaml`
to change role families and search terms. These are interests, not evidence of
skills. The private `config/discovery_relevance.yaml` adjusts seniority and
remote weights. Keep `domain_groups` unset there to use the profile's terms.

**Review before accepting.** Remote preference boosts ranking but does not
filter out on-site jobs or establish eligibility. Check the official posting
for permitted countries and states, time zones, travel, work authorization and
sponsorship. Leave unclear restrictions, years and software skills unresolved
until verified. Defer mismatches or unknowns even for a strong match.

The example enables no live sources. For a real search, use a fresh folder
and import local JSON from official public postings only, or configure the
[official source registry](docs/company_career_source_registry.md). Preview
approved sources with `python -m career_intel.cli discovery scan-all` before
adding `--write` to populate the private inbox. Rerun the shortlist after import.

## Repository Layout

```text
config/                         Editable scoring and search terms
config/career_preferences.yaml  Public-safe commute and lifestyle preference scoring
config/target_companies.yaml     Public-safe target company categories and aliases
config/company_career_sources.yaml Public-safe official careers-source registry
config/discovery_relevance.yaml Public-safe discovery-inbox triage rules
config/qualification_evidence.yaml Validated public-safe requirement evidence catalog
config/resume_angles.yaml        Public-safe resume-angle and evidence-anchor configuration
config/scoring.yaml              Final opportunity scoring weights and compensation targets
config/search_terms.yaml         Reference phrases for manual job and contract searches (not read by code)
data/raw/job_posts/             Manually saved public job descriptions
data/raw/contracting_opportunities/
data/profile/                   Local/private ignored profile inputs
data/pursuits/records/          Local/private ignored pursuit state
examples/demo_workspace/        Complete fake runnable demo workspace (zero owner data)
examples/public_safe_opportunities/
docs/FRONTIER_AI_AND_DISTRIBUTION_STUDY.md Frontier AI integration & web/local distribution architecture study
docs/MULTIUSER_PLATFORM_ROADMAP.md Multi-user platform epics & vertical slices roadmap
docs/PRODUCT_REQUIREMENTS_MULTIUSER.md Multi-user Career Intel product requirements document (PRD)
docs/company_review_workflow.md Target-company review workflow
docs/company_career_source_registry.md Company-first careers-source registry workflow
docs/compensation_normalization.md Conservative posted-compensation normalization
docs/discovery_coverage.md      Typed source-coverage contract (complete, partial, failed)
docs/ashby_discovery_adapter.md First approved live Ashby API adapter
docs/career_preference_workflow.md Commute and lifestyle preference workflow
docs/discovery_automation_plan.md Future public-source discovery plan
docs/discovery_feedback_calibration.md Local discovery-feedback calibration workflow
docs/discovery_change_detection.md Provider-neutral weekly change detection and briefing
docs/discovery_relevance_triage.md Discovery-inbox relevance triage workflow
docs/discovery_review_queue.md Local discovery candidate review queue
docs/greenhouse_discovery_adapter.md Bounded Greenhouse API adapter
docs/greenhouse_source_coverage_expansion.md Verified expanded Greenhouse source coverage
docs/icims_discovery_adapter.md Bounded public iCIMS adapter
docs/lever_discovery_adapter.md First approved live Lever API adapter
docs/local_ui_dashboard.md      Local dashboard, guided review, and safety
docs/manual_opportunity_pilot.md Manual current-opportunity pilot workflow
docs/official_job_url_intake.md No-network official posting intake
docs/private_source_intake_workflow.md Local-only private source intake and templates
docs/pursuit_tracker.md         Local accepted-opportunity pursuit workflow
docs/qualification_evidence_review.md Explicit requirement and public-safe evidence review
docs/multi_company_discovery.md Batch discovery across approved sources
docs/scoring_calibration.md First-pilot scoring correctness notes
docs/resume_workflow.md         Master resume source workflow
docs/resume_tailoring_workflow.md Opportunity-specific resume positioning workflow
docs/structured_source_coverage_expansion.md Source-coverage history
docs/successfactors_discovery_adapter.md Bounded public SuccessFactors page adapter
docs/workday_discovery_adapter.md Bounded public Workday adapter
resumes/source/                 Committed master resume source and markdown mirror
resumes/tailored/               Local tailored outputs, ignored except .gitkeep
src/career_intel/               Python package
templates/                      Markdown report templates
reports/                        Generated reports
tests/                          Pytest coverage with fake opportunities
```

## Input Format

Save one markdown file per opportunity in either:

- `data/raw/job_posts/*.md`
- `data/raw/contracting_opportunities/*.md`

These local raw markdown captures are intentionally ignored by Git. Keep committed examples under `examples/public_safe_opportunities/` or `examples/demo_workspace/` and use fake public-safe content in tests.

`data/profile/` is also intentionally ignored, except for its `.gitkeep`, and is meant for local/private profile inputs only. Committed public-safe profile information should live in `PROFILE.md` or another path that is deliberately allowlisted and reviewed for IP/privacy safety.

Target-company categories and aliases live in `config/target_companies.yaml`. Optional private target-company notes can live at `data/profile/company_lists/target_companies.md`; keep that file local and ignored. See `docs/company_review_workflow.md`.

Official company careers-source metadata lives in `config/company_career_sources.yaml`. It maps target companies to official careers pages, source-policy status, and future discovery methods without fetching jobs. See `docs/company_career_source_registry.md`.

The parser recognizes simple `Field: value` lines when present:

```markdown
# Senior Radar Systems Engineer

Title: Senior Radar Systems Engineer
Company: Example Defense Systems
Location: Remote / Arlington VA
Remote: Remote
Salary: $190,000 - $230,000
Clearance: Secret
Opportunity Type: W-2 job

Public job description text goes here.
```

Useful fields include `Title`, `Company`, `Customer`, `Prime`, `Location`, `Remote`, `Salary`, `Compensation`, `Estimated Value`, `Clearance`, `Opportunity Type`, `Vehicle`, `Source URL`, `Saved Date`, `Posted Date`, `Deadline`, `Contact`, `Conflict Review`, `Human Decision`, `Human Fit Notes`, `Employer Quality Review`, and `Employer Review Source`.

For the manual current-opportunity pilot, start from `templates/manual_opportunity_capture.md`, save real captures only in ignored local raw-data folders, and see `docs/manual_opportunity_pilot.md`.

Future public-source discovery automation is planned in `docs/discovery_automation_plan.md`. The plan keeps live scraping, source adapters, scheduling, and real discovery state out of the current MVP until safety gates and the human-review queue are implemented.

The local discovery review queue is documented in `docs/discovery_review_queue.md`. It supports fake/manual JSON imports, ignored local review state under `data/discovery/`, explicit accept/reject/defer/duplicate actions, and promotion of accepted candidates into the existing Markdown capture pipeline.

The live public-source adapters are documented in `docs/lever_discovery_adapter.md`, `docs/ashby_discovery_adapter.md`, `docs/greenhouse_discovery_adapter.md`, `docs/workday_discovery_adapter.md`, `docs/successfactors_discovery_adapter.md`, and `docs/icims_discovery_adapter.md`. They are bounded approved public-source adapters; the enabled company sources are listed in `config/company_career_sources.yaml`. They are read-only (Workday isolates one exact public search POST per verified tenant/site) and never submit applications. Indexes are lightweight, followed by at most the configured number of public job-detail requests. Valid public salary language flows into the conservative compensation analysis without currency conversion or assumed hourly-to-annual conversion. Use `docs/multi_company_discovery.md` for the provider-neutral batch command and `docs/structured_source_coverage_expansion.md` for source-coverage history. Discovery scans are dry-run by default and require `--write` before adding candidates to the ignored local review inbox. The Find Jobs preview may check up to four independent sources concurrently, then performs duplicate ownership and final assembly in deterministic source-priority order.

Discovery relevance triage is documented in `docs/discovery_relevance_triage.md`. It reads ignored inbox candidates, ranks them for human review, and stays separate from the final opportunity score.

Discovery feedback and calibration are documented in `docs/discovery_feedback_calibration.md`. Feedback sidecars stay local and ignored under `data/discovery/feedback/`; they record whether shortlist recommendations were useful without changing queue lifecycle states or final scoring.

The local pursuit tracker is documented in `docs/pursuit_tracker.md`. After an opportunity is accepted and promoted, an explicitly confirmed action may create a minimal ignored record under `data/pursuits/records/` and track preparation, application, screening, interviews, offer, and final outcome. The tracker makes no provider request and never contacts an employer or submits an application.

Provider-neutral change detection and the manual weekly briefing are documented in `docs/discovery_change_detection.md`. Versioned snapshots and run records stay ignored under `data/discovery/cache/` and `data/discovery/logs/`. Dry runs do not change the queue or saved baselines; explicit `--write` adds only new review candidates and advances only successful complete source baselines.

## Run

From the repository root:

```bash
python -m pip install -e .
python -m career_intel.cli --week current
```

To validate local manual captures without generating a report:

```bash
python -m career_intel.cli --week current --validate-captures
```

To validate and then generate the report:

```bash
python -m career_intel.cli --week current --validate-and-report
```

To dry-run one approved company source, or every approved source in deterministic scan-priority order:

```bash
python -m career_intel.cli discovery scan --company "Shield AI" --max-results 10
python -m career_intel.cli discovery scan-all --max-results 5
```

The approved companies and their providers are listed in `config/company_career_sources.yaml`; per-provider details are in the adapter docs listed above.

To compare every approved source with ignored local per-source baselines:

```bash
python -m career_intel.cli discovery weekly --max-results 250
python -m career_intel.cli discovery weekly --max-results 250 --show-all
python -m career_intel.cli discovery weekly --max-results 250 --output reports/discovery_weekly_briefing.md
python -m career_intel.cli discovery weekly --max-results 250 --write
```

The weekly command is dry-run by default. Only an explicit write can add candidates or advance baselines, and incomplete or failed sources never produce closure observations. This is a manual command, not a scheduler.

To add new candidates to the ignored local review inbox, add `--write` to either scan command:

```bash
python -m career_intel.cli discovery scan --company "Shield AI" --write
python -m career_intel.cli discovery scan-all --write
```

To rank the ignored discovery inbox for human review:

```bash
python -m career_intel.cli discovery shortlist
python -m career_intel.cli discovery shortlist --limit 20
python -m career_intel.cli discovery shortlist --show-low-priority
python -m career_intel.cli discovery shortlist --output reports/discovery_shortlist.md
```

Shortlist report output is limited to ignored Markdown files under `reports/`.

To record local feedback on shortlist usefulness and calibrate the discovery triage layer:

```bash
python -m career_intel.cli discovery feedback set <candidate-id> --judgment good_match --lane personal_career --reason strong_domain_fit
python -m career_intel.cli discovery feedback sample
python -m career_intel.cli discovery feedback sample --limit 40
python -m career_intel.cli discovery feedback sample --band strong_match --band possible_match
python -m career_intel.cli discovery feedback sample --output reports/discovery_feedback_sample.md
python -m career_intel.cli discovery feedback progress
python -m career_intel.cli discovery feedback show <candidate-id>
python -m career_intel.cli discovery feedback list
python -m career_intel.cli discovery feedback validate
python -m career_intel.cli discovery calibrate
python -m career_intel.cli discovery calibrate --output reports/discovery_calibration.md
```

Feedback sampling, progress, and calibration are local review aids only. They do not accept, reject, defer, duplicate, promote, tailor, apply, fetch providers, or change final opportunity scoring. Sample reports are limited to ignored Markdown files under `reports/`.

Or without installation:

```bash
PYTHONPATH=src python -m career_intel.cli --week current
```

The report is written to:

```text
reports/weekly_report.md
```

Generated reports are intentionally ignored by Git. Commit only curated templates, tests, and public-safe examples.

## Local Career Dashboard

The core CLI remains available with the minimal installation:

```bash
python -m pip install -e .
```

Install the optional local UI and launch it from the repository root:

```bash
python -m pip install -e ".[ui]"
python -m career_intel.ui --root .
```

The launcher binds Streamlit to `127.0.0.1` and disables Streamlit usage telemetry. Use **Find Jobs** to preview approved public sources, **Add Official Job** for a job-specific employer or official ATS URL plus pasted public text, and **Review Inbox** to inspect one saved opportunity at a time without copying an internal candidate ID.

**Find Jobs** lists only sources that pass the existing automation-ready policy and adapter gates. It opens immediately from validated ignored last-good results when they exist and makes no provider request during page load. A confirmed **Refresh public jobs** action checks the selected companies, with up to four independent sources in flight at once. Company selection, bounded result and timeout controls, and the approved-source registry live under **Advanced scan settings**. The complete dashboard/Review Inbox model is not loaded for Find Jobs, Add Official Job, or Help, so ordinary navigation to those pages does not parse unrelated local workflow state.

Completed scans open as a results-first workspace. **Local + Remote** is the default location view, labelled with your region's name once your profile sets one; clearly non-local on-site/hybrid jobs are hidden until **All locations** is chosen, while blank, nationwide, state-only, and multi-location records remain explicitly unclear. Until a region is configured, every on-site location is unclear, so the default view includes them. Additional views support Remote only, Local only, and Local + Remote + unclear. Quick views expose best fit, highest posted annual ceiling, highest annual ceiling with qualification-evidence tie-breakers, and fewest required-evidence gaps. Minimum annual ceiling, known-pay, fit-band, evidence-gap, and title/company/skill filters update the in-memory results without another provider request.

The primary table is limited to decision fields: title, company, location, work model, annual pay, fit, required-evidence review, listing confidence, and the public source. Full compensation, qualification, listing, public-text, and technical details stay in the selected-opportunity view. Source diagnostics appear after opportunities and distinguish **Success**, **Partial**, **Cached**, and **Failed**. A result-cap or other incomplete-coverage warning is partial coverage, not a failed pull. Cached results are visibly stale-capable and never serve as evidence that a posting remains open.

Potential-new results are ranked by the existing explainable discovery-fit model, using the public-safe domain, seniority, location, compensation, clearance, and target-company signals already used by the Review Inbox. A separate **listing confidence** field summarizes whether the normalized record has an official structured source, stable provider identity, verified job-specific link, public description, and usable public source date. It also flags contingent-award, funding, customer-approval, evergreen, future-opportunity, general-application, and candidate-pipeline language. Listing confidence is not employer quality, likelihood of interview, probability of hire, or a guarantee that the role will be filled, and it is never blended into the fit score.

Find Jobs and Opportunities also show conservative normalized posted compensation. Annual floor, midpoint, and ceiling remain separate from hourly values; hourly pay is never annualized, unknown pay is never zero, and bonus or equity language is flagged without assigning it a value. Fit/relevance remains the default order. Find Jobs exposes the four focused quick views above; Opportunities retains the broader annual ceiling, midpoint, floor, hourly ceiling, and qualification-review sorts. No view changes a score, confidence, evidence state, or queue state. Missing extracted requirements remain unknown rather than looking fully evidenced. See `docs/compensation_normalization.md`.

Explicit required and preferred qualification statements also receive a transparent public-safe evidence review. The dashboard shows relevant configured resume anchors, partial/adjacent evidence, current facts that require verification, and requirements with no configured evidence. This is never an automated qualified/unqualified decision, does not add to a score, and does not turn posting language into a resume claim. See `docs/qualification_evidence_review.md`.

Day-to-day job-search tools in the dashboard:

- **Search** on Opportunities and Review Inbox matches every word across title, company, location, clearance, posting text, and matched domains (for example `radar remote secret`).
- **Overview** shows follow-ups that are overdue or due within 7 days, plus a pipeline count by pursuit stage.
- **Pursuits** offers a **Download follow-up calendar (.ics)** file with one all-day event and a 09:00 reminder per dated next action, for import into your own calendar.
- **Resume Studio** exports a reviewed draft to DOCX after explicit confirmation and then offers a download of the exported file.
- Every opportunity detail is split into Summary, Compensation, Requirements, Why ranked, Posting, and Details tabs.

The scored dashboard model is cached until a file under `config/` or `data/discovery/` changes (or the date changes), so clicks stay fast with hundreds of records.

Nothing is selected or saved automatically. After inspecting the completed preview, select only the potential-new jobs you want, confirm the separate local write, and press **Save selected jobs**. The UI saves the exact full candidates already held in memory without contacting the providers again or rebuilding records from the shortened display preview. It rechecks the live queue first and reports saved, already-known/skipped, and failed records separately. Saving adds jobs only to the ignored local Review Inbox; it does not apply, accept, score, promote, generate a report, or advance a weekly baseline.

**Add Official Job** is the bounded path for an official posting found through a recruiter, LinkedIn, search, or an unsupported employer site. Supply the employer or official ATS job-specific HTTPS URL, company, title, and pasted public job text; optional public location and compensation may also be recorded. The service rejects aggregator URLs, credentials, fragments, custom ports, generic careers pages, unsafe paths, oversized inputs, and malformed values. It never opens, fetches, or scrapes the URL.

After explicit public-content confirmation, the job is normalized into the existing candidate model with deterministic URL-based identity and manual-public provenance. The page previews the existing fit and listing-confidence analysis in memory. A second confirmation is still required to save the exact candidate to the ignored Review Inbox. A previously known URL is shown as already known and cannot overwrite human notes or a prior queue decision. See `docs/official_job_url_intake.md`.

The two review steps remain deliberately separate:

- **Shortlist feedback** records Good match, Maybe, or Not relevant plus the intended opportunity lane and controlled reason tags. It never changes queue status.
- **Queue decision** explicitly accepts and promotes, defers, rejects, marks duplicate, or requeues where the existing lifecycle permits it. It never creates feedback.

Every mutation requires a submission and confirmation. **Accept & promote** uses the existing validation and duplicate protections, then creates an ignored local Markdown capture for formal scoring. It does not tailor a resume, contact anyone, or apply. Opening, browser reloading, filtering, selecting, and navigating make no provider request and do not change workflow state. Find Jobs has two separate boundaries: the confirmed refresh may make GET-only requests to approved public sources and atomically replace ignored per-source last-good preview files, while the confirmed save may add only the selected in-memory results to the local Review Inbox without making another network request. Add Official Job never makes a network request and uses the same separate confirmed save boundary. Last-good preview files are not queue records or weekly baselines, and none of these actions advances weekly change-detection state. See `docs/local_ui_dashboard.md`.

## Resume Workflow

The master resume markdown source lives at `resumes/source/MASTER_RESUME.md` (with optional Word mirror under `resumes/source/`). Historical and tailored resumes stay private unless explicitly allowlisted. See `docs/resume_workflow.md`.

## Resume Tailoring Workflow

Opportunity-specific positioning rules live in `config/resume_angles.yaml`. The report recommends a primary resume angle, optional secondary angle, contact profile, headline, opening summary, themes, evidence anchors, and human-review notes. It does not generate final tailored resumes. See `docs/resume_tailoring_workflow.md`.

## Career Preference Workflow

Commute and lifestyle preference rules live in `config/career_preferences.yaml`. The internal `location_fit` field is preserved for compatibility, but reports describe that dimension as `Commute / Lifestyle Fit`. Private nuance can live locally at `data/profile/private/career_preferences.private.md`; keep it ignored. See `docs/career_preference_workflow.md`.

## Test

```bash
python -m pytest --basetemp=.pytest_tmp
```

Use the flat `.pytest_tmp` path shown above on every platform. A nested path such
as `.tmp/pytest` requires its parent directory to exist before pytest starts and
can otherwise fail during `tmp_path` fixture setup on Windows.

Tests use fake opportunity content only.

## Scoring Model

The default weighted score is:

- 25% technical match
- 20% compensation fit
- 15% commute / lifestyle fit, stored internally as `location_fit`
- 15% clearance leverage
- 10% ChatterGuru business-development potential
- 10% strategic career value
- 5% application effort / friction

All scoring rules and compensation targets are configured per user in each workspace's `profile.yaml` and `config/scoring.yaml` (zero personal salary baselines are required by the product).

First-pilot scoring correctness notes live in `docs/scoring_calibration.md`.

## Trust Pack & License

- **License:** MIT License (`LICENSE`), Copyright (c) 2026 Chatterguru Consulting LLC
- **Privacy Notice:** `docs/PRIVACY_NOTICE.md`
- **Terms of Use & Disclaimers:** `docs/TERMS_AND_DISCLAIMERS.md`
- **Job-Board Provider Public-Terms Record:** `docs/PROVIDER_TERMS_RECORD.md`
- **IP & Security Boundary:** `IP_BOUNDARY.md`
