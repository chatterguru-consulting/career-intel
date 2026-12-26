from copy import deepcopy
from pathlib import Path

import pytest

from career_intel.cli import main
from career_intel.discovery import DiscoveryCandidate, DiscoveryQueue, load_candidate, save_candidate
from career_intel.discovery_relevance import (
    DEFAULT_DISCOVERY_RELEVANCE_CONFIG,
    DiscoveryRelevanceConfigError,
    build_discovery_shortlist,
    triage_discovery_candidate,
)


def _candidate(**overrides) -> DiscoveryCandidate:
    values = {
        "candidate_id": "",
        "source_external_id": "fake-001",
        "source_name": "Fake Public Provider",
        "source_type": "structured_public_api",
        "lead_source_name": "Fake public careers",
        "lead_source_url": "https://jobs.example/fake-001",
        "canonical_source_name": "Fake public careers",
        "canonical_source_url": "https://jobs.example/fake-001",
        "adapter_name": "fake_adapter",
        "adapter_version": "1",
        "discovered_at": "2026-07-14T10:00:00Z",
        "source_updated_at": "2026-07-14T09:00:00Z",
        "retrieved_at": "2026-07-14T10:00:00Z",
        "source_policy": "approved_structured_public",
        "title": "Principal Radar RF Systems Engineer",
        "company": "Example Defense Systems",
        "location": "Oakridge, Maryland",
        "work_model": "Onsite",
        "compensation_text": "$250,000 - $280,000",
        "clearance_text": "Secret clearance required",
        "opportunity_type": "W-2 job",
        "short_excerpt": "Fake public-safe radar and RF systems engineering role.",
        "public_content": "Radar, RF, SATCOM, DSP, tracking, modeling, simulation, MBSE, and systems engineering.",
        "public_content_available": True,
        "conflict_review_status": "needs review",
        "created_at": "2026-07-14T10:00:00Z",
        "updated_at": "2026-07-14T10:00:00Z",
    }
    values.update(overrides)
    return DiscoveryCandidate(**values)


def _add(queue: DiscoveryQueue, **overrides) -> DiscoveryCandidate:
    return queue.add_candidate(_candidate(**overrides))


def test_principal_radar_oakridge_ranks_above_foreign_general_bd(tmp_path):
    queue = DiscoveryQueue(tmp_path)
    local_radar = _add(queue, source_external_id="radar-local")
    foreign_bd = _add(
        queue,
        source_external_id="foreign-bd",
        canonical_source_url="https://jobs.example/foreign-bd",
        title="Business Development Lead",
        company="Example Commercial Growth",
        location="Helsinki, Finland",
        work_model="Onsite",
        compensation_text="",
        clearance_text="",
        short_excerpt="General international partnerships and sales pipeline role.",
        public_content="Business development, partnerships, sales, market expansion, and account strategy.",
    )

    result = build_discovery_shortlist(tmp_path, show_low_priority=True)

    assert result.results[0].candidate_id == local_radar.candidate_id
    bands = {item.candidate_id: item.band for item in result.results}
    assert bands[local_radar.candidate_id] == "strong_match"
    assert bands[foreign_bd.candidate_id] == "low_priority"


def test_remote_rf_ew_role_is_strong_match():
    candidate = _candidate(
        title="Senior RF EW Systems Engineer",
        location="Remote",
        work_model="Remote",
        public_content="RF, EW, electronic warfare, sensors, systems engineering, and modeling support.",
    )

    result = triage_discovery_candidate(candidate)

    assert result.band == "strong_match"
    assert "remote work" in result.reasons
    assert "rf_ew" in result.matched_domains


def test_distant_chief_engineer_radar_role_remains_visible_as_stretch():
    candidate = _candidate(
        title="Chief Engineer Radar Systems",
        location="San Diego, California",
        work_model="Onsite",
        compensation_text="",
        clearance_text="",
        public_content="Senior technical leadership for radar and systems engineering.",
    )

    result = triage_discovery_candidate(candidate)

    assert result.band == "stretch_match"
    assert any("distant onsite" in signal for signal in result.caution_signals)


def test_junior_and_foreign_nontechnical_roles_rank_below_senior_technical(tmp_path):
    queue = DiscoveryQueue(tmp_path)
    senior = _add(queue, source_external_id="senior-radar")
    junior = _add(
        queue,
        source_external_id="junior",
        canonical_source_url="https://jobs.example/junior",
        title="Radar Engineering Intern",
        public_content="Internship for basic radar lab support.",
    )
    foreign_sales = _add(
        queue,
        source_external_id="foreign-sales",
        canonical_source_url="https://jobs.example/foreign-sales",
        title="Sales Manager",
        location="London, United Kingdom",
        work_model="Hybrid",
        public_content="Channel sales and account executive growth role.",
    )

    result = build_discovery_shortlist(tmp_path, show_low_priority=True)
    ranks = {item.candidate_id: index for index, item in enumerate(result.results)}

    assert ranks[senior.candidate_id] < ranks[junior.candidate_id]
    assert ranks[senior.candidate_id] < ranks[foreign_sales.candidate_id]
    assert result.results[ranks[foreign_sales.candidate_id]].band == "low_priority"


def test_missing_location_or_compensation_is_uncertain_not_crashing_or_disqualifying():
    candidate = _candidate(
        title="Senior SATCOM Systems Engineer",
        location="",
        work_model="Unknown",
        compensation_text="",
        public_content="SATCOM, RF, space ground systems, MBSE, and systems engineering role.",
    )

    result = triage_discovery_candidate(candidate)

    assert result.band in {"possible_match", "stretch_match"}
    assert result.relevance > 0


def test_ranking_ties_are_deterministic_by_company_title_and_candidate_id(tmp_path):
    queue = DiscoveryQueue(tmp_path)
    beta = _add(
        queue,
        candidate_id="cand-beta",
        source_external_id="tie-beta",
        company="Beta Systems",
        canonical_source_url="https://jobs.example/tie-beta",
    )
    alpha = _add(
        queue,
        candidate_id="cand-alpha",
        source_external_id="tie-alpha",
        company="Alpha Systems",
        canonical_source_url="https://jobs.example/tie-alpha",
    )

    result = build_discovery_shortlist(tmp_path)

    assert [item.candidate_id for item in result.results[:2]] == [alpha.candidate_id, beta.candidate_id]


def test_review_band_thresholds_are_configurable():
    candidate = _candidate()
    default = triage_discovery_candidate(candidate)
    config = deepcopy(DEFAULT_DISCOVERY_RELEVANCE_CONFIG)
    config["thresholds"]["strong_match"] = 101

    adjusted = triage_discovery_candidate(candidate, config=config)

    assert default.band == "strong_match"
    assert adjusted.band != "strong_match"


def test_technical_applications_engineer_is_not_treated_as_generic_sales():
    candidate = _candidate(
        title="Technical Applications Engineer",
        public_content="Customer-facing RF sensor integration, radar demonstrations, and systems engineering support.",
    )

    result = triage_discovery_candidate(candidate)

    assert result.band in {"strong_match", "possible_match", "stretch_match"}
    assert "technical applications role" in result.reasons
    assert not any("generic business-development" in signal for signal in result.caution_signals)


def test_us_defense_technology_bd_can_remain_possible_or_stretch():
    candidate = _candidate(
        title="Defense Business Development Lead",
        location="Remote, United States",
        work_model="Remote",
        public_content="Defense capture and customer engagement for radar, RF, EW, and mission systems programs.",
    )

    result = triage_discovery_candidate(candidate)

    assert result.band in {"strong_match", "possible_match", "stretch_match"}
    assert "technical defense BD/capture signal" in result.reasons


def test_recruiter_hr_finance_roles_rank_low_without_keyword_false_positives():
    recruiter = _candidate(
        title="Technical Recruiter",
        short_excerpt="Talent acquisition role.",
        public_content="Talent acquisition and HR coordination for engineering hiring.",
    )
    finance = _candidate(
        title="Senior Finance Analyst",
        short_excerpt="Finance role.",
        public_content="Finance, accounting, and budget planning for a technology company.",
    )

    assert triage_discovery_candidate(recruiter).band == "low_priority"
    assert triage_discovery_candidate(finance).band == "low_priority"


def test_role_family_signals_are_title_centric_not_body_boilerplate():
    radar_with_boilerplate = _candidate(
        title="Principal Radar Engineer",
        short_excerpt="Senior public-safe radar engineering role.",
        public_content=(
            "Radar, RF, tracking, and systems engineering. Standard public posting boilerplate mentions "
            "human resources, HR, legal compliance, finance, facilities, and administrative coordination."
        ),
    )
    mentor = _candidate(
        title="Senior Systems Engineer",
        short_excerpt="Public-safe systems engineering role.",
        public_content="Systems engineering, MBSE, integration, and mentoring interns on general engineering practices.",
    )
    reports_to_chief = _candidate(
        title="Senior Radar Engineer",
        short_excerpt="Public-safe senior radar engineering role.",
        public_content="Radar systems engineering role that reports to the Chief Engineer.",
    )

    radar_result = triage_discovery_candidate(radar_with_boilerplate)
    mentor_result = triage_discovery_candidate(mentor)
    reports_result = triage_discovery_candidate(reports_to_chief)

    assert radar_result.band == "strong_match"
    assert not any("low-priority role family" in signal for signal in radar_result.caution_signals)
    assert not any("junior role signal" in signal for signal in mentor_result.caution_signals)
    assert "chief/technical leadership" not in reports_result.reasons


def test_role_family_title_classification_still_applies():
    intern = _candidate(
        title="Radar Engineering Intern",
        short_excerpt="Public-safe internship role.",
        public_content="Radar lab support and basic systems engineering exposure.",
    )
    chief = _candidate(
        title="Chief Engineer Radar Systems",
        short_excerpt="Public-safe chief engineer role.",
        public_content="Radar systems engineering and technical leadership.",
    )

    intern_result = triage_discovery_candidate(intern)
    chief_result = triage_discovery_candidate(chief)

    assert any("junior role signal" in signal for signal in intern_result.caution_signals)
    assert "chief/technical leadership" in chief_result.reasons


def test_remote_sensing_does_not_imply_remote_work():
    candidate = _candidate(
        title="Remote Sensing Radar Engineer",
        location="Pasadena, California",
        work_model="Unknown",
        public_content="Remote sensing radar algorithms, RF modeling, and signal processing.",
    )

    result = triage_discovery_candidate(candidate)

    assert result.work_model == "unknown"
    assert "remote work" not in result.reasons


@pytest.mark.parametrize(
    "clearance_text",
    [
        "Secret clearance required",
        "Active TS/SCI clearance required",
        "Top Secret clearance required",
    ],
)
def test_clearance_alignment_rewards_explicit_clearance_requirements(clearance_text):
    result = triage_discovery_candidate(_candidate(clearance_text=clearance_text))

    assert "clearance alignment signal" in result.reasons


@pytest.mark.parametrize(
    "clearance_text",
    [
        "No clearance required",
        "Clearance not required",
        "No security clearance",
        "No security clearance required",
        "ITAR eligibility required",
        "U.S. citizenship required",
    ],
)
def test_clearance_alignment_is_negation_and_export_control_aware(clearance_text):
    result = triage_discovery_candidate(_candidate(clearance_text=clearance_text))

    assert "clearance alignment signal" not in result.reasons


@pytest.mark.parametrize(
    "location",
    [
        "Tallinn, Estonia",
        "Madrid, Spain",
        "Singapore",
        "Abu Dhabi, UAE",
        "Abu Dhabi, United Arab Emirates",
    ],
)
def test_foreign_onsite_locations_are_low_priority(location):
    candidate = _candidate(
        title="Business Development Manager",
        location=location,
        work_model="Onsite",
        compensation_text="",
        clearance_text="",
        short_excerpt="General public-safe business development role.",
        public_content="General partnerships, sales pipeline, and market expansion.",
    )

    result = triage_discovery_candidate(candidate)

    assert result.band == "low_priority"
    assert any("foreign onsite" in signal for signal in result.caution_signals)


def test_provider_neutral_candidates_use_normalized_fields_only():
    lever = _candidate(
        source_name="Lever",
        source_external_id="lever-1",
        canonical_source_url="https://jobs.example/lever-1",
    )
    ashby = _candidate(
        source_name="Ashby/reliable",
        source_external_id="ashby-1",
        canonical_source_url="https://jobs.example/ashby-1",
    )
    ashby.extra_fields["application_ats_provider"] = "ashby"

    lever_result = triage_discovery_candidate(lever)
    ashby_result = triage_discovery_candidate(ashby)

    assert lever_result.band == ashby_result.band
    assert lever_result.relevance == ashby_result.relevance


def test_shortlist_reads_inbox_only_and_does_not_modify_queue_files(tmp_path):
    queue = DiscoveryQueue(tmp_path)
    inbox = _add(queue, source_external_id="inbox")
    deferred = _add(
        queue,
        source_external_id="deferred",
        canonical_source_url="https://jobs.example/deferred",
    )
    queue.defer_candidate(deferred.candidate_id, reason="Not today")
    accepted = _candidate(
        candidate_id="cand-accepted",
        source_external_id="accepted",
        discovery_status="accepted",
        canonical_source_url="https://jobs.example/accepted",
    )
    save_candidate(accepted, tmp_path / "data" / "discovery" / "accepted" / "cand-accepted.json")
    before = {
        path: path.read_text(encoding="utf-8")
        for path in (tmp_path / "data" / "discovery").glob("**/*.json")
    }

    result = build_discovery_shortlist(tmp_path, show_low_priority=True)
    after = {
        path: path.read_text(encoding="utf-8")
        for path in (tmp_path / "data" / "discovery").glob("**/*.json")
    }

    assert [item.candidate_id for item in result.results] == [inbox.candidate_id]
    assert before == after
    assert load_candidate(tmp_path / "data" / "discovery" / "deferred" / f"{deferred.candidate_id}.json").discovery_status == "deferred"


def test_shortlist_cli_empty_default_limit_show_low_and_report_output(tmp_path, capsys):
    assert main(["discovery", "--root", str(tmp_path), "shortlist"]) == 0
    empty_output = capsys.readouterr().out
    assert "Inbox candidates: 0" in empty_output

    queue = DiscoveryQueue(tmp_path)
    _add(queue, source_external_id="one", candidate_id="cand-one", canonical_source_url="https://jobs.example/one")
    _add(
        queue,
        source_external_id="two",
        candidate_id="cand-two",
        title="Business Development Lead",
        location="Helsinki, Finland",
        work_model="Onsite",
        public_content="General sales and partnerships.",
        canonical_source_url="https://jobs.example/two",
    )

    assert main(["discovery", "--root", str(tmp_path), "shortlist", "--limit", "1"]) == 0
    limited = capsys.readouterr().out
    assert "cand-one" in limited
    assert "cand-two" not in limited

    output_path = tmp_path / "reports" / "discovery_shortlist.md"
    assert (
        main(
            [
                "discovery",
                "--root",
                str(tmp_path),
                "shortlist",
                "--show-low-priority",
                "--output",
                "reports/discovery_shortlist.md",
            ]
        )
        == 0
    )
    output = capsys.readouterr().out
    report = output_path.read_text(encoding="utf-8")
    assert "cand-two" in output
    assert "Wrote" in output
    assert "# Discovery Relevance Shortlist" in report
    assert "final opportunity score" in report
    assert "Radar, RF, SATCOM" not in output


@pytest.mark.parametrize(
    "output_arg,target_parts",
    [
        ("reports/../config/scoring.md", ("config", "scoring.md")),
        ("reports/discovery_shortlist.txt", ("reports", "discovery_shortlist.txt")),
        ("config/scoring.md", ("config", "scoring.md")),
        ("data/discovery/inbox/cand-123.md", ("data", "discovery", "inbox", "cand-123.md")),
    ],
)
def test_shortlist_cli_rejects_unsafe_report_output_paths(tmp_path, capsys, output_arg, target_parts):
    assert main(["discovery", "--root", str(tmp_path), "shortlist", "--output", output_arg]) == 2

    captured = capsys.readouterr()
    assert "under reports/" in captured.err
    assert not (tmp_path.joinpath(*target_parts)).exists()


def test_shortlist_cli_rejects_absolute_report_output_outside_root(tmp_path, capsys):
    outside = tmp_path.parent / f"{tmp_path.name}-outside.md"

    assert main(["discovery", "--root", str(tmp_path), "shortlist", "--output", str(outside)]) == 2

    captured = capsys.readouterr()
    assert "under reports/" in captured.err
    assert not outside.exists()


def test_shortlist_cli_invalid_config_returns_controlled_error(tmp_path, capsys):
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "discovery_relevance.yaml").write_text("thresholds: [not-a-map]\n", encoding="utf-8")

    assert main(["discovery", "--root", str(tmp_path), "shortlist"]) == 2

    assert "Discovery relevance config requires thresholds" in capsys.readouterr().err


def test_discovery_relevance_config_validation_is_controlled():
    invalid_limit = deepcopy(DEFAULT_DISCOVERY_RELEVANCE_CONFIG)
    invalid_limit["default_limit"] = "nope"
    invalid_thresholds = deepcopy(DEFAULT_DISCOVERY_RELEVANCE_CONFIG)
    invalid_thresholds["thresholds"]["strong_match"] = 40

    with pytest.raises(DiscoveryRelevanceConfigError, match="default_limit"):
        triage_discovery_candidate(_candidate(), config=invalid_limit)
    with pytest.raises(DiscoveryRelevanceConfigError, match="thresholds must descend"):
        triage_discovery_candidate(_candidate(), config=invalid_thresholds)


def test_remote_engineering_shortlist_uses_private_profile(tmp_path, capsys):
    from shutil import copytree

    example = Path(__file__).resolve().parents[1] / "examples" / "remote_engineering"
    root = copytree(example, tmp_path / "private")
    queue = DiscoveryQueue(root)
    titles = [
        "Mechanical Design Engineer", "CAD Application Support Engineer",
        "Industrial Engineer", "Logistics Engineer", "Marketing Specialist",
    ]
    for index, title in enumerate(titles):
        url = f"https://jobs.example/fixture-{index}"
        _add(
            queue, source_external_id=f"fixture-{index}", canonical_source_url=url,
            lead_source_url=url, title=title, company="Fictional Fixtures",
            location="Remote - Canada only", work_model="Remote",
            compensation_text="", clearance_text="", short_excerpt=title,
            public_content="Local work authorization and two years of experience required.",
        )

    assert main(["discovery", "--root", str(root), "shortlist"]) == 0
    output = capsys.readouterr().out
    assert all(output.index(title) < output.index(titles[-1]) for title in titles[:-1])
    assert "target/roles" in output
    assert "Canada only" in output
    assert "work authorization" in output
    assert "years of experience and skills" in output


def test_shortlist_reports_invalid_profile(tmp_path, capsys):
    (tmp_path / "profile.yaml").write_text('schema_version: "999"\n', encoding="utf-8")
    assert main(["discovery", "--root", str(tmp_path), "shortlist"]) == 2
    assert "schema_version" in capsys.readouterr().err


@pytest.fixture
def engineering_workspace(tmp_path):
    from shutil import copytree

    example = Path(__file__).resolve().parents[1] / "examples" / "remote_engineering"
    return copytree(example, tmp_path / "engineering")


def test_shortlist_invalid_remote_scores(engineering_workspace, capsys):
    prefs = engineering_workspace / "config" / "career_preferences.yaml"
    prefs.write_text("scores: not_a_dict\n", encoding="utf-8")
    assert main(["discovery", "--root", str(engineering_workspace), "shortlist"]) == 2
    error = capsys.readouterr().err
    assert "scores must be a mapping" in error
    assert "Traceback" not in error


@pytest.mark.parametrize("title", [
    "Chief Engineer, Mechanical Design", "Technical Director",
    "Remote Technical Recruiter", "Human Resources Coordinator",
])
def test_engineering_example_low_priority(engineering_workspace, title):
    _add(
        DiscoveryQueue(engineering_workspace), title=title, company="Fictional Fixtures",
        location="Remote", work_model="Remote", compensation_text="", clearance_text="",
        short_excerpt=title, public_content=title,
    )
    result = build_discovery_shortlist(engineering_workspace)
    assert not result.displayed_results
    assert "chief/technical leadership" not in result.results[0].reasons
    assert "low-priority role family" in result.results[0].why


def test_partial_override_keeps_engineering_profile(engineering_workspace):
    fixture = Path(__file__).parent / "fixtures" / "fictional_cad_support.json"
    assert main(["discovery", "--root", str(engineering_workspace), "import", str(fixture)]) == 0
    baseline = build_discovery_shortlist(engineering_workspace)
    result = build_discovery_shortlist(engineering_workspace, config={"default_limit": 5})
    assert result.limit == 5
    assert result.results == baseline.results
    assert result.results[0].relevance == 57
