# Posted Compensation Normalization

## Purpose

Career Intel preserves public compensation exactly as supplied by an approved adapter or the no-network official-job intake. A separate read-only normalizer derives comparable annual and hourly values for review sorting. It does not replace the raw text, alter discovery relevance or final opportunity scoring, estimate unposted compensation, or predict total compensation.

The normalizer is used by Find Jobs previews and the saved Opportunities view. The default order remains fit/relevance first. Salary-first orders are explicit user choices.

## Derived Fields

For a usable public USD range, the presentation models expose:

- posted or unknown status
- source field: `compensation_text` or a compensation-context excerpt from `public_content`
- annual floor, midpoint, and ceiling
- hourly floor, midpoint, and ceiling
- bonus-language and equity-language indicators
- controlled ambiguity warnings

Unknown compensation remains `None` internally and **Unknown** in the UI. It is never converted to zero.

## Source Selection

An explicit non-placeholder `compensation_text` is checked first. If it has no usable numeric range, the normalizer may inspect bounded excerpts of `public_content` around strong pay terms such as salary, base pay, compensation range, hourly rate, per year, or per hour. It does not treat an arbitrary number elsewhere in a description as compensation.

The raw candidate fields remain unchanged. A source excerpt records where the derived values came from, but is not a new provider fact.

## Conservative Rules

Supported examples include public forms such as:

- `$191,000 - $253,000`
- `$191K–$253K base salary`
- `USD 180,000 to 240,000 per year`
- `$175.50 to $250 per hour`

Annual and hourly ranges remain separate. Hourly pay is never annualized. Daily, weekly, and monthly amounts are not normalized. Non-USD and ambiguous-currency ranges are not converted or compared.

When multiple annual or hourly ranges appear, the presentation layer exposes the full posted envelope and adds a warning. This is useful for multi-location postings, but the displayed ceiling is still upside—not a promise that the user qualifies for that geography or pay point. Reversed ranges are placed in ascending order and disclosed with a warning. Mixed annual and hourly text keeps both units and adds a warning.

Bonus and equity keywords produce presence indicators only. The system does not assign a value to bonus targets, stock, options, RSUs, benefits, sign-on incentives, or other compensation.

## Sorting

Find Jobs offers:

- fit, highest first — the unchanged default
- required-evidence review — explicit required statements with fewer items needing review, then annual ceiling
- annual ceiling, then required evidence — posted annual upside first, with evidence review used only for equal ceilings
- annual ceiling, highest first
- annual midpoint, highest first
- annual floor, highest first
- hourly ceiling, highest first

Opportunities offers the same annual and hourly salary-first choices in addition to its existing relevance and text orders. Salary sorts are deterministic, keep unknown values after posted values for that unit, and use existing fit/relevance plus stable company, title, and internal-ID tie-breakers.

The annual-ceiling-plus-evidence order remains lexicographic rather than blended: known annual ceiling, descending annual ceiling, known explicit required-statement analysis, fewer required statements needing review, more required statements with evidence found, then existing fit/relevance and stable identifiers. A requirement that is partial, current-verification-required, or missing configured evidence remains “needing review.” Qualification evidence never overrules a higher posted ceiling in this view; it breaks equal-ceiling ties only.

The separate required-evidence order reverses the review emphasis: known analysis with at least one explicit required statement, fewer required items needing review, more required items with evidence found, known annual ceiling, descending annual ceiling, then existing fit/relevance and stable identifiers. Analysis unavailable and no explicit required statements both remain unknown and sort after known required-statement analysis. They are not treated as zero gaps.

The lanes answer different questions:

- ceiling highlights disclosed upside
- midpoint provides a neutral center of the posted range
- floor emphasizes guaranteed-range strength
- hourly ceiling remains separate for consulting or contract work

No salary or evidence review order changes a candidate's fit score, review band, listing confidence, evidence state, queue status, feedback, weekly baseline, or final scored-report result.

## Safety Boundary

Normalization is local and makes no network request. It writes no candidate, queue, feedback, baseline, log, report, or configuration file. It uses only normalized public candidate fields already in memory. Tests use fake public-safe postings and do not contact live employers.
