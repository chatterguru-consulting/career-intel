# Discovery Feedback and Calibration

Discovery feedback records whether a human reviewer found a discovery shortlist recommendation useful. It is a local calibration aid for the discovery triage layer, not a final opportunity score and not a queue lifecycle decision.

## Purpose

Use feedback after reviewing shortlist rows:

```bash
python -m career_intel.cli discovery shortlist
python -m career_intel.cli discovery feedback sample
python -m career_intel.cli discovery feedback set <candidate-id> --judgment good_match --lane personal_career --reason strong_domain_fit
python -m career_intel.cli discovery feedback progress
python -m career_intel.cli discovery calibrate
```

The feedback answers:

- Was this discovery triage recommendation useful?
- Was the opportunity lane personal career, ChatterGuru, or both?
- Why did the human reviewer agree or disagree?

It does not accept, reject, defer, duplicate, promote, tailor, apply, change final scoring weights, call providers, fetch websites, or mutate queue candidate JSON.

## Storage Boundary

Feedback sidecars are ignored local JSON files under:

```text
data/discovery/feedback/
```

One sidecar is stored per candidate ID:

```text
data/discovery/feedback/<candidate-id>.json
```

The full `data/discovery/` tree is ignored by Git. Do not commit real feedback records, real inbox candidates, fetched postings, private notes, generated reports, or local calibration exports.

## Feedback Schema

Each sidecar uses a versioned schema:

- `schema_version`
- `candidate_id`
- `judgment`
- `opportunity_lane`
- `reason_tags`
- `notes`
- `predicted_band_at_review`
- `relevance_score_at_review`
- `created_at`
- `updated_at`

Unknown optional fields are preserved where practical for future compatibility.

Controlled `judgment` values:

- `good_match`
- `maybe`
- `not_relevant`

Controlled `opportunity_lane` values:

- `personal_career`
- `chatterguru`
- `both`

Controlled `reason_tags` include:

- `wrong_location`
- `wrong_seniority`
- `wrong_discipline`
- `incidental_keyword_match`
- `compensation_too_low`
- `clearance_mismatch`
- `strong_domain_fit`
- `strong_transferable_fit`
- `technical_leadership`
- `remote_or_dmv`
- `strategic_chatterguru_fit`
- `other`

Unknown controlled values are rejected with a controlled CLI error.

## Commands

Build a deterministic review sample:

```bash
python -m career_intel.cli discovery feedback sample
python -m career_intel.cli discovery feedback sample --limit 40
python -m career_intel.cli discovery feedback sample --band strong_match --band possible_match
python -m career_intel.cli discovery feedback sample --include-reviewed
python -m career_intel.cli discovery feedback sample --output reports/discovery_feedback_sample.md
```

The sample is read-only. It reads the ignored inbox and feedback sidecars, excludes candidates with valid feedback by default, balances rows across populated review bands and companies where practical, and writes a Markdown worklist only when `--output` points under ignored `reports/`.

Create or update feedback:

```bash
python -m career_intel.cli discovery feedback set <candidate-id> --judgment good_match --lane personal_career --reason strong_domain_fit --reason technical_leadership
```

Add an optional private local note:

```bash
python -m career_intel.cli discovery feedback set <candidate-id> --judgment maybe --lane both --reason other --notes "Review after compensation is clearer."
```

Show one feedback record:

```bash
python -m career_intel.cli discovery feedback show <candidate-id>
```

List feedback records:

```bash
python -m career_intel.cli discovery feedback list
```

Validate feedback sidecars:

```bash
python -m career_intel.cli discovery feedback validate
```

Report labeling progress:

```bash
python -m career_intel.cli discovery feedback progress
```

Progress reports reviewed, pending, and total counts overall, by current review band, and by company. Malformed or orphan feedback sidecars are surfaced as warnings and are not deleted or rewritten.

Run calibration:

```bash
python -m career_intel.cli discovery calibrate
python -m career_intel.cli discovery calibrate --output reports/discovery_calibration.md
```

Calibration report output must be an ignored Markdown file under `reports/`.

## Sampling Strategy

`discovery feedback sample` is deterministic and does not use random sampling:

1. Recompute current discovery relevance for ignored inbox candidates.
2. Exclude candidates with valid feedback unless `--include-reviewed` is set.
3. Apply repeated `--band` filters when supplied.
4. Partition candidates by populated review band.
5. Within each band, distribute candidates across companies where practical.
6. Round-robin across populated bands until the limit is reached.
7. Use candidate ID as the final stable tie-breaker.

This keeps the worklist representative enough for calibration without tuning relevance rules or changing queue state.

## Validation

Feedback validation checks:

- schema version
- filename-safe candidate ID
- physical filename matching `candidate_id`
- controlled judgment, lane, and reason-tag values
- numeric relevance snapshot
- ISO timestamps
- orphan feedback records
- malformed sidecar JSON

Orphan feedback is reported as a warning, not deleted. This protects local review history if a candidate was moved, restored, or cleaned up manually.

## Calibration Metrics

`discovery calibrate` recomputes current deterministic discovery relevance for every valid feedback record with a matching candidate.

It compares:

- human positive: `good_match`
- human negative: `not_relevant`
- excluded: `maybe`
- algorithm attention-positive: `strong_match`, `possible_match`, `stretch_match`
- algorithm attention-negative: `low_priority`, `insufficient_data`

The output reports:

- total feedback records
- evaluated records
- orphan feedback records skipped
- counts by judgment, lane, and current band
- agreement and disagreement counts
- false positives
- false negatives
- maybe-excluded count
- precision and recall with zero-denominator handling
- common reason tags
- concise disagreement rows

These are discovery-triage metrics only. They are not final career scoring accuracy, employer rankings, compensation decisions, or application recommendations.

## Privacy and IP Boundary

Feedback may contain private reviewer notes, so keep it local. Do not include proprietary employer information, CUI, ITAR/EAR-controlled details, classified information, non-public customer information, private recruiter messages, private LinkedIn content, current-employer analysis, or stale AI-generated resume claims.

Use fake public-safe feedback in tests only.
