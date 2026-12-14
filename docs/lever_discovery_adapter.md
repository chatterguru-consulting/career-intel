# Lever Discovery Adapter

Issue #21 adds the first controlled live public-source adapter for ChatterGuru Career Intel.

The adapter retrieves published job postings from Lever's documented public Postings API and normalizes them into `DiscoveryCandidate` records. It does not scrape HTML, use browser automation, authenticate, submit applications, upload resumes, schedule scans, or promote candidates into raw opportunity captures.

Official Lever source:

- [Lever Postings API](https://github.com/lever/postings-api)

## Approved Sources

Approved Lever structured sources include Shield AI, CesiumAstro, and Palantir. Example registry entries:

```yaml
canonical_company_name: Shield AI
official_careers_url: https://shield.ai/careers/
careers_domain: shield.ai
discovery_provider: lever
application_ats_provider: lever
provider_evidence_url: https://jobs.lever.co/shieldai
discovery_mode: structured_api
source_identifier: shieldai
source_policy_status: approved_structured_public
```

```yaml
canonical_company_name: CesiumAstro
official_careers_url: https://www.cesiumastro.com/careers
provider_evidence_url: https://jobs.lever.co/CesiumAstro
source_identifier: CesiumAstro
source_policy_status: approved_structured_public
```

```yaml
canonical_company_name: Palantir
official_careers_url: https://www.palantir.com/careers/
provider_evidence_url: https://jobs.lever.co/palantir
source_identifier: palantir
source_policy_status: approved_structured_public
```

Source-coverage approvals are documented in `docs/structured_source_coverage_expansion.md`.

## Safety Boundary

Permitted:

- `GET https://api.lever.co/v0/postings/{site}?mode=json`
- Bounded pagination with `skip` and `limit`
- Public published postings only
- Normalization into the ignored local discovery review queue when `--write` is explicit

Forbidden:

- `POST` application submission
- resume upload or candidate data submission
- API keys, authentication, cookies, or logged-in sessions
- internal postings
- undocumented private endpoints
- HTML scraping, browser automation, aggregators, scheduling, or auto-application behavior

This is API retrieval from a public structured postings endpoint, not HTML web scraping. Published-posting retrieval is separate from application submission; application submission is not implemented.

## Architecture

```text
approved company source
    -> DiscoveryScanner readiness gate
    -> LeverPostingsAdapter
    -> GET-only UrlLibJsonTransport
    -> DiscoveryCandidate normalization
    -> dry-run summary or explicit queue write
    -> ignored data/discovery/inbox/
    -> human review
```

The adapter layer is split across:

- `src/career_intel/adapters/base.py`: shared options, result model, errors, and protocols
- `src/career_intel/adapters/http.py`: bounded GET-only JSON transport
- `src/career_intel/adapters/lever.py`: Lever pagination, parsing, and candidate normalization
- `src/career_intel/discovery_scanner.py`: registry readiness gate, adapter selection, duplicate checks, and queue ingestion

The adapter factory selects by `discovery_provider`, not `application_ats_provider`.

## Registry Readiness Gate

A scan requires the selected company source to:

- exist in `config/company_career_sources.yaml`
- be enabled
- use `discovery_mode: structured_api`
- use `discovery_provider: lever`
- have a valid `source_identifier`
- use `source_policy_status: approved_structured_public`
- have `source_policy_reviewed_at`
- have no blocking registry-validation errors
- be returned by `automation_ready_entries()`

There is no CLI bypass flag.

## HTTP Guardrails

The production transport uses the Python standard library and enforces:

- HTTPS only
- GET only
- explicit timeout, default 15 seconds and maximum 60 seconds
- response size limit, default maximum 5 MiB
- allowlisted host: `api.lever.co`
- redirect target validation before urllib follows a redirect
- final URL validation after any allowed redirect
- no cookies or authentication
- no environment proxy use in the default opener
- JSON content-type and JSON decoding checks
- no response-body logging on errors

It rejects HTTP, credentials, fragments, unexpected hosts, arbitrary ports, invalid ports, malformed source identifiers, invalid UTF-8, malformed JSON, empty bodies, wrong content types, and oversized responses.

Redirect targets are validated before the redirected request is created. A redirect to another host, an HTTP downgrade, a non-443 port, credentials, or a fragment is blocked before contacting the target.

HTTP 429 surfaces a rate-limit error and preserves `Retry-After` when present. It does not sleep or retry indefinitely.

## Pagination

Lever list retrieval uses bounded pagination:

```text
limit=100
skip=0,100,200,...
```

Scanning stops when an empty page is returned, fewer than the requested page size are returned, `max_results` is reached, or `max_pages` is reached. Duplicate posting IDs inside a run are skipped with a warning.

The adapter advances `skip` by the number of raw records returned so duplicate or invalid postings near the configured result cap do not cause raw provider records to be skipped. If scanning stops because `max_results` or `max_pages` is reached, the run emits a warning that more postings may exist.

Defaults:

- `max_results`: 250
- maximum accepted `max_results`: 1000
- page size: 100
- maximum pages: 20
- max response body: 5 MiB

## Coverage Completeness

The adapter returns an explicit `coverage_complete` flag and `coverage_reason`. Coverage is complete only after an empty or short final page and when every returned posting identity could be interpreted safely. Reaching `max_results`, reaching `max_pages`, or skipping an unusable record makes coverage incomplete. Weekly change detection therefore never infers closures or advances the Lever baseline from a truncated or uncertain result.

## Field Mapping

The Lever adapter reads public fields including:

- `id`
- `text`
- `categories.location`
- `categories.allLocations`
- `categories.commitment`
- `categories.team`
- `categories.department`
- `country`
- `descriptionPlain`
- `description`
- `openingPlain`
- `additionalPlain`
- `hostedUrl`
- `applyUrl`
- `workplaceType`
- `salaryRange`
- `salaryDescriptionPlain`
- `lists`

Plain-text fields are preferred. If plain text is missing, the adapter uses a small bounded HTML-to-text fallback that strips scripts/styles and tags; it does not execute or render HTML. Lever `lists` content, such as requirements and benefits, is included even when plain description fields exist, with each list heading preserved before its safely converted content.

Normalized candidates include:

- `source_name: Lever`
- `source_type: structured_public_api`
- `source_external_id`: Lever posting ID
- `canonical_source_name`: `<company> / Lever`
- `canonical_source_url`: hosted posting URL when present
- `adapter_name: lever_postings`
- `adapter_version: 1`
- `source_policy: approved_structured_public`
- title, company, location, work model, compensation text, excerpt, and bounded public content

Provider metadata such as commitment, team, department, country, all locations, workplace type, hosted URL, apply URL, and salary fields is preserved in extra fields. `application_url` is metadata only and never triggers an application action.

The adapter does not guess clearance, customer, prime, citizenship, export-control status, commute, currency conversion, or ambiguous opportunity types. Generic `Contract`, `Contractor`, `Temporary`, internship, or part-time commitments remain `unknown` unless the posting explicitly indicates `1099` or independent-contractor status.

## CLI

Dry-run is the default:

```powershell
python -m career_intel.cli discovery scan --company "Shield AI"
```

Write new candidates to the ignored review inbox only when explicit:

```powershell
python -m career_intel.cli discovery scan --company "Shield AI" --write
```

Useful options:

```powershell
python -m career_intel.cli discovery scan --company "Shield AI" --max-results 10
python -m career_intel.cli discovery scan --company "Shield AI" --show-all
python -m career_intel.cli discovery scan --company "Shield AI" --timeout-seconds 20
```

Exit codes:

- `0`: success
- `1`: completed with candidate-level warnings
- `2`: controlled configuration, usage, or source-policy error
- `3`: network/provider failure

The CLI prints counts and concise candidate rows only. It does not print full job descriptions by default.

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

- same Lever posting ID produces the same candidate ID
- existing candidates in any queue state are reported as already known
- existing rejected, deferred, duplicate, accepted, or stale candidates are not requeued
- human notes and decisions are not overwritten
- changed existing postings are reported as already known until a future change-detection policy exists

Human review remains mandatory before any accepted candidate is promoted into the existing markdown capture pipeline.

## Manual Live Smoke Test

After tests pass, run:

```powershell
python -m career_intel.cli discovery scan --company "Shield AI" --max-results 10
python -m career_intel.cli discovery scan --company "CesiumAstro" --max-results 10
python -m career_intel.cli discovery scan --company "Palantir" --max-results 10
```

Confirm:

- the run succeeds or fails with a controlled provider error
- no queue files are written without `--write`
- no fetched candidate JSON is staged
- no raw postings, generated reports, credentials, or private files are staged

## Limitations

- This document covers only the Lever adapter; the Ashby adapter is documented separately in `docs/ashby_discovery_adapter.md`.
- Lever automation-ready coverage is limited to approved registry entries in `config/company_career_sources.yaml`.
- There is no scheduling, change detection, relevance filtering, auto-scoring before review, application submission, or aggregator access.
- EU or alternate Lever hosts are not enabled.
- Formal source-change detection is a future issue.

## Next Provider Roadmap

Future adapters should follow the same pattern: explicit registry approval, source-specific provider code, bounded public retrieval, fake-transport tests, dry-run default, ignored review queue writes, and mandatory human promotion.
