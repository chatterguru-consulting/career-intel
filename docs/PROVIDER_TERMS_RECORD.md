# Job-Board Provider Public-Terms Audit Record — Career Intel (FR-0.4)

> **Product:** Career Intel (Chatterguru Consulting LLC)
> **Status:** Owner review recorded (`#114`, E3.3, 2026-12-13).

## Policy Baseline
1. **Official public endpoints only:** Never scrape logged-in job aggregators (LinkedIn, Indeed, Glassdoor, ZipRecruiter, Monster, SimplyHired, Dice, CareerBuilder).
2. **Bounded, polite access:** The shared index refresh caps companies scanned per provider, postings kept per company and per provider, waits between two requests to the same provider (`tools/build_public_job_index.py`, `src/career_intel/public_job_index.py`), and the adapters cap each response's size.
3. **Public index gating (operator policy):** The person running a shared public job index refresh (`E3.3`) should include only providers marked **Approved** in the Owner Sign-Off column below. The code does not read this record or its sign-off boxes. What the code checks:
   - `tools/build_public_job_index.py` refuses to run without `--provider-terms-checked`. That flag is the operator's own confirmation that they have checked each listed provider's terms; the code cannot verify it.
   - The refresh accepts only `greenhouse`, `lever`, and `ashby` (`DEFAULT_ALLOWED_PROVIDERS` in `src/career_intel/public_job_index.py`), whether or not they are signed off here.
   - The refresh is skipped when the existing index is under 20 hours old, unless `--force` is given.

## Provider Review Matrix

"Refresh tool" means `tools/build_public_job_index.py` as described above. Desktop scans run only when the user starts a live scan for a source they configured.

| Provider | Public Endpoint / Mechanism | Automated Shared Public Index (E3.3) | Per-User Local Desktop Scan | Review Notes & Terms Check | Owner Sign-Off |
| --- | --- | --- | --- | --- | --- |
| **Greenhouse** | Public Job Board API (`boards-api.greenhouse.io/v1/boards/<token>/jobs`) | Accepted by refresh tool; policy: approved (2026-12-13) | Supported (structured public JSON) | Documented public job-board JSON API intended for public careers embeds; store only minimum public posting metadata with direct canonical employer links and honor takedowns promptly. | [x] Approved (2026-12-13) |
| **Lever** | Public Postings API (`api.lever.co/v0/postings/<site>`) | Accepted by refresh tool; policy: approved (2026-12-13) | Supported (structured public JSON) | Documented public postings JSON endpoint; store only short public metadata excerpts (`<= 400` chars) and canonical employer URLs, honoring takedowns promptly. | [x] Approved (2026-12-13) |
| **Ashby** | Public Job Board API (`api.ashbyhq.com/posting-api/job-board/<site>`) | Accepted by refresh tool; policy: approved (2026-12-13) | Supported (structured public JSON) | Documented public job-board JSON API (`isListed: true` honored); store only short public metadata excerpts and canonical links, honoring takedowns promptly. | [x] Approved (2026-12-13) |
| **SmartRecruiters** | Public Posting API (`api.smartrecruiters.com/v1/companies/<id>/postings?limit=<n>&offset=<n>`) | Not accepted by refresh tool | Supported (E3.6 adapter, for sources set to `structured_api` / `approved_structured_public`; requests only `api.smartrecruiters.com`) | Documented public postings JSON API; kept strictly local-only and excluded from the E3.3 shared public index. | [x] Local-only (2026-12-13) |
| **Workday** | Employer-hosted public CXS JSON (`<tenant>.wd<N>.myworkdayjobs.com`) | Not accepted by refresh tool | Supported (explicit user-approved source) | Tenant-specific public endpoints; terms vary per employer. Kept strictly local-only; never included in shared public index. | [x] Local-only (2026-12-13) |
| **iCIMS** | Employer-hosted public career portals (`*.icims.com`) | Not accepted by refresh tool | Supported (explicit user-approved source) | HTML portal parsing with employer-specific terms; kept strictly local per-user. | [x] Local-only (2026-12-13) |
| **SuccessFactors** | Employer-hosted public career sites (`*.successfactors.com`) | Not accepted by refresh tool | Supported (explicit user-approved source) | Employer-specific terms and layout variance; kept strictly local per-user. | [x] Local-only (2026-12-13) |
| **Johns Hopkins APL** (`jhuapl`) | Employer careers JSON API (`careers.jhuapl.edu/api/jobs?page=<n>&limit=10` and `/api/jobs/<id>/en-us`), GET-only HTTPS via Python `urllib`, no proxy, redirects refused | Not accepted by refresh tool | Supported (for sources set to `structured_api` / `approved_structured_public`; requests only `careers.jhuapl.edu`) | Single-employer API; kept strictly local per-user and never included in shared public index. | [x] Local-only (2026-12-13) |

## Shared Public Index Minimum Data Rules (E3.3)
- Store only public posting metadata (for example `company`, `title`, `location`, `work_model`, `compensation_text`, `canonical_url`, `posted_at`, short excerpt `<= 400` chars).
- Always link directly to the employer's canonical public job URL.
- Honor takedown or opt-out requests promptly by removing the employer entry from `directories/*.yaml`.
