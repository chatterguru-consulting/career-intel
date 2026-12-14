# Manual Opportunity Pilot Workflow

This workflow is for the first real-world calibration pass using 5-10 human-saved public opportunities.

## Purpose

The pilot is not automated discovery. Do not scrape websites, fetch source URLs, automate applications, or tune weights just to make tests look good.

The loop is:

1. Find a public opportunity manually.
2. Save one ignored local markdown capture under `data/raw/job_posts/` or `data/raw/contracting_opportunities/`.
3. Validate the capture metadata.
4. Generate the report.
5. Compare machine recommendations with human judgment.
6. Record calibration observations for future scoring or discovery work.

## Local Capture Paths

Real opportunity captures are ignored by Git:

- `data/raw/job_posts/*.md`
- `data/raw/contracting_opportunities/*.md`

Use `templates/manual_opportunity_capture.md` as the starting format. Tests and examples must use fake public-safe content only.

## Recommended Fields

Core fields:

- `Title`
- `Company` or `Customer`
- `Location`
- `Remote`
- `Salary`, `Compensation`, `Estimated Value`, or `Hourly Rate`
- `Clearance`
- `Opportunity Type` or `Vehicle`

Pilot review fields:

- `Source URL`
- `Saved Date`
- `Posted Date`
- `Deadline`
- `Contact`
- `Conflict Review`
- `Human Decision`
- `Human Fit Notes`
- `Employer Quality Review`
- `Employer Review Source`

`Employer Quality Review` is manual and human-saved only in this PR. Do not scrape Glassdoor or other sites, and do not add an automatic employer-culture score yet.

Validation checks structured metadata without network access:

- `Source URL` must use basic `http://` or `https://` syntax.
- `Saved Date`, `Posted Date`, and `Deadline` should use `YYYY-MM-DD`.
- Expired deadlines are surfaced for human review.
- Missing or unresolved `Conflict Review` is surfaced prominently.
- Missing human decisions are tracked as `not reviewed` so the pilot can compare machine and human judgment later.

## Validate and Run

From the repository root:

```powershell
python -m career_intel.cli --week current --validate-captures
```

This validates local markdown metadata, prints public-safe per-file results and totals, and exits without generating a report. It returns nonzero only when validation errors are present.

To validate and then generate the report:

```powershell
python -m career_intel.cli --week current --validate-and-report
```

The report is written to `reports/weekly_report.md`, which remains ignored.

## Calibration Notes

After reviewing the report, record observations outside committed raw captures unless they are intentionally public-safe. Useful calibration questions:

- Did the top-ranked roles match human judgment?
- Did compensation need a no-brainer adjustment?
- Did commute/lifestyle fit reflect reality?
- Did a W-2 opportunity stay in the career section?
- Did ChatterGuru business leads stay separate?
- Did manual employer-quality notes change the human decision?
- Where did machine action and human decision mismatch?
- Which captures had validation errors, expired deadlines, or unresolved conflict review?

Keep private notes, recruiter correspondence, and sensitive personal context out of committed files.
