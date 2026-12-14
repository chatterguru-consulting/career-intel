# Discovery Review Queue

The discovery review queue is the local human-review boundary for public-source opportunity discovery. The queue itself does not fetch websites, scrape pages, call ATS APIs, schedule jobs, access Gmail, or automate applications.

Approved adapters create `DiscoveryCandidate` records and may add them to the queue only when explicitly requested. They should not write directly to `data/raw/job_posts/` or `data/raw/contracting_opportunities/`.

## Architecture

```text
approved adapter or manual fake import
    -> DiscoveryCandidate JSON
    -> ignored data/discovery/inbox/
    -> optional discovery relevance shortlist
    -> optional local feedback sidecar
    -> human review
    -> accept, reject, defer, duplicate, or requeue
    -> accepted candidate renders to existing Markdown capture
    -> existing parser, validator, scorer, resume positioning, and report
```

Real discovery state remains local and ignored under:

- `data/discovery/inbox/`
- `data/discovery/accepted/`
- `data/discovery/rejected/`
- `data/discovery/deferred/`
- `data/discovery/duplicates/`
- `data/discovery/stale/`
- `data/discovery/feedback/`
- `data/discovery/cache/` for versioned complete per-source comparison baselines
- `data/discovery/logs/` for versioned write-run summaries

Committed fake examples live under `examples/public_safe_discovery_candidates/`.

## Candidate Schema

`DiscoveryCandidate` is a JSON-serialized dataclass with these groups of fields:

- Identity: `schema_version`, `candidate_id`, `source_external_id`
- Source and provenance: `source_name`, `source_type`, `lead_source_name`, `lead_source_url`, `canonical_source_name`, `canonical_source_url`, `adapter_name`, `adapter_version`, `discovered_at`, `source_updated_at`, `retrieved_at`, `source_policy`
- Opportunity metadata: `title`, `company`, `customer`, `prime`, `location`, `work_model`, `compensation_text`, `clearance_text`, `opportunity_type`, `short_excerpt`, `public_content`, `public_content_available`
- Human review: `conflict_review_status`, `human_notes`, `employer_quality_review`, `employer_review_source`
- Lifecycle: `discovery_status`, `status_reason`, `duplicate_of`, `created_at`, `updated_at`

Unknown optional JSON fields are preserved for forward compatibility. Candidate files are UTF-8 JSON with deterministic field ordering and readable indentation.

Candidate IDs are restricted to a conservative filename-safe shape: letters, numbers, dots, underscores, and hyphens, up to 96 characters. Generated IDs use the deterministic `cand-<hex>` form. Unsafe IDs with path separators, `..`, absolute paths, drive paths, control characters, or leading/trailing whitespace are rejected before queue paths are read or written.

## Lifecycle States

Supported `discovery_status` values are:

- `new`
- `needs_review`
- `accepted`
- `rejected`
- `deferred`
- `duplicate`
- `stale`

The file lives in the directory corresponding to its status. `new` and `needs_review` both live in `data/discovery/inbox/`; the serialized status is the source of truth inside that inbox.

Manual imports and future adapter inserts must enter the queue as `new` or `needs_review`. Terminal states such as `accepted`, `rejected`, `duplicate`, and `stale` cannot be forged through normal import. State restoration, if ever needed, should be a separate explicit maintenance workflow.

Allowed transitions are intentionally narrow:

- `new` / `needs_review` -> `accepted`, `rejected`, `deferred`, `duplicate`
- `deferred` -> `needs_review`, `accepted`, `rejected`, `duplicate`
- `rejected` -> `needs_review`
- `duplicate` -> `needs_review`
- `stale` -> `needs_review`, `rejected`
- `accepted` is normally terminal

## Validation

Candidate validation checks:

- required schema version, candidate ID, title, source name, and discovery status
- supported status, source type, and source policy values
- ISO date/timestamp syntax
- basic `http://` or `https://` URL syntax
- duplicate candidates have `duplicate_of` and do not point to themselves
- accepted candidates satisfy promotion requirements
- physical queue directory and serialized lifecycle state agree

Warnings are used for recommended but nonblocking fields such as missing identity, source URL, location, work model, opportunity type, or conflict-review status. Compensation and clearance are not required.

## Promotion Requirements

Accepting a candidate is strict. The queue requires:

- confirmed opportunity type
- company, customer, or prime identity
- location, or the explicit value `Unknown`
- work model, or the explicit value `Unknown`
- conflict review set to `clear`, `no conflict`, or `not applicable`

`needs review` and `possible conflict` block promotion. The system does not automatically clear conflicts.

Accepted candidates are rendered into parser-compatible Markdown with fields such as `Title`, `Company`, `Customer`, `Prime`, `Location`, `Remote`, `Salary`, `Clearance`, `Opportunity Type`, `Source URL`, `Conflict Review`, `Human Fit Notes`, and provenance fields. The rendered Markdown is parsed and validated with the existing manual-pilot validator before the candidate is moved to `accepted`.

Career opportunity types route to:

```text
data/raw/job_posts/
```

ChatterGuru business-development and contracting types route to:

```text
data/raw/contracting_opportunities/
```

Unknown or ambiguous opportunity types block promotion.

## Duplicate Hints

Duplicate detection is conservative and advisory only. It checks:

1. same source name plus same external ID
2. same normalized canonical source URL
3. same normalized company, title, and location

Candidates are never automatically merged or deleted. `duplicate` is an explicit human action and preserves the target candidate ID in `duplicate_of`.

Exact high-confidence duplicates block promotion before Markdown is written:

- same discovery candidate ID already in a raw capture is treated as idempotent/already promoted
- same source name plus source external ID blocks promotion
- same normalized canonical URL blocks promotion
- same company, title, and location remains a review hint

## CLI

From the repository root:

```bash
python -m career_intel.cli discovery import examples/public_safe_discovery_candidates/fake_w2_radar_candidate.json
python -m career_intel.cli discovery scan --company "Shield AI"
python -m career_intel.cli discovery scan --company "Shield AI" --write
python -m career_intel.cli discovery scan --company "Reliable Robotics"
python -m career_intel.cli discovery scan --company "Reliable Robotics" --write
python -m career_intel.cli discovery scan --company "CesiumAstro"
python -m career_intel.cli discovery scan --company "Slingshot Aerospace"
python -m career_intel.cli discovery scan --company "Palantir"
python -m career_intel.cli discovery scan --company "LeoLabs"
python -m career_intel.cli discovery scan-all
python -m career_intel.cli discovery scan-all --write
python -m career_intel.cli discovery weekly --max-results 250
python -m career_intel.cli discovery weekly --max-results 250 --show-all
python -m career_intel.cli discovery weekly --max-results 250 --output reports/discovery_weekly_briefing.md
python -m career_intel.cli discovery weekly --max-results 250 --write
python -m career_intel.cli discovery shortlist
python -m career_intel.cli discovery shortlist --limit 20
python -m career_intel.cli discovery shortlist --show-low-priority
python -m career_intel.cli discovery shortlist --output reports/discovery_shortlist.md
python -m career_intel.cli discovery feedback sample
python -m career_intel.cli discovery feedback sample --limit 40
python -m career_intel.cli discovery feedback sample --band strong_match --band possible_match
python -m career_intel.cli discovery feedback sample --output reports/discovery_feedback_sample.md
python -m career_intel.cli discovery feedback progress
python -m career_intel.cli discovery feedback set <candidate-id> --judgment good_match --lane personal_career --reason strong_domain_fit
python -m career_intel.cli discovery feedback show <candidate-id>
python -m career_intel.cli discovery feedback list
python -m career_intel.cli discovery feedback validate
python -m career_intel.cli discovery calibrate
python -m career_intel.cli discovery calibrate --output reports/discovery_calibration.md
python -m career_intel.cli discovery list
python -m career_intel.cli discovery show <candidate-id>
python -m career_intel.cli discovery validate
python -m career_intel.cli discovery accept <candidate-id>
python -m career_intel.cli discovery reject <candidate-id> --reason "Not relevant"
python -m career_intel.cli discovery defer <candidate-id> --reason "Review next week"
python -m career_intel.cli discovery duplicate <candidate-id> --of <other-candidate-id>
python -m career_intel.cli discovery requeue <candidate-id>
```

Use `--root` after `discovery` when operating on a temporary or alternate checkout:

```bash
python -m career_intel.cli discovery --root C:/path/to/repo list
```

The original weekly report CLI remains unchanged:

```bash
python -m career_intel.cli --week current
```

## Relevance Shortlist

`discovery shortlist` is a read-only triage aid for the ignored inbox. It reads only `data/discovery/inbox/`, assigns review bands such as `strong_match`, `possible_match`, `stretch_match`, `low_priority`, and `insufficient_data`, then prints a ranked table with candidate IDs and concise reasons.

The shortlist is not the final opportunity score. It does not accept, reject, defer, duplicate, promote, mutate queue JSON, fetch provider data, tailor resumes, or apply to roles. Optional report output is limited to ignored Markdown files under `reports/`; queue and config paths are rejected. Low-priority candidates remain in the queue until a human takes an explicit lifecycle action. See `docs/discovery_relevance_triage.md`.

## Feedback and Calibration

`discovery feedback` records local human feedback about whether shortlist triage was useful. Feedback is stored in one ignored JSON sidecar per candidate under `data/discovery/feedback/`; it is not written into the candidate JSON and does not change `discovery_status`.

`discovery feedback sample` creates a deterministic read-only worklist for collecting feedback labels. It reads the ignored inbox and feedback sidecars, excludes already reviewed candidates by default, can include reviewed candidates with `--include-reviewed`, supports repeated `--band` filters, and can write an ignored Markdown worklist under `reports/`. It balances the default sample across populated review bands and companies where practical.

`discovery feedback progress` reports reviewed, pending, and total counts overall, by current review band, and by company. Malformed or orphan feedback sidecars are shown as warnings and are not deleted or rewritten.

Supported judgments are `good_match`, `maybe`, and `not_relevant`. Supported lanes are `personal_career`, `chatterguru`, and `both`. Controlled reason tags keep feedback analyzable without turning private notes into committed config.

`discovery calibrate` recomputes current discovery relevance for candidates with valid feedback and reports discovery-triage metrics such as false positives, false negatives, precision, recall, common reason tags, and concise disagreement rows. `maybe` feedback is excluded from binary precision/recall. Calibration is not final career scoring accuracy and does not modify queue files.

See `docs/discovery_feedback_calibration.md`.

## Change Detection and Weekly Briefing

`discovery weekly` runs the same approved public-source providers as `scan-all`, then compares each result with an ignored local baseline. Dry runs do not modify the queue or baseline. An explicit write can add new candidates through the normal duplicate-safe inbox path and independently advance only sources that completed with explicit full coverage.

`updated`, `possibly_closed`, and `possible_repost` are observations only. They never overwrite a queue candidate or change accepted, rejected, deferred, duplicate, stale, conflict-review, note, or feedback state. Failed and incomplete scans preserve the last complete baseline and use `indeterminate` rather than inferring closure. See `docs/discovery_change_detection.md`.

## Privacy and IP Boundary

Do not put real queue state in Git. The full `data/discovery/` tree remains ignored.

Do not ingest proprietary employer documents, CUI, ITAR/EAR-controlled material, classified information, internal screenshots, employer-private analysis, non-public customer data, private recruiter messages, private LinkedIn messages, or personal contact exports.

The current live adapter surface is limited to the approved bounded paths documented in `docs/lever_discovery_adapter.md`, `docs/ashby_discovery_adapter.md`, `docs/greenhouse_discovery_adapter.md`, `docs/workday_discovery_adapter.md`, and `docs/successfactors_discovery_adapter.md`. Lever, Ashby, Greenhouse, and SuccessFactors are GET only; Workday isolates one exact public-search POST per verified tenant/site. The batch command is documented in `docs/multi_company_discovery.md`, and read-only inbox triage is documented in `docs/discovery_relevance_triage.md`. Discovery is dry-run by default, writes only to the ignored discovery inbox when `--write` is explicit, and preserves this human-review gate.

There is no general-purpose crawling, scheduling, credentials, Gmail integration, aggregator access, resume submission, or application automation. The SuccessFactors adapter parses only server-rendered public search and job pages on three reviewed employer-owned hosts.

## Current Limitations

- The only live discovery adapters are the approved Lever, Ashby, Greenhouse, Workday, and SuccessFactors public paths for automation-ready entries in `config/company_career_sources.yaml`.
- Duplicate detection is exact/conservative, not fuzzy matching.
- Promotion is intentionally strict around conflict review and opportunity type.
- Generated reports, raw opportunity captures, and discovery state remain ignored local outputs.
