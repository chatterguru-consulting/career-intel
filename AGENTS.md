# AGENTS.md

## Operating Rules

- Before making changes, verify the repository, branch, and git status.
- Keep changes scoped to the requested task.
- Do not modify unrelated repositories.
- Do not commit generated reports, virtual environments, caches, or local temporary files.
- Do not commit real raw opportunity captures, private resumes, private notes, local company lists, or local exports.
- Keep committed sample opportunities fake and public-safe under `examples/public_safe_opportunities/` or `tests/fixtures/`.
- Prefer small focused PRs with tests and clear validation notes.

## IP and Security Boundary

- Do not ingest proprietary employer documents.
- Do not ingest CUI, ITAR, EAR, classified, or non-public customer material.
- Do not copy employer code, analysis tools, screenshots, or internal documents.
- Use only public job postings, public opportunity notices, user-owned resume/profile summaries, and ChatterGuru-owned public-safe materials.
- Keep ChatterGuru business opportunities separate from current-employer conflicts.
- Flag possible conflicts of interest for human review.
- Do not make claims about a candidate's experience that are not supported by the profile or resume source material.

## GitHub CLI Note

Before diagnosing a GitHub CLI authentication failure, distinguish credential failure from blocked sandbox or network access. If `gh auth status` reports an invalid token, verify network availability and the GitHub connector first, then retry with network access. Request `gh auth login` or `gh auth refresh` only after an authenticated GitHub API check fails while network access is available.
