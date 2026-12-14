"""Build deterministic static JSON assets for Career Intel Lite (Slice E6.2).

Generates ``web/career_intel_lite/demo-companies.json`` from the curated
``directories/*.yaml`` packs and ``web/career_intel_lite/demo-index.json``
from public-safe synthetic demo postings. Contains zero user data and zero
network requests.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from career_intel.company_directory import load_directory_pack, validate_all_directory_packs
from career_intel.public_job_index import PUBLIC_JOB_INDEX_SCHEMA_VERSION

LITE_DIR = REPO_ROOT / "web" / "career_intel_lite"
LITE_COMPANIES_SCHEMA_VERSION = "1"
FIXED_GENERATED_AT = "2026-06-15T00:00:00Z"


def _shippable_pack_paths(packs_dir: Path, *, require_git: bool) -> list[Path]:
    """Pack files that are tracked by git; untracked local packs never ship.

    The repo's own ``directories/`` must be listable with git (fail closed).
    For an explicitly given folder outside a checkout (e.g. a test fixture),
    every non-symlink ``*.yaml`` file is used.
    """
    candidates = sorted(
        (path for path in Path(packs_dir).glob("*.yaml") if not path.is_symlink()),
        key=lambda path: path.name,
    )
    try:
        result = subprocess.run(
            ["git", "ls-files", "-z", "--", "."],
            cwd=packs_dir,
            capture_output=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        if require_git:
            raise SystemExit(f"Refusing to build Lite assets: cannot list git-tracked packs ({exc}).") from None
        return candidates
    # Paths are relative to packs_dir; only top-level tracked files count.
    tracked = {name for name in result.stdout.decode("utf-8").split("\0") if name and "/" not in name}
    return [path for path in candidates if path.name in tracked]


def build_demo_companies_payload(directories_dir: Path | None = None) -> dict[str, Any]:
    """Serialize all curated public directory packs into a same-origin JSON payload."""
    packs_dir = directories_dir or (REPO_ROOT / "directories")
    packs = tuple(load_directory_pack(path) for path in _shippable_pack_paths(packs_dir, require_git=directories_dir is None))
    # Never ship a pack the repo's own validator rejects (aggregator or
    # non-official careers URLs, duplicates across packs).
    validation = validate_all_directory_packs(packs)
    if validation.error_count:
        problems = "; ".join(
            f"{issue.pack_id}: {issue.message}" for issue in validation.issues if issue.severity == "error"
        )
        raise SystemExit(f"Refusing to build Lite assets: directory packs failed validation: {problems}")
    companies: list[dict[str, Any]] = []
    pack_summaries: list[dict[str, str]] = []

    for pack in packs:
        pack_summaries.append({"pack_id": pack.pack_id, "label": pack.display_name})
        for entry in pack.companies:
            companies.append(
                {
                    "company": entry.canonical_company_name,
                    "pack_id": pack.pack_id,
                    "pack_label": pack.display_name,
                    "mission": entry.mission_summary,
                    "industry_tags": list(entry.industry_tags),
                    "size_band": entry.size_band,
                    "remote_posture": entry.remote_posture,
                    "hub_metros": list(entry.hub_metros),
                    "careers_url": entry.official_careers_url,
                    "board_provider": entry.discovery_provider,
                    "board_ready": entry.has_structured_ats,
                }
            )

    companies.sort(key=lambda item: (item["pack_id"], item["company"].casefold()))
    return {
        "schema_version": LITE_COMPANIES_SCHEMA_VERSION,
        "generated_at": FIXED_GENERATED_AT,
        "packs": pack_summaries,
        "company_count": len(companies),
        "companies": companies,
    }


def build_demo_job_index_payload() -> dict[str, Any]:
    """Build a deterministic, 100% public-safe synthetic demo public job index."""
    postings = [
        {
            "posting_id": "pub-demo-sw-001",
            "company": "Cedar Cloud Systems",
            "pack_id": "fintech_saas",
            "provider": "greenhouse",
            "title": "Staff Platform Engineer (Python & Distributed Systems)",
            "location": "Remote (US)",
            "work_model": "remote",
            "compensation_text": "$215,000 - $250,000 annual salary plus equity",
            "canonical_url": "https://careers.example.com/cedar-cloud/jobs/sw-001",
            "posted_at": "2026-06-10T00:00:00Z",
            "short_excerpt": (
                "Lead Python, Go, PostgreSQL, Kubernetes, and distributed systems architecture "
                "with clear SLOs and zero-downtime data pipelines."
            ),
            "industry_tags": ["cloud", "distributed-systems", "saas"],
            "size_band": "midsize",
            "remote_posture": "remote_first",
        },
        {
            "posting_id": "pub-demo-sw-002",
            "company": "Harbor Ledger",
            "pack_id": "fintech_saas",
            "provider": "ashby",
            "title": "Senior Data Platform Engineer",
            "location": "Austin, TX",
            "work_model": "hybrid",
            "compensation_text": "$190,000 - $220,000",
            "canonical_url": "https://careers.example.com/harbor-ledger/jobs/sw-002",
            "posted_at": "2026-06-08T00:00:00Z",
            "short_excerpt": (
                "Build Kafka streaming ingestion, SQL data models, dbt transformations, "
                "and Python reliability tooling."
            ),
            "industry_tags": ["fintech", "data-platform", "sql"],
            "size_band": "growth",
            "remote_posture": "hybrid",
        },
        {
            "posting_id": "pub-demo-aero-001",
            "company": "Apex Sensor Systems",
            "pack_id": "aerospace_defense",
            "provider": "greenhouse",
            "title": "Principal Radar & Phased-Array Systems Engineer",
            "location": "Reston, VA",
            "work_model": "hybrid",
            "compensation_text": "$225,000 - $265,000",
            "canonical_url": "https://careers.example.com/apex-sensor/jobs/aero-001",
            "posted_at": "2026-06-12T00:00:00Z",
            "short_excerpt": (
                "Lead AESA phased-array modeling, radar detection/tracking algorithms, "
                "RF receiver architecture, MATLAB, and Python simulation analysis."
            ),
            "industry_tags": ["aerospace", "radar", "rf", "systems-engineering"],
            "size_band": "midsize",
            "remote_posture": "hybrid",
        },
        {
            "posting_id": "pub-demo-aero-002",
            "company": "Meridian Space Labs",
            "pack_id": "aerospace_defense",
            "provider": "lever",
            "title": "Staff SATCOM & Ground Systems Architect",
            "location": "Remote (US)",
            "work_model": "remote",
            "compensation_text": "$210,000 - $245,000",
            "canonical_url": "https://careers.example.com/meridian-space/jobs/aero-002",
            "posted_at": "2026-06-06T00:00:00Z",
            "short_excerpt": (
                "Design LEO tracking-layer ground mission processing, MBSE/SysML baselines, "
                "link-budget trade studies, and MATLAB/Python prototypes."
            ),
            "industry_tags": ["space", "satcom", "mbse"],
            "size_band": "midsize",
            "remote_posture": "remote_first",
        },
        {
            "posting_id": "pub-demo-clim-001",
            "company": "Solstice Grid Systems",
            "pack_id": "climate_energy",
            "provider": "greenhouse",
            "title": "Principal Grid Telemetry & Forecasting Engineer",
            "location": "Remote (US)",
            "work_model": "remote",
            "compensation_text": "$195,000 - $230,000",
            "canonical_url": "https://careers.example.com/solstice-grid/jobs/clim-001",
            "posted_at": "2026-06-09T00:00:00Z",
            "short_excerpt": (
                "Architect Python time-series pipelines, Kubernetes telemetry services, "
                "and real-time grid optimization models."
            ),
            "industry_tags": ["climate", "energy", "python", "data-platform"],
            "size_band": "growth",
            "remote_posture": "remote_first",
        },
        {
            "posting_id": "pub-demo-health-001",
            "company": "Meadowbrook Health Tech",
            "pack_id": "healthtech",
            "provider": "ashby",
            "title": "Clinical Operations & Quality Improvement Lead",
            "location": "Boston, MA",
            "work_model": "hybrid",
            "compensation_text": "$145,000 - $175,000",
            "canonical_url": "https://careers.example.com/meadowbrook/jobs/health-001",
            "posted_at": "2026-06-11T00:00:00Z",
            "short_excerpt": (
                "Lead clinical workflow design, EHR integration, patient safety audits, "
                "and quality metrics across outpatient clinics."
            ),
            "industry_tags": ["healthtech", "clinical-operations", "quality"],
            "size_band": "midsize",
            "remote_posture": "hybrid",
        },
        {
            "posting_id": "pub-demo-ops-001",
            "company": "Northstar Logistics Co",
            "pack_id": "fintech_saas",
            "provider": "lever",
            "title": "Director of Business Operations & Strategy",
            "location": "Remote (US)",
            "work_model": "remote",
            "compensation_text": "$170,000 - $205,000 plus annual bonus",
            "canonical_url": "https://careers.example.com/northstar-ops/jobs/ops-001",
            "posted_at": "2026-06-07T00:00:00Z",
            "short_excerpt": (
                "Own annual operating planning, vendor governance, KPI dashboards, "
                "and cross-functional program execution."
            ),
            "industry_tags": ["operations", "strategy", "program-management"],
            "size_band": "growth",
            "remote_posture": "remote_first",
        },
        {
            "posting_id": "pub-demo-rob-001",
            "company": "Redwood Autonomy",
            "pack_id": "robotics_autonomy",
            "provider": "greenhouse",
            "title": "Staff Perception & Sensor Fusion Engineer",
            "location": "Seattle, WA",
            "work_model": "onsite",
            "compensation_text": "",
            "canonical_url": "https://careers.example.com/redwood-autonomy/jobs/rob-001",
            "posted_at": "2026-06-05T00:00:00Z",
            "short_excerpt": (
                "Develop C++ and Python sensor fusion, radar/lidar tracking filters, "
                "and simulation validation harnesses. Compensation not posted."
            ),
            "industry_tags": ["robotics", "autonomy", "sensor-fusion"],
            "size_band": "startup",
            "remote_posture": "onsite",
        },
        {
            "posting_id": "pub-demo-consult-001",
            "company": "Summit Advisory Partners",
            "pack_id": "aerospace_defense",
            "provider": "lever",
            "title": "Principal Systems Architecture Advisor (Contract)",
            "location": "Remote (US)",
            "work_model": "remote",
            "compensation_text": "$145 - $180/hr",
            "canonical_url": "https://careers.example.com/summit-advisory/jobs/con-001",
            "posted_at": "2026-06-13T00:00:00Z",
            "short_excerpt": (
                "Independent consulting engagement supporting RF/radar architecture reviews, "
                "proposal technical volumes, and systems engineering trade studies."
            ),
            "industry_tags": ["consulting", "systems-engineering", "aerospace"],
            "size_band": "small",
            "remote_posture": "remote_first",
        },
        {
            "posting_id": "pub-demo-evergreen-001",
            "company": "Cascade Enterprise Corp",
            "pack_id": "fintech_saas",
            "provider": "greenhouse",
            "title": "General Application — Future Engineering Pipeline",
            "location": "New York, NY",
            "work_model": "onsite",
            "compensation_text": "$120,000 - $150,000",
            "canonical_url": "https://careers.example.com/cascade/jobs/evg-001",
            "posted_at": "2025-11-15T00:00:00Z",
            "short_excerpt": (
                "Evergreen requisition for building a candidate pipeline for future opportunities. "
                "Relocation required; 24/7 primary on-call rotation."
            ),
            "industry_tags": ["enterprise", "general-application"],
            "size_band": "enterprise",
            "remote_posture": "onsite",
        },
    ]

    return {
        "schema_version": PUBLIC_JOB_INDEX_SCHEMA_VERSION,
        "generated_at": FIXED_GENERATED_AT,
        "source_mode": "synthetic_demo",
        "posting_count": len(postings),
        "postings": postings,
    }


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    rendered = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".lite_", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(rendered)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def write_lite_assets(output_dir: Path | None = None) -> tuple[Path, Path]:
    """Generate both same-origin JSON assets for Career Intel Lite."""
    target_dir = output_dir or LITE_DIR
    companies_path = target_dir / "demo-companies.json"
    index_path = target_dir / "demo-index.json"
    _atomic_write_json(companies_path, build_demo_companies_payload())
    _atomic_write_json(index_path, build_demo_job_index_payload())
    return companies_path, index_path


if __name__ == "__main__":
    companies_file, index_file = write_lite_assets()
    print(f"Wrote {companies_file} and {index_file}")
