# Workday Discovery Adapter

Issue #59 adds a bounded public Workday adapter and initially approves Aerospace Corporation and AeroVironment. The adapter retrieves public published jobs, normalizes them into the existing `DiscoveryCandidate` schema, and preserves the human-review boundary.

It does not scrape HTML, automate a browser, authenticate, retain cookies, submit applications, upload resumes, retrieve application questions, schedule scans, or read private sources.

## Verified Public Sources

The public contracts were reviewed on July 28, 2026:

| Company | Official careers surface | Public Workday site | Tenant | Site |
|---|---|---|---|---|
| Aerospace Corporation | `https://www.aero.org/careers` | `https://aero.wd5.myworkdayjobs.com/External` | `aero` | `External` |
| AeroVironment | `https://www.avinc.com/careers/` | `https://avav.wd1.myworkdayjobs.com/AVAV` | `avav` | `AVAV` |

Each official careers surface directs job seekers to the corresponding public Workday site. The registry records the exact tenant host, tenant identifier, and public site. A login page, returning-applicant page, guessed tenant, or third-party listing is not sufficient evidence.

AeroVironment is scanned once. BlueHalo remains a separate target/business-unit identity with `parent_company` and `shared_source_with` set to AeroVironment, but it is not approved as a duplicate scan and AeroVironment postings are not relabeled as BlueHalo unless their public text says so.

## Narrow Request Contract

Workday's public listing contract requires one isolated POST exception:

```text
POST https://{verified_host}/wday/cxs/{tenant}/{site}/jobs
GET  https://{verified_host}/wday/cxs/{tenant}/{site}/job/{public_path}/{posting_id}
```

The search request body has exactly four fields:

```json
{
  "appliedFacets": {},
  "limit": 20,
  "offset": 0,
  "searchText": ""
}
```

The adapter does not accept arbitrary search text, facets, methods, hosts, tenant names, site names, paths, query strings, request headers, or bodies. The POST is not a general HTTP capability and is not used for applications.

The transport enforces:

- HTTPS on one registry-verified `<tenant>.wdN.myworkdayjobs.com` host
- exact tenant, site, search path, and public job-detail path
- a fixed empty public query and page-aligned offsets
- a Workday page size of at most 20 and bounded pagination
- no credentials, cookies, environment proxy use, arbitrary ports, query strings, or fragments
- rejection of every redirect before a second request
- final URL, JSON content type, UTF-8, JSON schema, timeout, and response-size checks
- sanitized controlled failures without response-body logging

The first search page must report a coherent total. Both verified tenants report `total: 0` on later nonempty pages; the adapter accepts that narrow provider sentinel only after page zero and preserves the first verified total.

## Bounded Selection

The adapter retrieves a lightweight index before any full descriptions. Its index lookahead is bounded by both `max_pages` and:

```text
max(40, max_results * 4)
```

up to the configured page boundary.

Index records matching both approved domain and location/remote hints are selected first. Domain-only and location-only records are interleaved next, followed by provider-ordered fallback records. Hints improve bounded recall; they do not exclude unmatched jobs, assign a fit score, or decide whether the user is qualified.

The adapter then retrieves no more than `max_results` public details sequentially. An individual detail failure remains isolated, produces a concise warning, and makes coverage incomplete without discarding other valid candidates.

## Normalization

Each accepted detail must be unauthenticated, currently posted, tied to the verified site, and identity-matched to the search index. Its canonical public URL must exactly match the verified host, site, external path, and posting ID.

Normalized fields include:

- a stable candidate ID derived from host, tenant, site, and public posting ID
- complete source, policy, adapter, and retrieval provenance
- title, public location, bounded public description, and short excerpt
- conservative work model and W-2 opportunity type when public evidence supports them
- public requisition, posted-on, start-date, time-type, and hiring-organization metadata

Salary, bonus, and equity language remains in the bounded public description. The existing compensation analyzer may normalize an explicit posted annual or hourly range. The adapter does not convert currencies, annualize hourly pay, infer missing compensation, or treat unknown pay as zero.

The adapter does not retain an application URL, application state, application questions, candidate data, clearance claims, or unsupported qualification claims.

## Coverage And Change Detection

The result exposes `coverage_complete` and `coverage_reason`. Coverage is complete only when:

- the full reported index fits within the configured bounds;
- every usable index record fits within `max_results`;
- all selected details are retrieved and identity-matched; and
- the public contract remains stable.

Index-lookahead truncation, max-result truncation, unusable records, changing totals, and detail failures all produce partial coverage. Weekly change detection never infers closures or advances a baseline from an incomplete Workday result.

## Commands

Dry-run is the default:

```bash
python -m career_intel.cli discovery scan --company "Aerospace Corporation" --max-results 5
python -m career_intel.cli discovery scan --company "AeroVironment" --max-results 5
```

Writing requires `--write` and adds only new candidates to the ignored Review Inbox:

```bash
python -m career_intel.cli discovery scan --company "Aerospace Corporation" --write
```

Both approved sources participate automatically in:

```bash
python -m career_intel.cli discovery scan-all --max-results 5
```

## Live Read-Only Validation

On July 28, 2026, public contract probes returned:

- Aerospace Corporation: 338 reported jobs and a valid unauthenticated public detail.
- AeroVironment: 280 reported jobs and a valid unauthenticated public detail.

A bounded adapter smoke test retrieved 40 index records and normalized five unique candidates from each source. Both results correctly reported `index_lookahead` partial coverage. The hosted validation environment required an injected outbound proxy opener; the production transport's exact URL, payload, response, identity, and normalization checks were unchanged. No `--write` action, queue mutation, provider response storage, application action, credential use, or private data was involved.

Live counts change as public boards change and are validation evidence, not committed job data.
