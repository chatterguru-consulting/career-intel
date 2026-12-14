"""Adversarial tests for grounded drafting and rule-based claim verifier (Slice E4.4 / FR-4.4)."""

from __future__ import annotations

import json

import pytest

from career_intel.claim_verifier import (
    _extract_claims,
    DraftSentence,
    EvidenceSource,
    build_polish_prompt_payload,
    polish_and_verify_draft,
    verify_grounded_draft,
)


def _base_evidence() -> tuple[EvidenceSource, ...]:
    return (
        EvidenceSource(
            source_id="exp-1",
            text=(
                "Staff Software Engineer at Cedar Cloud Systems (2022-2026). "
                "Led a team of 6 engineers building Python and PostgreSQL distributed backend services."
            ),
        ),
        EvidenceSource(
            source_id="edu-1",
            text="B.S. in Computer Science, Central State University, 2015.",
        ),
    )


@pytest.mark.parametrize(
    "injected_sentence,expected_claim_type",
    [
        ("Reduced deployment latency by 42% across services.", "percentage"),
        ("Saved $2.5 million in annual infrastructure spend.", "dollar_amount"),
        ("Led a team of 15 engineers building Python services.", "number"),
        ("Architected backend services in 2019 using Python.", "date_or_year"),
        ("Earned a Ph.D. in Distributed Systems.", "degree"),
        ("Hold an active AWS Certified Solutions Architect credential and PMP.", "certification"),
        ("Maintained an active TS/SCI clearance with FS Poly.", "clearance"),
        ("Served as Vice President of Engineering building Python services.", "job_title"),
        ("Built backend systems at Quantum Orbital Corp.", "employer_name"),
        ("Migrated clusters to Kubernetes and Snowflake.", "product_name"),
    ],
)
def test_adversarial_injected_claims_are_always_flagged(injected_sentence, expected_claim_type):
    report = verify_grounded_draft(
        (DraftSentence(text=injected_sentence, cited_source_ids=("exp-1",)),),
        _base_evidence(),
    )
    assert report.passed_strict is False
    assert report.flagged_count == 1
    assert report.sentences[0].status == "flagged_unverified"
    assert report.sentences[0].requires_human_review is True
    flagged_types = {v.claim_type for v in report.violations}
    assert expected_claim_type in flagged_types


def test_reworded_qualitative_claims_route_to_human_review_and_fallback_works():
    evidence = _base_evidence()
    rule_based = (
        DraftSentence(
            text="Led a team of 6 engineers building Python and PostgreSQL distributed backend services.",
            cited_source_ids=("exp-1",),
        ),
    )

    # Exact verbatim rule-based sentence verifies cleanly without human-review flag.
    offline_result = polish_and_verify_draft(evidence, rule_based, polisher_fn=None)
    assert offline_result.used_fallback is True
    assert offline_result.verification.passed_strict is True
    assert offline_result.verification.verbatim_count == 1
    assert offline_result.verification.requires_human_review is False

    # Qualitative rewording ("led a team of 6" -> "led large teams") has no numeric token to
    # catch by rule, so it MUST route to explicit sentence-by-sentence human review (FR-4.4).
    reworded_result = polish_and_verify_draft(
        evidence,
        rule_based,
        polisher_fn=lambda _: json.dumps(
            {
                "sentences": [
                    {
                        "text": "Led large teams delivering reliable Python and PostgreSQL backend services.",
                        "cited_source_ids": ["exp-1"],
                    }
                ]
            }
        ),
    )
    assert reworded_result.used_fallback is False
    assert reworded_result.verification.passed_strict is True
    assert reworded_result.verification.human_review_count == 1
    assert reworded_result.verification.requires_human_review is True
    assert reworded_result.verification.sentences[0].status == "human_review_required"

    # One-click fallback restores the deterministic rule-based draft.
    reverted = reworded_result.apply_rule_based_fallback(evidence)
    assert reverted.used_fallback is True
    assert reverted.draft_sentences == rule_based
    assert reverted.verification.verbatim_count == 1


def test_missing_or_unknown_source_id_citations_are_flagged():
    evidence = _base_evidence()
    report = verify_grounded_draft(
        (
            DraftSentence(text="Built Python services.", cited_source_ids=()),
            DraftSentence(text="Built Python services.", cited_source_ids=("ghost-999",)),
        ),
        evidence,
    )
    assert report.passed_strict is False
    assert report.flagged_count == 2
    assert all(v.claim_type == "missing_citation" for v in report.violations)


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


def _verify_one(sentence: str, evidence_text: str):
    return verify_grounded_draft(
        (DraftSentence(text=sentence, cited_source_ids=("ev-1",)),),
        (EvidenceSource(source_id="ev-1", text=evidence_text),),
    )


@pytest.mark.parametrize(
    ("sentence", "evidence_text", "claim_type"),
    [
        ("Led a team of 15 engineers.", "Graduated in 2015 and led engineers.", "number"),
        ("Cut costs by 50% overall.", "Grew traffic by 150% overall.", "percentage"),
        ("Built pipelines at Meta.", "Built metadata pipelines.", "product_name"),
        ("Wrote services in Go.", "Wrote services at Google.", "product_name"),
        ("Served 1 region.", "Served 1.5 regions.", "number"),
    ],
)
def test_evidence_match_respects_token_boundaries(sentence, evidence_text, claim_type):
    report = _verify_one(sentence, evidence_text)
    assert report.passed_strict is False
    assert claim_type in {v.claim_type for v in report.violations}


@pytest.mark.parametrize(
    ("sentence", "claim_type"),
    [
        ("Scaled the platform to 3M users.", "number"),
        ("Scaled the platform to 10k users.", "number"),
        ("Scaled the platform to 2 million users.", "number"),
        ("Managed fifty engineers across sites.", "number"),
        ("Managed twenty-five engineers across sites.", "number"),
        ("Held a TS clearance for the program.", "clearance"),
        ("Earned the CCIE and OSCP certifications.", "certification"),
        ("Earned the XQZT credential.", "unrecognized_acronym"),
    ],
)
def test_broadened_claim_formats_are_flagged(sentence, claim_type):
    report = _verify_one(sentence, "Built backend services with a small team.")
    assert report.passed_strict is False
    assert claim_type in {v.claim_type for v in report.violations}


@pytest.mark.parametrize(
    ("sentence", "evidence_text"),
    [
        ("Scaled the platform to 3M users.", "Scaled the platform to 3 million users."),
        ("Scaled the platform to 10k users.", "Scaled the platform to 10K users."),
        ("Managed fifty engineers.", "Managed fifty engineers."),
        ("Held a TS clearance.", "Held a TS clearance."),
        ("Earned the CCIE certification.", "Earned the CCIE certification in networking."),
        ("Cut costs by 30 percent.", "Cut costs by 30% year over year."),
        ("Cut costs by 30%.", "Cut costs by 30 percent year over year."),
        ("Saved $2,500,000 annually.", "Saved $2500000 annually through consolidation."),
        ("Saved $2500000 annually.", "Saved $2,500,000 annually through consolidation."),
        ("Built REST APIs in Python.", "Built Python services exposing REST endpoints."),
    ],
)
def test_equivalent_claims_in_evidence_pass(sentence, evidence_text):
    report = _verify_one(sentence, evidence_text)
    assert report.passed_strict is True, report.violations


def test_fragment_dropping_negation_is_not_verbatim():
    report = _verify_one("Held a TS/SCI clearance.", "Never held a TS/SCI clearance.")
    sentence = report.sentences[0]
    assert sentence.status == "human_review_required"
    assert sentence.requires_human_review is True
    assert report.verbatim_count == 0


def test_whole_evidence_sentence_is_verbatim():
    report = _verify_one(
        "led a team of 6 engineers",
        "Joined in 2020. Led a team of 6 engineers. Shipped the billing rewrite.",
    )
    assert report.sentences[0].status == "verified_verbatim"
    assert report.verbatim_count == 1


def test_polish_prompt_includes_draft_sentences_and_allowed_keys():
    evidence = _base_evidence()
    rule_based = (
        DraftSentence(
            text="Led a team of 6 engineers building Python and PostgreSQL distributed backend services.",
            cited_source_ids=("exp-1",),
        ),
    )
    payload = build_polish_prompt_payload(evidence, rule_based)
    assert set(payload) <= _ALLOWED_EVIDENCE_FIELDS_SNAPSHOT
    anchors = payload["approved_evidence_anchors"]
    assert anchors["draft_sentences"] == [
        {"text": rule_based[0].text, "cited_source_ids": ["exp-1"]}
    ]
    assert {e["source_id"] for e in anchors["evidence"]} == {"exp-1", "edu-1"}

    seen: list[str] = []

    def _polisher(prompt: str) -> str:
        seen.append(prompt)
        return json.dumps({"sentences": [{"text": rule_based[0].text, "cited_source_ids": ["exp-1"]}]})

    polish_and_verify_draft(evidence, rule_based, polisher_fn=_polisher)
    sent = json.loads(seen[0])
    assert set(sent) <= _ALLOWED_EVIDENCE_FIELDS_SNAPSHOT
    assert sent["approved_evidence_anchors"]["draft_sentences"][0]["text"] == rule_based[0].text


# --- Review round 2 ---------------------------------------------------------


@pytest.mark.parametrize(
    ("evidence_text", "draft"),
    [
        ("I have not\nled a team of 12 engineers.", "Led a team of 12 engineers."),
        ("Never held a\nTS/SCI clearance.", "TS/SCI clearance."),
        ("Not responsible for: Hiring decisions.", "Hiring decisions."),
        ("Did not support the U.S. Army radar upgrade.", "Army radar upgrade."),
        ("Did not lead the e.g. billing rewrite.", "Billing rewrite."),
        ("Title (2020-2022): Led a team of 6 engineers.", "Led a team of 6 engineers."),
    ],
)
def test_evidence_fragments_are_never_verbatim(evidence_text, draft):
    report = _verify_one(draft, evidence_text)
    assert report.sentences[0].status != "verified_verbatim"
    assert report.verbatim_count == 0
    assert report.requires_human_review is True


@pytest.mark.parametrize(
    ("evidence_text", "draft"),
    [
        ("Joined in 2020.\n\nLed a team of 6 engineers.", "Led a team of 6 engineers."),
        ("- Joined in 2020.\n- Led a team of 6 engineers.", "Led a team of 6 engineers."),
        ("1. Joined in 2020.\n2. Led a team of 6 engineers.", "Led a team of 6 engineers."),
        ("Led a team\nof 6 engineers.", "Led a team of 6 engineers."),
        ("Supported the U.S. Army radar upgrade. Shipped on time.", "Supported the U.S. Army radar upgrade."),
    ],
)
def test_whole_sentences_across_bullets_and_wraps_are_verbatim(evidence_text, draft):
    report = _verify_one(draft, evidence_text)
    assert report.sentences[0].status == "verified_verbatim", report.to_dict()


@pytest.mark.parametrize(
    ("sentence", "evidence_text", "passes"),
    [
        ("Designed FPGAs for radar.", "Designed FPGA firmware for radar.", True),
        ("Designed FPGA firmware.", "Designed FPGAs for radar.", True),
        ("Built ASICs for radar.", "Built firmware for radar.", False),
        ("Built RAG pipelines.", "Built search pipelines.", False),
        ("Built LLM tooling.", "Built search tooling.", False),
        ("Led the SRE rotation.", "Led the on-call rotation.", False),
        ("Owned IAM and RBAC policy.", "Owned access policy.", False),
        ("Rolled out SSO.", "Rolled out login.", False),
        ("NOT ALL NEW services ONLY.", "Services were updated.", True),
        ("Shipped JSON and CSV exports over HTTP.", "Shipped data exports.", True),
    ],
)
def test_round2_acronym_rules(sentence, evidence_text, passes):
    report = _verify_one(sentence, evidence_text)
    assert report.passed_strict is passes, report.violations


@pytest.mark.parametrize(
    ("sentence", "evidence_text"),
    [
        ("Led two engineers.", "Led 2 engineers."),
        ("Led 2 engineers.", "Led two engineers."),
        ("Managed fifty engineers.", "Managed 50 engineers."),
        ("Managed twenty-five engineers.", "Managed 25 engineers."),
        ("Served 10k users.", "Served 10,000 users."),
        ("Served 10,000 users.", "Served 10k users."),
        ("Saved $2.5M annually.", "Saved $2,500,000 annually."),
        ("Saved $2.5 million annually.", "Saved $2.5M annually."),
    ],
)
def test_round2_number_equivalence(sentence, evidence_text):
    report = _verify_one(sentence, evidence_text)
    assert report.passed_strict is True, report.violations


def test_round2_number_mismatch_still_flagged():
    report = _verify_one("Led three engineers.", "Led 2 engineers.")
    assert report.passed_strict is False


@pytest.mark.parametrize(
    "sentence",
    [
        "Built transmit modules with GaN TR hardware.",
        "Modelled the system with SysML.",
    ],
)
def test_technical_terms_after_with_are_not_employers(sentence):
    assert "employer_name" not in {ctype for ctype, _ in _extract_claims(sentence)}


def test_unlisted_employer_after_with_still_flagged():
    report = _verify_one("Partnered with Acme Orbital on launch.", "Partnered on launch.")
    assert "employer_name" in {v.claim_type for v in report.violations}


# --- Review round 3 ---------------------------------------------------------


@pytest.mark.parametrize(
    "sentence",
    [
        "Partnered with DeepMind on research.",
        "Consulted with McKinsey on strategy.",
        "Integrated payments with PayPal.",
        "Worked with JPMorgan on settlement.",
        "Shipped features with LinkedIn.",
    ],
)
def test_camelcase_employers_after_with_are_flagged(sentence):
    report = _verify_one(sentence, "Built backend services with a small team.")
    assert report.passed_strict is False
    assert "employer_name" in {v.claim_type for v in report.violations}


@pytest.mark.parametrize(
    ("evidence_text", "draft"),
    [
        ("Was not responsible for budgets; hiring; or vendor selection.", "Hiring."),
        ("Did not own: budgets; hiring decisions.", "Hiring decisions."),
        ("I have not\n\nled a team of 12 engineers.", "Led a team of 12 engineers."),
        ("Never:\n- held a TS/SCI clearance.", "Held a TS/SCI clearance."),
    ],
)
def test_round3_negated_fragments_are_not_verbatim(evidence_text, draft):
    report = _verify_one(draft, evidence_text)
    assert report.sentences[0].status != "verified_verbatim"
    assert report.verbatim_count == 0
