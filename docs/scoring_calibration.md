# Scoring Calibration Notes

This document records first-pilot scoring correctness fixes. These changes are not broad weight tuning and are not intended to force a specific ranking of the five real pilot opportunities. They correct objectively misleading signals before automated discovery increases opportunity volume.

## Public-Safe Scope

- Use fake public-safe regression fixtures.
- Do not commit real pilot captures.
- Do not use private recruiter notes, current-employer material, CUI, ITAR/EAR-controlled details, classified information, or non-public customer content.
- Do not add live discovery, HTTP requests, scraping, source adapters, scheduling, or application automation.

## Clearance Negation

Clearance scoring now evaluates explicit negative signals before positive clearance keywords. Phrases such as `no security clearance required`, `clearance not required`, and `no security clearance stated` no longer create strong clearance leverage merely because they contain the word `clearance`.

ITAR/export-control eligibility is treated separately from a security clearance. ITAR eligibility alone is not a Secret, Top Secret, or TS/SCI requirement.

## Structured Target-Company Matching

Target-company matching now uses structured identity fields:

- `Company`
- `Customer`
- `Prime`
- `Customer/Prime`

The matcher does not scan arbitrary title/body text for target-company names. This prevents false positives such as `Chief Engineer, Intel Systems` matching Intel Corporation, or Microsoft Office requirements matching Microsoft as the employer.

Alias handling remains supported for structured identity fields.

## Compensation Range Handling

Compensation scoring now considers:

- range floor
- range midpoint
- range ceiling
- broad-range uncertainty

The ceiling is treated as upside, not guaranteed compensation. A broad range such as `$150,000 - $300,000` should not score the same as a high-floor range such as `$254,000 - $336,000`.

Unknown compensation remains neutral rather than zero.

## Strategic Score Breadth

Strategic career value now scores breadth across independent categories rather than raw keyword count. Categories include seniority/leadership, core domain fit, systems architecture, defense/space relevance, ChatterGuru/business-development relevance, and career expansion.

Generic words appearing in a posting should not saturate the strategic score by themselves.

## Distant Hybrid / Relocation Review

The commute/lifestyle model now treats clearly nonlocal U.S. hybrid or onsite roles as distant/relocation-review cases for a Maryland-based user. Fully remote roles remain remote regardless of company headquarters.

This rule uses conservative configured location signals and does not call map APIs.

## Fulton / Maple Lawn

Fulton and Maple Lawn are configured as moderate commute locations. They should not be treated as generic unknown Maryland, but they also should not score like Rockville or Germantown.

Hybrid work can improve the score relative to onsite work, consistent with the existing commute model.

## Section-Aware Technical Matching

Technical matching now recognizes common public job posting sections:

- responsibilities / duties / what you will do
- required qualifications
- preferred qualifications
- company/benefits/legal boilerplate

Terms in responsibilities carry the most influence. Required qualifications are meaningful. Preferred qualifications are discounted. Boilerplate has little influence. Unstructured legacy postings still use the previous flat keyword behavior.

## Hard Qualification Review

Hard requirements are surfaced as review signals instead of automatic disqualifiers. The first MVP prioritizes:

- explicit active-clearance requirements
- recent SAP experience/access requirements
- clearly mandatory degree requirements
- clearly mandatory certification/license requirements

When supporting public-safe profile evidence is unknown, the report says human verification is needed. It does not declare the user unqualified.

## Remaining Limitations

- The section parser is intentionally lightweight and may miss unusual heading formats.
- Hard-qualification review is conservative and does not replace human judgment.
- Compensation parsing does not estimate likely offers, equity value, or bonus probability.
- Distant-location rules are configured signals, not exact commute-time calculations.
- Strategic score categories may need future calibration after more public-safe pilot examples.
