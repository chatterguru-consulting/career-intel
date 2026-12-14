# Target Company Review Workflow

This project separates committed public-safe target-company configuration from private local notes.

## Files

- `config/target_companies.yaml`: committed public-safe company names, aliases, categories, and scoring bonus.
- `PROFILE.md`: committed public-safe preferred-company summary.
- `data/profile/company_lists/target_companies.md`: optional local/private ignored file for personal notes, friend-shared lists, application history, and scratch review.

Do not commit private local company-list files unless explicitly approved.

## Review Cycle

1. Add private notes locally in `data/profile/company_lists/target_companies.md`.
2. Keep one company per line or bullet when possible.
3. Review the local list for privacy, IP, and conflict-of-interest issues.
4. Promote only public-safe company names into `config/target_companies.yaml`.
5. Add aliases for common variants such as `GDMS`, `RTX`, or `Project Kuiper`.
6. Run `python -m pytest --basetemp .pytest_tmp`.
7. Generate the weekly report and confirm target-company matches appear only as public-safe company names.

## Review Criteria

- Strategic fit with radar, RF, EW, SATCOM, SDA, DSP, MBSE, or systems engineering.
- Compensation upside versus current W-2 and contractor baselines.
- Remote or DC / Maryland / Virginia fit.
- ChatterGuru business-development potential.
- Conflict-of-interest or current-employer sensitivity.
- Whether the opportunity is personal W-2, 1099, subcontracting, proposal support, or networking.

## Safety Rules

- Do not scrape websites yet.
- Do not commit real applications, rejection notes, referral notes, resumes, exports, or private company lists.
- Do not copy private friend-shared commentary into committed config.
- Keep committed entries to company names, categories, aliases, and generic review workflow.
- Flag possible conflicts of interest for human review.
