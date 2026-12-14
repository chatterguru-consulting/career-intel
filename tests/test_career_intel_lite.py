"""Tests for Career Intel Lite static web tier, profile continuity, and JS/Python parity (Slice E6.2)."""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from career_intel.bundle import export_profile_json, import_profile_json
from career_intel.career_preferences import (
    career_preferences_from_profile,
    evaluate_commute_lifestyle,
)
from career_intel.models import Opportunity
from career_intel.score import score_opportunity, scoring_config_from_profile
from career_intel.workspace_profile import save_workspace_profile

REPO_ROOT = Path(__file__).resolve().parents[1]
LITE_DIR = REPO_ROOT / "web" / "career_intel_lite"
NODE_BIN = shutil.which("node")


def _load_build_lite_module():
    spec = importlib.util.spec_from_file_location(
        "build_lite_assets", REPO_ROOT / "tools" / "build_lite_assets.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _run_node_json(script: str) -> object:
    assert NODE_BIN is not None
    proc = subprocess.run(
        [NODE_BIN, "-e", script],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    )
    return json.loads(proc.stdout)


def test_static_assets_have_zero_external_requests_and_no_innerhtml():
    required = (
        "index.html",
        "styles.css",
        "matcher.js",
        "app.js",
        "demo-index.json",
        "demo-companies.json",
        "README.md",
    )
    for filename in required:
        assert (LITE_DIR / filename).is_file(), f"Missing static web asset: {filename}"

    external_load_re = re.compile(
        r"""(?:src|href)\s*=\s*["']https?://|fetch\s*\(\s*["']https?://|@import\s+url\s*\(\s*["']?https?://""",
        re.IGNORECASE,
    )
    for filename in ("index.html", "styles.css", "matcher.js", "app.js"):
        text = (LITE_DIR / filename).read_text(encoding="utf-8")
        assert not external_load_re.search(text), f"External resource load found in {filename}"
        assert "innerHTML" not in text, f"Unsafe innerHTML usage found in {filename}"

    # Verify responsive media query and WCAG skip link / labels exist.
    css = (LITE_DIR / "styles.css").read_text(encoding="utf-8")
    html = (LITE_DIR / "index.html").read_text(encoding="utf-8")
    assert "@media (max-width: 768px)" in css
    assert 'class="skip-link"' in html
    assert 'role="tablist"' in html


def test_generated_json_assets_are_deterministic_and_public_safe(tmp_path):
    builder = _load_build_lite_module()
    dir_override = None if (REPO_ROOT / ".git").exists() else (REPO_ROOT / "directories")
    expected_companies = builder.build_demo_companies_payload(directories_dir=dir_override)
    expected_index = builder.build_demo_job_index_payload()

    actual_companies = json.loads((LITE_DIR / "demo-companies.json").read_text(encoding="utf-8"))
    actual_index = json.loads((LITE_DIR / "demo-index.json").read_text(encoding="utf-8"))
    assert actual_companies == expected_companies
    assert actual_index == expected_index
    assert actual_companies["company_count"] >= 30
    assert actual_index["posting_count"] >= 8

    # Verify E0.3 private-data release gate passes cleanly on web/career_intel_lite/.
    terms_file = tmp_path / "private_terms.txt"
    terms_file.write_text("SECRET_SYNTHETIC_FOUNDER_TOKEN_999\n555-867-5309\n", encoding="utf-8")
    proc = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "tools" / "check_public_safe.py"),
            "--private-list",
            str(terms_file),
            str(LITE_DIR),
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, f"E0.3 gate failed: {proc.stdout}\n{proc.stderr}"


@pytest.mark.skipif(NODE_BIN is None, reason="Node.js is required for JS matcher parity tests")
def test_js_presets_and_python_bundle_profile_json_round_trip(tmp_path):
    presets = _run_node_json(
        """
        const lite = require('./web/career_intel_lite/matcher.js');
        const out = {};
        for (const id of Object.keys(lite.PRESET_PROFILES)) {
          out[id] = lite.normalizeProfile(lite.createDefaultProfile(id));
        }
        console.log(JSON.stringify(out));
        """
    )
    assert isinstance(presets, dict)
    assert set(presets.keys()) >= {
        "software_data",
        "aerospace_rf",
        "healthcare_clinical",
        "operations_business",
        "blank",
    }

    # Every browser-exported preset JSON must validate cleanly via bundle.import_profile_json().
    for preset_id, profile_dict in presets.items():
        parsed = import_profile_json(json.dumps(profile_dict))
        assert parsed.schema_version == "1", f"Preset {preset_id} failed schema check"

        # Round-trip back from desktop bundle.export_profile_json() into JS normalizeProfile().
        ws = tmp_path / f"ws_{preset_id}"
        ws.mkdir()
        save_workspace_profile(parsed, ws / "profile.yaml")
        exported_json = export_profile_json(ws)
        reloaded = _run_node_json(
            f"""
            const lite = require('./web/career_intel_lite/matcher.js');
            const input = {exported_json};
            console.log(JSON.stringify(lite.normalizeProfile(input)));
            """
        )
        assert import_profile_json(json.dumps(reloaded)).to_dict() == parsed.to_dict()


@pytest.mark.skipif(NODE_BIN is None, reason="Node.js is required for JS matcher parity tests")
def test_js_matcher_ranking_parity_with_python_engine_and_company_filters(tmp_path):
    shared_postings = [
        {
            "posting_id": "fixture-strong",
            "company": "Cedar Cloud",
            "title": "Staff Platform Engineer",
            "location": "Remote (US)",
            "work_model": "remote",
            "compensation_text": "$220,000 - $250,000",
            "short_excerpt": "Lead Python, Go, PostgreSQL, Kubernetes, and distributed systems architecture.",
            "industry_tags": ["cloud", "distributed-systems"],
        },
        {
            "posting_id": "fixture-medium-unposted",
            "company": "Harbor Data",
            "title": "Senior Data Platform Engineer",
            "location": "Austin, TX",
            "work_model": "hybrid",
            "compensation_text": "",
            "short_excerpt": "Build Python and SQL analytics pipelines in Austin.",
            "industry_tags": ["data-platform"],
        },
        {
            "posting_id": "fixture-weak-evergreen",
            "company": "Cascade Corp",
            "title": "General Application — Future Operations Pipeline",
            "location": "Miami, FL",
            "work_model": "onsite",
            "compensation_text": "$110,000 - $130,000",
            "short_excerpt": "Evergreen requisition for candidate pipeline. Relocation required; 24/7 primary on-call.",
            "industry_tags": ["enterprise"],
        },
    ]

    js_result = _run_node_json(
        f"""
        const fs = require('fs');
        const lite = require('./web/career_intel_lite/matcher.js');
        const profile = lite.createDefaultProfile('software_data');
        const postings = {json.dumps(shared_postings)};
        const ranked = lite.rankPostings(postings, profile);
        const companies = JSON.parse(fs.readFileSync('./web/career_intel_lite/demo-companies.json', 'utf8')).companies;
        const remoteClimate = lite.filterCompanies(companies, {{ pack_id: 'climate_energy' }});
        console.log(JSON.stringify({{ profile, ranked, climate_count: remoteClimate.length }}));
        """
    )
    assert isinstance(js_result, dict)
    js_order = [item["posting"]["posting_id"] for item in js_result["ranked"]]
    assert js_order == ["fixture-strong", "fixture-medium-unposted", "fixture-weak-evergreen"]
    assert js_result["climate_count"] >= 1

    # Verify unposted pay stays unknown and evergreen posting gets flagged.
    by_id = {item["posting"]["posting_id"]: item for item in js_result["ranked"]}
    assert by_id["fixture-medium-unposted"]["pay_position"] == "unknown"
    assert by_id["fixture-medium-unposted"]["pay_badge"] == "Pay not posted"
    assert by_id["fixture-weak-evergreen"]["freshness_flag"] is not None

    # Score the exact same 3 fixtures with the Python engine using the exact same profile.
    py_profile = import_profile_json(json.dumps(js_result["profile"]))
    prefs = career_preferences_from_profile(py_profile)
    cfg = scoring_config_from_profile(py_profile)
    cfg["career_preferences"] = prefs

    py_scores = []
    for item in shared_postings:
        opp = Opportunity(
            source_path=tmp_path / f"{item['posting_id']}.md",
            title=item["title"],
            company=item["company"],
            location=item["location"],
            remote_status=item["work_model"],
            salary_range=item["compensation_text"],
            clearance="",
            opportunity_type="W-2 job",
            text=item["short_excerpt"],
        )
        scored = score_opportunity(opp, cfg)
        scored.commute_preference = evaluate_commute_lifestyle(opp, prefs)
        py_scores.append((item["posting_id"], scored.score.total))

    py_scores.sort(key=lambda pair: pair[1], reverse=True)
    py_order = [pair[0] for pair in py_scores]
    assert js_order == py_order


@pytest.mark.skipif(NODE_BIN is None, reason="Node.js is required for JS matcher tests")
def test_js_pay_parser_formats_units_and_target_only_position():
    result = _run_node_json(
        """
        const lite = require('./web/career_intel_lite/matcher.js');
        const texts = ['$120,000 - 150,000', 'USD 120000-150000', '120k-150k', '$150k - $180k',
                       '$85/hr', '$70 - $90 per hour', '$9,000 per month', '$2,500/week',
                       'Competitive', '$160,000 base; roughly $77 an hour',
                       '$9,000 USD per month', '$9,000 - $11,000 USD/month', 'Monthly salary: $9,000',
                       '$4,000 biweekly', '$45—$55 USD per hour', '$45 - $55 USD/hr', 'Hourly: $45 - $55',
                       '$75 per hr', '$9,000 per month, Monday-Friday', '$150,000 per year, paid monthly'];
        const parsed = texts.map((t) => lite.parsePostedPay(t));
        const profile = lite.createDefaultProfile('software_data');
        profile.compensation.w2_min = null;
        profile.compensation.w2_target = 200000;
        const below = lite.scorePosting({ posting_id: 'p', title: 'Engineer', company: 'Fixture Co',
          location: 'Remote (US)', work_model: 'remote', compensation_text: '$150,000 - $180,000',
          short_excerpt: 'Python' }, profile);
        console.log(JSON.stringify({ parsed, below: below.pay_position }));
        """
    )
    assert isinstance(result, dict)
    parsed = result["parsed"]
    for item in parsed[:4]:
        assert item["status"] == "posted" and item["unit"] == "annual"
    assert (parsed[0]["floor"], parsed[0]["ceiling"]) == (120000, 150000)
    assert (parsed[1]["floor"], parsed[1]["ceiling"]) == (120000, 150000)
    assert (parsed[2]["floor"], parsed[2]["ceiling"]) == (120000, 150000)
    assert (parsed[3]["floor"], parsed[3]["ceiling"]) == (150000, 180000)
    assert parsed[4]["unit"] == "hourly" and parsed[4]["floor"] == 85
    assert parsed[5]["unit"] == "hourly" and (parsed[5]["floor"], parsed[5]["ceiling"]) == (70, 90)
    # Monthly and weekly pay is never compared against an annual target.
    assert parsed[6]["status"] == "unknown" and "per month" in parsed[6]["display"]
    assert parsed[7]["status"] == "unknown" and "per week" in parsed[7]["display"]
    assert parsed[8]["status"] == "unknown"
    # An annual salary that later mentions an hourly equivalent stays annual.
    assert parsed[9]["unit"] == "annual" and parsed[9]["floor"] == 160000
    # A currency code before the unit, or the unit stated before the amount.
    for item in parsed[10:14]:
        assert item["status"] == "unknown" and "not compared" in item["display"]
    assert "per two weeks" in parsed[13]["display"]
    for item in parsed[14:17]:
        assert item["unit"] == "hourly" and (item["floor"], item["ceiling"]) == (45, 55)
    assert parsed[17]["unit"] == "hourly" and parsed[17]["floor"] == 75
    # The label names the matched unit ("Monday" is not "per day").
    assert "per month" in parsed[18]["display"]
    assert parsed[19]["unit"] == "annual" and parsed[19]["floor"] == 150000
    # With only a target set, pay under it is "below target", not "above floor".
    assert result["below"] == "below_target"


@pytest.mark.skipif(NODE_BIN is None, reason="Node.js is required for JS matcher tests")
def test_js_skill_matching_is_whole_term_and_role_words_keep_stems():
    result = _run_node_json(
        """
        const lite = require('./web/career_intel_lite/matcher.js');
        const profile = lite.createDefaultProfile('software_data');
        const base = { posting_id: 'p', company: 'Fixture Co', location: 'Remote (US)',
          work_model: 'remote', compensation_text: '' };
        const falsePos = lite.scorePosting({ ...base, title: 'Algorithms Researcher',
          short_excerpt: 'Design algorithms and maintain PostgreSQL-free ergonomics.' }, profile);
        const truePos = lite.scorePosting({ ...base, title: 'Engineer',
          short_excerpt: 'Write Go services; tune SQL queries and PostgreSQL.' }, profile);
        const onsite = lite.createDefaultProfile('software_data');
        onsite.geography.remote_preference = 'onsite_preferred';
        const remoteForOnsite = lite.scorePosting({ ...base, title: 'Engineer', short_excerpt: 'Python' }, onsite);
        const rf = lite.createDefaultProfile('aerospace_rf');
        rf.target_role_families = ['Systems Architect'];
        const stem = lite.scorePosting({ ...base, title: 'Principal Systems Architecture Advisor',
          short_excerpt: '' }, rf);
        const noStem = lite.scorePosting({ ...base, title: 'Principal Program Advisor', short_excerpt: '' }, rf);
        console.log(JSON.stringify({ falsePos: falsePos.matched_skills, truePos: truePos.matched_skills,
          tradeoffs: remoteForOnsite.tradeoffs, stem: stem.breakdown, noStem: noStem.breakdown }));
        """
    )
    assert isinstance(result, dict)
    false_pos = [s.lower() for s in result["falsePos"]]
    assert "go" not in false_pos  # "algorithms" must not match "Go"
    assert "sql" not in false_pos  # "PostgreSQL" must not match "SQL"
    true_pos = [s.lower() for s in result["truePos"]]
    assert {"go", "sql", "postgresql"} <= set(true_pos)
    # Like the Python engine, a remote role is not a tradeoff for an onsite preference.
    assert not any("prefers onsite" in str(t) for t in result["tradeoffs"])
    # Role words keep word stems: "Architect" matches "Architecture".
    assert result["stem"]["skills"] > result["noStem"]["skills"]


def test_lite_builder_refuses_invalid_packs(tmp_path):
    mod = _load_build_lite_module()
    packs = tmp_path / "directories"
    packs.mkdir()
    # Start from a shipped pack, then point one company at an aggregator.
    source = (REPO_ROOT / "directories" / "aerospace_defense.yaml").read_text(encoding="utf-8")
    assert "https://www.anduril.com/careers/" in source
    (packs / "aerospace_defense.yaml").write_text(
        source.replace("https://www.anduril.com/careers/", "https://www.linkedin.com/company/fixture/jobs/"),
        encoding="utf-8",
    )
    with pytest.raises(SystemExit, match="failed validation"):
        mod.build_demo_companies_payload(packs)


def test_lite_builder_fails_closed_without_git_for_repo_packs(monkeypatch):
    mod = _load_build_lite_module()

    def no_git(*args, **kwargs):
        raise OSError("git not available")

    monkeypatch.setattr(mod.subprocess, "run", no_git)
    with pytest.raises(SystemExit, match="cannot list git-tracked packs"):
        mod.build_demo_companies_payload()
