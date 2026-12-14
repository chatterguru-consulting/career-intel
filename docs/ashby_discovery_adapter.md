# Ashby Discovery Adapter

Issue #23 adds the second controlled live public-source adapter for ChatterGuru Career Intel.

The adapter retrieves published job postings from Ashby's documented public Job Postings API and normalizes them into `DiscoveryCandidate` records. It does not scrape HTML, use browser automation, authenticate, submit applications, upload resumes, schedule scans, or promote candidates into raw opportunity captures.

Authoritative public evidence:

- [Ashby Job Postings API](https://developers.ashbyhq.com/docs/public-job-posting-api)
- [Ashby Job Board Embedding](https://www.ashbyhq.com/job-board-embed-examples)
- [Reliable Robotics Ashby job board](https://jobs.ashbyhq.com/reliable-robotics)
- [Slingshot Aerospace Ashby job board](https://jobs.ashbyhq.com/slingshot-aerospace)

The verified public endpoint for Reliable Robotics is:

```text
GET https://api.ashbyhq.com/posting-api/job-board/reliable-robotics?includeCompensation=true
```

A manual public GET check on July 12, 2026 returned `apiVersion: "1"`, a `jobs` list, and current published postings without authentication.

## Approved Sources

Approved Ashby structured sources include Reliable Robotics and Slingshot Aerospace. Example registry entries:

```yaml
canonical_company_name: Reliable Robotics
official_careers_url: https://reliable.co/careers
careers_domain: reliable.co
discovery_provider: ashby
application_ats_provider: ashby
provider_evidence_url: https://jobs.ashbyhq.com/reliable-robotics
discovery_mode: structured_api
source_identifier: reliable-robotics
source_policy_status: approved_structured_public
```

```yaml
canonical_company_name: Slingshot Aerospace
official_careers_url: https://www.slingshot.space/careers
provider_evidence_url: https://jobs.ashbyhq.com/slingshot-aerospace
source_identifier: slingshot-aerospace
source_policy_status: approved_structured_public
```

Source-coverage approvals are documented in `docs/structured_source_coverage_expansion.md`.

## Safety Boundary

Permitted:

- `GET https://api.ashbyhq.com/posting-api/job-board/{site}?includeCompensation=true`
- Public published postings only
- Bounded result handling with `max_results`
- Normalization into the ignored local discovery review queue when `--write` is explicit

Forbidden:

- application submission
- resume upload or candidate data submission
- API keys, authentication, cookies, or logged-in sessions
- undocumented private endpoints
- generic HTML scraping, browser automation, aggregators, scheduling, or auto-application behavior

This is API retrieval from a public structured postings endpoint, not HTML web scraping. Published-posting retrieval is separate from application submission; application submission is not implemented.

## Architecture

```text
approved company source
    -> DiscoveryScanner readiness gate
    -> AshbyPostingsAdapter
    -> GET-only UrlLibJsonTransport
    -> DiscoveryCandidate normalization
    -> dry-run summary or explicit queue write
    -> ignored data/discovery/inbox/
    -> human review
```

The shared pieces are:

- `src/career_intel/adapters/base.py`: shared options, result model, errors, and protocols
- `src/career_intel/adapters/http.py`: bounded GET-only JSON transport with provider-specific host allowlists
- `src/career_intel/discovery_scanner.py`: registry readiness gate, adapter selection, duplicate checks, and queue ingestion

The provider-specific pieces are:

- `src/career_intel/adapters/ashby.py`: Ashby endpoint construction, source-id validation, response parsing, URL validation, and candidate normalization
- `config/company_career_sources.yaml`: source-policy approvals for automation-ready Ashby companies

The adapter factory selects by `discovery_provider`, not `application_ats_provider`.

## Registry Readiness Gate

A scan requires the selected company source to:

- exist in `config/company_career_sources.yaml`
- be enabled
- use `discovery_mode: structured_api`
- use a provider supported by the adapter factory
- have a valid `source_identifier`
- use `source_policy_status: approved_structured_public`
- have a current `source_policy_reviewed_at`
- have no blocking registry-validation errors
- be returned by `automation_ready_entries()`

There is no CLI bypass flag.

## HTTP Guardrails

The production transport uses the Python standard library and enforces:

- HTTPS only
- GET only
- explicit timeout, default 15 seconds and maximum 60 seconds
- response size limit, default maximum 5 MiB
- Ashby API allowlisted host: `api.ashbyhq.com`
- redirect target validation before urllib follows a redirect
- final URL validation after any allowed redirect
- no cookies or authentication
- no environment proxy use in the default opener
- JSON content-type and JSON decoding checks
- no response-body logging on errors

It rejects HTTP, credentials, fragments, unexpected hosts, arbitrary ports, invalid ports, malformed source identifiers, invalid UTF-8, malformed JSON, empty bodies, wrong content types, and oversized responses.

Payload job URLs and application URLs are separately validated before use. They must use HTTPS, host `jobs.ashbyhq.com`, use an allowed port, contain no credentials or fragments, and match the configured Ashby board plus posting ID. Invalid payload URLs are ignored with warnings; canonical provenance falls back to the trusted registry evidence URL.

## Response Contract

The public Ashby response is a JSON object with:

- `apiVersion`: required string; currently only `"1"` is supported
- `jobs`

The adapter rejects missing, non-string, or unsupported `apiVersion` values with a controlled provider error rather than interpreting an unknown contract with stale assumptions.

The adapter reads public fields including:

- `id`
- `title`
- `location`
- `secondaryLocations`
- `department`
- `team`
- `isListed`
- `isRemote`
- `workplaceType`
- `employmentType`
- `descriptionPlain`
- `descriptionHtml`
- `publishedAt`
- `jobUrl`
- `applyUrl`
- `compensation`

It also supports optional public-safe section-like fields if Ashby exposes them, such as responsibilities, qualifications, benefits, compensation notes, or `sections`.

`isListed` is treated as a public-board boundary. The adapter includes only postings with `isListed: true`. It skips `isListed: false` because Ashby documents those postings as direct-link-only rather than listed job-board entries. Missing or non-boolean `isListed` values are skipped conservatively with a warning count.

## Coverage Completeness

The adapter returns an explicit `coverage_complete` flag and `coverage_reason`. A validated response is complete only when the full returned jobs list is processed without `max_results` truncation or an unusable/ambiguous listing record. Unlisted records with explicit `isListed: false` are intentionally excluded and do not make coverage incomplete. Weekly change detection never infers closures or advances the Ashby baseline from an incomplete result.

## Field Mapping

Normalized candidates include:

- `source_name`: `Ashby/<source_identifier>`
- `source_type: structured_public_api`
- `source_external_id`: original Ashby posting ID
- `candidate_id`: stable provider-scoped ID based on `ashby:<source_identifier>:<posting_id>`
- `canonical_source_name`: `<company> / Ashby`
- `canonical_source_url`: validated Ashby posting URL or registry evidence fallback
- `adapter_name: ashby_postings`
- `adapter_version: 1`
- `source_policy: approved_structured_public`
- title, company, location, work model, compensation text, excerpt, and bounded public content

Provider metadata such as source identifier, original posting ID, department, team, location, secondary locations, workplace type, `isRemote`, `isListed`, employment type, published timestamp, validated job URL, validated apply URL, and compensation details is preserved in extra fields.

`application_url` is metadata only and never triggers an application action.

The adapter does not guess clearance, customer, prime, citizenship, export-control status, commute, currency conversion, or ambiguous opportunity types.

## Employment And Work Model

Employment mapping is conservative:

- `FullTime` -> `W-2 job`
- explicit `1099`, `IndependentContractor`, or `IndependentConsultant` -> `1099 contract`
- generic `Contract`, `Temporary`, `Intern`, or `PartTime` -> `unknown`

Work model mapping is conservative:

- `Remote` -> `Remote`
- `Hybrid` -> `Hybrid`
- `OnSite` / `on-site` -> `Onsite`
- `isRemote: true` with no workplace type -> `Remote`
- missing or unclear -> `Unknown`

The raw provider values are preserved.

## Compensation

When compensation exists, the adapter preserves:

- `compensationTierSummary`
- `scrapeableCompensationSalarySummary`
- summary components with currency, minimum, maximum, interval, and compensation type

The adapter does not annualize hourly amounts or convert currencies.

## Content Bounds

The adapter captures the complete useful public posting text available in the response:

- plain description when available
- safe HTML fallback when plain text is absent
- optional responsibilities, qualifications, benefits, compensation notes, and structured sections when present
- compensation summary when present

HTML is converted to bounded plain text. Scripts, styles, and tags are removed; HTML is not executed or rendered.

Stored content remains bounded:

- short excerpt: 500 characters
- public content: 200,000 characters
- individual metadata fields: 2,000 characters

Truncation creates a warning.

## CLI

Dry-run is the default:

```powershell
python -m career_intel.cli discovery scan --company "Reliable Robotics"
```

Write new candidates to the ignored review inbox only when explicit:

```powershell
python -m career_intel.cli discovery scan --company "Reliable Robotics" --write
```

Useful options:

```powershell
python -m career_intel.cli discovery scan --company "Reliable Robotics" --max-results 10
python -m career_intel.cli discovery scan --company "Reliable Robotics" --show-all
python -m career_intel.cli discovery scan --company "Reliable Robotics" --timeout-seconds 20
```

Exit codes:

- `0`: success
- `1`: completed with candidate-level warnings
- `2`: controlled configuration, usage, or source-policy error
- `3`: network/provider failure

The CLI remains provider-neutral and prints concise rows only. It does not print full job descriptions by default.

## Queue Behavior

Default dry-run behavior fetches, normalizes, and summarizes without writing files.

`--write` writes only new candidates to:

```text
data/discovery/inbox/
```

The scanner never writes directly to:

```text
data/raw/job_posts/
data/raw/contracting_opportunities/
```

Rediscovery is idempotent:

- same Ashby source identifier plus posting ID produces the same candidate ID
- existing candidates in any queue state are reported as already known
- existing rejected, deferred, duplicate, accepted, or stale candidates are not requeued
- human notes and decisions are not overwritten
- changed existing postings are reported as already known until a future change-detection policy exists

Human review remains mandatory before any accepted candidate is promoted into the existing markdown capture pipeline.

## Manual Live Smoke Test

After tests pass, run:

```powershell
python -m career_intel.cli discovery scan --company "Reliable Robotics" --max-results 10
python -m career_intel.cli discovery scan --company "Slingshot Aerospace" --max-results 10
python -m career_intel.cli discovery scan --company "Shield AI" --max-results 10
```

Confirm:

- the run succeeds or fails with a controlled provider error
- no queue files are written without `--write`
- no fetched candidate JSON is staged
- no raw postings, generated reports, credentials, or private files are staged

## Limitations

- Ashby automation-ready coverage is limited to approved registry entries in `config/company_career_sources.yaml`.
- Ashby retrieval is currently a single bounded response, not a paginated loop.
- There is no scheduling, change detection, relevance filtering, auto-scoring before review, application submission, or aggregator access.
- Formal source-change detection is a future issue.

## Next Provider Roadmap

Future adapters should follow the same pattern: explicit registry approval, source-specific provider code, bounded public retrieval, fake-transport tests, dry-run default, ignored review queue writes, and mandatory human promotion.
