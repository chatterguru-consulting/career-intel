# Local Pursuit Tracker

## Purpose

The Pursuits page closes the gap between accepting an opportunity and acting on it. It tracks a deliberately small local pipeline from preparation through application, screening, interviews, offer, and final outcome.

Tracking is not application automation. It never contacts an employer, opens a browser, sends email, creates a calendar event, submits a form, or makes a provider request.

## Eligibility

Only a discovery candidate already in the `accepted` state can start a pursuit. The create action rechecks that accepted state at submission time and requires a separate confirmation checkbox and button.

The accepted candidate supplies only:

- stable candidate ID
- title
- company
- normalized canonical public source URL

Full job descriptions, résumé content, private notes, contacts, and human-review text are not copied into pursuit state.

## Local Record

Real records stay ignored under:

```text
data/pursuits/records/<candidate_id>.json
```

Schema version 1 contains exactly:

- `schema_version`
- `candidate_id`
- `title`
- `company`
- `canonical_source_url`
- `stage`
- `outcome`
- `next_action`
- `next_action_due`
- `stage_changed_at`
- `created_at`
- `updated_at`

The candidate ID is both the record identity and filename. A normalized canonical URL may belong to only one pursuit.

## Lifecycle

Supported stages are:

1. `preparing`
2. `applied`
3. `screening`
4. `interviewing`
5. `offer`
6. `closed`

A new pursuit starts at `preparing`. Active stages require a blank outcome. Closing requires one of:

- `accepted`
- `rejected`
- `withdrawn`
- `declined`
- `role_closed`
- `other`

Closed pursuits are read-only. Reopening and deletion are intentionally outside this increment.

## Updates And Ordering

An update may change stage, next action, and optional ISO `YYYY-MM-DD` due date together. Every update requires explicit confirmation and the exact `updated_at` revision loaded by the page. A stale page cannot overwrite a newer local change.

Active pursuits are ordered by:

1. overdue due dates
2. upcoming due dates
3. no due date
4. company, title, and candidate ID as deterministic tie-breakers

The page supports active, all, and exact-stage filters. Closed records remain available through the Closed or All filter but have no update form.

## Storage Safeguards

The store:

- validates the exact schema and every field type
- rejects unsafe or Windows-reserved filenames
- rejects invalid stages, outcomes, dates, timestamps, and public URLs
- rejects duplicate candidate IDs and normalized canonical URLs
- rejects oversized, non-JSON, unsupported-schema, symlinked, and non-regular files
- rejects symlinked directory components
- writes a same-directory temporary file, flushes it, and atomically replaces the target
- preserves the previous valid record when replacement fails
- isolates malformed individual records as page warnings instead of hiding valid pursuits
- blocks mutations while invalid pursuit files remain unresolved

No real pursuit record belongs in Git. Automated tests use only fake public-safe candidates in temporary directories.

## Explicitly Not Included

- application submission
- email, calendar, notifications, reminders, or browser automation
- recruiter or contact management
- attachments or private notes
- résumé generation or tailoring
- Overview metrics
- pursuit deletion or reopening
- provider requests or new source adapters
- scoring, relevance, or listing-confidence changes

## Validation

Run:

```bash
python -m pytest tests/test_pursuits.py tests/test_pursuits_ui.py --basetemp=.pytest_tmp
python -m pytest --basetemp=.pytest_tmp
python -m ruff check src/career_intel/pursuits.py src/career_intel/ui/pursuits.py tests/test_pursuits.py tests/test_pursuits_ui.py
python -m black --check src/career_intel/pursuits.py src/career_intel/ui/pursuits.py tests/test_pursuits.py tests/test_pursuits_ui.py
python -m compileall -q src tests
git diff --check
git check-ignore -v data/pursuits/records/example.json
```
