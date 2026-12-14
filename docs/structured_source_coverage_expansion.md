# Structured Source Coverage Expansion

Issue #29 expands automation-ready discovery coverage using only the existing Lever and Ashby adapters.

No new provider, scraping path, browser automation, credential flow, application submission, scheduling, scoring change, or private-source intake is added. All live validation remained dry-run only.

## Summary

Before this change, automation-ready coverage was:

- Shield AI through Lever
- Reliable Robotics through Ashby

After this change, automation-ready coverage is:

- CesiumAstro through Lever
- Reliable Robotics through Ashby
- Slingshot Aerospace through Ashby
- Palantir through Lever
- Shield AI through Lever

The count increases from 2 to 5 automation-ready structured public sources.

Follow-up Issue #35 adds the first Greenhouse adapter and approves LeoLabs, bringing current automation-ready coverage to six sources. See `docs/greenhouse_discovery_adapter.md` for the Greenhouse evidence, safety contract, and live dry-run workflow.

Follow-up Issue #49 approves five more companies through that unchanged Greenhouse adapter, bringing current automation-ready coverage to 11 sources. See `docs/greenhouse_source_coverage_expansion.md` for the exact board tokens, current evidence, and Capella/IonQ shared-source handling.

Follow-up Issue #59 adds the bounded Workday adapter and approves Aerospace Corporation and AeroVironment, bringing current automation-ready coverage to 13 sources. BlueHalo remains a distinct target identity sharing the AeroVironment relationship and is not scanned twice. See `docs/workday_discovery_adapter.md` for the exact tenant/site contracts, narrow POST boundary, coverage semantics, and live validation.

Follow-up Issue #67 adds the first narrowly allowlisted public career-page adapter for SES Space & Defense and Thales Defense & Security. Issue #75 extends that exact adapter allowlist to Leonardo DRS, bringing current automation-ready coverage to 16 sources. See `docs/successfactors_discovery_adapter.md` for the exact employer hosts, fixed GET-only search/detail paths, HTML contract, and live validation.

Registry `priority` remains scan order only. It is not employer quality, employer desirability, compensation fit, culture quality, or a recommendation ranking.

## Approved Sources

### CesiumAstro

- Official careers page: https://www.cesiumastro.com/careers
- Public ATS board: https://jobs.lever.co/CesiumAstro
- Provider: Lever
- Source identifier: `CesiumAstro`
- Public GET endpoint: `https://api.lever.co/v0/postings/CesiumAstro?mode=json&skip=0&limit=<n>`
- Official evidence chain: the CesiumAstro careers page contains "See open roles" links directly to `https://jobs.lever.co/CesiumAstro`.
- Response contract observed: Lever public postings endpoint returned a JSON list of posting objects.
- Policy review date: 2026-07-14
- Safety finding: GET-only public API; no authentication, credentials, cookies, browser session, resume upload, or application submission required. Existing Lever host, redirect, source-id, timeout, response-size, and JSON protections remain compatible.

### Slingshot Aerospace

- Official careers page: https://www.slingshot.space/careers
- Public ATS board: https://jobs.ashbyhq.com/slingshot-aerospace
- Provider: Ashby
- Source identifier: `slingshot-aerospace`
- Public GET endpoint: `https://api.ashbyhq.com/posting-api/job-board/slingshot-aerospace?includeCompensation=true`
- Official evidence chain: the Slingshot careers page embeds an Ashby job-board integration with `ASHBY_JOB_BOARD_NAME = 'slingshot-aerospace'` and calls Ashby's public job-board API for that identifier.
- Response contract observed: Ashby public endpoint returned an object with `apiVersion: "1"` and a `jobs` list.
- Policy review date: 2026-07-14
- Safety finding: GET-only public API; no authentication, credentials, cookies, browser session, resume upload, or application submission required. Existing Ashby host, API-version, source-id, payload URL, timeout, response-size, and JSON protections remain compatible.

### Palantir

- Official careers page: https://www.palantir.com/careers/
- Public ATS board: https://jobs.lever.co/palantir
- Provider: Lever
- Source identifier: `palantir`
- Public GET endpoint: `https://api.lever.co/v0/postings/palantir?mode=json&skip=0&limit=<n>`
- Official evidence chain: the Palantir careers page links directly to `https://jobs.lever.co/palantir`.
- Response contract observed: Lever public postings endpoint returned a JSON list of posting objects.
- Policy review date: 2026-07-14
- Safety finding: GET-only public API; no authentication, credentials, cookies, browser session, resume upload, or application submission required. Existing Lever host, redirect, source-id, timeout, response-size, and JSON protections remain compatible.

## Researched But Deferred

- Turion Space: Ashby public endpoint `turion-space` is live and relevant, but the official careers page did not expose a strong enough static evidence chain tying the exact board identifier to the official surface during this pass.
- Skydio: Ashby public endpoint `skydio` is live and relevant to autonomy/UAS, but the official careers page did not expose a clear official careers-to-Ashby-board link in the reviewed static assets.
- Silvus Technologies: highly relevant RF target, but current official page retrieval was blocked and current Lever token guesses did not verify.
- Capella Space: resolved by Issue #49 as a preserved target identity sharing IonQ's single approved Greenhouse scan; it is intentionally not approved as a duplicate source.
- Astranis, BlackSky, and Terran Orbital: resolved by Issue #49 through the existing Greenhouse adapter.
- Millennium Space Systems and Maxar/Vantor: official sources point to Workday, but their exact tenant/site contracts and source-policy evidence still require separate review before approval.
- Vast: Ashby public endpoint returned an empty supported contract, but the official careers page did not expose a clear Ashby evidence chain during this pass.
- Apple, Microsoft, Iridium, SpaceX, ThinKom, Stellant Systems, Kratos, Applied Research Associates, and STR: reviewed for quick evidence; no approved Lever/Ashby chain was verified in this pass.

Deferred does not mean low quality. It means the source did not satisfy the current source-policy evidence gate for already-supported Lever/Ashby automation.

## Provider Compatibility

No provider compatibility change was required.

The existing adapters already support:

- case-sensitive Lever source identifiers such as `CesiumAstro`;
- Ashby board identifiers with hyphens such as `slingshot-aerospace`;
- provider-specific host allowlists;
- redirect validation;
- Ashby API-version validation;
- Ashby payload URL validation;
- bounded GET-only retrieval;
- dry-run by default;
- ignored queue writes only when `--write` is explicit.

## Live Dry-Run Summary

The following dry-runs were run without `--write`. No queue files, raw captures, fetched postings, provider responses, generated reports, credentials, or private files were written or staged.

`python -m career_intel.cli discovery scan-all --max-results 5`

- Exit code: 1 because every provider stopped at the configured per-company `max-results` limit and emitted a warning.
- Selected companies: 5
- Completed companies: 5
- Failed companies: 0
- Fetched postings: 113
- Normalized candidates: 25
- Would add: 25
- Already known: 0
- Warnings: 5

Per-new-company dry runs:

- CesiumAstro: Lever, fetched 5, normalized 5, would add 5, warning for max-results.
- Slingshot Aerospace: Ashby, fetched 30, normalized 5, would add 5, warning for max-results.
- Palantir: Lever, fetched 5, normalized 5, would add 5, warning for max-results.

## Privacy Boundary

This coverage expansion commits only registry metadata, documentation, and fake public-safe tests. It does not commit live API responses, job descriptions, queue records, raw opportunity captures, generated reports, local resumes, private notes, credentials, cookies, or exported files.
