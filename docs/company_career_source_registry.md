# Company Career-Source Registry

The company career-source registry maps the existing target-company universe to official company career sources and future discovery methods.

It is the source-resolution layer between `config/target_companies.yaml` and the `DiscoveryCandidate` review queue:

```text
target company
    -> official company careers source
    -> discovery-provider / application-ATS / source-policy classification
    -> future source-specific adapter
    -> DiscoveryCandidate inbox
    -> human review
```

The registry itself does not fetch jobs, scrape pages, call ATS APIs, schedule discovery runs, store credentials, or create discovery candidates. Approved discovery commands may consume registry entries as source-policy inputs.

## Source-Of-Truth Rules

- Aggregators are lead sources.
- Official company careers pages or official ATS/job-board pages are canonical sources.
- Official company URLs should be preferred for application and detail retrieval.
- Lead provenance and canonical official-source provenance should both be preserved when future discovery creates candidates.
- One attractive lead at a company should trigger inspection of related official openings at that company.
- Stable official source identifiers should drive deduplication when available.
- LinkedIn, Indeed, Google job surfaces, ClearanceJobs, Glassdoor, ZipRecruiter, and similar aggregators remain manual or lead-only unless a permitted official interface is separately reviewed.

## Configuration

Committed registry path:

```text
config/company_career_sources.yaml
```

Top-level schema:

```yaml
schema_version: "1"
companies:
  - canonical_company_name: Example Company
    aliases: [Example]
    official_careers_url: https://example.com/careers
    careers_domain: example.com
    discovery_provider: unknown
    application_ats_provider: unknown
    provider_evidence_url: ""
    discovery_mode: public_career_page
    source_identifier: ""
    source_policy_status: needs_review
    source_policy_notes: Official careers page verified; adapter access not reviewed.
    source_policy_reviewed_at: 2026-07-12
    priority: high
    enabled: true
    parent_company: ""
    shared_source_with: ""
    location_filters: [remote, Maryland, Virginia, Washington DC]
    domain_filters: [radar, RF, EW, systems engineering]
    notes: ""
```

Unknown future fields are preserved by the loader and surfaced as validation warnings rather than silently discarded.

## Allowed Values

`discovery_mode`:

- `structured_api`
- `public_career_page`
- `manual_only`
- `unknown`

`discovery_provider`:

- `ashby`
- `greenhouse`
- `lever`
- `workday`
- `icims`
- `phenom`
- `smartrecruiters`
- `successfactors`
- `taleo`
- `custom`
- `unknown`

`application_ats_provider`:

- `ashby`
- `brassring`
- `greenhouse`
- `lever`
- `workday`
- `icims`
- `phenom`
- `smartrecruiters`
- `successfactors`
- `taleo`
- `custom`
- `unknown`

`source_policy_status`:

- `approved_structured_public`
- `approved_public_page`
- `manual_only`
- `needs_review`
- `disabled`

`priority`:

- `critical`
- `high`
- `medium`
- `watch`

The `priority` field is a discovery/search priority only. It controls source-research order, future scan cadence, review-volume allocation, and company-watch coverage. It is not an employer ranking, culture score, endorsement, blacklist, or claim that every team at a company is a good fit. Actual opportunity scoring remains job-specific, and team, manager, and program fit remain human-reviewed.

`enabled: true` means an entry participates in registry and research workflows. It does not mean the source is approved for automation. Automation approval is controlled by `source_policy_status`, `discovery_mode`, provider evidence, and validation.

## Validation Rules

The validator checks:

- supported schema version
- companies list exists and is nonempty
- canonical company names are present and unique after normalization
- aliases do not collide with other aliases or another company canonical name
- official careers URLs are HTTP/HTTPS, have no credentials, and have no fragments
- aggregator URLs are rejected as official sources
- careers domains are hostnames rather than URLs
- domain/URL host mismatches are documented
- discovery mode, discovery provider, application ATS provider, policy, and priority use supported values
- non-unknown provider classifications have a public evidence URL
- provider evidence URLs are HTTP/HTTPS, have no credentials, and have no fragments
- structured API entries have discovery provider, source identifier, and `approved_structured_public`
- approved sources have a verified discovery provider and provider evidence URL
- approved policies match their discovery mode
- unknown mode is not marked approved
- source identifiers are filename/config safe
- review dates use `YYYY-MM-DD`
- approved sources have a review date
- approved-source policy reviews older than 365 days produce a warning
- duplicate provider/source IDs, duplicate official URLs, and duplicate domains are surfaced

Warnings alone do not make the CLI fail. Errors do.

## Automation-Ready Definition

An entry is automation-ready only when:

- `enabled` is true
- a valid official careers URL exists
- a verified non-unknown `discovery_provider` exists
- `provider_evidence_url` documents the public evidence for that provider
- the discovery mode is approved for that source type
- policy status is approved for that mode
- required discovery-provider/source-identifier metadata exists for structured APIs
- review date is present
- validation has no blocking errors for the entry

`needs_review`, `manual_only`, `unknown`, and `disabled` entries are never automation-ready.

The registry remains intentionally conservative. Most entries record official sources and provider clues but remain `needs_review`; current automation-ready sources are Aerospace Corporation and AeroVironment through Workday; Shield AI, CesiumAstro, and Palantir through Lever; Reliable Robotics and Slingshot Aerospace through Ashby; Anduril, Astranis, BlackSky, IonQ, LeoLabs, and Terran Orbital through Greenhouse; and Leonardo DRS, SES Space & Defense, and Thales Defense & Security through narrowly allowlisted employer-owned SuccessFactors career pages.

## Provider Semantics

`discovery_provider` is the public listing platform a future adapter would read from. `application_ats_provider` is the backend or application system a candidate may encounter after choosing a role. These can differ.

Future adapter selection must use `discovery_provider`, not `application_ats_provider`.

If a provider is only suspected, leave both fields as `unknown` or leave the unverified side as `unknown`. A returning-applicant Workday link, profile-login page, or third-party hint is not enough to mark the public discovery provider as Workday. Use `provider_evidence_url` only for public evidence tied to an official or clearly associated job-board source.

## Parent And Business-Unit Handling

Parent companies and business units may have separate registry entries. For example:

- `RTX / Raytheon` is the target-company identity used by scoring.
- `Collins Aerospace` is a separate business-unit target.
- Both can point at `careers.rtx.com` with notes documenting the shared parent/source relationship.

The registry should not silently collapse parent and business-unit identities. Use aliases, notes, and explicit entries to preserve intent.

## Target-Company Reconciliation

The registry reconciles against `config/target_companies.yaml` without mutating it.

Coverage reports identify:

- exact target-company matches
- alias matches
- uncovered target companies
- registry entries not found in the target-company config
- ambiguous matches
- automation-ready companies
- needs-review companies
- manual-only companies
- disabled companies
- uncovered core-domain target companies

Registry entries do not silently add scoring aliases or rename target-company entries.

## CLI

```bash
python -m career_intel.cli sources list
python -m career_intel.cli sources list --ready
python -m career_intel.cli sources list --priority high
python -m career_intel.cli sources list --provider workday
python -m career_intel.cli sources list --policy needs_review
python -m career_intel.cli sources show "Anduril"
python -m career_intel.cli sources validate
python -m career_intel.cli sources coverage
```

The `sources` namespace is read-only and makes no network calls.

Approved discovery adapters use the separate `discovery scan` namespace. Approved live scans include:

```bash
python -m career_intel.cli discovery scan --company "Shield AI" --max-results 10
python -m career_intel.cli discovery scan --company "Reliable Robotics" --max-results 10
python -m career_intel.cli discovery scan --company "CesiumAstro" --max-results 10
python -m career_intel.cli discovery scan --company "Slingshot Aerospace" --max-results 10
python -m career_intel.cli discovery scan --company "Palantir" --max-results 10
python -m career_intel.cli discovery scan --company "LeoLabs" --max-results 10
python -m career_intel.cli discovery scan --company "Anduril" --max-results 10
python -m career_intel.cli discovery scan --company "Astranis" --max-results 10
python -m career_intel.cli discovery scan --company "BlackSky" --max-results 10
python -m career_intel.cli discovery scan --company "IonQ" --max-results 10
python -m career_intel.cli discovery scan --company "Terran Orbital" --max-results 10
python -m career_intel.cli discovery scan-all --max-results 5
```

Those commands are dry-run by default. See `docs/lever_discovery_adapter.md`, `docs/ashby_discovery_adapter.md`, `docs/greenhouse_discovery_adapter.md`, `docs/multi_company_discovery.md`, and `docs/structured_source_coverage_expansion.md`.

Registry `priority` is discovery scan order only. It must not be interpreted as employer quality, desirability, culture, opportunity fit, compensation fit, a blacklist, or a recommendation to prefer one employer over another.

## Adding A Company Safely

1. Start from an existing target company in `config/target_companies.yaml`.
2. Find the official company careers page, not an aggregator result.
3. Record the official careers URL and hostname.
4. Record `discovery_provider` evidence only when it identifies the public listing source a future adapter would inspect.
5. Record `application_ats_provider` separately when the application backend is visible and relevant.
6. Leave unverified provider fields as `unknown`.
7. Leave `source_identifier` blank unless it is known and reviewed.
8. Use `source_policy_status: needs_review` until adapter behavior and source policy are reviewed.
9. Keep runtime state, discovery results, raw postings, private notes, and credentials out of committed config.
10. Run `python -m career_intel.cli sources validate` and `python -m career_intel.cli sources coverage`.

## Public Research Notes

Public web research on July 12, 2026 prioritized official company careers pages and public job-board evidence. No runtime web access was added to the repo.

Seeded official-source references:

- [Anduril Careers](https://www.anduril.com/careers)
- [RTX Careers](https://careers.rtx.com/global/en/)
- [Collins Aerospace Careers at RTX](https://careers.rtx.com/global/en/collins-aerospace)
- [Leidos Careers](https://careers.leidos.com/)
- [MTSI Careers](https://careers.mtsi-va.com/)
- [General Dynamics Mission Systems Careers](https://gdmissionsystems.com/careers)
- [Leonardo DRS Careers](https://careers.leonardodrs.com/)
- [Northrop Grumman Careers](https://www.northropgrumman.com/careers)
- [Lockheed Martin Careers](https://www.lockheedmartin.com/en-us/careers/index.html)
- [L3Harris Careers](https://careers.l3harris.com/en)
- [MITRE Careers](https://careers.mitre.org/)
- [Johns Hopkins APL Careers](https://www.jhuapl.edu/careers)
- [General Atomics Careers](https://www.ga.com/careers/)
- [Epirus Careers](https://www.epirusinc.com/careers)
- [Shield AI Careers](https://shield.ai/careers/)
- [Capella Space Careers](https://www.capellaspace.com/careers)
- [Viasat Careers](https://careers.viasat.com/)
- [CAES Careers](https://careers.caes.com/careers-home/)
- [Reliable Robotics Careers](https://reliable.co/careers)
- [KBR Careers](https://careers.kbr.com/)
- [Boeing Careers](https://jobs.boeing.com/)
- [Booz Allen Careers](https://www.boozallen.com/careers.html)
- [SAIC Careers](https://jobs.saic.com/)
- [CACI Careers](https://careers.caci.com/)
- [BAE Systems Careers](https://careers.baesystems.com/)
- [Peraton Careers](https://www.careers.peraton.com/)
- [AeroVironment Careers](https://www.avinc.com/careers/)
- [AeroVironment Workday job board](https://avav.wd1.myworkdayjobs.com/AVAV)
- [AeroVironment and BlueHalo completion announcement](https://www.avinc.com/2025/05/01/aerovironment-and-bluehalo-complete-transaction-creating-a-global-defense-technology/)
- [Aerospace Corporation Careers](https://www.aero.org/careers)
- [Aerospace Corporation Workday job board](https://aero.wd5.myworkdayjobs.com/External)
- [Shield AI Lever job board](https://jobs.lever.co/shieldai)
- [Lever Postings API documentation](https://github.com/lever/postings-api)
- [Reliable Robotics Ashby job board](https://jobs.ashbyhq.com/reliable-robotics)
- [Ashby Job Postings API documentation](https://developers.ashbyhq.com/docs/public-job-posting-api)
- [Ashby Job Board Embedding](https://www.ashbyhq.com/job-board-embed-examples)
- [CesiumAstro Careers](https://www.cesiumastro.com/careers)
- [CesiumAstro Lever job board](https://jobs.lever.co/CesiumAstro)
- [Slingshot Aerospace Careers](https://www.slingshot.space/careers)
- [Slingshot Aerospace Ashby job board](https://jobs.ashbyhq.com/slingshot-aerospace)
- [Palantir Careers](https://www.palantir.com/careers/)
- [Palantir Lever job board](https://jobs.lever.co/palantir)
- [LeoLabs Careers](https://leolabs.space/careers/)
- [LeoLabs Greenhouse job board](https://job-boards.greenhouse.io/leolabsinc)
- [Anduril Careers](https://www.anduril.com/careers)
- [Anduril Greenhouse job board](https://job-boards.greenhouse.io/andurilindustries)
- [Astranis Careers](https://www.astranis.com/careers)
- [Astranis Greenhouse job board](https://job-boards.greenhouse.io/astranis)
- [BlackSky Careers](https://blacksky.com/company/careers/)
- [BlackSky Greenhouse job board](https://job-boards.greenhouse.io/blacksky)
- [IonQ Careers](https://www.ionq.com/careers)
- [IonQ Greenhouse job board](https://job-boards.greenhouse.io/ionq)
- [Terran Orbital Careers](https://terranorbital.com/careers/)
- [Terran Orbital Greenhouse job board](https://job-boards.greenhouse.io/terranorbitalcorporation)
- [Greenhouse Job Board API documentation](https://developers.greenhouse.io/job-board.html)

BlueHalo is included as a target-company registry placeholder, but a distinct official BlueHalo careers source was not verified. AeroVironment announced completion of the BlueHalo transaction on May 1, 2025, so the registry records `parent_company: AeroVironment` and `shared_source_with: AeroVironment`. The approved AeroVironment Workday source is scanned once while BlueHalo remains a useful technical/business-unit search concept; postings are not relabeled BlueHalo without supporting public text.

Capella Space is also preserved as a separate target identity. Its current branded jobs share IonQ's Greenhouse board, so the registry records `parent_company: IonQ` and `shared_source_with: IonQ` while approving only IonQ for automation. Terran Orbital records its Lockheed Martin parent but retains a distinct Greenhouse source. Aggregator and third-party pages were intentionally not used as canonical sources.

## Adapter Contract

Approved adapters consume the registry conceptually like this:

```python
for entry in registry.automation_ready_entries():
    adapter = adapter_factory(entry.discovery_provider)
    candidates = adapter.discover(entry)
    for candidate in candidates:
        queue.add_candidate(candidate)
```

The current committed implementation includes narrow Lever, Ashby, Greenhouse, Workday, and SuccessFactors adapters driven by approved registry entries. The SuccessFactors adapter is the only HTML parser: it is limited to fixed public search and job paths on three reviewed employer-owned hosts. General-purpose HTML crawling, scheduling, and other providers remain out of scope.

## Current Limitations

- The seeded entries are mostly source-policy `needs_review`; 16 sources are currently automation-ready across Lever, Ashby, Greenhouse, Workday, and SuccessFactors.
- Provider clues are not adapter approval.
- BlueHalo is intentionally disabled as a duplicate source while the approved AeroVironment Workday source covers the shared parent relationship.
- Capella Space is intentionally disabled as a second source because current Capella roles share the approved IonQ board.
- Duplicate domains can be valid for parent/business-unit relationships when documented.
- The registry does not replace target-company scoring configuration.
