"""Tests for optional AI fit commentary and badged company suggestions (Slice E4.3)."""

from __future__ import annotations

import json

import pytest

from career_intel.ai_fit_assist import (
    AI_COMMENTARY_BADGE,
    AI_SUGGESTION_BADGE,
    COMPANY_DISCOVERY_PAYLOAD_KEYS,
    FIT_ASSIST_PAYLOAD_KEYS,
    UNVERIFIED_AI_STATUS,
    AIAdjacentTitleSuggestion,
    AICompanySuggestion,
    AIFitAssistError,
    build_ai_company_suggestions,
    build_fit_assist_overlay,
)
from career_intel.discovery import DiscoveryCandidate
from career_intel.models import Opportunity
from career_intel.score import score_opportunity, scoring_config_from_profile
from career_intel.workspace_profile import CompensationTargets, GeographyProfile, WorkspaceProfile


def _profile() -> WorkspaceProfile:
    return WorkspaceProfile(
        display_name="Devon Park",
        target_role_families=("Staff Platform Engineer",),
        domains=("Python", "Distributed Systems", "Climate Telemetry"),
        geography=GeographyProfile(region_label="Austin Metro", remote_preference="remote_first"),
        compensation=CompensationTargets(w2_min=190_000, w2_target=225_000),
        source_kind="profile_yaml",
    )


def _candidate() -> DiscoveryCandidate:
    return DiscoveryCandidate(
        candidate_id="cand-fit-1",
        source_name="greenhouse:solstice",
        source_type="structured_public_api",
        source_policy="approved_structured_public",
        source_external_id="101",
        canonical_source_url="https://boards.greenhouse.io/solstice/jobs/101",
        company="Solstice Grid",
        title="Principal Grid Telemetry Engineer",
        location="Remote (US)",
        work_model="remote",
        compensation_text="$205,000 - $235,000",
        short_excerpt="Evergreen requisition for candidate pipeline.",
        public_content="Build Python telemetry services. Evergreen requisition.",
        public_content_available=True,
        source_updated_at="2026-06-10T00:00:00Z",
    )


def test_ai_commentary_stays_strictly_separate_from_score_pay_and_listing_confidence(tmp_path):
    profile = _profile()
    cand = _candidate()
    opp = Opportunity(
        source_path=tmp_path / "job.md",
        title=cand.title,
        company=cand.company,
        location=cand.location,
        remote_status=cand.work_model,
        salary_range=cand.compensation_text,
        clearance="",
        opportunity_type="W-2 job",
        text=cand.public_content,
    )
    scored = score_opportunity(opp, scoring_config_from_profile(profile))

    # Offline mode (model_fn=None) preserves rule-based facts and disables AI commentary.
    offline = build_fit_assist_overlay(scored=scored, candidate=cand, profile=profile, model_fn=None)
    assert offline.ai_enabled is False
    assert offline.facts.total_score == round(scored.score.total, 1)
    assert offline.facts.compensation_text == "$205,000 - $235,000"
    assert offline.facts.listing_confidence_level == "low"  # evergreen wording

    # Optional AI commentary attaches cleanly without altering score, pay, or listing confidence.
    ai_overlay = build_fit_assist_overlay(
        scored=scored,
        candidate=cand,
        profile=profile,
        model_fn=lambda _: json.dumps(
            {
                "transferable_skills": ["Telemetry ingestion maps cleanly to distributed Python systems."],
                "adjacent_fit_notes": ["Strong overlap in reliability architecture."],
                "caution_notes": ["Confirm grid-domain ramp-up expectations."],
            }
        ),
    )
    assert ai_overlay.ai_enabled is True
    assert ai_overlay.commentary_badge == AI_COMMENTARY_BADGE
    assert ai_overlay.facts == offline.facts
    assert len(ai_overlay.transferable_skills) == 1

    # Attempting to override score, pay, or listing confidence from AI JSON is rejected.
    for forbidden_key in ("score", "salary", "listing_confidence"):
        with pytest.raises(AIFitAssistError, match="must not override deterministic fields"):
            build_fit_assist_overlay(
                scored=scored,
                candidate=cand,
                profile=profile,
                model_fn=lambda _, fk=forbidden_key: json.dumps({fk: "99"}),
            )


def test_ai_company_suggestions_always_badged_unverified_and_reject_aggregators():
    profile = _profile()

    # Offline returns empty suggestions with zero network calls.
    offline = build_ai_company_suggestions(profile, model_fn=None)
    assert offline.ai_enabled is False
    assert offline.companies == ()

    # Valid AI suggestions carry mandatory badge and unverified_ai_suggestion status.
    result = build_ai_company_suggestions(
        profile,
        model_fn=lambda _: json.dumps(
            {
                "companies": [
                    {
                        "company_name": "Solstice Grid Systems",
                        "rationale": "Builds distributed telemetry software for clean-energy grids.",
                        "suggested_official_url": "https://solsticegrid.example/careers",
                        "adjacent_titles": ["Staff Grid Platform Engineer"],
                    }
                ],
                "adjacent_titles": ["Principal Energy Telemetry Architect"],
            }
        ),
    )
    assert result.ai_enabled is True
    assert result.badge == AI_SUGGESTION_BADGE
    assert len(result.companies) == 1
    assert result.companies[0].badge == AI_SUGGESTION_BADGE
    assert result.companies[0].verification_status == UNVERIFIED_AI_STATUS
    assert result.companies[0].to_dict()["requires_e3_5_verification"] is True

    # Aggregator URLs and tampered verification statuses are rejected.
    with pytest.raises(AIFitAssistError, match="aggregator domain"):
        AICompanySuggestion(
            company_name="Bad Suggestion",
            rationale="Aggregator link",
            suggested_official_url="https://www.linkedin.com/company/example/jobs",
        )
    with pytest.raises(AIFitAssistError, match="verification_status"):
        AICompanySuggestion(
            company_name="Tampered",
            rationale="Cannot self-approve",
            verification_status="approved",
        )


# Copy of career_intel.ai_provider.ALLOWED_EVIDENCE_FIELDS (that module ships in a
# separate PR). Every payload key handed to model_fn must stay inside it.
_AI_PROVIDER_ALLOWED_EVIDENCE_FIELDS = frozenset(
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


def test_model_fn_payload_keys_stay_within_ai_provider_allowlist():
    assert FIT_ASSIST_PAYLOAD_KEYS <= _AI_PROVIDER_ALLOWED_EVIDENCE_FIELDS
    assert COMPANY_DISCOVERY_PAYLOAD_KEYS <= _AI_PROVIDER_ALLOWED_EVIDENCE_FIELDS

    sent: list[dict] = []

    def _recording_model_fn(prompt: str) -> str:
        sent.append(json.loads(prompt))
        return "{}"

    build_fit_assist_overlay(candidate=_candidate(), profile=_profile(), model_fn=_recording_model_fn)
    build_ai_company_suggestions(_profile(), model_fn=_recording_model_fn)
    assert set(sent[0]) == set(FIT_ASSIST_PAYLOAD_KEYS)
    assert set(sent[1]) == set(COMPANY_DISCOVERY_PAYLOAD_KEYS)
    for payload in sent:
        assert set(payload) <= _AI_PROVIDER_ALLOWED_EVIDENCE_FIELDS


def test_company_items_with_non_string_fields_are_skipped_with_warning():
    good = {
        "company_name": "Harbor Example Labs",
        "rationale": "Builds telemetry platforms.",
        "suggested_official_url": "https://harbor.example.com/careers",
    }
    bad_items = [
        {"company_name": None, "rationale": "Null name."},
        {"company_name": {"nested": "x"}, "rationale": "Dict name."},
        {"company_name": 42, "rationale": "Numeric name."},
        {"company_name": "Numeric Rationale Co", "rationale": 7},
        {"company_name": "Null Rationale Co", "rationale": None},
        {"company_name": "Missing Rationale Co"},
        {"company_name": "Null Url Co", "rationale": "x", "suggested_official_url": None},
        {"company_name": "List Url Co", "rationale": "x", "suggested_official_url": ["https://a.example.com"]},
    ]
    result = build_ai_company_suggestions(
        _profile(),
        model_fn=lambda _: json.dumps({"companies": [*bad_items, good]}),
    )
    assert [c.company_name for c in result.companies] == ["Harbor Example Labs"]
    assert len(result.warnings) == len(bad_items)
    assert all("must be a string" in w for w in result.warnings)
    assert "None" not in {c.company_name for c in result.companies}
    assert result.to_dict()["warnings"] == list(result.warnings)


def test_each_top_level_adjacent_title_carries_badge_and_status():
    result = build_ai_company_suggestions(
        _profile(),
        model_fn=lambda _: json.dumps(
            {"adjacent_titles": ["Staff Telemetry Engineer", "Principal Data Platform Engineer"]}
        ),
    )
    assert len(result.adjacent_titles) == 2
    for title in result.adjacent_titles:
        assert isinstance(title, AIAdjacentTitleSuggestion)
        assert title.badge == AI_SUGGESTION_BADGE
        assert title.verification_status == UNVERIFIED_AI_STATUS
    for item in result.to_dict()["adjacent_titles"]:
        assert item["badge"] == AI_SUGGESTION_BADGE
        assert item["verification_status"] == UNVERIFIED_AI_STATUS
    assert result.to_dict()["adjacent_titles"][0]["title"] == "Staff Telemetry Engineer"

    with pytest.raises(AIFitAssistError, match="verification_status"):
        AIAdjacentTitleSuggestion(title="Self Approved", verification_status="verified")
    with pytest.raises(AIFitAssistError, match="badge"):
        AIAdjacentTitleSuggestion(title="No Badge", badge="")


def test_suggested_official_url_rejects_ip_literals_private_hosts_and_non_https():
    for bad_url in (
        "https://203.0.113.10/careers",
        "https://10.0.0.5/careers",
        "https://127.0.0.1/jobs",
        "https://127.1/jobs",
        "https://0x7f.0.0.1/jobs",
        "https://[2001:db8::1]/careers",
        "https://[::1]/careers",
        "https://localhost/careers",
        "https://intranet.local/careers",
        "https://app.localhost/careers",
        "https://user:pass@harbor.example.com/careers",
        "http://harbor.example.com/careers",
        "ftp://harbor.example.com/careers",
    ):
        with pytest.raises(AIFitAssistError):
            AICompanySuggestion(
                company_name="Harbor Example Labs",
                rationale="Builds telemetry platforms.",
                suggested_official_url=bad_url,
            )

    ok = AICompanySuggestion(
        company_name="Harbor Example Labs",
        rationale="Builds telemetry platforms.",
        suggested_official_url="https://careers.harbor.example.com/jobs",
    )
    assert ok.suggested_official_url == "https://careers.harbor.example.com/jobs"
