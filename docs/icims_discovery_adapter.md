# iCIMS Discovery Adapter

Issue #77 adds one bounded public iCIMS contract for General Dynamics Mission
Systems (GDMS). It is not a general iCIMS crawler and does not authorize any
other employer or host.

## Current public evidence

On August 8, 2026, `https://gdmissionsystems.com/careers` linked to the public
GDMS iCIMS board. The board's public search surface was
`https://careers-gdms.icims.com/jobs/search?branding=live&ss=1&searchkeyword=`;
public details used `/jobs/<numeric-id>/<slug>/job`. This adapter is approved
only while that unauthenticated public contract remains verifiable.

## Fixed GET contract

```text
GET https://careers-gdms.icims.com/jobs/search?branding=live&ss=1&searchkeyword=
GET https://careers-gdms.icims.com/jobs/{numeric_id}/{validated_slug}/job
```

The transport allows HTTPS on that one host, exact paths and query order, GET,
`Accept` and `User-Agent` headers only. It rejects redirects, cookies,
credentials, arbitrary ports, fragments, application/talent/resume/alert
paths, and all non-public endpoints. Listing links are untrusted until their
numeric identity and canonical detail path are checked.

The current GDMS evidence does not establish a public pager or an end-of-list
signal. The adapter therefore reads only that one listing URL and always marks
coverage incomplete; it never infers closure or advances a weekly baseline.
At most `max_results` details are read. Detail failures and malformed
job-shaped index links are isolated and typed incomplete. Candidate identity is
deterministic from `gdms` and the public numeric posting ID; title, canonical
URL, location/work-model evidence, the bounded public body, and explicit
`Combined Salary Range USD ... /Yr.` text are retained with public provenance.

Run read-only by default:

```bash
python -m career_intel.cli discovery scan --company "General Dynamics Mission Systems" --max-results 5
```
