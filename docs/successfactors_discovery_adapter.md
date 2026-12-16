# SuccessFactors Discovery Adapter

Issue #67 adds a bounded public career-page adapter, expanded by Issue #75 to Leonardo DRS. It normalizes public employer postings into the existing `DiscoveryCandidate` schema while preserving the Review Inbox and human-decision boundary.

This is a source-specific HTML adapter, not a general crawler. It does not automate a browser, authenticate, retain cookies, follow redirects, search arbitrary text, submit applications, upload resumes, join talent communities, create alerts, schedule scans, or read private sources.

## Verified Public Sources

The SES and Thales public contracts were reviewed on July 31, 2026; Leonardo DRS was re-verified on August 8, 2026:

| Company | Employer career site | Source identifier | Approved mode and policy |
|---|---|---|---|
| Leonardo DRS | `https://careers.leonardodrs.com/` | `leonardodrs` | `public_career_page` / `approved_public_page` |
| SES Space & Defense | `https://careers.sessd.com/` | `sessd` | `public_career_page` / `approved_public_page` |
| Thales Defense & Security | `https://careers.thalesdsi.com/` | `thalesdsi` | `public_career_page` / `approved_public_page` |

Both employer-owned sites expose server-rendered search results and public job pages without authentication. Their robots files permit the search and job paths used here while identifying application, pre-application, talent-community, subscription, and service paths that the adapter does not request.

Approval is an exact provider/mode/policy contract. Supporting `public_career_page` for SuccessFactors does not enable public-page parsing for Greenhouse, Lever, Ashby, Workday, another SuccessFactors host, or a custom provider.

## Fixed GET Contract

The adapter constructs only these requests:

```text
GET https://{approved_host}/search/?q=&sortColumn=referencedate&sortDirection=desc
GET https://{approved_host}/search/?q=&sortColumn=referencedate&sortDirection=desc&startrow={bounded_offset}
GET https://{approved_host}/job/{validated_public_slug}/{numeric_posting_id}/
```

The transport enforces:

- HTTPS on exactly one approved employer-owned host: `careers.leonardodrs.com`, `careers.sessd.com`, or `careers.thalesdsi.com`
- a source identifier that matches the approved host
- fixed empty-query search parameters in fixed order
- a bounded numeric `startrow`
- canonical public job paths with one safe slug and numeric posting identity
- GET only, with only `Accept` and `User-Agent` request headers
- no credentials, cookies, environment proxy use, arbitrary ports, fragments, or redirects
- final URL, HTML content type, UTF-8, timeout, and response-size checks
- sanitized controlled failures without response-body logging

Search-result URLs are untrusted page data. Every path is validated before a detail request is constructed. Application, profile, pre-application, service, subscription, alert, and talent-community paths do not match the job-path contract and are never followed.

## Bounded Index And Detail Retrieval

The public search page is a lightweight index containing title, location, date or organizational context, and a job-specific path. Pagination is sequential and bounded by `max_pages` and this index lookahead:

```text
max(40, max_results * 4)
```

The parser requires a coherent public pagination summary and an exact matching number of server-rendered result rows. Duplicate paths, nonadvancing pagination, changing totals, malformed links, or inconsistent result counts cannot silently establish complete coverage.

Within the bounded index, records matching both approved domain and location/remote hints are selected first. Domain-only and location-only records are interleaved next, followed by source-ordered fallback records. These hints improve recall under a result cap; they do not exclude unmatched jobs, assign a qualification score, or decide whether the user should apply.

The adapter retrieves at most `max_results` public job details, sequentially. A detail failure is isolated to that posting, produces a concise warning, and makes coverage incomplete without discarding other valid candidates.

## Detail Identity And Normalization

Each accepted detail must provide:

- public `JobPosting` metadata
- a canonical URL exactly matching the approved host and indexed job identity
- a title matching the search index
- a nonempty public description

Normalized fields include:

- a stable candidate ID derived from host and numeric posting ID
- full source, policy, adapter, and retrieval provenance
- title, schema-derived public location, bounded public description, and short excerpt
- conservative work model only when supported by explicit public evidence
- public posting date, requisition ID, work arrangement, and hiring organization when present
- W-2 opportunity type and the existing `needs review` conflict boundary

Public compensation language remains in the bounded description. The existing compensation analyzer may recognize explicit annual, hourly, bonus, or incentive language. The adapter does not convert currencies, annualize hourly rates, infer missing pay, or treat unknown compensation as zero.

The adapter does not retain an application URL, application questions, applicant data, credentials, clearance claims, or unsupported qualification claims.

## Coverage And Change Detection

Every result exposes `coverage_complete` and `coverage_reason`. Coverage is complete only when:

- the full reported index fits within the page and lookahead bounds;
- every unique usable index record fits within `max_results`;
- all selected details are retrieved, identity-matched, and normalized; and
- pagination totals remain stable.

Index-lookahead truncation, max-result truncation, duplicate or unusable records, changing totals, and detail failures all produce partial coverage. Weekly change detection never infers closure or advances a baseline from an incomplete SuccessFactors result.

## Commands

Dry-run is the default:

```bash
python -m career_intel.cli discovery scan --company "Leonardo DRS" --max-results 5
python -m career_intel.cli discovery scan --company "SES Space & Defense" --max-results 5
python -m career_intel.cli discovery scan --company "Thales Defense & Security" --max-results 5
```

Writing requires `--write` and adds only new candidates to the ignored Review Inbox:

```bash
python -m career_intel.cli discovery scan --company "SES Space & Defense" --write
```

Both sources participate automatically in:

```bash
python -m career_intel.cli discovery scan-all --max-results 5
```

## Live Read-Only Validation

On July 31, 2026, public contract probes found 34 SES Space & Defense postings and 35 Thales Defense & Security postings. The search parser read all server-rendered first-page rows. A public detail from each site passed canonical identity, title, schema, description, location, date, and work-model normalization checks.

The hosted validation environment required public pages to be supplied through its allowed outbound path; the production adapter's exact host, request, response, identity, and normalization checks were unchanged. No `--write` action, queue mutation, response fixture, job description, credential, application action, or private data was committed.

Live counts change as public boards change and are validation evidence, not committed job data.
