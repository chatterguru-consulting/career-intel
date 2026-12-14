# Discovery Change Detection and Weekly Briefing

`discovery weekly` compares the current results from every automation-ready approved public source with ignored local per-source baselines. It reduces repeated review of unchanged postings, highlights meaningful public changes, and summarizes source health plus the human-review backlog.

This is a manually invoked workflow. It does not install or run cron, Windows Task Scheduler, GitHub Actions, a daemon, or any background service.

## Commands

Dry-run the weekly comparison:

```bash
python -m career_intel.cli discovery weekly --max-results 250
```

Show concise rows for all observations, including unchanged and indeterminate rows:

```bash
python -m career_intel.cli discovery weekly --max-results 250 --show-all
```

Write an ignored companion briefing without changing the queue or baseline:

```bash
python -m career_intel.cli discovery weekly --max-results 250 --output reports/discovery_weekly_briefing.md
```

Explicitly add new queue candidates and advance eligible source baselines:

```bash
python -m career_intel.cli discovery weekly --max-results 250 --write
```

`--max-results` is a per-company bound. A source that reaches a result or page cap is incomplete and cannot produce closure observations or advance its baseline.

## Source Selection and Order

The weekly command reuses the validated registry selection, provider factory, normalization, shared duplicate index, and failure isolation from `discovery scan-all`. It automatically includes future sources only after they become automation-ready and have an implemented provider.

Registry `priority` controls deterministic discovery order only: `critical`, `high`, `medium`, `watch`, then unknown values, with canonical company-name ordering inside each priority. It does not represent employer quality, opportunity fit, compensation, culture, or a recommendation ranking.

## Coverage Completeness

Lever, Ashby, Greenhouse, Workday, and SuccessFactors results explicitly report whether the current public source identity set is complete. The weekly workflow does not infer completeness from warning text.

Coverage is incomplete when, for example:

- `max-results` truncates the source
- Lever reaches its configured page cap
- a posting record cannot be interpreted safely
- the provider times out, rate-limits, fails, or returns malformed data

An incomplete or failed source preserves its last successful baseline. Previously seen identities that are not visible in an incomplete result are `indeterminate`, never `possibly_closed`.

## Change Classifications

- `new`: the stable provider/source/job identity is absent from the saved complete baseline
- `updated`: the stable identity remains, but its normalized public fingerprint changed
- `unchanged`: the stable identity and public fingerprint are unchanged
- `possibly_closed`: a previously present identity is absent from a later successful complete scan of the same source
- `possible_repost`: a new identity uniquely matches a previously missing posting by normalized canonical URL or by exact title, company, and location
- `indeterminate`: absence cannot be interpreted because the source failed or coverage is incomplete

`possibly_closed` and `possible_repost` are conservative observations for human review. They do not mark a queue candidate stale, merge records, or change a lifecycle state.

Fingerprints use normalized public posting fields such as title, company, location, work model, compensation, clearance, opportunity type, canonical URL, public description, and nonvolatile provider metadata. They exclude retrieval/generated timestamps, source-update timestamps, queue lifecycle fields, feedback, conflict review, and human annotations.

## Baseline Bootstrap

Without a saved baseline:

- the command states that comparison history is not established
- current identities are initial `new` observations for queue purposes
- no closure or repost inference is made
- a dry run creates no queue or state directories
- only `--write` plus successful complete coverage establishes that source baseline

Later write runs advance each source independently. A complete successful source can advance even when another provider fails; the failed source baseline remains unchanged.

## Local State

Real runtime state is ignored under:

```text
data/discovery/cache/
data/discovery/logs/
```

Snapshots and run records are versioned, validated, size-bounded JSON written with a temporary file and atomic replacement. Snapshot filenames derive from a safe provider/source key. Snapshots retain only compact public identity metadata, fingerprints, provenance, first/last-seen timestamps, presence, and the last classification. New run records also retain concise public observation fields for the local read-only dashboard; older run records remain valid without observation rows. They do not store full job descriptions, credentials, cookies, resumes, private notes, feedback notes, or recruiter correspondence.

Malformed, oversized, mismatched, or unsupported snapshot state stops that source cleanly before provider access while healthy sources continue. A saved snapshot always represents successful complete source coverage.

## Queue Boundary

Dry runs do not create or modify queue files or baselines. In write mode, new candidates still use the existing exact duplicate index and `DiscoveryQueue.add_candidate()` path. The command never overwrites an existing candidate, including accepted, rejected, deferred, duplicate, or stale records.

Human notes, conflict review, feedback sidecars, lifecycle status, and decisions remain untouched. A failed queue write is reported as failed and is not counted as added.

The command never writes directly to `data/raw/job_posts/` or `data/raw/contracting_opportunities/`.

## Briefing

Terminal output and the optional ignored Markdown briefing include:

- run mode and baseline policy
- selected, completed, complete, incomplete, and failed source counts
- per-source provider health and coverage
- all six change counts
- queue additions, already-known candidates, and failed writes
- backlog counts for every lifecycle status
- concise public-safe rows for new, updated, possibly closed, and possible repost observations
- warnings requiring human attention

Terminal output is summary-only by default. `--show-all` displays concise rows for every classification. The optional Markdown briefing includes actionable new, updated, possibly closed, and possible repost rows by default, and includes unchanged plus indeterminate rows when `--show-all` is also set. Full descriptions and provider response bodies are never printed.

The briefing is a discovery companion. It does not replace or modify `reports/weekly_report.md`, final opportunity scoring, shortlist relevance, feedback, or calibration.

## Manual Validation

Run tests and registry checks before a live dry run:

```bash
python -m pytest --basetemp .pytest_tmp
git diff --check
python -m career_intel.cli sources validate
python -m career_intel.cli sources coverage
python -m career_intel.cli discovery weekly --max-results 5
```

The final command may contact only approved public providers. At the small cap, sources with more than five postings will report incomplete coverage. Do not add `--write` during validation, and do not commit live output.

## Safety Boundary

There is no scheduling, notification, application submission, resume upload, recruiter contact, private-source intake, browser automation, HTML scraping, credential use, LLM, embedding, score change, new provider, or new company approval in this workflow.

Keep all real snapshots, run logs, candidates, queue files, fetched postings, briefings, reports, feedback, private notes, resumes, and exports local and uncommitted.
