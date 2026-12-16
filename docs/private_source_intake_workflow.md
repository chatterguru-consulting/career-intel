# Private Source Intake Workflow

This workflow defines how private career source material (LinkedIn exports, user-reviewed recruiter/email summaries, local resume directories, and private networking or company notes) can safely inform ChatterGuru Career Intel **without committing raw private data, controlled technical details, or personal correspondence**.

## Scope and Non-Goals

### Sources Covered

- LinkedIn profile export archives or copied profile text
- User-reviewed recruiter and email summaries
- Local historical resume directories
- Private company lists and networking notes

### Explicit Non-Goals

- No direct email/mailbox access or automated inbox ingestion
- No automated LinkedIn browsing, scraping, or authentication
- No committing raw resumes, email text, LinkedIn exports, contact exports, private notes, or private company lists
- No automated opportunity discovery or employer outreach

## Ignored Local Input Folders

Place raw private inputs **only** inside these Git-ignored local directories:

| Local Ignored Folder | Purpose | Git Status |
|---|---|---|
| `data/profile/private/` | Private preferences, recruiter contact summaries (`recruiter_contacts.private.md`), and career signal notes (`career_signals.private.md`) | Ignored |
| `data/profile/resumes/` | Historical local resumes (`.docx`, `.pdf`, `.md`) used only as reference during manual curation | Ignored |
| `data/profile/company_lists/` | Local private target-company notes (`target_companies.private.md` / `target_companies.md`) | Ignored |
| `data/profile/email_summaries/` | User-reviewed summaries extracted from recruiter or networking emails (never raw unreviewed email threads) | Ignored |

`.gitignore` blocks `data/profile/*` (except `data/profile/.gitkeep`), the four explicit subdirectories above, `*.private.md`, `*.local.md`, `*.docx`, `*.pdf`, `*.xlsx`, `*.csv`, `*.eml`, and `*.msg`.

## Committed Public-Safe vs. Ignored Private Boundary

This repository is public, so the owner files below live in a separate private workspace folder (`CAREER_INTEL_WORKSPACE` or `--root`) and are never committed here. Root-level `PROFILE.md`, `profile.yaml`, `config/`, `data/`, `reports/` and `resumes/` are ignored. "Reviewed" means the contents are curated and safe to reuse in generated documents, not that the file belongs in this repository.

| File / Path | Classification | Allowed Contents |
|---|---|---|
| `PROFILE.md` | Reviewed, private workspace | Generic domain strengths, work-style/commute preferences, baseline target tiers, clearance disclaimer |
| `resumes/source/MASTER_RESUME.md` | Reviewed, private workspace | Human-reviewed, public-safe career summary and generic evidence bullets |
| `config/qualification_evidence.yaml` | Reviewed, private workspace | Curated requirement-matching catalog grounded in public-safe anchors |
| `config/resume_angles.yaml` | Reviewed, private workspace | Positioning headlines, summaries, and generic themes |
| `config/target_companies.yaml` | Reviewed, private workspace | Target company categories and public aliases only (no personal rationale or contacts) |
| `templates/private_intake/*.template.md` | Committed public-safe | Fake-data-only structural templates for local intake outputs |
| `data/profile/private/*.private.md` | Ignored local private | Private preferences, recruiter contacts, career signals, negotiation context |
| `data/profile/company_lists/target_companies.private.md` | Ignored local private | Personal employer notes, network ties, conflict flags |
| `data/profile/resumes/*` | Ignored local private | Raw historical resumes and private archives |
| `data/profile/email_summaries/*` | Ignored local private | User-reviewed recruiter/outreach summaries |
| `resumes/tailored/*` | Ignored local private | Generated opportunity-specific drafts and evidence manifests |

## Step-by-Step Safe Sanitization Workflow

1. **Stage raw inputs locally:** Copy raw LinkedIn export text, historical resumes, or manually extracted email notes into the appropriate ignored folder under `data/profile/`.
2. **Strip disallowed material first:** Remove all:
   - proprietary employer documents, internal tool names, screenshots, or code;
   - CUI, ITAR/EAR-controlled technical parameters, classified data, or non-public customer details;
   - raw personal correspondence, third-party contact details, or compensation history not meant for sharing;
   - unverified metrics or claims not backed by user-verified history.
3. **Draft structured local summaries from templates:** Start from the fake-data templates in `templates/private_intake/`:
   - `templates/private_intake/resume_master_public_safe.template.md` → stage locally as `data/profile/private/resume_master_public_safe.md`, then review and copy approved generic bullets into `resumes/source/MASTER_RESUME.md` (and update `config/qualification_evidence.yaml` / `config/resume_angles.yaml` if needed).
   - `templates/private_intake/target_companies.private.template.md` → save locally as `data/profile/company_lists/target_companies.private.md` (stays ignored).
   - `templates/private_intake/recruiter_contacts.private.template.md` → save locally as `data/profile/private/recruiter_contacts.private.md` (stays ignored).
   - `templates/private_intake/career_signals.private.template.md` → save locally as `data/profile/private/career_signals.private.md` (stays ignored).
4. **Flag conflicts of interest for human review:** Any lead touching a current employer, active customer, or competing pursuit must remain marked `Conflict Review: needs review` until explicitly cleared by a human.
5. **Verify before every commit:**
   - Run `git status` and confirm zero files under `data/profile/`, `resumes/tailored/`, or matching `*.private.md` / `*.local.md` appear as untracked or staged.
   - Run `git diff --cached` and verify only generic, public-safe language is staged.
   - Run `python -m pytest --basetemp=.pytest_tmp tests/test_private_source_intake.py` to confirm `.gitignore` protections remain intact.
