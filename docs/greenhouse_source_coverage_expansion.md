# Greenhouse Source Coverage Expansion

Issue #49 expands the existing bounded Greenhouse adapter through source-policy and registry changes only. It does not add another provider, HTML scraping, browser automation, credentials, application submission, scheduling, scoring changes, or private-source intake.

## Coverage Result

Automation-ready coverage increases from 6 to 11 structured public sources. Greenhouse coverage increases from LeoLabs alone to:

| Company | Official careers surface | Greenhouse board token |
|---|---|---|
| Anduril | https://www.anduril.com/careers | `andurilindustries` |
| Astranis | https://www.astranis.com/careers | `astranis` |
| BlackSky | https://blacksky.com/company/careers/ | `blacksky` |
| IonQ | https://www.ionq.com/careers | `ionq` |
| LeoLabs | https://leolabs.space/careers/ | `leolabsinc` |
| Terran Orbital | https://terranorbital.com/careers/ | `terranorbitalcorporation` |

Issue #62 updates every approved token to the staged public request shape:

```text
GET https://boards-api.greenhouse.io/v1/boards/{board_token}/jobs
GET https://boards-api.greenhouse.io/v1/boards/{board_token}/jobs/{job_id}?pay_transparency=true
```

The first request is a lightweight board index. The adapter validates and prioritizes bounded public index records, then makes no more than the configured number of sequential detail requests. Greenhouse documents the board token as the Job Board URL token and states that its Job Board GET endpoints are public and unauthenticated. The separate application endpoint is POST-based, authenticated, and remains unimplemented.

## Evidence Review

Public evidence was reviewed on July 25, 2026:

- Anduril's official careers surface leads to its official open-roles experience. The `andurilindustries` Greenhouse board root redirects to that official surface, while current branded job pages retain the exact token.
- Astranis's official careers page links individual openings directly to the `astranis` Greenhouse board, whose live board lists current Astranis openings.
- BlackSky's `blacksky` Greenhouse board root redirects to BlackSky's official open-positions surface, while current branded job pages retain the exact token.
- IonQ's official careers surface and live `ionq` board publish current IonQ openings. The same board also contains current postings explicitly branded “Capella, an IonQ company.”
- Terran Orbital's official careers page links directly to the `terranorbitalcorporation` board, whose live board lists current Terran Orbital openings.
- Greenhouse's official [Job Board API documentation](https://developers.greenhouse.io/job-board.html) defines the public GET response contract used by the existing adapter.

Search results, aggregators, and third-party listings were not used as the canonical evidence chain.

## Shared And Parent Sources

Capella Space remains a distinct target-company and registry identity. Its official careers page states that Capella is part of IonQ, current Capella-branded jobs are published on the `ionq` board, and the legacy `capellaspace` Greenhouse board redirects to Capella's official careers site.

The registry therefore records:

```yaml
canonical_company_name: Capella Space
parent_company: IonQ
shared_source_with: IonQ
enabled: false
```

Only IonQ is automation-ready for the shared board. This prevents duplicate requests and duplicate queue candidates while preserving Capella as a search and relevance concept.

Terran Orbital records `parent_company: Lockheed Martin`, but it keeps its distinct `terranorbitalcorporation` board. The Lockheed Martin careers source is not substituted, combined, or scanned as part of this approval.

## Adapter Compatibility

Issue #49 required no company-specific adapter change. Issue #62 later changed the provider-general retrieval strategy without changing the approved company identities or tokens. All approved tokens satisfy the conservative token grammar and construct URLs on the single allowlisted API host. The adapter continues to enforce:

- HTTPS and GET only
- exact API-host, redirect, final-URL, and payload-URL validation
- no credentials, cookies, browser session, or environment proxies
- bounded timeouts, response sizes, collections, text fields, and result counts
- controlled content-type, encoding, JSON, and payload-contract failures
- stable candidate IDs and complete public provenance
- deterministic hint-based index priority without excluding fallback records
- bounded public pay-transparency preservation without currency conversion
- dry-run by default, with ignored queue writes only after explicit `--write`

The provider-neutral registry selection automatically exposes the new sources to `discovery scan-all`, weekly discovery, and the Find Jobs dashboard without company-specific UI logic.

## Validation Commands

Run the single-company checks without `--write`:

```bash
python -m career_intel.cli discovery scan --company "Anduril" --max-results 5
python -m career_intel.cli discovery scan --company "Astranis" --max-results 5
python -m career_intel.cli discovery scan --company "BlackSky" --max-results 5
python -m career_intel.cli discovery scan --company "IonQ" --max-results 5
python -m career_intel.cli discovery scan --company "Terran Orbital" --max-results 5
python -m career_intel.cli discovery scan-all --max-results 5
```

Before and after live validation, inspect the ignored queue, discovery state, logs, reports, and Git status. Live responses, fetched candidates, queue records, baselines, reports, credentials, and private material must not be committed.

## Deferred Separate Source

Capella Space is intentionally not approved as a second Greenhouse source. This is not a coverage rejection: its current jobs are reached through the single approved IonQ scan. A separate Capella scan would duplicate a shared source and conflict with the registry's duplicate-provider/source guard.
