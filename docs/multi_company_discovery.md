# Multi-Company Discovery

The multi-company discovery command scans every approved public source with an implemented provider contract in one safe run:

```bash
python -m career_intel.cli discovery scan-all
```

This saves time when several company sources have already passed the registry, source-policy, and adapter safety gates. The command remains a discovery intake tool only: it does not score opportunities, generate reports, tailor resumes, submit applications, upload resumes, schedule scans, perform general-purpose crawling, or contact private sources.

## Source Selection

`scan-all` loads `config/company_career_sources.yaml`, validates the registry, and selects only entries that satisfy both the registry automation-ready workflow and the scanner's live-discovery readiness policy.

A source must be:

- enabled
- configured with the exact mode/policy pair implemented for its provider
- within the allowed source-policy review age
- backed by an implemented discovery provider
- backed by a stable source identifier and public provider evidence URL
- free of blocking registry-validation errors

The implemented pairs are `structured_api` plus `approved_structured_public` for Lever, Ashby, Greenhouse, and Workday, and `public_career_page` plus `approved_public_page` for the narrowly allowlisted SuccessFactors adapter. A provider is never enabled for an unimplemented pair merely because another mode is supported.

Sources that are disabled, `needs_review`, stale, unsupported, malformed, or manual-only are not selected, contacted, attempted, or counted as failed company outcomes. Global registry errors stop the batch before any provider request.

Current committed automation-ready sources are:

- Aerospace Corporation through Workday
- Anduril through Greenhouse
- Astranis through Greenhouse
- BlackSky through Greenhouse
- CesiumAstro through Lever
- IonQ through Greenhouse
- Leonardo DRS through SuccessFactors
- LeoLabs through Greenhouse
- Reliable Robotics through Ashby
- SES Space & Defense through SuccessFactors
- Slingshot Aerospace through Ashby
- Terran Orbital through Greenhouse
- Thales Defense & Security through SuccessFactors
- AeroVironment through Workday
- Palantir through Lever
- Shield AI through Lever

The batch logic does not hard-code those names. Future supported and approved sources are included automatically by the registry selection and adapter factory.

## Discovery Priority

Registry `priority` means scan order only. It is not employer quality, culture quality, desirability, compensation fit, opportunity fit, a blacklist, or a recommendation to prefer one employer over another.

The CLI batch execution and result order are deterministic:

1. `critical`
2. `high`
3. `medium`
4. `watch`
5. unknown or unrecognized values

Within the same priority, companies are sorted by canonical company name.

## Commands

Dry-run every approved source:

```bash
python -m career_intel.cli discovery scan-all
```

Use a smaller per-company result cap:

```bash
python -m career_intel.cli discovery scan-all --max-results 5
```

Adjust request bounds:

```bash
python -m career_intel.cli discovery scan-all --timeout-seconds 20 --max-response-bytes 5242880
```

Show concise candidate rows grouped by company:

```bash
python -m career_intel.cli discovery scan-all --show-all
```

Write new candidates to the ignored review inbox:

```bash
python -m career_intel.cli discovery scan-all --write
```

`--max-results` is a per-company limit, not a global batch limit.

After a write run, rank the local inbox for human review:

```bash
python -m career_intel.cli discovery shortlist
python -m career_intel.cli discovery shortlist --output reports/discovery_shortlist.md
```

The shortlist command is read-only triage. It makes no network requests and does not accept, reject, defer, duplicate, promote, or score opportunities with the final scoring model. See `docs/discovery_relevance_triage.md`.

For provider-neutral comparison with the last successful complete per-source baselines, use the manual weekly workflow:

```bash
python -m career_intel.cli discovery weekly --max-results 250
python -m career_intel.cli discovery weekly --max-results 250 --write
```

The weekly command reuses this batch selection, ordering, adapter factory, duplicate index, and failure isolation. It adds explicit coverage completeness and change observations; it does not change scan priority semantics. See `docs/discovery_change_detection.md`.

## Dry-Run Versus Write

Dry-run is the default. It fetches public provider data, normalizes candidates, deduplicates against the queue and raw captures, prints what would be added, and writes no queue files.

Write mode requires `--write`. It may add new candidates only to:

```text
data/discovery/inbox/
```

The scanner never writes directly to:

```text
data/raw/job_posts/
data/raw/contracting_opportunities/
```

Human review remains mandatory before any discovery candidate is promoted into a raw opportunity capture.

`discovery shortlist` can help decide which inbox candidates to inspect first, but it does not change queue files or lifecycle states.

## Shared Duplicate Index

The batch uses one duplicate view across the full run. It includes:

- discovery candidates in every queue state
- raw-capture discovery candidate IDs
- normalized raw-capture source, lead, and canonical URLs
- provider/source name plus external ID
- normalized canonical URLs
- candidates accepted earlier in the same batch

In dry-run mode, a would-add candidate is observed in memory so later companies can detect high-confidence duplicates. In write mode, a candidate is observed only after the queue write succeeds. Failed writes are counted as `queue_failed` and do not poison the in-memory duplicate view.

Duplicate checks remain exact and conservative. This command does not add fuzzy title/company matching.

## Failure Isolation

Each selected source produces a typed company outcome:

- `success`
- `success_with_warnings`
- `policy_error`
- `provider_error`

Controlled policy/configuration and provider/network failures are recorded for the affected company, and the batch continues to later sources. Expected controlled errors are printed concisely without stack traces or response bodies.

Unexpected programming exceptions are not silently converted into normal provider errors.

## Exit Codes

The aggregate exit code is the highest severity observed:

- `0`: all selected sources completed without warnings
- `1`: all scans completed, but at least one source produced nonfatal warnings
- `2`: at least one selected source had a controlled policy/configuration failure, or no automation-ready sources were available
- `3`: at least one selected source had a controlled provider/network failure

When multiple severities occur, the highest value wins after all possible scans complete.

## Output

The per-company table includes:

```text
Company | Provider | Status | Fetched | Normalized | Would Add/Added | Known | Queue Failed | Warnings | Error
```

Aggregate totals include:

- selected companies
- attempted companies
- completed companies
- failed companies
- fetched postings
- normalized candidates
- would-add or added count
- already-known count
- queue-failed count
- warnings

`--show-all` prints concise rows only:

```text
ID | Disposition | Title | Location | Work Model | Employment | Canonical URL
```

Candidate disposition is provider-neutral:

- `would_add`: new candidate in dry-run mode
- `added`: candidate written to `data/discovery/inbox/`
- `already_known`: high-confidence duplicate already seen in queue, raw captures, or the current batch
- `queue_failed`: candidate could not be written and was not observed as added

Full job descriptions, JSON response bodies, credentials, and private paths are not printed.

## Safety Boundary

The batch orchestrator does not construct provider URLs. It uses the existing provider adapter factory so Lever, Ashby, Greenhouse, Workday, and SuccessFactors keep their own allowlists, redirect checks, final URL validation, timeouts, response-size limits, response parsing, and provider-specific normalization. Workday's exact public-search POST remains isolated inside its provider adapter and cannot be used for arbitrary requests or applications. SuccessFactors permits only fixed empty-query search GETs and validated public job-detail GETs on the two approved employer hosts; it never follows application or talent-community links.

The CLI does not opt into concurrency. The separate local Find Jobs preview may overlap a bounded number of independent company adapters, but it still finalizes duplicate ownership and results in this deterministic priority order. Neither path adds a retry loop, scheduling, browser automation, general-purpose crawling, application submission, resume upload, aggregator access, scoring change, automatic rejection, or automatic promotion.

Provider results also expose explicit complete/incomplete coverage for change detection. Result or page-cap truncation remains a successful bounded fetch with incomplete coverage, so it cannot imply that a posting closed.

The companion relevance triage command adds no provider access. It only reads ignored inbox JSON and optionally writes an ignored Markdown report under `reports/`, such as `reports/discovery_shortlist.md`.

## Manual Smoke Test

After tests pass:

```bash
python -m career_intel.cli discovery scan-all --max-results 5
python -m career_intel.cli discovery scan --company "Shield AI" --max-results 5
python -m career_intel.cli discovery scan --company "Reliable Robotics" --max-results 5
python -m career_intel.cli discovery scan --company "CesiumAstro" --max-results 5
python -m career_intel.cli discovery scan --company "Slingshot Aerospace" --max-results 5
python -m career_intel.cli discovery scan --company "Palantir" --max-results 5
python -m career_intel.cli discovery scan --company "LeoLabs" --max-results 5
python -m career_intel.cli discovery scan --company "Anduril" --max-results 5
python -m career_intel.cli discovery scan --company "Astranis" --max-results 5
python -m career_intel.cli discovery scan --company "BlackSky" --max-results 5
python -m career_intel.cli discovery scan --company "IonQ" --max-results 5
python -m career_intel.cli discovery scan --company "Leonardo DRS" --max-results 5
python -m career_intel.cli discovery scan --company "Terran Orbital" --max-results 5
python -m career_intel.cli discovery scan --company "Aerospace Corporation" --max-results 5
python -m career_intel.cli discovery scan --company "AeroVironment" --max-results 5
python -m career_intel.cli discovery scan --company "SES Space & Defense" --max-results 5
python -m career_intel.cli discovery scan --company "Thales Defense & Security" --max-results 5
```

Confirm:

- Aerospace Corporation is attempted through Workday
- Anduril is attempted through Greenhouse
- Astranis is attempted through Greenhouse
- BlackSky is attempted through Greenhouse
- CesiumAstro is attempted through Lever
- IonQ is attempted through Greenhouse
- Leonardo DRS is attempted through SuccessFactors
- LeoLabs is attempted through Greenhouse
- Reliable Robotics is attempted through Ashby
- SES Space & Defense is attempted through SuccessFactors
- Slingshot Aerospace is attempted through Ashby
- Terran Orbital is attempted through Greenhouse
- Thales Defense & Security is attempted through SuccessFactors
- AeroVironment is attempted through Workday
- Palantir is attempted through Lever
- Shield AI is attempted through Lever
- ordering is deterministic
- aggregate totals are printed
- no queue files are written without `--write`
- no API responses, fetched candidates, raw captures, reports, credentials, or private data are staged
