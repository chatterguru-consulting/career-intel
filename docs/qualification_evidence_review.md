# Qualification Evidence Review

## Purpose

Career Intel can map explicit public job requirements to curated public-safe resume evidence. The result is a human-review matrix, not an automated qualified/unqualified decision, interview prediction, application recommendation, or new score.

The matrix is available in Find Jobs, Add Official Job, and saved Opportunities. It does not change fit-first or salary-first ordering.

## Conservative Requirement Extraction

The analyzer reads only the normalized public posting text already held by a `DiscoveryCandidate`. It extracts bounded statements from headings such as:

- Required Qualifications
- Minimum Qualifications
- Basic Qualifications
- Requirements
- Preferred Qualifications
- Desired Qualifications
- Nice to Have

Outside an explicit section, a sentence must contain a strong requirement or preference signal such as **must have**, **required**, a scoped years-of-experience phrase, **preferred**, or **nice to have**.

Required and preferred statements remain separate. Responsibilities, duties, benefits, compensation, employer descriptions, equal-opportunity text, and unrelated years or numbers are not promoted into the matrix. A later recognized or unrecognized section heading terminates the previous qualification section so marketing or culture bullets cannot inherit its classification. The analyzer caps public text, statement length, and the number of required and preferred results. Truncation is disclosed.

## Evidence Catalog

`config/qualification_evidence.yaml` is the versioned public-safe evidence catalog. Each capability has:

- a stable ID and display label
- conservative posting match terms
- an evidence state
- bounded anchors that begin with `MASTER_RESUME:`, `PROFILE:`, or `resume_angles:`
- human-review cautions

The catalog does not parse a private resume, infer new experience, or copy a posting requirement into a resume claim. Its anchors summarize only already committed public-safe evidence. Validation rejects unsupported schema versions or fields, missing fields, duplicate or malformed IDs, invalid states, oversized lists or strings, unsafe links/contact data, and ungrounded anchors.

## Evidence States

Each extracted statement receives one of four states:

- **Evidence found** — at least one configured public-safe anchor is relevant. This does not prove every clause, duration, tool version, or ownership level.
- **Partial evidence** — evidence is adjacent or narrower than the posting asks for. Examples include production C++ depth, formal people management, cost/schedule authority, spacecraft operations, or hardware-production ownership.
- **Current verification required** — the requirement depends on exact current or scoped facts. Clearance level/status/polygraph and quantified years in a requested tool or domain always stay here.
- **No configured evidence** — no public-safe catalog anchor matched. This is not proof that the experience does not exist; it is a prohibition against inferring or claiming it automatically.

When one statement matches multiple capabilities, the most conservative state wins: current verification, then partial evidence, then evidence found. A compound statement also remains partial if any distinct clause lacks a configured evidence overlap; matching two known skills cannot hide a third unmatched clause.

## High-Risk Claims

The catalog deliberately distinguishes adjacent experience from exact claims:

- general tracking evidence does not establish production JPDA or MHT implementation
- C++ simulation/interface/test evidence does not establish a large modern production codebase
- technical-team leadership does not establish formal direct reports, hiring, or performance-review authority
- schedule and tasking support does not establish budget ownership or EVMS authority
- ground-system and RF payload-concept evidence does not establish spacecraft-bus, launch, or on-orbit operations ownership
- citizenship evidence does not establish current clearance, access, investigation, polygraph, or reinstatement status
- more than 20 years overall does not establish a requested duration in one specific tool, algorithm, or responsibility

These distinctions must remain visible during human review.

## Presentation And Failure Isolation

The preview and dashboard show:

- required, preferred, and required-needing-review counts
- exact bounded public requirement text
- evidence state
- relevant capability labels
- public-safe evidence anchors
- cautions and analysis warnings

A catalog or per-candidate analysis failure never hides a successfully fetched opportunity. The posting remains visible with qualification evidence marked unavailable and a controlled notice.

## Review Ordering

The default preview and Opportunities order remains fit/relevance first. Two explicit review orders reuse the immutable counts above:

- **Required evidence: fewest needing review** — analysis with at least one explicit required statement first; unresolved required count ascending; evidence-found required count descending; known posted annual ceiling; annual ceiling descending; then existing fit/relevance and stable identifiers.
- **Annual ceiling, then required evidence** — known posted annual ceiling first; annual ceiling descending; then the required-evidence tuple above for equal ceilings; then existing fit/relevance and stable identifiers.

In preview results, potential-new versus already-known disposition is a later deterministic tie-breaker. It does not change salary or evidence precedence.

Partial evidence, current verification required, and no configured evidence all count as needing review. Analysis unavailable or zero extracted required statements remains **unknown** and sorts after known required-statement analysis; it is never interpreted as zero gaps. Hourly pay is not annualized, and neither order estimates total compensation, qualification, interview likelihood, or application value.

## Read And Mutation Boundary

Qualification analysis is local and read-only. It makes no network request and does not create or modify:

- candidate fields or public posting text
- queue records or lifecycle state
- feedback
- weekly snapshots or baselines
- relevance or final scoring
- compensation or listing confidence
- resume files or generated reports
- source configuration other than the committed catalog itself

Tests use fake public-safe opportunities and temporary catalogs only. No live posting or private resume variant is a fixture.
