# Official Job URL Intake

## Purpose

Official Job URL intake closes the immediate gap between a manually found posting and the Career Intel Review Inbox. It is useful for employer sites and ATS platforms that do not yet have an approved discovery adapter.

The workflow is intentionally no-network:

1. The user finds a role through any lawful manual method.
2. The user opens the employer or official ATS posting themselves.
3. The user supplies that job-specific official URL and pastes only the public posting text.
4. Career Intel validates and previews the normalized record in memory.
5. A separate explicit confirmation may save the exact candidate to the ignored Review Inbox.

Career Intel does not open, fetch, scrape, authenticate to, or follow the supplied URL.

## Dashboard Workflow

Launch the local UI:

```bash
python -m pip install -e ".[ui]"
python -m career_intel.ui --root .
```

Open **Add Official Job** and provide:

- official employer or official ATS HTTPS job URL
- company
- title
- pasted public job description and qualifications
- optional public location
- optional posted compensation text

Confirm that the URL and text are public, then press **Preview official job**. The result remains in browser-session memory. Review its fit reasons, listing-confidence evidence and warnings, canonical link, and bounded public-text preview.

If the record is potential-new, select it under **Save selected jobs**, confirm the local write, and save it to the Review Inbox. The save does not revisit the URL.

## URL Policy

The intake accepts only a job-specific HTTPS URL with:

- a canonical public hostname
- no username or password
- no fragment
- no arbitrary port
- no unsafe slash, backslash, control-character, or traversal encoding
- a path or recognized job-ID query that identifies one posting

It rejects generic careers and job-search roots. It also rejects LinkedIn, Indeed, ClearanceJobs, Glassdoor, ZipRecruiter, and Google Jobs URLs because those are lead surfaces, not canonical employer postings. If a role was found on one of those services, open the employer's public posting and supply that official URL instead.

Tracking parameters such as `utm_*`, `fbclid`, and `gclid` are removed. The normalized official URL drives a stable candidate ID and stored SHA-256 URL fingerprint. No provider requisition ID is invented. Repeating the same canonical URL therefore resolves to the same local opportunity even when the capture time or pasted display fields differ.

## Public Text And Provenance

Required company, title, and posting text and optional location and compensation are size-bounded. Pasted markup is reduced to plain text; script and style content is discarded, including encoded markup. Validation errors never include the pasted body.

Normalized records use:

- source type: `manual_input`
- source policy: `manual_public`
- adapter marker: `manual_official_job_intake`
- explicit `manual_intake_network_access: false` provenance
- unknown work model and opportunity type unless a later human review confirms them

The intake does not invent a posted date, work arrangement, clearance, salary, requisition ID, or provider verification. Optional compensation is stored as the user's copy of public posting text and remains subject to human verification.

## Analysis And Duplicate Safety

The in-memory result reuses the existing discovery-relevance model and listing-confidence evaluator. The manually supplied URL is shown for navigation and duplicate identity, but it is not counted as adapter-verified job-link evidence, an approved structured API, or a live availability check. A missing public source date remains visible as a listing warning.

Before preview and again before save, the workflow checks existing candidate IDs, source identities, canonical URLs, and promoted raw captures. A known URL is shown as already known and cannot be selected for save. Existing lifecycle status, human notes, feedback, and unknown future fields are never overwritten.

The second confirmed save delegates to the existing `DiscoveryQueue` and writes only one candidate under the ignored `data/discovery/inbox/` path. It does not modify weekly baselines, logs, reports, feedback, accepted captures, configuration, or unrelated files.

## Safety Boundary

Paste only public posting material. Do not paste recruiter correspondence, private notes, resume content, employer-private material, internal screenshots, CUI, ITAR/EAR-controlled details, classified information, non-public customer information, credentials, cookies, or authenticated content.

The workflow has no application submission, recruiter contact, resume upload, browser automation, arbitrary page retrieval, scoring-weight change, queue-lifecycle shortcut, notification, or scheduling capability.

Automated tests use only fake public-safe examples and make no live network requests.
