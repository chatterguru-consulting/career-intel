# Public-Source Discovery Automation Plan

Issue #6 defines the architecture for future automated opportunity discovery. It does not implement live source access, scraping, scheduling, credentials, or ingestion of real postings.

Status note: Issue #21 implements the first narrow live source after this plan: a GET-only Lever Postings API adapter for the approved Shield AI registry entry. Issue #23 adds a second controlled structured source: a GET-only Ashby Job Postings API adapter for the approved Reliable Robotics registry entry. Issue #25 adds a sequential provider-neutral `discovery scan-all` command for all automation-ready structured sources. Issue #27 adds read-only discovery relevance triage through `discovery shortlist`. Issue #29 expands approved Lever/Ashby coverage through registry-only approvals for CesiumAstro, Slingshot Aerospace, and Palantir. Issue #31 adds local ignored discovery-feedback sidecars and calibration metrics through `discovery feedback` and `discovery calibrate`. Issue #33 adds deterministic feedback sampling and progress reporting through `discovery feedback sample` and `discovery feedback progress`. Issue #35 adds the first GET-only Greenhouse Job Board API adapter and initially approves LeoLabs. Issue #49 expands that adapter to five more verified sources while preventing a duplicate IonQ/Capella scan. Issue #59 adds a narrowly allowlisted Workday public-search POST plus public detail GETs and initially approves Aerospace Corporation and AeroVironment without duplicating BlueHalo. Issue #67 adds the first approved employer career-page adapter: fixed GET-only SuccessFactors search and job paths for SES Space & Defense and Thales Defense & Security. Issue #75 extends that exact allowlist to Leonardo DRS without adding a provider or general crawler. See `docs/lever_discovery_adapter.md`, `docs/ashby_discovery_adapter.md`, `docs/greenhouse_discovery_adapter.md`, `docs/workday_discovery_adapter.md`, `docs/successfactors_discovery_adapter.md`, `docs/greenhouse_source_coverage_expansion.md`, `docs/multi_company_discovery.md`, `docs/discovery_relevance_triage.md`, `docs/discovery_feedback_calibration.md`, and `docs/structured_source_coverage_expansion.md`.

## Goals

- Plan a public-safe discovery workflow for personal W-2 roles, personal 1099 opportunities, recruiter/networking targets, and ChatterGuru consulting/business-development leads.
- Feed discovered opportunities into the existing manual capture, validation, scoring, resume-positioning, and weekly-report pipeline.
- Define source policy, candidate schema, adapter boundaries, deduplication, provenance, human review, conflict review, storage boundaries, and implementation sequencing.
- Keep discovery broad enough to surface obvious matches, stretch roles, high-paying opportunities, ChatterGuru leads, and adjacent radar/RF/sensor/space opportunities.

Priority domains include systems engineering, radar, RF, EW, SATCOM, communications, sensors, command and control, tracking, modeling and simulation, technical prototyping, MBSE, defense technology, space/SDA, and technical leadership or Chief Engineer roles.

Geographic priorities include the user's configured home area, the surrounding region, reasonable hybrid commute options, strong remote roles, and exceptional out-of-area opportunities that justify human review.

## Non-Goals

- Do not scrape websites in this PR.
- Do not make HTTP requests or add network behavior.
- Do not add credentials, secrets, API keys, scheduled jobs, or automation against logged-in sessions.
- Do not automate LinkedIn, Indeed, clearance job boards, SAM.gov, or company career pages yet.
- Do not create real discovery data, real fixtures, or committed postings.
- Do not create a second final scoring or reporting system.
- Do not tune the first pilot's scoring findings in this issue.

## Architecture

Discovery should feed the existing manual pipeline instead of replacing it.

```mermaid
flowchart TD
    A["Manual or scheduled discovery run"] --> B["Source adapters"]
    B --> C["Minimal normalized DiscoveryCandidate records"]
    C --> D["Deduplication and change detection"]
    D --> E["Cheap prefilter / relevance triage"]
    E --> F["Ignored local human-review inbox"]
    F --> X["Optional ignored feedback sidecar"]
    X --> Y["Calibration metrics"]
    F --> G{"Human decision"}
    G -->|Accept| H["Render existing opportunity markdown"]
    G -->|Reject| I["Ignored rejected state"]
    G -->|Defer| J["Ignored deferred state"]
    G -->|Duplicate| K["Ignored duplicate marker"]
    H --> L["Existing validation"]
    L --> M["Existing parser/scorer"]
    M --> N["Existing resume positioning"]
    N --> O["Existing weekly report"]
```

The important boundary is the human-review gate. Automated discovery may suggest candidates, but accepted candidates become the existing opportunity markdown format only after human review.

## Company-First Discovery Strategy

Discovery should be centered on the curated company universe already maintained in `config/target_companies.yaml`. That list includes profile-preferred employers, defense primes, radar/RF/EW specialists, space/SDA/SATCOM companies, public-sector labs, autonomy/UAS organizations, commercial-tech stretch companies, and adjacent-industry watchlists. It should be a primary seed set, not only a scoring bonus after discovery.

The system should support two complementary paths.

### Path A: Target-Company Watchlist Discovery

This is the primary path.

```text
existing target-company list
    ->
resolve official careers source for each company
    ->
identify source type / ATS provider
    ->
scan public openings from that official source
    ->
light relevance triage
    ->
human review queue
```

This path inspects many jobs at companies the user already cares about, including roles the user may not have searched for by title. It also supports company-specific discovery such as "show me all current radar, RF, space, autonomy, systems, modeling, or Chief Engineer openings at this company."

### Path B: Broad-Market Lead Discovery

This is the secondary path.

```text
aggregator / search lead
    ->
identify company + role + lead URL
    ->
resolve canonical official company/ATS posting
    ->
retrieve authoritative details from official source when permitted
    ->
search the same company for related openings
    ->
human review queue
```

Aggregator and search surfaces should be treated primarily as lead-generation inputs, not the preferred system of record. A useful broad-market lead should drive the system toward the official company or ATS posting and should also trigger review of related current openings at that same company.

## Source-of-Truth Rule

Discovery should preserve both lead provenance and authoritative source provenance.

- Aggregator results are discovery leads.
- Official company career pages or official public ATS postings are preferred authoritative records.
- The official posting URL should be preferred for detail retrieval and application when source policy permits.
- Final provenance should preserve both the lead source and canonical official source when both exist.
- Discovering one attractive role at a company should trigger review of related current openings at that company.
- Do not duplicate a candidate merely because LinkedIn, Indeed, Google Jobs, ClearanceJobs, and the company site expose the same requisition.

Suggested provenance distinction:

- `lead_source_name`
- `lead_source_url`
- `lead_discovered_at`
- `canonical_source_name`
- `canonical_source_url`
- `canonical_external_id`
- `canonical_resolved_at`

Deduplication should prefer stable ATS/job IDs and canonical official URLs over aggregator URLs.

## Terminology: API Retrieval vs Web Scraping

Avoid treating all HTTP retrieval as "scraping."

- Calling an official/public JSON job API or ATS endpoint is API retrieval, not traditional HTML web scraping.
- Parsing public HTML from a company careers page is web scraping.
- Source-specific, allowlisted public company-career-page scraping may be considered only after policy review and only when no better structured source exists.
- Do not automate LinkedIn scraping.
- Indeed, Google job-search surfaces, ClearanceJobs, and other aggregators should remain manual or lead-only until a source-specific permitted interface and policy are reviewed.

## Source Policy

### Tier 1: Preferred Structured Public Sources

Use structured public sources first when future implementation begins. Examples include:

- Official public job-board APIs.
- Official ATS public job-board endpoints.
- Official public opportunity APIs.
- Public feeds intended for job or opportunity publication.

Greenhouse, Lever, Ashby, and the verified Workday public job contracts are structured publishing surfaces. Their implemented adapters remain source-policy gated, host allowlisted, bounded, dry-run by default, and documented separately. Lever, Ashby, and Greenhouse remain GET only. Workday adds one isolated exact public-search POST per verified tenant/site; it does not add arbitrary POSTs or application submission.

### Tier 2: Public Company Career Pages

Public career pages may be considered after source-specific review. Adapters must be allowlisted per source and use stable selectors, bounded minimal retrieval, and the existing preview cache where applicable. Issues #67 and #75 implement this only for three employer-owned SuccessFactors sites; it does not create a general-purpose HTML retrieval capability.

Before implementing any HTML source, review:

- Access requirements.
- Robots directives where relevant.
- Published terms.
- Authentication requirements.
- Technical stability.
- Whether a structured public endpoint exists instead.

Do not bypass access controls or automate source behavior that conflicts with the source policy.

### Tier 3: Manual / Restricted Platform Inputs and Aggregator Leads

Examples include LinkedIn, Indeed, Google job-search surfaces, ClearanceJobs, private recruiter messages, authenticated job platforms, copied email content, and user-owned exports.

Do not automate LinkedIn scraping. LinkedIn should remain a manual intake source unless a permitted official interface is available.

Future manual workflows may accept:

- A user-pasted public job URL.
- Copied public job text.
- A human-created summary.
- User-owned exports handled under an ignored private-source workflow.

Aggregator/search results should be lead inputs. When a lead identifies an interesting company and role, the future workflow should resolve the official company/ATS posting before retrieving authoritative details or rendering an accepted capture.

### Tier 4: Disallowed Automation

Do not:

- Bypass login requirements.
- Bypass CAPTCHAs.
- Evade anti-bot controls.
- Rotate identities to avoid restrictions.
- Scrape private profiles or private messages.
- Automate authenticated sessions against source policy.
- Use stolen, shared, or third-party credentials.
- Collect personal data unrelated to opportunity evaluation.
- Scrape employer-private portals.
- Ingest proprietary employer content.

## Public-Safe Boundary

Only public opportunity material should enter discovery.

Never ingest:

- Current-employer proprietary information.
- CUI.
- ITAR/EAR-controlled technical material.
- Classified information.
- Internal screenshots.
- Employer-private documents.
- Non-public customer information.
- Private recruiter correspondence.
- Private LinkedIn messages.
- Personal contact exports.

A posting may publicly mention cleared, controlled, or classified work. The system may preserve that high-level public statement as opportunity context, but it must not collect, infer, or expand controlled technical details.

## Discovery Candidate Schema

Future implementation should define a normalized `DiscoveryCandidate` model that separates discovery metadata from full public content, human annotations, and final scored opportunities.

Conceptual fields:

| Field | Purpose |
|---|---|
| `source_name` | Human-readable source, such as an ATS, company career site, or public opportunity feed. |
| `source_type` | Source tier/category, such as `structured_public_api`, `public_career_page`, or `manual_input`. |
| `source_external_id` | Stable source-provided ID when available. |
| `source_url` | Canonical public URL. |
| `lead_source_name` | Aggregator/search/manual lead source when different from the official source. |
| `lead_source_url` | Lead URL when the candidate was first found somewhere other than the official source. |
| `canonical_source_name` | Official company, ATS, or opportunity source preferred as the authoritative record. |
| `canonical_source_url` | Official posting URL preferred for detail retrieval and application. |
| `canonical_external_id` | Stable official requisition/job ID when available. |
| `discovered_at` | Timestamp when discovery first saw the candidate. |
| `source_updated_at` | Source-provided update timestamp when available. |
| `title` | Opportunity title. |
| `company` | Employer or organization. |
| `customer` | Public customer field when relevant and public-safe. |
| `prime` | Public prime contractor field when relevant and public-safe. |
| `location` | Raw public location text. |
| `work_model` | Remote, hybrid, onsite, travel, or unknown. |
| `compensation_text` | Raw public compensation text. |
| `clearance_text` | Raw public clearance text. |
| `opportunity_type` | W-2, 1099, recruiter target, subcontract, SBIR/STTR, RFI/RFP, SAM.gov opportunity, or unknown. |
| `short_excerpt` | Brief public-safe excerpt for review triage. |
| `public_content_available` | Whether full public posting text can be retrieved under source policy. |
| `source_policy` | Source-tier classification and access notes. |
| `provenance` | Adapter, retrieval timestamp, canonicalization, and content attribution. |
| `conflict_review_status` | Human-controlled state such as `needs review`, `possible conflict`, or `clear`. |
| `discovery_status` | Review lifecycle state. |

Suggested `discovery_status` values:

- `new`
- `needs review`
- `accepted`
- `rejected`
- `deferred`
- `duplicate`
- `stale`

Do not mix these layers:

1. Discovery metadata.
2. Full public opportunity content.
3. Human annotations.
4. Normalized scored opportunity.

## Adapter Contract

Keep the future adapter interface small and source-specific. Source adapters should normally be driven by an approved company career-source registry entry, not by an unbounded web crawl.

Conceptual interface:

```python
class DiscoveryAdapter:
    adapter_name: str
    adapter_version: str

    def source_policy(self) -> SourcePolicy:
        ...

    def discover(self, query_config: DiscoveryQueryConfig) -> list[DiscoveryCandidate]:
        ...

    def fetch_details(self, candidate: DiscoveryCandidate) -> PublicOpportunityContent:
        ...

    def canonicalize_url(self, url: str) -> str:
        ...

    def health_check(self) -> SourceHealth:
        ...
```

`discover()` should return lightweight candidates. `fetch_details()` should be optional and source-policy aware. A source that cannot safely fetch detail content may still return metadata and a URL for human review. Broad-market lead intake may create a partial candidate first, then pass it through canonical official-source resolution before details are fetched.

## Target-Company Career-Source Registry

The target-company list should be paired with a future public-safe career-source registry. The registry maps a canonical company name to the official place where its jobs are published and to the approved discovery mode.

Conceptual committed config path:

```text
config/company_career_sources.yaml
```

Conceptual shape:

```yaml
companies:
  Example Defense Systems:
    canonical_company_name: Example Defense Systems
    careers_url: https://example.com/careers
    careers_domain: example.com
    ats_provider: greenhouse
    discovery_mode: structured_api
    source_identifier: example-defense-systems
    source_policy_status: approved
    source_policy_reviewed_at: 2026-07-08
    priority: high
    enabled: true
    location_filters: [remote, Maryland, Virginia, Washington DC]
    domain_filters: [radar, RF, EW, SATCOM, SDA, systems engineering]
```

Suggested fields:

- `canonical_company_name`
- `careers_url`
- `careers_domain`
- `ats_provider`
- `discovery_mode`
- `source_identifier`
- `source_policy_status`
- `source_policy_reviewed_at`
- `priority`
- `enabled`
- Optional company-specific location filters.
- Optional company-specific domain filters.

Suggested `discovery_mode` values:

- `structured_api`
- `public_career_page`
- `manual_only`
- `unknown`

Do not put runtime state, last-check timestamps, raw response hashes, or discovery cache data into committed config unless there is a clear design reason. Those belong in ignored local state.

### Source Resolver Workflow

A future one-time source resolver should:

1. Start with canonical company name and official careers URL.
2. Detect known ATS patterns when possible.
3. Identify board token, site slug, or source identifier.
4. Classify the source under the source policy.
5. Require human approval before enabling automated access.

Do not implement this resolver in PR #15.

## Future Configuration

A future `config/discovery.yaml` can hold public-safe discovery configuration.

Conceptual fields:

- Enabled sources.
- Source tiers and adapter names.
- Target-company career-source registry references.
- Search terms and domain expansions.
- Target companies and aliases.
- Location priorities.
- Remote/hybrid preferences.
- Maximum candidates per source.
- Recency window.
- Source-specific rate limits.
- Cache/staleness policy.
- Review queue volume limits.

Do not commit credentials. If future sources require credentials, use environment variables or an ignored local secret mechanism.

## Local Storage and Review Gate

Discovery state should remain ignored/local unless a fixture is intentionally fake and public-safe.

Recommended future paths:

```text
data/discovery/inbox/
data/discovery/accepted/
data/discovery/rejected/
data/discovery/deferred/
data/discovery/duplicates/
data/discovery/cache/
data/discovery/logs/
```

The review gate should let the user:

- Accept.
- Reject.
- Defer.
- Mark duplicate.
- Set or confirm `Opportunity Type`.
- Confirm location/work model.
- Set `Conflict Review`.
- Optionally add `Human Fit Notes`.
- Optionally add employer-quality or source-quality notes.

Discovery should not automatically dump every candidate into `data/raw/job_posts/` or `data/raw/contracting_opportunities/`.

Only accepted candidates should be rendered into the existing opportunity markdown format, with fields such as `Source URL`, `Saved Date`, `Posted Date`, `Deadline`, `Conflict Review`, `Human Decision`, and human notes preserved where appropriate.

## Provenance

Every discovered candidate should preserve:

- Source name.
- Source URL.
- External source ID when available.
- Discovery timestamp.
- Source update timestamp when available.
- Adapter name and version.
- Content retrieval timestamp.
- Source policy classification.
- Canonical URL after normalization.
- Whether content was retrieved automatically or entered manually.

Avoid unattributed copied content. The manual pilot showed that `Source URL` is important for traceability.

## Deduplication

Use staged deduplication:

1. Exact source plus external ID.
2. Canonical source URL.
3. Canonical official source plus official requisition/job ID.
4. Normalized company plus title plus location.
5. Conservative fuzzy similarity as a review hint only.

Do not automatically merge uncertain opportunities. A reposted job may be the same requisition, a reopened requisition, or a new requisition with the same title. Preserve ambiguity for human review.

When the same job appears in an aggregator and on the company site, preserve lead-source provenance but prefer the canonical company/ATS posting for identity, detail retrieval, and application.

## Prefiltering

Discovery should use cheap filtering before expensive scoring or detail retrieval.

Possible stages:

1. Source-native filters.
2. Location and work-model filters.
3. Title/domain keyword signals.
4. Target-company signals.
5. Broad relevance threshold.

Do not require perfect technical match before human review. The system should still surface stretch Chief Engineer roles, high-paying adjacent roles, strong consulting leads, and unexpected RF/sensor/space opportunities.

Discovery may use a lightweight `discovery_relevance` score to control review volume. It must be clearly separate from the existing final opportunity score.

Implemented shortlist behavior is read-only: `python -m career_intel.cli discovery shortlist` reads ignored inbox candidates, assigns explainable review bands, ranks deterministically, and optionally writes an ignored Markdown report under `reports/`, such as `reports/discovery_shortlist.md`. It does not mutate lifecycle states, call networks, promote candidates, tailor resumes, or change final scoring weights.

## Scoring and Report Integration

Do not create discovery-specific final scores. Accepted opportunities should flow through the existing:

- Parser.
- Manual capture validation.
- Scoring model.
- Commute/lifestyle scoring.
- Target-company logic.
- Resume tailoring.
- Weekly report.

The discovery layer should answer, "Should this candidate enter human review?" The existing scoring pipeline should answer, "What should the user do next?"

## Conflict Review

Discovery must never automatically declare a conflict clear.

Future behavior should:

- Default conflict review to `needs review`.
- Flag known current-employer-related companies/topics for review without encoding private details in committed fixtures.
- Keep personal W-2 and ChatterGuru business opportunities distinguishable.
- Allow states such as `needs review`, `possible conflict`, `clear`, and `not applicable`.
- Require human confirmation before accepted candidates enter the permanent raw opportunity folders.

## Change Detection

Future discovery should distinguish:

- New opportunity.
- Updated opportunity.
- Removed or closed opportunity.
- Reposted opportunity.
- Unchanged opportunity.

Use stable source IDs where available. Avoid repeatedly showing the same unchanged job every week. When only weak identity signals are available, mark potential duplicates for review rather than silently merging.

## Failure Handling

One broken source must not break the whole weekly discovery run.

Future implementation should handle:

- Timeout.
- Rate limit.
- Malformed response.
- Source schema change.
- Unavailable source.
- Partial result.
- Stale cache.
- Adapter health failure.

Failures should be recorded as public-safe local logs or metrics and surfaced in the review/report workflow without leaking credentials or private content.

## Observability

Future local logs and metrics should include:

- Source queried.
- Candidates returned.
- Candidates filtered.
- Duplicates removed.
- Candidates queued for review.
- Accepted, rejected, deferred, and duplicate counts.
- Source failures.
- Run duration.
- Cache hit/miss counts.

Do not log credentials, private messages, sensitive personal content, or private notes from restricted platforms.

## Automation Cadence

The repository now supports a manually invoked local weekly comparison:

- `discovery weekly` scans automation-ready structured sources sequentially.
- Explicit provider coverage determines whether a source baseline may advance.
- Versioned snapshots and run records remain ignored under `data/discovery/`.
- Change classifications are review observations and do not alter queue lifecycle state.
- An optional ignored Markdown companion briefing summarizes source health, changes, and backlog.

This remains a manual cadence. Scheduling, background services, notifications, and automatic stale/closed lifecycle handling are not implemented. See `docs/discovery_change_detection.md`.

## First-Pilot Calibration Backlog

The five-opportunity manual pilot exposed correctness issues that should be handled as calibration work before or alongside broad live automation:

1. Clearance negation: `no security clearance stated` must not create maximum clearance leverage.
2. Target-company false positives: `Intel Systems` at Anduril must not match Intel Corporation, and mentions of Microsoft Office must not match Microsoft as the employer.
3. Strategic score saturation: all five pilot jobs receiving strategic score 100 makes the dimension non-discriminating.
4. Compensation range optimism: a broad range such as `$150K-$300K` should not automatically equal a high-floor range such as `$254K-$336K`.
5. Distant hybrid/relocation: San Francisco Bay Area hybrid should not receive neutral commute treatment for a user based in another region.
6. Local geography: a town within the user's region needs a meaningful commute tier rather than a generic unknown-state result.
7. Responsibilities vs qualifications: terms in candidate requirements should not necessarily outweigh actual day-to-day responsibilities.
8. Hard qualification gaps: recent SAP experience and similar hard requirements should be distinguishable from generic clearance leverage.

Do not fix all of these in Issue #6. Create a focused follow-up calibration issue before or alongside broad live automation.

## Proposed Follow-On Issues

### 1. First-Pilot Scoring Correctness Fixes

Goal: Fix obvious scoring false positives and non-discriminating dimensions found in the first manual pilot.

Scope: Clearance negation, target-company false positives, strategic score saturation, broad compensation range handling, distant hybrid treatment, regional commute tiering, responsibilities vs qualifications, and hard qualification gaps.

Non-goals: Broad weight tuning, live discovery, new source adapters, or final application automation.

Safety boundary: Use fake fixtures and user-approved public-safe pilot observations only. Do not commit real postings.

Acceptance criteria:

- Regression tests cover each corrected false positive.
- Existing tests pass.
- No private/current-employer details are committed.

Dependencies: Issue #5 pilot findings and the current scoring/report code.

### 2. Discovery Candidate Model and Local Review Queue

Goal: Add the local data model and review queue for discovery candidates without live source adapters.

Scope: `DiscoveryCandidate`, lifecycle states, ignored local storage, accept/reject/defer/duplicate commands, and rendering accepted candidates into existing opportunity markdown.

Non-goals: HTTP calls, scraping, scheduled discovery, or source-specific parsing.

Safety boundary: Real discovery state remains ignored. Tests use fake public-safe candidates only.

Acceptance criteria:

- Accepted fake candidates render to the existing markdown capture format.
- Rejected/deferred/duplicate states are preserved locally.
- Existing validation/scoring/report pipeline works on accepted captures.

Dependencies: Issue #6 plan and existing manual capture workflow.

### 3. Target-Company Career-Source Registry and Source Resolver

Goal: Add the company-first source registry and a review workflow for resolving target companies to their official career sources.

Scope: Public-safe config shape, source-policy review fields, discovery modes, source identifiers, priority/enabled flags, optional location/domain filters, and a non-network or manually assisted resolver workflow.

Non-goals: Live scanning of company jobs, broad-market aggregator automation, credentials, scheduling, or application automation.

Safety boundary: Registry entries must use public official career-source information and require human approval before enabling automated access.

Acceptance criteria:

- Target companies can be mapped to official career sources.
- Entries distinguish `structured_api`, `public_career_page`, `manual_only`, and `unknown`.
- Runtime check state remains ignored/local.
- No live network access is required for tests.

Dependencies: Discovery candidate model and local review queue.

### 4. Public ATS Discovery Adapter MVP

Goal: Implement first structured public-source adapters for official ATS-style public postings.

Scope: Source-specific allowlisted adapters for Greenhouse-style and Lever-style public postings endpoints, driven by approved target-company career-source registry entries.

Non-goals: HTML scraping, LinkedIn automation, authenticated platforms, scheduling, or application automation.

Safety boundary: Public listings only, respectful rate limits, caching, no credentials, no bypassing access controls.

Acceptance criteria:

- Adapters return `DiscoveryCandidate` records with provenance.
- Adapter errors are isolated.
- No candidate bypasses the review queue.
- Tests mock source responses and make no live network calls.

Dependencies: Discovery candidate model, review queue, and target-company career-source registry.

### 5. Selected Company Career-Page Adapters

Goal: Add allowlisted adapters for selected company career pages where structured feeds are unavailable.

Scope: Source-specific review, source-specific parsing, caching, rate limits, canonical URLs, and provenance.

Non-goals: General-purpose crawling, browser automation against anti-bot controls, authenticated scraping, or private data collection.

Safety boundary: Implement only after source-policy review for each company.

Acceptance criteria:

- Each adapter has documented source policy review.
- Source failure does not break the full discovery run.
- Candidates enter only the review queue.

Dependencies: Target-company career-source registry, public ATS adapter MVP, and adapter health/error framework.

### 6. Broad-Market Lead Intake and Canonical Posting Resolution

Goal: Add a manual or permitted lead-intake path for aggregator/search discoveries and resolve those leads to official company/ATS postings.

Scope: Lead-source metadata, canonical-source resolution, related-opening review at the same company, and deduplication against the official source.

Implemented first bounded slice: the local dashboard can accept a user-supplied job-specific official URL plus pasted public posting text without fetching the URL. It normalizes deterministic manual-public provenance, previews existing fit and listing-confidence analysis, and uses the confirmed Review Inbox save boundary. Automated aggregator lead ingestion, live canonical resolution, and related-opening discovery remain deferred.

Non-goals: LinkedIn scraping, Indeed scraping, Google job-search scraping, ClearanceJobs automation, credentials, or private-message ingestion.

Safety boundary: Aggregators are lead surfaces only unless a source-specific permitted interface is reviewed and approved.

Acceptance criteria:

- Lead provenance and canonical official provenance are both preserved.
- Official posting URL is preferred for details and application.
- Duplicate lead/official pairs collapse to one review candidate with both provenance records.
- Related openings at the same company can be queued for review.

Dependencies: Target-company career-source registry and structured public-source adapters.

### 7. Scheduled Weekly Discovery and Change Detection

Goal: Add an optional weekly discovery cadence and change tracking.

Scope: Manual and scheduled runs, unchanged/updated/closed/reposted detection, stale candidate handling, and public-safe run metrics.

Non-goals: Email sending, application automation, private-source automation, or source scraping outside policy.

Safety boundary: Schedules run only allowlisted adapters and write ignored local state.

Acceptance criteria:

- Unchanged candidates are not repeatedly surfaced as new.
- Closed/stale candidates are tracked.
- Run summaries show source failures and queue counts.

Dependencies: Stable adapters and review queue.

### 8. Discovery Report / Review Workflow Integration

Goal: Surface discovery queue state and accepted-candidate history in the existing weekly report or a companion review report.

Scope: Counts, source health, review backlog, accepted/rejected/deferred summary, duplicate hints, relevance shortlist summaries, and calibration notes.

Non-goals: New final score model or application tracking system.

Safety boundary: Reports must not commit real generated output or private review notes.

Acceptance criteria:

- Existing weekly report remains the final opportunity intelligence artifact.
- Discovery metrics are concise and actionable.
- Generated reports remain ignored.

Dependencies: Review queue and change detection.

### 9. Optional Public Contracting-Opportunity Adapters

Goal: Evaluate and implement public contracting-opportunity adapters when policy and data shape are clear.

Scope: Public opportunity notices, public API/feed evaluation, source-specific adapter design, ChatterGuru opportunity type classification, and conflict review handoff.

Non-goals: Proprietary capture systems, private customer portals, authenticated scraping, or proposal generation.

Safety boundary: Public notices only, conflict review required, no CUI/ITAR/EAR/classified details.

Acceptance criteria:

- Candidates preserve source/provenance.
- ChatterGuru leads remain separate from personal W-2 opportunities.
- Accepted leads enter existing capture/scoring/report flow.

Dependencies: Discovery candidate model, review queue, and conflict review workflow.

## Recommended Roadmap

Preferred order after Issue #6:

1. First-pilot correctness fixes.
2. Discovery candidate model plus local human-review queue.
3. Target-company career-source registry and source resolver design/implementation.
4. Structured public ATS adapters driven by that registry.
5. Selected allowlisted company-career-page adapters for companies without structured sources.
6. Broad-market lead intake and canonical company-posting resolution.
7. Weekly discovery and change detection.
8. Private-source intake Issue #8.

Rationale: The first pilot showed that the existing scorer needs a few correctness guardrails before volume increases. The candidate model and review queue should exist before any live source adapter so no source can bypass human review. The company-source registry should come before first live adapters because the goal is a focused opportunity radar centered on a curated company universe, not a crawl of the entire web. Structured public-source adapters should come before career-page HTML adapters because they are easier to attribute, deduplicate, and keep within source policy. Broad-market lead intake should then supplement the curated company universe by resolving interesting leads back to official company postings. Scheduling should wait until source identity and change detection are stable. Private-source intake should come later because it has a stronger privacy/IP boundary than public-source discovery.
