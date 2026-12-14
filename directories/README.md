# Curated Multi-Industry Company Directory Packs

**Upkeep Owner:** Chatterguru Consulting LLC (Directory Maintenance)  
**Schema Version:** `1`

These modular YAML packs power Career Intel's offline **Company Explorer** and
shared public job index (**Epic 3**), helping job seekers discover strong,
mission-driven, and specialized employers well beyond the handful of famous
names promoted by ad-driven aggregators.

## Packs Included

| Pack File | Industry Focus |
|---|---|
| `aerospace_defense.yaml` | Defense tech, space launch, Earth observation, and aerospace systems |
| `climate_energy.yaml` | Geothermal, grid storage, fusion, clean compute, and electrification |
| `robotics_autonomy.yaml` | Autonomous drones, maritime autonomy, simulation, and humanoid/industrial robotics |
| `healthtech.yaml` | Precision medicine, computational biology, oncology data, and modern care delivery |
| `fintech_saas.yaml` | Cloud infrastructure, developer tooling, networking, and financial software |
| `national_labs_research.yaml` | Federally funded R&D centers (FFRDCs) and U.S. national laboratories |

## Guardrails & Policy Rules

1. **Official employer sites only:** Every `official_careers_url` MUST be an HTTPS URL hosted on the employer's official domain (or verified official public job board). Aggregator domains (LinkedIn, Indeed, Glassdoor, ZipRecruiter, Monster, etc.) are strictly rejected by `validate_directory_pack`.
2. **Human verification before automation:** Directory entries start with `verification_status: catalog_seeded`. Adding an employer to a user watchlist drafts a `needs_review` entry with `enabled: false` until verified.
3. **Ongoing freshness:** Scheduled directory health checks (**Slice E3.2**) re-verify every URL and flag stale or moved career pages rather than silently dropping them. Run `python tools/check_directory_health.py` (weekly is enough); it writes `reports/directory_health.json` and `.md`, which git ignores. Statuses: `live`; `moved` (redirected to another host or permanently to another path); `dead` (404/410 or the host name no longer resolves); `policy_blocked` (401/403/429/451, or a redirect onto an aggregator, a private address or a non-standard port); `error` (timeouts, TLS or server errors; recheck before editing the pack). Every non-`live` entry is flagged for the upkeep owner.
4. **Board identifiers are checked, not guessed:** a `discovery_provider` with an
   adapter (Greenhouse, Lever, Ashby, Workday, iCIMS, SuccessFactors) must come with
   the employer's `source_identifier`. When the board is not known, use
   `custom_careers_page`. Every Greenhouse, Lever and Ashby identifier here was last
   checked against that provider's public job-board API on 2026-12-04.
