# Resume Tailoring Workflow

The resume-tailoring engine recommends opportunity-specific positioning. It does not generate final tailored resumes, Word files, PDFs, applications, or outreach.

## Inputs

- `resumes/source/MASTER_RESUME.md`: committed master resume evidence source of truth.
- `PROFILE.md`: concise public-safe profile and preferences.
- `config/resume_angles.yaml`: editable resume-angle configuration.
- Parsed opportunity fields and text from public-safe markdown opportunity captures.
- Existing scoring output, including technical, business-development, strategic, and target-company signals.

## How An Opportunity Becomes A Resume Angle

The engine compares the opportunity title, company, type, fields, and description against configured opportunity signals in `config/resume_angles.yaml`.

It selects:

- one primary angle when a supported signal is strong enough;
- one optional secondary angle when it adds real positioning value;
- a human-review fallback when no supported angle is strong enough.

The engine should not return every possible angle. If a radar role also has meaningful MATLAB/Python modeling language, for example, the radar angle can be primary and the DSP/modeling angle can be secondary. If the secondary signal is weak, it is omitted.

## Evidence Grounding

Each configured angle includes public-safe evidence anchors and evidence keywords. Anchors should point to committed master-resume sections or high-level career evidence, not private raw resume files.

Evidence strength is reported as:

- `strong`: multiple supporting evidence signals are present in the master resume/profile evidence text.
- `partial`: evidence is adjacent or limited and should be tailored carefully.
- `weak`: the opportunity asks for something that is not clearly supported, or signals are too sparse.

The engine may recommend emphasis only when the master resume or profile supports the capability. It must not infer a capability merely because a job posting asks for it.

The dashboard qualification-evidence matrix is a separate earlier review layer. It uses `config/qualification_evidence.yaml` to map explicit public requirements to curated anchors and cautions without generating resume language. An **evidence found** state is not a determination that the complete requirement is satisfied. See `qualification_evidence_review.md`.

## Contact Profile Selection

The master resume contains separate contact profiles. Reports only show the profile ID, not the underlying email or phone.

- `personal_career`: default for W-2 roles and most personal career opportunities.
- `chatterguru_business`: default for subcontracting, teaming, proposal, RFI/RFP, SAM.gov, SBIR/STTR, and consulting/business-development opportunities.

Personal 1099 roles usually use `personal_career`, but the report flags them for human review.

## Human Review

Human review is required before external use. Review especially:

- exact clearance wording;
- formal titles and dates;
- metrics and proposal-value claims;
- controlled, classified, CUI, ITAR/EAR, customer-sensitive, or employer-private content;
- weak or adjacent evidence;
- possible current-employer conflict-of-interest boundaries;
- contact-profile choice for ambiguous consulting or 1099 opportunities.

## What The Engine Does Not Do

The engine does not:

- generate final tailored DOCX or PDF resumes;
- rewrite the master resume;
- scrape job sites;
- automate applications;
- send outreach;
- create unsupported experience;
- resolve clearance wording automatically;
- commit historical resume variants or private notes.
