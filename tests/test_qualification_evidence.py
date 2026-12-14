from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from career_intel.discovery import DiscoveryCandidate, candidate_to_dict
from career_intel.qualification_evidence import (
    MAX_ANALYSIS_CONTENT,
    MAX_CATALOG_BYTES,
    MAX_REQUIREMENTS_PER_TYPE,
    QualificationEvidenceError,
    analyze_candidate_qualifications,
    load_qualification_evidence_catalog,
    qualification_review_order_key,
)


def _candidate(content: str) -> DiscoveryCandidate:
    return DiscoveryCandidate(
        candidate_id="fake-qualification-001",
        title="Principal Fake Radar Systems Engineer",
        company="Example Space Systems",
        public_content=content,
        public_content_available=True,
        short_excerpt="Fake public-safe opportunity excerpt.",
    )


def _catalog(root: Path):
    return load_qualification_evidence_catalog(
        root / "examples" / "demo_workspace" / "config" / "qualification_evidence.yaml"
    )


def _fake_config():
    return {
        "schema_version": "1",
        "capabilities": [
            {
                "id": "fake_radar",
                "display_name": "Fake radar evidence",
                "evidence_state": "evidence_found",
                "match_terms": ["radar"],
                "evidence_anchors": ["MASTER_RESUME: Fake public-safe radar evidence."],
                "cautions": ["Verify exact fake scope."],
            },
            {
                "id": "quantified_experience",
                "display_name": "Fake quantified experience",
                "evidence_state": "verification_required",
                "match_terms": ["years of experience"],
                "evidence_anchors": [
                    "PROFILE: Fake overall experience needs scoped verification."
                ],
                "cautions": ["Verify years in the exact fake scope."],
            },
        ],
    }


def _write_config(path: Path, config=None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(config or _fake_config(), sort_keys=False),
        encoding="utf-8",
    )
    return path


def test_repository_catalog_is_valid_and_public_safe():
    root = Path(__file__).resolve().parents[1]

    catalog = _catalog(root)

    assert catalog.schema_version == "1"
    assert catalog.capability("radar_tracking") is not None
    assert catalog.capability("clearance_current_status").evidence_state == (
        "verification_required"
    )
    assert all(
        anchor.startswith(("MASTER_RESUME:", "PROFILE:", "resume_angles:"))
        for capability in catalog.capabilities
        for anchor in capability.evidence_anchors
    )


def test_qualification_review_order_keeps_missing_analysis_unknown():
    fully_evidenced = qualification_review_order_key(
        analysis_available=True,
        required_count=3,
        unresolved_required_count=0,
    )
    one_gap_more_evidence = qualification_review_order_key(
        analysis_available=True,
        required_count=5,
        unresolved_required_count=1,
    )
    one_gap_less_evidence = qualification_review_order_key(
        analysis_available=True,
        required_count=2,
        unresolved_required_count=1,
    )
    no_requirements = qualification_review_order_key(
        analysis_available=True,
        required_count=0,
        unresolved_required_count=0,
    )
    unavailable = qualification_review_order_key(
        analysis_available=False,
        required_count=0,
        unresolved_required_count=0,
    )

    assert fully_evidenced < one_gap_more_evidence < one_gap_less_evidence
    assert no_requirements[0] is True
    assert unavailable[0] is True
    assert no_requirements == unavailable


def test_required_and_preferred_sections_are_extracted_separately():
    root = Path(__file__).resolve().parents[1]
    candidate = _candidate(
        """
Responsibilities:
- Lead fake public-safe design reviews.
- Coordinate a multidisciplinary team.

Required Qualifications:
- Bachelor's degree in electrical engineering.
- 10+ years of experience with radar and sensor performance.
- Active Secret clearance.

Preferred Qualifications:
- MATLAB and Python experience preferred.
- Experience with JPDA or MHT is a plus.

Benefits:
- Fake public-safe benefits.
"""
    )
    before = candidate_to_dict(candidate)

    result = analyze_candidate_qualifications(candidate, _catalog(root))

    assert [item.statement for item in result.required] == [
        "Bachelor's degree in electrical engineering.",
        "10+ years of experience with radar and sensor performance.",
        "Active Secret clearance.",
    ]
    assert [item.statement for item in result.preferred] == [
        "MATLAB and Python experience preferred.",
        "Experience with JPDA or MHT is a plus.",
    ]
    assert all("Lead fake" not in item.statement for item in result.requirements)
    assert all(
        "benefits" not in item.statement.casefold() for item in result.requirements
    )
    assert candidate_to_dict(candidate) == before


def test_evidence_states_are_conservative_and_explainable():
    root = Path(__file__).resolve().parents[1]
    result = analyze_candidate_qualifications(
        _candidate(
            """
Required Qualifications:
- Radar systems engineering and MATLAB.
- Production C++ in a large codebase.
- Active TS/SCI with polygraph.
- 12 years using a specialized fake tool.
- 10 years of systems engineering experience.
- Kubernetes administration.
"""
        ),
        _catalog(root),
    )
    by_text = {item.statement: item for item in result.required}

    radar = by_text["Radar systems engineering and MATLAB."]
    assert radar.evidence_state == "evidence_found"
    assert {"radar_tracking", "matlab"} <= set(radar.capability_ids)
    assert radar.evidence_anchors

    cpp = by_text["Production C++ in a large codebase."]
    assert cpp.evidence_state == "partial_evidence"
    assert {"cpp", "production_software"} <= set(cpp.capability_ids)
    assert any("production" in caution.casefold() for caution in cpp.cautions)

    clearance = by_text["Active TS/SCI with polygraph."]
    assert clearance.evidence_state == "verification_required"
    assert clearance.capability_ids == ("clearance_current_status",)

    years = by_text["12 years using a specialized fake tool."]
    assert years.evidence_state == "verification_required"
    assert "quantified_experience" in years.capability_ids

    scoped_years = by_text["10 years of systems engineering experience."]
    assert scoped_years.evidence_state == "verification_required"
    assert {"systems_architecture", "quantified_experience"} <= set(
        scoped_years.capability_ids
    )

    unknown = by_text["Kubernetes administration."]
    assert unknown.evidence_state == "no_configured_evidence"
    assert unknown.evidence_anchors == ()
    assert "do not infer" in unknown.cautions[0].casefold()
    assert result.unresolved_required_count == 5

    compound = analyze_candidate_qualifications(
        _candidate("Required Qualifications:\n- Python and Kubernetes administration."),
        _catalog(root),
    ).required[0]
    assert compound.evidence_state == "partial_evidence"
    assert compound.capability_ids == ("python",)
    assert any("every clause" in caution for caution in compound.cautions)

    three_clauses = analyze_candidate_qualifications(
        _candidate(
            "Required Qualifications:\n- Radar, Kubernetes administration, and MATLAB."
        ),
        _catalog(root),
    ).required[0]
    assert three_clauses.evidence_state == "partial_evidence"
    assert {"radar_tracking", "matlab"} == set(three_clauses.capability_ids)

    one_capability = analyze_candidate_qualifications(
        _candidate("Required Qualifications:\n- Radar and sensor performance."),
        _catalog(root),
    ).required[0]
    assert one_capability.evidence_state == "evidence_found"
    assert one_capability.capability_ids == ("radar_tracking",)

    spanning_phrase = analyze_candidate_qualifications(
        _candidate("Required Qualifications:\n- Modeling and simulation."),
        _catalog(root),
    ).required[0]
    assert spanning_phrase.evidence_state == "evidence_found"
    assert spanning_phrase.capability_ids == ("modeling_simulation",)


def test_explicit_sentences_work_without_sections_but_unrelated_prose_does_not():
    root = Path(__file__).resolve().parents[1]
    result = analyze_candidate_qualifications(
        _candidate(
            "Example Space Systems builds fake public-safe products. "
            "Applicants must have systems engineering experience. "
            "Python is preferred. "
            "The team has operated for 25 years. "
            "Our company has twenty years of experience building fake products. "
            "Eight to ten years of experience with radar. "
            "Salary reporting is required by local law."
        ),
        _catalog(root),
    )

    assert [item.statement for item in result.required] == [
        "Applicants must have systems engineering experience.",
        "Eight to ten years of experience with radar.",
    ]
    assert result.required[1].evidence_state == "verification_required"
    assert [item.statement for item in result.preferred] == ["Python is preferred."]
    assert all(
        "operated for 25 years" not in item.statement for item in result.requirements
    )
    assert all(
        "company has twenty years" not in item.statement.casefold()
        for item in result.requirements
    )


def test_heading_prefixes_and_cpp_versions_do_not_break_conservative_matching():
    root = Path(__file__).resolve().parents[1]
    result = analyze_candidate_qualifications(
        _candidate(
            """
Qualifications Summary
This paragraph describes the employer rather than a requirement.

Required Qualifications:
- Experience implementing fake analysis in C++17.
"""
        ),
        _catalog(root),
    )

    assert [item.statement for item in result.required] == [
        "Experience implementing fake analysis in C++17."
    ]
    assert result.required[0].evidence_state == "partial_evidence"
    assert "cpp" in result.required[0].capability_ids


def test_responsibility_sections_do_not_promote_must_language():
    root = Path(__file__).resolve().parents[1]
    result = analyze_candidate_qualifications(
        _candidate(
            """
What You'll Do:
- Must coordinate fake design reviews.
- Must prepare public-safe briefings.

Minimum Qualifications:
- Systems engineering experience.
"""
        ),
        _catalog(root),
    )

    assert [item.statement for item in result.required] == [
        "Systems engineering experience."
    ]


def test_unrecognized_later_sections_stop_requirement_inheritance():
    root = Path(__file__).resolve().parents[1]
    result = analyze_candidate_qualifications(
        _candidate(
            """
Required Qualifications:
- Python.

Company Overview:
- Radar is part of the employer's fake public-safe product description.

Our Award-Winning Culture
- MATLAB appears in a fake marketing statement.

Preferred Qualifications:
- Systems engineering.
"""
        ),
        _catalog(root),
    )

    assert [item.statement for item in result.required] == ["Python."]
    assert [item.statement for item in result.preferred] == ["Systems engineering."]


def test_common_security_and_desired_skill_headings_are_classified():
    root = Path(__file__).resolve().parents[1]
    result = analyze_candidate_qualifications(
        _candidate(
            """
Security Clearance Requirements:
- Ability to obtain and maintain a Secret clearance.

Desired Skills:
- Python.
"""
        ),
        _catalog(root),
    )

    assert result.required[0].evidence_state == "verification_required"
    assert result.required[0].capability_ids == ("clearance_current_status",)
    assert result.preferred[0].statement == "Python."
    assert result.preferred[0].evidence_state == "evidence_found"


def test_common_large_employer_heading_variants_are_supported():
    root = Path(__file__).resolve().parents[1]
    result = analyze_candidate_qualifications(
        _candidate(
            """
What You’ll Bring:
- Systems engineering and radar experience.

Qualifications We Prefer:
- MATLAB.

Compensation and Benefits:
- Salary range required by local law.
"""
        ),
        _catalog(root),
    )

    assert [item.statement for item in result.required] == [
        "Systems engineering and radar experience."
    ]
    assert [item.statement for item in result.preferred] == ["MATLAB."]


def test_results_and_content_are_strictly_bounded():
    root = Path(__file__).resolve().parents[1]
    bullets = "\n".join(
        f"- Fake requirement {index} must have radar experience."
        for index in range(MAX_REQUIREMENTS_PER_TYPE + 8)
    )
    content = (
        "Required Qualifications:\n"
        + bullets
        + "\n"
        + ("x" * (MAX_ANALYSIS_CONTENT + 2000))
    )

    result = analyze_candidate_qualifications(_candidate(content), _catalog(root))

    assert len(result.required) == MAX_REQUIREMENTS_PER_TYPE
    assert all(len(item.statement) <= 500 for item in result.requirements)
    assert any("capped" in warning for warning in result.warnings)
    assert any("truncated" in warning for warning in result.warnings)


@pytest.mark.parametrize(
    ("mutator", "message"),
    [
        (
            lambda config: config.update(schema_version="2"),
            "schema version",
        ),
        (
            lambda config: config["capabilities"].append(
                dict(config["capabilities"][0])
            ),
            "duplicated",
        ),
        (
            lambda config: config["capabilities"][0].update(evidence_state="qualified"),
            "invalid evidence state",
        ),
        (
            lambda config: config["capabilities"][0].update(
                evidence_anchors=["https://private.example/evidence"]
            ),
            "unsafe evidence anchor",
        ),
        (
            lambda config: config["capabilities"][0].update(
                cautions=["Contact fake.person@example.com for proof."]
            ),
            "unsafe catalog text",
        ),
        (
            lambda config: config["capabilities"][0].update(match_terms=["x"] * 25),
            "bounded list",
        ),
        (
            lambda config: config["capabilities"][0].update(
                unsupported_private_field="fake"
            ),
            "unsupported fields",
        ),
    ],
)
def test_catalog_validation_rejects_unsafe_or_malformed_values(
    tmp_path, mutator, message
):
    config = _fake_config()
    mutator(config)
    path = _write_config(tmp_path / "qualification_evidence.yaml", config)

    with pytest.raises(QualificationEvidenceError, match=message):
        load_qualification_evidence_catalog(path)


def test_missing_and_malformed_catalog_errors_are_controlled(tmp_path):
    with pytest.raises(QualificationEvidenceError, match="missing"):
        load_qualification_evidence_catalog(tmp_path / "missing.yaml")

    malformed = tmp_path / "malformed.yaml"
    malformed.write_text("{", encoding="utf-8")
    with pytest.raises(QualificationEvidenceError, match="malformed"):
        load_qualification_evidence_catalog(malformed)

    oversized = tmp_path / "oversized.yaml"
    oversized.write_text("x" * (MAX_CATALOG_BYTES + 1), encoding="utf-8")
    with pytest.raises(QualificationEvidenceError, match="oversized"):
        load_qualification_evidence_catalog(oversized)


def test_refreshed_rf_aesa_sdr_hfss_and_architecture_evidence_matches_deterministically():
    root = Path(__file__).resolve().parents[1]
    catalog = _catalog(root)

    for capability_id in (
        "aesa_phased_array",
        "sdr_receiver_architecture",
        "hfss_em_simulation",
        "radar_tracking",
        "systems_architecture",
    ):
        capability = catalog.capability(capability_id)
        assert capability is not None
        assert capability.evidence_state == "evidence_found"
        assert capability.evidence_anchors

    candidate = _candidate(
        """
Required Qualifications:
- Experience with HFSS electromagnetic simulation output analysis.
- Software-defined radio and receiver architectures.
- AESA phased-array beam steering, beam-pattern analysis, array calibration, and G/T assessment.
- End-to-end radar architecture and system performance analysis.
- Radar performance analysis covering waveform selection, detector performance, and tracker performance.
"""
    )
    first = analyze_candidate_qualifications(candidate, catalog)
    second = analyze_candidate_qualifications(candidate, catalog)
    assert first == second

    by_text = {item.statement: item for item in first.required}
    assert (
        "hfss_em_simulation"
        in by_text[
            "Experience with HFSS electromagnetic simulation output analysis."
        ].capability_ids
    )
    assert by_text[
        "Software-defined radio and receiver architectures."
    ].capability_ids == ("sdr_receiver_architecture",)
    assert (
        "aesa_phased_array"
        in by_text[
            "AESA phased-array beam steering, beam-pattern analysis, array calibration, and G/T assessment."
        ].capability_ids
    )
    assert (
        "systems_architecture"
        in by_text[
            "End-to-end radar architecture and system performance analysis."
        ].capability_ids
    )
    assert (
        "radar_tracking"
        in by_text[
            "Radar performance analysis covering waveform selection, detector performance, and tracker performance."
        ].capability_ids
    )
    assert all(item.evidence_state == "evidence_found" for item in first.required)
