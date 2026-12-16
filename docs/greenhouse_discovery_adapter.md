# Greenhouse Discovery Adapter

Issue #35 adds the first controlled Greenhouse public Job Board API adapter and initially approves LeoLabs. Issue #49 expands verified source coverage. Issue #62 replaces the all-content board request with staged public retrieval so large boards remain within the existing response-size boundary. See `greenhouse_source_coverage_expansion.md` for the current approved companies, exact tokens, relationship handling, and evidence review.

The adapter retrieves public published jobs, normalizes them into `DiscoveryCandidate` records, and keeps the existing human-review queue boundary. It does not scrape HTML, automate a browser, authenticate, submit an application, upload a resume, schedule scans, score opportunities, or read private sources.

## Public Evidence

The staged Greenhouse API contract was reviewed on July 27, 2026:

- [LeoLabs careers](https://leolabs.space/careers/)
- [LeoLabs Greenhouse board](https://job-boards.greenhouse.io/leolabsinc)
- [Greenhouse Job Board API](https://developers.greenhouse.io/job-board.html)
- Lightweight public index: `https://boards-api.greenhouse.io/v1/boards/leolabsinc/jobs`
- Public job detail: `https://boards-api.greenhouse.io/v1/boards/leolabsinc/jobs/{job_id}?pay_transparency=true`

The official LeoLabs careers surface links to the public Greenhouse board. Greenhouse documents public Job Board GET requests separately from its authenticated application POST endpoint. This project implements only the public GET path.

## Initially Approved Source

LeoLabs is the initial Greenhouse source approved by Issue #35:

```yaml
canonical_company_name: LeoLabs
official_careers_url: https://leolabs.space/careers/
careers_domain: leolabs.space
discovery_provider: greenhouse
application_ats_provider: greenhouse
provider_evidence_url: https://job-boards.greenhouse.io/leolabsinc
discovery_mode: structured_api
source_identifier: leolabsinc
source_policy_status: approved_structured_public
source_policy_reviewed_at: 2026-07-16
priority: critical
enabled: true
```

Registry priority controls deterministic scan order only. It is not employer quality, culture quality, compensation fit, opportunity fit, or a recommendation ranking.

## Retrieval Boundary

The permitted requests are:

```text
GET https://boards-api.greenhouse.io/v1/boards/{board_token}/jobs
GET https://boards-api.greenhouse.io/v1/boards/{board_token}/jobs/{job_id}?pay_transparency=true
```

The adapter enforces:

- HTTPS and GET only
- API host allowlist containing only `boards-api.greenhouse.io`
- redirect validation before following and final URL validation afterward
- no arbitrary ports, credentials, or URL fragments
- conservative board-token and posting-ID validation before URL construction
- explicit timeout and per-response size limits
- JSON content-type, UTF-8, and JSON decoding checks
- an index JSON object containing a `jobs` list
- a job-detail JSON object whose ID exactly matches the requested index record
- no environment proxy use, cookies, authentication, API keys, or browser session
- no response-body logging for controlled errors

The index is retrieved without `content=true`. Valid unique records are prioritized deterministically using only the approved source's bounded public domain and location hints. Records matching both hint groups come first. Domain-only and location-only records are then interleaved, with each group retaining original provider order, so a large set of distant technical roles cannot consume every detail request before local or remote roles with different title wording. Unmatched records remain as provider-ordered fallback; hint matching does not exclude them, create a fit score, or make a qualification decision. Common public spellings such as `MD`, `VA`, `Washington, D.C.`, and `District of Columbia` are recognized only in location evidence.

The adapter then requests details sequentially for at most `max_results` records. It requests public pay transparency but never requests application questions. One controlled detail failure produces a concise warning and partial coverage while preserving other successfully normalized jobs.

The adapter never calls the Greenhouse application POST endpoint. Application submission, resume upload, candidate data submission, recruiter contact, application-question retrieval, and authenticated Greenhouse APIs are prohibited.

## Normalization

Each valid public posting maps to the existing provider-neutral candidate schema:

- `candidate_id`: stable hash of `greenhouse:<board_token>:<job_id>`
- `source_external_id`: Greenhouse job ID
- `source_name`: `Greenhouse/<board_token>`
- `source_type`: `structured_public_api`
- complete lead, canonical, adapter, policy, retrieval, and source-update provenance
- title and public location
- work model only when remote, hybrid, or onsite evidence is explicit
- bounded HTML-to-text public content and a 500-character excerpt
- validated public job URL tied to the configured board and job ID
- bounded department, office, metadata, requisition, internal-job, language, and publication fields
- bounded public `pay_input_ranges`, with a conservative text representation for the shared compensation analyzer

Greenhouse pay values remain exactly in their published currency and cents. USD receives a display symbol; no currency is converted. The adapter does not supply a pay period that Greenhouse did not publish. The shared compensation analyzer may recognize an explicit title such as `Annual Salary Range` or `Hourly Pay Range`; otherwise its existing conservative plausibility rules apply. Non-USD ranges stay visible but are not normalized into comparable USD values. Missing or malformed pay ranges do not become zero.

The adapter does not invent clearance, employment type, opportunity type, customer, prime, citizenship, export-control claims, bonus, equity, or total compensation. Missing or ambiguous values remain empty or `Unknown`.

Greenhouse payload job URLs are data, not trusted request targets. A candidate URL must use HTTPS, contain no credentials or fragment, use a permitted port and host, and remain tied to the posting ID. Greenhouse board hosts must also match the configured board token. Invalid payload URLs are ignored with a warning and are never followed.

## Work Model

Work-model mapping is intentionally conservative:

- explicit `Remote` evidence -> `Remote`
- explicit `Hybrid` evidence -> `Hybrid`
- explicit `Onsite`, `On-site`, or `On site` evidence -> `Onsite`
- missing, conflicting, or ambiguous evidence -> `Unknown`

The mapping uses the public location and relevant workplace metadata. A phrase such as `Remote Sensing Office` is not treated as remote work.

## Content And Metadata Bounds

- short excerpt: 500 characters
- public content: 200,000 characters
- individual text fields: 2,000 characters
- department, office, and metadata collections: 100 items each
- pay-transparency collection: 100 ranges
- each public index or detail HTTP response: at most 5 MiB
- shared result limit: at most 1,000 selected details, with a lower CLI/UI-configured limit supported

Scripts, styles, and HTML tags are removed rather than rendered. Truncation and malformed individual postings produce concise warnings without exposing response bodies.

## Coverage Completeness

The adapter returns an explicit `coverage_complete` flag and `coverage_reason`. `fetched_count` is the number of records advertised by the lightweight index; `normalized_count` is the number of selected details that became valid candidates. A validated response is complete only when every unique usable index record fits within `max_results` and every selected detail is retrieved, identity-matched, and normalized. Max-result truncation, unusable index records, and detail failures all produce partial coverage. Weekly change detection never infers closures or advances the Greenhouse baseline from an incomplete result.

## Commands

Dry-run is the default:

```bash
python -m career_intel.cli discovery scan --company "LeoLabs" --max-results 10
python -m career_intel.cli discovery scan --company "LeoLabs" --max-results 10 --show-all
```

Writing requires an explicit flag and adds only new candidates to the ignored review inbox:

```bash
python -m career_intel.cli discovery scan --company "LeoLabs" --write
```

Every approved Greenhouse source participates automatically in the provider-neutral batch:

```bash
python -m career_intel.cli discovery scan-all --max-results 5
```

The scanner never writes directly to `data/raw/job_posts/` or `data/raw/contracting_opportunities/`. Repeated writes are idempotent, terminal queue states are not reset, and human notes are preserved.

## Controlled Errors

Expected policy, network, HTTP, payload-contract, decoding, and candidate-level errors are sanitized. A malformed index contract produces a controlled provider error. A malformed index record or selected job detail is skipped with a warning and marks that source partial. Batch discovery isolates a controlled index failure so later approved providers can still run.

Unexpected programming errors are not silently converted into ordinary provider failures.

## Live Dry-Run Validation

Run live checks without `--write`:

```bash
python -m career_intel.cli discovery scan --company "LeoLabs" --max-results 10
python -m career_intel.cli discovery scan-all --max-results 5
```

Live responses, fetched candidate JSON, queue records, raw captures, generated reports, credentials, and private data must remain uncommitted.

Historical dry-run results from the original all-content adapter on July 16, 2026:

- LeoLabs single-company scan: 25 fetched, 10 normalized, 10 would add, 0 already known, and 1 expected max-results warning.
- Provider-neutral batch: 6 selected, 6 completed, 0 failed, 135 fetched, 30 normalized, 5 would add, 25 already known from the ignored local queue, and 6 expected per-provider max-results warnings.
- Both commands returned warning exit code `1`; neither used `--write`, created queue files, or saved provider responses.

Those counts predate staged retrieval and are retained only as historical validation evidence. Live counts change as public boards and the ignored local queue change. The aggregate summary records validation behavior, not committed posting data.

## Scope

Source approval remains separate from adapter support. Every additional company requires an official evidence chain, exact board token, source-policy review, compatible public response, registry approval, fake-data tests, and a review PR. Issue #49 performs that review for Anduril, Astranis, BlackSky, IonQ, and Terran Orbital; Capella Space shares IonQ's approved source and is not scanned twice.
