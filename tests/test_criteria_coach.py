"""Tests for Criteria Coach Q&A, strict JSON schema, and confirmed profile diff (Slice E4.2)."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from career_intel.criteria_coach import (
    MAX_RATIONALE_CHARS,
    CriteriaCoachError,
    build_coach_prompt_payload,
    apply_criteria_coach_diff,
    parse_coach_response_json,
    propose_criteria_coach_diff,
)
from career_intel.workspace_profile import (
    CompensationTargets,
    GeographyProfile,
    WorkspaceProfile,
    load_workspace_profile,
    save_workspace_profile,
)


def _base_profile() -> WorkspaceProfile:
    return WorkspaceProfile(
        display_name="Devon Park",
        target_role_families=("Senior Systems Engineer",),
        domains=("Python",),
        geography=GeographyProfile(
            region_label="Austin Metro",
            home_zones=("Austin",),
            remote_preference="hybrid_preferred",
            relocation_policy="avoid",
        ),
        compensation=CompensationTargets(w2_min=180_000, w2_target=210_000),
        source_kind="profile_yaml",
    )


def test_mock_model_strict_schema_and_mandatory_diff_approval(tmp_path):
    profile = _base_profile()
    profile_path = save_workspace_profile(profile, tmp_path / "profile.yaml")
    before_bytes = profile_path.read_bytes()

    def _mock_model(prompt_json: str) -> str:
        assert "climate" in prompt_json.casefold()
        return json.dumps(
            {
                "target_role_families": ["Principal Technical Lead", "Staff Climate Systems Engineer"],
                "domains": ["Climate Modeling", "Space Ground Systems"],
                "dealbreakers": ["Mandatory on-site lab work"],
                "remote_preference": "remote_only",
                "w2_min": 200_000,
                "w2_target": 240_000,
                "rationale": "Shifts toward remote technical leadership in climate and space.",
            }
        )

    diff = propose_criteria_coach_diff(
        profile,
        "I'm burned out on lab work and want remote technical leadership in climate or space.",
        model_fn=_mock_model,
    )
    assert diff.source_mode == "ai_assisted"
    assert diff.has_changes is True
    assert "remote_only" in diff.unified_yaml_diff
    changed_paths = {d.field_path for d in diff.field_diffs}
    assert {"domains", "dealbreakers", "geography.remote_preference", "compensation.w2_min"} <= changed_paths

    # Unconfirmed apply MUST raise and leave profile.yaml untouched byte-for-byte.
    with pytest.raises(CriteriaCoachError, match="Explicit diff approval"):
        apply_criteria_coach_diff(tmp_path, diff, confirmed=False)
    assert profile_path.read_bytes() == before_bytes

    # Confirmed apply writes atomically and preserves existing items alongside additions.
    updated = apply_criteria_coach_diff(tmp_path, diff, confirmed=True)
    assert "Python" in updated.domains
    assert "Climate Modeling" in updated.domains
    assert updated.geography.remote_preference == "remote_only"
    assert updated.compensation.w2_min == 200_000
    assert load_workspace_profile(tmp_path).geography.remote_preference == "remote_only"


def test_offline_fallback_and_strict_schema_rejection():
    profile = _base_profile()

    # Offline fallback works with zero model callback.
    offline_diff = propose_criteria_coach_diff(
        profile,
        "I'm burned out on lab work and want remote technical leadership in climate or space.",
        model_fn=None,
    )
    assert offline_diff.source_mode == "offline_rule_based"
    assert offline_diff.after_profile.geography.remote_preference == "remote_only"
    assert any("Climate" in d for d in offline_diff.after_profile.domains)
    assert any("Space" in d for d in offline_diff.after_profile.domains)
    assert any("lab work" in db.casefold() for db in offline_diff.after_profile.dealbreakers)

    # Strict schema rejects unknown keys, invalid enums, and non-JSON responses.
    with pytest.raises(CriteriaCoachError, match="unsupported keys"):
        parse_coach_response_json('{"domains": ["Python"], "api_key": "nope"}')
    with pytest.raises(CriteriaCoachError, match="remote_preference"):
        parse_coach_response_json('{"remote_preference": "teleport"}')
    with pytest.raises(CriteriaCoachError, match="w2_min cannot exceed"):
        parse_coach_response_json('{"w2_min": 250000, "w2_target": 200000}')
    with pytest.raises(CriteriaCoachError, match="not valid JSON"):
        parse_coach_response_json("Sure, here are some ideas!")


# --- Review fixes -----------------------------------------------------------

_ALLOWED_EVIDENCE_FIELDS_SNAPSHOT = frozenset(
    {
        "workflow",
        "instruction",
        "approved_profile_summary",
        "approved_capabilities",
        "approved_evidence_anchors",
        "posting_summary",
        "posting_requirements",
        "target_role",
        "target_company",
    }
)


def test_apply_refuses_when_profile_changed_since_diff(tmp_path):
    profile = _base_profile()
    profile_path = save_workspace_profile(profile, tmp_path / "profile.yaml")
    diff = propose_criteria_coach_diff(profile, "I want remote work in climate.")

    # The user edits profile.yaml after the diff was proposed.
    edited = replace(profile, domains=("Python", "Rust"))
    save_workspace_profile(edited, profile_path)
    edited_bytes = profile_path.read_bytes()

    with pytest.raises(CriteriaCoachError, match="changed on disk"):
        apply_criteria_coach_diff(tmp_path, diff, confirmed=True)
    assert profile_path.read_bytes() == edited_bytes


def test_apply_writes_to_existing_config_profile_location(tmp_path):
    profile = _base_profile()
    config_path = save_workspace_profile(profile, tmp_path / "config" / "profile.yaml")
    diff = propose_criteria_coach_diff(profile, "I want remote work in climate.")

    updated = apply_criteria_coach_diff(tmp_path, diff, confirmed=True)
    assert not (tmp_path / "profile.yaml").exists()
    assert updated.geography.remote_preference == "remote_only"
    assert "remote_only" in config_path.read_text(encoding="utf-8")


def test_apply_creates_root_profile_when_none_exists(tmp_path):
    current = load_workspace_profile(tmp_path)
    diff = propose_criteria_coach_diff(current, "I want remote work in climate.")
    apply_criteria_coach_diff(tmp_path, diff, confirmed=True)
    assert (tmp_path / "profile.yaml").exists()


def _open_remote_profile() -> WorkspaceProfile:
    base = _base_profile()
    return replace(base, geography=replace(base.geography, remote_preference="open"))


@pytest.mark.parametrize(
    ("goals", "expected_remote"),
    [
        ("I do not want remote work; I prefer hybrid", "hybrid_preferred"),
        ("I don't want fully remote roles", "open"),
        ("No remote roles for me", "open"),
        ("I want remote work", "remote_only"),
        ("Fully remote please", "remote_only"),
        ("Remote is fine", "remote_first"),
        ("I prefer hybrid", "hybrid_preferred"),
    ],
)
def test_offline_parser_respects_negation_for_remote(goals, expected_remote):
    diff = propose_criteria_coach_diff(_open_remote_profile(), goals)
    assert diff.after_profile.geography.remote_preference == expected_remote


def test_offline_parser_respects_negation_for_roles():
    diff = propose_criteria_coach_diff(
        _base_profile(), "I never want to be a manager or director again"
    )
    roles = diff.after_profile.target_role_families
    assert "Engineering Manager" not in roles
    assert "Engineering Director" not in roles

    positive = propose_criteria_coach_diff(
        _base_profile(), "I want to be a manager or director next"
    )
    assert "Engineering Manager" in positive.after_profile.target_role_families
    assert "Engineering Director" in positive.after_profile.target_role_families


def test_offline_parser_respects_negation_for_domains():
    diff = propose_criteria_coach_diff(_base_profile(), "Not interested in AI or security roles")
    domains = diff.after_profile.domains
    assert "Applied AI / ML" not in domains
    assert "Security Engineering" not in domains

    positive = propose_criteria_coach_diff(_base_profile(), "Interested in AI or security roles")
    assert "Applied AI / ML" in positive.after_profile.domains
    assert "Security Engineering" in positive.after_profile.domains

    # A negation in an earlier clause does not suppress a later affirmed keyword.
    mixed = propose_criteria_coach_diff(
        _base_profile(), "Avoid fintech, but I love robotics and space"
    )
    assert "Fintech" not in mixed.after_profile.domains
    assert "Robotics & Autonomy" in mixed.after_profile.domains
    assert "Space Systems" in mixed.after_profile.domains


def test_model_rationale_is_capped():
    proposal = parse_coach_response_json(json.dumps({"rationale": "x" * 5000}))
    assert len(proposal.rationale) <= MAX_RATIONALE_CHARS


def test_pay_decrease_is_flagged_in_diff():
    def _lower_pay(_prompt: str) -> str:
        return json.dumps({"w2_min": 150_000, "w2_target": 200_000})

    diff = propose_criteria_coach_diff(_base_profile(), "Open to lower pay", model_fn=_lower_pay)
    assert any("compensation.w2_min" in w for w in diff.warnings)
    assert any("compensation.w2_target" in w for w in diff.warnings)
    assert diff.to_dict()["warnings"] == list(diff.warnings)

    def _higher_pay(_prompt: str) -> str:
        return json.dumps({"w2_min": 200_000, "w2_target": 240_000})

    up = propose_criteria_coach_diff(_base_profile(), "Aim higher", model_fn=_higher_pay)
    assert up.warnings == ()


def test_prompt_payload_keys_fit_ai_provider_allowlist():
    payload = build_coach_prompt_payload(_base_profile(), "I want remote work in climate.")
    assert set(payload) <= _ALLOWED_EVIDENCE_FIELDS_SNAPSHOT


# --- Review round 2 ---------------------------------------------------------


@pytest.mark.parametrize(
    ("goals", "expected_remote"),
    [
        ("I wouldn't want remote work. Hybrid please.", "hybrid_preferred"),
        ("Doesn't have to be remote, hybrid works", "hybrid_preferred"),
        ("Remote isn't important to me; hybrid is fine", "hybrid_preferred"),
        ("Remote not required; hybrid is fine", "hybrid_preferred"),
        ("I'd hate to be remote; hybrid is ideal", "hybrid_preferred"),
        ("Hybrid preferred over remote", "hybrid_preferred"),
        ("Anything except remote", "open"),
        ("Anything other than remote", "open"),
        ("Nothing but remote", "remote_only"),
        ("No long commute, want remote", "remote_only"),
        ("No on-site, fully remote", "remote_only"),
        ("I cannot relocate and want remote roles in space", "remote_only"),
        ("No relocation and remote-first please, staff level in robotics", "remote_first"),
    ],
)
def test_round2_remote_negation_cases(goals, expected_remote):
    diff = propose_criteria_coach_diff(_open_remote_profile(), goals)
    assert diff.after_profile.geography.remote_preference == expected_remote


@pytest.mark.parametrize(
    ("goals", "absent_roles"),
    [
        ("I shouldn't be a manager", {"Engineering Manager"}),
        ("I'm tired of being a manager", {"Engineering Manager"}),
        ("Done with director roles", {"Engineering Director"}),
    ],
)
def test_round2_negated_roles_are_not_added(goals, absent_roles):
    roles = set(propose_criteria_coach_diff(_base_profile(), goals).after_profile.target_role_families)
    assert not (absent_roles & roles)


@pytest.mark.parametrize(
    ("goals", "expected_roles", "expected_domains"),
    [
        (
            "No relocation and remote-first please, staff level in robotics",
            {"Staff Engineer"},
            {"Robotics & Autonomy"},
        ),
        ("I cannot relocate and want remote roles in space", set(), {"Space Systems"}),
        ("I'd avoid travel and want a principal role", {"Principal Engineer"}, set()),
        (
            "No more than 10% travel, interested in AI and data",
            set(),
            {"Applied AI / ML", "Data Platforms"},
        ),
        (
            "I want to move away from management toward a principal architect role",
            {"Principal Engineer", "Systems / Solutions Architect"},
            set(),
        ),
    ],
)
def test_round2_negation_does_not_leak_past_and_or_comma(goals, expected_roles, expected_domains):
    after = propose_criteria_coach_diff(_open_remote_profile(), goals).after_profile
    assert expected_roles <= set(after.target_role_families)
    assert expected_domains <= set(after.domains)


def test_round2_dealbreakers_and_relocation_still_detected():
    after = propose_criteria_coach_diff(
        _open_remote_profile(), "No relocation and remote-first please, staff level in robotics"
    ).after_profile
    assert "Mandatory relocation" in after.dealbreakers
    assert after.geography.relocation_policy == "avoid"


# --- Review round 3 ---------------------------------------------------------

@pytest.mark.parametrize(
    ("goals", "forbidden"),
    [
        (
            "Not interested in AI, security, or data",
            {"Applied AI / ML", "Security Engineering", "Data Platforms"},
        ),
        ("No crypto, fintech or gambling", {"Fintech"}),
        (
            "I don't want manager, director or architect roles",
            {"Engineering Manager", "Engineering Director", "Systems / Solutions Architect"},
        ),
        (
            "I never want to be a manager, director, or architect",
            {"Engineering Manager", "Engineering Director", "Systems / Solutions Architect"},
        ),
        (
            "Avoid health, fintech and security",
            {"Healthcare / Clinical", "Fintech", "Security Engineering"},
        ),
        (
            "Please no AI, data or platform work",
            {"Applied AI / ML", "Data Platforms", "Platform Engineering"},
        ),
        (
            "Not climate, energy or health",
            {"Climate & Clean Energy", "Energy Systems", "Healthcare / Clinical"},
        ),
        (
            "Not looking for security, health or fintech roles",
            {"Security Engineering", "Healthcare / Clinical", "Fintech"},
        ),
        ("I'm not into fintech and health. Space and radar please.", {"Fintech", "Healthcare / Clinical"}),
        ("Neither manager nor director", {"Engineering Manager", "Engineering Director"}),
        ("Zero interest in fintech", {"Fintech"}),
        ("Everything but fintech", {"Fintech"}),
    ],
)
def test_round3_negated_lists_stay_negated(goals, forbidden):
    after = propose_criteria_coach_diff(_open_remote_profile(), goals).after_profile
    got = set(after.target_role_families) | set(after.domains)
    assert not (forbidden & got), sorted(forbidden & got)


def test_round3_positive_items_after_negated_list_sentence():
    after = propose_criteria_coach_diff(
        _open_remote_profile(), "I'm not into fintech and health. Space and radar please."
    ).after_profile
    assert {"Space Systems", "Radar & Sensor Systems"} <= set(after.domains)


@pytest.mark.parametrize(
    ("goals", "expected", "expected_remote"),
    [
        (
            "No relocation and remote-first please, staff level in robotics",
            {"Staff Engineer", "Robotics & Autonomy"},
            "remote_first",
        ),
        ("I cannot relocate and want remote roles in space", {"Space Systems"}, "remote_only"),
        ("No long commute, want remote", set(), "remote_only"),
        ("No commute over an hour, I want remote", set(), "remote_only"),
        ("No on-site, fully remote", set(), "remote_only"),
        (
            "No relocation, staff roles in space, robotics or radar",
            {"Staff Engineer", "Space Systems", "Robotics & Autonomy", "Radar & Sensor Systems"},
            "open",
        ),
        (
            "Interested in AI, security, or data",
            {"Applied AI / ML", "Security Engineering", "Data Platforms"},
            "open",
        ),
    ],
)
def test_round3_affirmed_lists_after_negation_still_detected(goals, expected, expected_remote):
    after = propose_criteria_coach_diff(_open_remote_profile(), goals).after_profile
    assert expected <= set(after.target_role_families) | set(after.domains)
    assert after.geography.remote_preference == expected_remote
