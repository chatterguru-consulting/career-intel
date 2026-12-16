# Resume Source Workflow

This repository keeps one intentional master resume source for future tailoring and keeps historical resume variants private.

## Reviewed Source Files (Private Workspace)

- `resumes/source/*Master_Resume.docx`: optional Word master resume source generated from the markdown mirror.
- `resumes/source/MASTER_RESUME.md`: diffable master resume source for review and Codex edits.
- `resumes/tailored/.gitkeep`: placeholder for local tailored outputs.
- `docs/resume_workflow.md`: this workflow.

## Private / Ignored Files

- `data/profile/resumes/`
- `data/profile/private/`
- `data/profile/private/resume_inventory.private.md`
- `resumes/tailored/*` except `.gitkeep`
- Historical resumes, tailored resumes, exports, PDFs, DOCX files, CSV/XLSX files, and local notes unless explicitly allowlisted.

## Master Resume Rule

Use `resumes/source/MASTER_RESUME.md` as the editing source. Regenerate any Word master resume mirror from that markdown after meaningful edits.

The master resume is intentionally comprehensive. It is not meant to be submitted as-is. Tailored resumes should select relevant modules and remove unrelated material.

## Creating Tailored Resumes

1. Start from `resumes/source/MASTER_RESUME.md`.
2. Select the relevant module:
   - radar algorithms / phased array
   - RF / EW / electronic protection
   - SATCOM / SDA / space ground systems
   - systems engineering / MBSE / chief engineer
   - ChatterGuru consulting / business development
3. Save local drafts under `resumes/tailored/`; they are ignored by Git.
4. Verify all dates, employers, titles, metrics, clearance wording, and program details before external use.
5. Remove private notes, human-review flags, and unrelated modules before sending.

## Safety Rules

- Do not commit the historical resume directory.
- Do not commit stale tailored resumes.
- Do not commit private resume inventory notes.
- Do not promote claims from AI-generated tailored resumes unless supported by user-owned source material.
- Do not include proprietary employer information, CUI, ITAR/EAR-controlled details, classified information, non-public customer details, internal screenshots, or employer-private analysis.
- Keep radar, EW, SATCOM, SDA, and MBSE language public-safe and generic unless the user explicitly approves a public source.

## Inventory Workflow

The private inventory lives at `data/profile/private/resume_inventory.private.md`. It may list historical filenames and source signals, but it must remain ignored. Use it to decide which historical variants are stale, duplicate, specialized, or useful for source material.

Before adding any new resume source to your workspace:

1. Confirm the file is inside your private workspace folder, not this repository.
2. Keep only intentional master sources under `resumes/source/`; leave drafts in `resumes/tailored/` and private notes in `data/profile/private/`.
3. If you back the workspace up with its own private Git repository, run `git status --short --ignored` there and check what is staged.
4. In this repository, run `git status` and confirm that no personal files appear.
