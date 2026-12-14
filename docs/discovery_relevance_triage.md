# Discovery Relevance Triage

Discovery relevance triage turns the ignored local discovery inbox into a ranked human-review surface:

```bash
python -m career_intel.cli discovery shortlist
```

This command is useful after broad company-board retrieval:

```bash
python -m career_intel.cli discovery scan-all --write
python -m career_intel.cli discovery shortlist
```

It reads `data/discovery/inbox/`, ranks candidates by lightweight relevance, prints a concise table, and can optionally write an ignored Markdown companion report. It does not fetch websites, call provider APIs, modify queue JSON, move lifecycle states, accept, reject, defer, duplicate, promote, tailor resumes, upload resumes, or apply to jobs.

Human feedback on shortlist usefulness can be recorded separately with `discovery feedback` and summarized with `discovery calibrate`. Feedback sidecars remain ignored under `data/discovery/feedback/` and do not change shortlist behavior, queue lifecycle state, or final scoring weights.

## Boundary

Discovery relevance answers:

> Should this candidate receive attention in the human-review queue?

It is not the existing final opportunity score. Accepted candidates still flow through the normal Markdown capture, validation, final scoring, commute/lifestyle analysis, target-company logic, resume positioning, and weekly report.

The editable public-safe configuration lives at:

```text
config/discovery_relevance.yaml
```

Private rationale, recruiter notes, home-address detail, or current-employer proprietary information must not be added to that config.

## Review Bands

The triage engine uses explainable review bands:

- `strong_match`: likely high-priority review based on strong domain, seniority, and/or location signals.
- `possible_match`: worth review, but with weaker or incomplete signals.
- `stretch_match`: keep visible for exceptional senior, technical, or strategic opportunities despite friction such as distance.
- `low_priority`: likely low-value for this review queue, usually due to unrelated role family, foreign onsite general business development, recruiter/HR/finance/legal, or weak technical evidence.
- `insufficient_data`: too little normalized candidate data for confident triage.

Default output displays strong, possible, stretch, and insufficient-data rows, subject to the configured/default limit. Low-priority rows are summarized by count unless `--show-low-priority` is supplied.

## Signals

Positive signals include radar, RF, EW, SATCOM, SDA, DSP, sensors, tracking, modeling and simulation, systems engineering, MBSE, autonomy, UAS, C2, phased arrays, missile defense, technical software tied to those domains, Chief Engineer roles, and senior technical leadership.

Location and work-model handling reuses the public-safe career preference tiers where practical:

- Rockville and Germantown are strongest local signals.
- Nearby Montgomery County and reasonable DMV hybrid roles receive positive review priority.
- Strong remote roles receive positive review priority.
- Distant non-remote roles are not hidden when the technical/leadership signal is exceptional; they usually become stretch matches.
- Foreign onsite or foreign hybrid nontechnical roles are normally low priority.

The command only treats explicit normalized work-model/location fields as remote-work evidence. Text such as `remote sensing` does not imply remote work.

Business-development, capture, product, and applications roles are handled with nuance:

- technical applications engineer roles are not treated as generic sales when technical domain evidence is present;
- U.S. or remote defense-technology BD/capture roles with radar/RF/systems relevance may remain possible or stretch;
- foreign general-sales or weakly technical BD roles rank low.

Missing compensation or clearance information does not automatically disqualify a candidate. Strong public compensation or clearance alignment can add a small positive signal.

## Commands

Default shortlist:

```bash
python -m career_intel.cli discovery shortlist
```

Limit displayed rows:

```bash
python -m career_intel.cli discovery shortlist --limit 20
```

Include low-priority rows:

```bash
python -m career_intel.cli discovery shortlist --show-low-priority
```

Write an ignored Markdown report:

```bash
python -m career_intel.cli discovery shortlist --output reports/discovery_shortlist.md
```

The output path must resolve to a `.md` file under the repository's ignored `reports/` directory. The command rejects paths outside `reports/`, non-Markdown extensions, and attempts to overwrite queue, config, source, or private paths. The report includes a generated timestamp, counts by review band, ranked rows, concise reasons, low-priority summary, and review commands.

## Output

The CLI prints:

```text
Discovery Shortlist
Inbox candidates: 42
Strong matches: 4
Possible matches: 7
Stretch matches: 5
Low priority: 24
Insufficient data: 2

Rank | Band | Relevance | Candidate ID | Company | Title | Location | Work Model | Why | Source URL
```

The `Why` column is derived from structured signals, for example:

- `radar + principal seniority + Rockville/Germantown area`
- `rf/ew + remote work + target-company source`
- `chief/technical leadership; distant onsite: California`
- `foreign onsite: Finland; generic business-development/sales signal`

Full job descriptions and local private paths are not printed by default.

## Human Review

Use the candidate ID from the shortlist:

```bash
python -m career_intel.cli discovery show <candidate-id>
python -m career_intel.cli discovery feedback set <candidate-id> --judgment good_match --lane personal_career --reason strong_domain_fit
python -m career_intel.cli discovery accept <candidate-id>
python -m career_intel.cli discovery defer <candidate-id> --reason "Review next week"
```

Acceptance still requires the queue's normal promotion checks: confirmed type, identity, location/work model, and safe conflict review.

To inspect or calibrate the feedback loop:

```bash
python -m career_intel.cli discovery feedback list
python -m career_intel.cli discovery feedback validate
python -m career_intel.cli discovery calibrate
python -m career_intel.cli discovery calibrate --output reports/discovery_calibration.md
```

Calibration compares human `good_match` / `not_relevant` judgments against the current deterministic review band. It labels false positives and false negatives for discovery triage only; it is not final opportunity scoring accuracy. See `docs/discovery_feedback_calibration.md`.

## Limitations

- The model is transparent keyword/field triage, not semantic final scoring.
- It uses public-safe normalized candidate fields and committed config only.
- It does not add fuzzy duplicate matching, source adapters, scheduling, notifications, application tracking, or scoring-weight changes.
- It does not decide whether a role is a no-brainer career move; final scoring and human judgment still handle that.
