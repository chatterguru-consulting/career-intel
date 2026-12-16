# Career Preference Workflow

This workflow keeps commute, lifestyle, and career-preference scoring transparent and public-safe.

## Committed Public-Safe Inputs

- `config/career_preferences.yaml` contains editable public-safe commute tiers, work-model scores, relocation signals, and regional location groupings.
- `PROFILE.md` contains a concise public-safe summary of work style and location preferences.

The committed configuration is a heuristic, not a routing engine. It does not use map APIs, exact home address data, or inferred travel times.

## Private Local Inputs

Private nuance may be kept locally at:

`data/profile/private/career_preferences.private.md`

That file is ignored and must not be committed. It may contain personal context that should not appear in a repository, such as private rationale, sensitive correspondence, private recruiter notes, or negotiation details.

Do not commit home address, partner or family information, lease details, management conflict notes, private compensation negotiations, or sensitive personal correspondence.

## Scoring Model

The existing `ScoreBreakdown.location_fit` field is preserved for compatibility. In reports and human-facing language, that dimension is interpreted as `Commute / Lifestyle Fit`.

The structured commute preference result includes:

- `score`
- `commute_tier`
- `work_model`
- `career_path`
- `relocation_required`
- `relocation_support_offered`
- `matched_location_signals`
- `reasons`
- `human_review_notes`

## Commute Tiers

- `remote`: strongly positive for flexibility, but not automatically the maximum lifestyle score.
- `very_short`: your configured home towns and similarly short commutes.
- `nearby`: towns you configure as close to home.
- `moderate`: places that may be workable, especially with hybrid flexibility, but should not score like local roles.
- `long`: daily onsite travel is a meaningful quality-of-life cost and needs compensating upside.
- `relocation`: not preferred and requires no-brainer compensation, role-quality, and strategic upside. Relocation support is preserved as a human-review signal but does not erase the relocation-required flag.
- `unknown`: neutral score with human review when location or work model is ambiguous.

## Work-Model Behavior

Remote work scores highly. Short-commute onsite or hybrid work can score even higher because meaningful in-person collaboration, workday structure, and closer technical relationships can be valuable when the commute is easy.

Hybrid work becomes more valuable as commute burden increases. A hybrid role in a moderate-commute city should score better than the same location full-time onsite, but a whole state or region (`broad_region`) should not be treated like a configured home town. The engine ships no built-in places; every tier comes from the workspace.

The model intentionally evaluates the explicit `Location` field for commute tiering. Company names, titles, and body text should not make a role look local merely because they mention a place name or an acronym such as `DC`.

## W-2, Contract, and ChatterGuru Handling

Personal W-2 opportunities apply commute/lifestyle preferences strongly.

Personal 1099 opportunities use the same commute/work-model heuristic, while the resume-tailoring engine remains responsible for contact-profile identity.

ChatterGuru business opportunities are evaluated as delivery-fit opportunities rather than personal daily-commute decisions. Remote delivery scores highly. Unknown delivery location is treated neutrally with human review instead of being unfairly penalized like a W-2 move.
