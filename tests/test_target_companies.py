from datetime import date
from pathlib import Path

from career_intel.report import build_report
from career_intel.score import default_config, parse_opportunity_text, score_opportunity, target_company_matches
from career_intel.target_companies import (
    extract_company_names_from_markdown,
    load_target_companies,
    merge_target_companies_into_scoring_config,
    target_company_terms,
)


def test_loads_committed_profile_and_local_target_companies(tmp_path):
    config_path = tmp_path / "target_companies.yaml"
    local_path = tmp_path / "target_companies_local.md"
    config_path.write_text(
        """scoring:
  strategic_bonus: 20

target_companies:
  core: [General Dynamics Mission Systems, Leonardo DRS]

aliases:
  General Dynamics Mission Systems: [GDMS, General Dynamics]
""",
        encoding="utf-8",
    )
    local_path.write_text("- Private Local Target\n", encoding="utf-8")
    profile_text = """# Profile

## Preferred Companies and Organizations

- Leidos
- MITRE
"""

    loaded = load_target_companies(config_path, profile_text=profile_text, local_path=local_path)
    terms = target_company_terms(loaded)

    assert loaded["scoring"]["strategic_bonus"] == 20
    assert "Leidos" in loaded["target_companies"]["profile_preferred"]
    assert "Private Local Target" in loaded["target_companies"]["local_private"]
    assert "GDMS" in terms["General Dynamics Mission Systems"]


def test_extract_company_names_strips_private_notes():
    names = extract_company_names_from_markdown(
        """# Local private notes

- GDMS — referral note
- RTX - recruiter follow-up
- Applied 2025: Lockheed Martin - rejected
- Company: MITRE
- STR - Systems Technology Research
"""
    )

    assert names == [
        "GDMS",
        "RTX",
        "Lockheed Martin",
        "MITRE",
        "STR - Systems Technology Research",
    ]
    assert all("referral" not in name.lower() for name in names)
    assert all("recruiter" not in name.lower() for name in names)
    assert all("rejected" not in name.lower() for name in names)


def test_target_company_match_boosts_strategic_score():
    target_config = {
        "target_companies": {"core": ["General Dynamics Mission Systems"]},
        "aliases": {"General Dynamics Mission Systems": ["GDMS"]},
        "scoring": {"strategic_bonus": 20},
    }
    config = merge_target_companies_into_scoring_config(default_config(), target_config)
    target = parse_opportunity_text(
        """# Signal Processing Engineer

Company: GDMS
Location: Remote
Salary: $260,000 - $285,000
Opportunity Type: W-2 job

Public-safe posting for signal processing and systems integration.
""",
        Path("target.md"),
    )
    non_target = parse_opportunity_text(
        target.text.replace("Company: GDMS", "Company: Example Systems"),
        Path("non_target.md"),
    )

    scored_target = score_opportunity(target, config)
    scored_non_target = score_opportunity(non_target, config)

    assert scored_target.score.target_company_matches == ["General Dynamics Mission Systems"]
    assert scored_target.score.strategic_career > scored_non_target.score.strategic_career
    assert scored_target.score.total > scored_non_target.score.total


def test_short_aliases_do_not_match_inside_words():
    config = merge_target_companies_into_scoring_config(
        default_config(),
        {
            "target_companies": {
                "core": ["National Instruments", "STR - Systems Technology Research"],
            },
            "aliases": {
                "National Instruments": ["NI"],
                "STR - Systems Technology Research": ["STR"],
            },
        },
    )
    senior_engineering = parse_opportunity_text(
        """# Senior Engineering Role

Company: Example Systems

Public-safe description mentioning senior engineering work.
""",
        Path("senior_engineering.md"),
    )
    strategic_systems = parse_opportunity_text(
        """# Strategic Systems Role

Company: Example Systems

Public-safe description mentioning strategic systems work.
""",
        Path("strategic_systems.md"),
    )

    assert "National Instruments" not in target_company_matches(senior_engineering, config)
    assert "STR - Systems Technology Research" not in target_company_matches(strategic_systems, config)


def test_short_aliases_match_explicit_company_fields():
    config = merge_target_companies_into_scoring_config(
        default_config(),
        {
            "target_companies": {
                "core": ["National Instruments", "STR - Systems Technology Research"],
            },
            "aliases": {
                "National Instruments": ["NI"],
                "STR - Systems Technology Research": ["STR"],
            },
        },
    )
    ni_role = parse_opportunity_text(
        """# RF Test Systems Engineer

Company: NI

Public-safe description for RF test systems.
""",
        Path("ni.md"),
    )
    str_role = parse_opportunity_text(
        """# Radar Systems Engineer

Company: STR

Public-safe description for radar systems.
""",
        Path("str.md"),
    )

    assert target_company_matches(ni_role, config) == ["National Instruments"]
    assert target_company_matches(str_role, config) == ["STR - Systems Technology Research"]


def test_report_includes_target_company_match(tmp_path):
    root = tmp_path
    (root / "config").mkdir()
    (root / "data" / "raw" / "job_posts").mkdir(parents=True)
    (root / "data" / "raw" / "contracting_opportunities").mkdir(parents=True)
    (root / "reports").mkdir()
    (root / "PROFILE.md").write_text("", encoding="utf-8")
    (root / "config" / "scoring.yaml").write_text("", encoding="utf-8")
    (root / "config" / "target_companies.yaml").write_text(
        """target_companies:
  core: [General Dynamics Mission Systems]

aliases:
  General Dynamics Mission Systems: [GDMS]
""",
        encoding="utf-8",
    )
    (root / "data" / "raw" / "job_posts" / "gdms_role.md").write_text(
        """# Principal Radar Systems Engineer

Company: GDMS
Location: Remote
Salary: $260,000 - $285,000
Clearance: Secret
Opportunity Type: W-2 job

Public posting mentioning radar, RF, SATCOM, DSP, Python, MBSE, and systems engineering.
""",
        encoding="utf-8",
    )

    report = build_report(root=root, week="2026-W27", generated_date=date(2026, 7, 3))

    assert "Target company match: General Dynamics Mission Systems" in report
    assert "Target company match" in report
