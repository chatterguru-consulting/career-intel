import os
import subprocess
import sys
from pathlib import Path

import pytest

import career_intel.cli
from career_intel import ui

APP_TEST_TIMEOUT_SECONDS = 15


def _preview_save_confirmation_app():
    from pathlib import Path

    from career_intel.discovery_preview import (
        DiscoveryCandidatePreview,
        DiscoveryPreviewResult,
    )
    from career_intel.ui.app import _render_preview_save

    candidates = tuple(
        DiscoveryCandidatePreview(
            candidate_id=f"cand-fake-{index}",
            disposition="potential_new",
            title=f"Radar Systems Engineer {index}",
            company="Example Defense",
            location="Oakridge, Maryland",
            work_model="Hybrid",
            compensation="Not stated",
            source_url=f"https://jobs.example/example-defense/{index}",
            public_preview="Fake public-safe radar opportunity.",
        )
        for index in (1, 2)
    )
    preview = DiscoveryPreviewResult(
        result_id="fake-selection-confirmation",
        generated_at="2026-07-22T12:00:00Z",
        mode="dry-run",
        selected_count=1,
        completed_count=1,
        failed_count=0,
        fetched_count=2,
        normalized_count=2,
        potential_new_count=2,
        already_known_count=0,
        warning_count=0,
        max_results=25,
        timeout_seconds=15,
        sources=(),
        candidates=candidates,
    )
    _render_preview_save(Path("."), preview)


def _ranked_preview_app():
    from pathlib import Path

    from career_intel.discovery_preview import (
        DiscoveryCandidatePreview,
        DiscoveryPreviewResult,
    )
    from career_intel.qualification_evidence import (
        QualificationRequirementResult,
    )
    from career_intel.ui.app import _render_discovery_preview_result

    candidate = DiscoveryCandidatePreview(
        candidate_id="cand-fake-ranked",
        disposition="potential_new",
        title="Principal Radar Systems Engineer",
        company="Example Defense",
        location="Oakridge, Maryland",
        work_model="Hybrid",
        compensation="$250,000 - $280,000",
        source_url="https://jobs.example/example-defense/fake-ranked",
        public_preview="Fake public-safe radar and RF opportunity.",
        fit_score=91.0,
        fit_band="strong_match",
        fit_reasons=("radar, RF, and systems domain fit", "principal seniority"),
        listing_confidence="low",
        listing_evidence=(
            "Official structured public source",
            "Stable provider job identity",
        ),
        listing_warning_codes=("contingent_award",),
        listing_warnings=("Contingent on a contract or task-order award",),
        listing_source_date="2026-07-10T12:00:00Z",
        listing_source_date_kind="published",
        listing_age_days=13,
        compensation_status="posted",
        compensation_source="compensation_text",
        annual_compensation_floor=250_000,
        annual_compensation_midpoint=265_000,
        annual_compensation_ceiling=280_000,
        compensation_has_equity=True,
        qualification_analysis_available=True,
        qualification_required_count=2,
        qualification_preferred_count=1,
        qualification_unresolved_required_count=1,
        qualification_requirements=(
            QualificationRequirementResult(
                requirement_type="required",
                statement="Fake radar systems engineering experience.",
                evidence_state="evidence_found",
                capability_ids=("fake_radar",),
                capability_labels=("Fake radar evidence",),
                evidence_anchors=("MASTER_RESUME: Fake public-safe radar evidence.",),
                cautions=("Verify exact fake scope.",),
            ),
            QualificationRequirementResult(
                requirement_type="required",
                statement="Active fake clearance.",
                evidence_state="verification_required",
                capability_ids=("fake_clearance",),
                capability_labels=("Fake clearance status",),
                evidence_anchors=("PROFILE: Fake clearance requires verification.",),
                cautions=("Verify current fake status.",),
            ),
            QualificationRequirementResult(
                requirement_type="preferred",
                statement="Fake Python experience preferred.",
                evidence_state="evidence_found",
                capability_ids=("fake_python",),
                capability_labels=("Fake Python evidence",),
                evidence_anchors=("MASTER_RESUME: Fake public-safe Python evidence.",),
            ),
        ),
    )
    preview = DiscoveryPreviewResult(
        result_id="fake-ranked-preview",
        generated_at="2026-07-23T12:00:00Z",
        mode="dry-run",
        selected_count=1,
        completed_count=1,
        failed_count=0,
        fetched_count=1,
        normalized_count=1,
        potential_new_count=1,
        already_known_count=0,
        warning_count=0,
        max_results=25,
        timeout_seconds=15,
        sources=(),
        candidates=(candidate,),
    )
    _render_discovery_preview_result(Path("."), preview)


def _official_job_intake_app(root):
    from pathlib import Path

    from career_intel.ui.app import _render_add_official_job

    _render_add_official_job(Path(root))


# Its configured home zone includes Oakridge.
DEMO_WORKSPACE = str(Path(__file__).resolve().parents[1] / "examples" / "demo_workspace")


def _targeted_workspace_app(root):
    from pathlib import Path

    from career_intel.discovery_preview import (
        DiscoveryCandidatePreview,
        DiscoveryPreviewResult,
        DiscoverySourceOutcomeView,
    )
    from career_intel.ui.app import _render_discovery_preview_result

    def candidate(
        candidate_id,
        *,
        title,
        location,
        work_model,
        fit_band,
        fit_score,
        annual_floor=None,
        annual_ceiling=None,
        analysis_available=True,
        required_count=2,
        unresolved_count=0,
    ):
        return DiscoveryCandidatePreview(
            candidate_id=candidate_id,
            disposition="potential_new",
            title=title,
            company="Example Defense Systems",
            location=location,
            work_model=work_model,
            compensation="Fake posted public compensation",
            source_url=f"https://jobs.example/{candidate_id}",
            public_preview="Fake public-safe radar, RF, and systems engineering role.",
            fit_score=fit_score,
            fit_band=fit_band,
            fit_reasons=("radar and RF domain fit",),
            listing_confidence="high",
            annual_compensation_floor=annual_floor,
            annual_compensation_ceiling=annual_ceiling,
            qualification_analysis_available=analysis_available,
            qualification_required_count=required_count,
            qualification_unresolved_required_count=unresolved_count,
        )

    candidates = (
        candidate(
            "dmv-high",
            title="Principal Radar Architect",
            location="Oakridge, Maryland",
            work_model="Hybrid",
            fit_band="strong_match",
            fit_score=94,
            annual_floor=240_000,
            annual_ceiling=280_000,
        ),
        candidate(
            "remote",
            title="Remote RF Systems Engineer",
            location="Wichita, Kansas",
            work_model="Remote",
            fit_band="possible_match",
            fit_score=78,
            annual_floor=210_000,
            annual_ceiling=250_000,
            unresolved_count=1,
        ),
        candidate(
            "distant-highest",
            title="California Radar Director",
            location="San Francisco, California",
            work_model="Onsite",
            fit_band="strong_match",
            fit_score=92,
            annual_floor=280_000,
            annual_ceiling=330_000,
        ),
        candidate(
            "unclear",
            title="Systems Engineering Lead",
            location="United States",
            work_model="Unknown",
            fit_band="unavailable",
            fit_score=None,
            analysis_available=False,
            required_count=0,
        ),
    )
    sources = (
        DiscoverySourceOutcomeView(
            company="Alpha Systems",
            provider="Greenhouse",
            priority="primary",
            status="success",
            fetched_count=2,
            normalized_count=2,
            potential_new_count=2,
            already_known_count=0,
            warning_count=0,
            warnings=(),
            error="",
            coverage_complete=True,
            coverage_reason="complete",
        ),
        DiscoverySourceOutcomeView(
            company="Beta Systems",
            provider="Lever",
            priority="secondary",
            status="success",
            fetched_count=2,
            normalized_count=2,
            potential_new_count=2,
            already_known_count=0,
            warning_count=1,
            warnings=("Fake source stopped at the configured result cap.",),
            error="",
            coverage_complete=False,
            coverage_reason="max_results",
        ),
        DiscoverySourceOutcomeView(
            company="Gamma Systems",
            provider="Ashby",
            priority="secondary",
            status="failed",
            fetched_count=0,
            normalized_count=0,
            potential_new_count=0,
            already_known_count=0,
            warning_count=0,
            warnings=(),
            error="Controlled fake source failure.",
            coverage_complete=False,
            coverage_reason="provider_error",
        ),
        DiscoverySourceOutcomeView(
            company="Delta Systems",
            provider="Greenhouse",
            priority="secondary",
            status="provider_error_cached",
            fetched_count=1,
            normalized_count=1,
            potential_new_count=1,
            already_known_count=0,
            warning_count=1,
            warnings=("Showing a local last-good preview.",),
            error="Controlled fake live refresh failure.",
            coverage_complete=False,
            coverage_reason="cached_after_provider_error",
            cache_used=True,
            cached_at="2026-07-27T12:00:00Z",
        ),
    )
    preview = DiscoveryPreviewResult(
        result_id="fake-targeted-workspace",
        generated_at="2026-07-28T12:00:00Z",
        mode="dry-run",
        selected_count=4,
        completed_count=2,
        failed_count=1,
        fetched_count=4,
        normalized_count=4,
        potential_new_count=4,
        already_known_count=0,
        warning_count=1,
        max_results=25,
        timeout_seconds=15,
        sources=sources,
        candidates=candidates,
    )
    _render_discovery_preview_result(Path(root), preview)


def _find_jobs_controls_app():
    from pathlib import Path

    from career_intel.discovery_preview import DiscoverySourceOption
    from career_intel.ui.pages import discovery

    sources = (
        DiscoverySourceOption(
            company="Alpha Systems",
            provider="Greenhouse",
            priority="primary",
        ),
        DiscoverySourceOption(
            company="Beta Systems",
            provider="Lever",
            priority="secondary",
        ),
    )
    discovery.load_discovery_source_options = lambda root: sources
    discovery.load_cached_discovery_preview = lambda *args, **kwargs: None
    discovery._render_find_jobs(Path("."))


def test_ui_package_and_core_cli_import_without_importing_streamlit():
    assert callable(ui.main)
    assert callable(career_intel.cli.main)
    assert "streamlit" not in ui.__dict__


def test_ui_launcher_gives_friendly_optional_dependency_error(
    tmp_path, monkeypatch, capsys
):
    def missing():
        raise ModuleNotFoundError("No module named 'streamlit'", name="streamlit")

    monkeypatch.setattr(ui, "_load_streamlit_main", missing)

    assert ui.main(["--root", str(tmp_path)]) == 2
    assert "optional UI dependency" in capsys.readouterr().err


def test_ui_launcher_forces_localhost_and_disables_telemetry(tmp_path, monkeypatch):
    captured = {}

    def fake_streamlit_main():
        captured["argv"] = list(sys.argv)
        return 0

    monkeypatch.setattr(ui, "_load_streamlit_main", lambda: fake_streamlit_main)
    monkeypatch.delenv("STREAMLIT_BROWSER_GATHER_USAGE_STATS", raising=False)

    assert ui.main(["--root", str(tmp_path)]) == 0
    assert "--server.address=127.0.0.1" in captured["argv"]
    assert "--server.headless=true" in captured["argv"]
    assert "--browser.gatherUsageStats=false" in captured["argv"]
    assert "--client.toolbarMode=minimal" in captured["argv"]
    assert "--client.showSidebarNavigation=false" in captured["argv"]
    assert "--theme.base=light" in captured["argv"]
    assert captured["argv"][-2:] == ["--root", str(tmp_path.resolve())]
    assert ui.os.environ["STREAMLIT_BROWSER_GATHER_USAGE_STATS"] == "false"


def test_ui_launcher_rejects_missing_root_before_loading_streamlit(
    tmp_path, monkeypatch, capsys
):
    called = False

    def loader():
        nonlocal called
        called = True

    monkeypatch.setattr(ui, "_load_streamlit_main", loader)

    assert ui.main(["--root", str(tmp_path / "missing")]) == 2
    assert called is False
    assert "does not exist" in capsys.readouterr().err


def test_preview_save_confirmation_resets_when_selected_job_set_changes():
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    app = AppTest.from_function(_preview_save_confirmation_app).run(
        timeout=APP_TEST_TIMEOUT_SECONDS
    )
    candidate_ids = ["cand-fake-1", "cand-fake-2"]
    assert len(app.multiselect[0].options) == len(candidate_ids)

    app.multiselect[0].set_value([candidate_ids[0]]).run(
        timeout=APP_TEST_TIMEOUT_SECONDS
    )
    app.checkbox[0].check().run(timeout=APP_TEST_TIMEOUT_SECONDS)
    assert app.checkbox[0].value is True
    assert (
        app.button(key="preview_save_submit_fake-selection-confirmation").disabled
        is False
    )

    app.multiselect[0].set_value(candidate_ids).run(timeout=APP_TEST_TIMEOUT_SECONDS)
    assert app.checkbox[0].value is False
    assert (
        app.button(key="preview_save_submit_fake-selection-confirmation").disabled
        is True
    )

    app.checkbox[0].check().run(timeout=APP_TEST_TIMEOUT_SECONDS)
    app.multiselect[0].set_value([candidate_ids[1]]).run(
        timeout=APP_TEST_TIMEOUT_SECONDS
    )
    assert app.checkbox[0].value is False
    assert (
        app.button(key="preview_save_submit_fake-selection-confirmation").disabled
        is True
    )


def test_ranked_preview_shows_fit_and_listing_confidence_separately():
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    app = AppTest.from_function(_ranked_preview_app).run(
        timeout=APP_TEST_TIMEOUT_SECONDS
    )
    metrics = {item.label: item.value for item in app.metric}

    assert metrics["Fit review priority"] == "Strong match (91.0)"
    assert metrics["Listing confidence"] == "Low"
    assert metrics["Public source date"] == "Posted 2026-07-10 (13d)"
    assert metrics["Annual range"] == "$250,000–$280,000"
    assert metrics["Hourly range"] == "Unknown"
    assert metrics["Additional pay"] == "Equity"
    assert metrics["Required statements"] == "2"
    assert metrics["Preferred statements"] == "1"
    assert metrics["Required needing review"] == "1"
    assert any(
        "Contingent on a contract or task-order award" in item.value
        for item in app.warning
    )
    assert any(
        "does not predict an interview or offer" in item.value for item in app.caption
    )
    assert any(
        "not a qualified/unqualified decision" in item.value for item in app.info
    )

    app.selectbox(key="preview_sort_fake-ranked-preview").set_value(
        "required_evidence_review"
    ).run(timeout=APP_TEST_TIMEOUT_SECONDS)
    assert any(
        "no extracted requirements or unavailable analysis stays unknown" in item.value
        for item in app.caption
    )

    app.selectbox(key="preview_sort_fake-ranked-preview").set_value(
        "annual_ceiling_evidence_desc"
    ).run(timeout=APP_TEST_TIMEOUT_SECONDS)
    assert any(
        "required evidence breaks equal-ceiling ties" in item.value
        for item in app.caption
    )


def test_official_job_form_previews_fake_public_input_without_writing(tmp_path):
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    before = list(tmp_path.rglob("*"))
    app = AppTest.from_function(
        _official_job_intake_app,
        args=(str(tmp_path),),
    ).run(timeout=APP_TEST_TIMEOUT_SECONDS)

    assert not app.exception
    # Submitting without the public-source confirmation is refused and writes nothing.
    assert app.button[0].disabled is False
    app.button[0].click().run(timeout=APP_TEST_TIMEOUT_SECONDS)
    assert any("Confirm that the URL" in item.value for item in app.error)
    assert list(tmp_path.rglob("*")) == before
    app.text_input[0].input("https://careers.example.com/jobs/principal-radar-fake")
    app.text_input[1].input("Example Defense Systems")
    app.text_input[2].input("Principal Radar Systems Engineer")
    app.text_input[3].input("Reston, Virginia")
    app.text_input[4].input("$195,000 - $255,000")
    app.text_area[0].input(
        "Fake public-safe radar, RF, tracking, and systems engineering role."
    )
    app.checkbox[0].check()
    app.button[0].click().run(timeout=APP_TEST_TIMEOUT_SECONDS)

    assert not app.exception
    assert any("No network request" in item.value for item in app.caption)
    assert {item.label: item.value for item in app.metric}["Potential new"] == "1"
    assert list(tmp_path.rglob("*")) == before


def test_pages_without_workflow_state_do_not_load_dashboard(tmp_path, monkeypatch):
    import career_intel.ui.app as app_module

    loaded = []
    sentinel = object()

    def fake_load(root):
        loaded.append(root)
        return sentinel

    monkeypatch.setattr(app_module, "load_dashboard", fake_load)

    for page in (
        "Find Jobs",
        "Companies & Coverage",
        "Add Official Job",
        "Pursuits",
        "Resume Studio",
        "Help",
    ):
        assert app_module._load_dashboard_for_page(tmp_path, page) is None
    assert loaded == []
    assert app_module._load_dashboard_for_page(tmp_path, "Overview") is sentinel
    assert loaded == [tmp_path]


def test_dashboard_model_is_reused_until_local_inputs_change(tmp_path, monkeypatch):
    pytest.importorskip("streamlit")
    import career_intel.ui.app as app_module

    loaded = []

    def fake_load(root):
        loaded.append(root)
        return object()

    monkeypatch.setattr(app_module, "load_dashboard", fake_load)
    (tmp_path / "config").mkdir()
    first = app_module._load_dashboard_for_page(tmp_path, "Review Inbox")
    assert app_module._load_dashboard_for_page(tmp_path, "Opportunities") is first
    assert len(loaded) == 1

    inbox = tmp_path / "data" / "discovery" / "inbox"
    inbox.mkdir(parents=True)
    (inbox / "fake.json").write_text("{}", encoding="utf-8")
    second = app_module._load_dashboard_for_page(tmp_path, "Overview")
    assert second is not first
    assert len(loaded) == 2


def test_find_jobs_hides_source_mechanics_under_advanced_settings():
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    app = AppTest.from_function(_find_jobs_controls_app).run(
        timeout=APP_TEST_TIMEOUT_SECONDS
    )

    assert not app.exception
    assert app.expander[0].label == "Advanced scan settings"
    assert set(app.multiselect[0].value) == {"Alpha Systems", "Beta Systems"}
    assert app.button[0].label == "Refresh public jobs"
    assert app.button[0].disabled is True
    assert any(
        "Ready to search 2 of 2 approved company sources" in item.value
        for item in app.caption
    )


def test_targeted_workspace_defaults_to_local_remote_and_compact_results():
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    app = AppTest.from_function(
        _targeted_workspace_app, args=(DEMO_WORKSPACE,)
    ).run(
        timeout=APP_TEST_TIMEOUT_SECONDS
    )

    assert not app.exception
    assert (
        app.selectbox(key="preview_geography_fake-targeted-workspace").value
        == "local_remote"
    )
    opportunities = app.dataframe[0].value
    assert set(opportunities["Title"]) == {
        "Principal Radar Architect",
        "Remote RF Systems Engineer",
    }
    assert list(opportunities.columns) == [
        "Title",
        "Company",
        "Location",
        "Work model",
        "Annual pay",
        "Fit",
        "Required review",
        "Listing",
        "Source",
    ]
    assert app.button(key="preview_select_all_fake-targeted-workspace").label == (
        "Select all visible potential-new jobs"
    )
    headings = [item.value for item in app.subheader]
    assert headings.index("Opportunities") < headings.index("Source diagnostics")
    diagnostics = app.dataframe[1].value
    assert set(diagnostics["State"]) == {"Success", "Partial", "Cached", "Failed"}
    assert any(
        "Partial means the source responded" in item.value for item in app.caption
    )
    assert any(
        "1 source(s) use last-good results" in item.value for item in app.warning
    )
    assert any(
        "1 source(s) show last-good local results" in item.value for item in app.warning
    )


def test_find_jobs_shows_unclear_locations_until_a_region_is_configured(tmp_path):
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    app = AppTest.from_function(_targeted_workspace_app, args=(str(tmp_path),)).run(
        timeout=APP_TEST_TIMEOUT_SECONDS
    )

    assert not app.exception
    assert (
        app.selectbox(key="preview_geography_fake-targeted-workspace").value
        == "local_remote_unclear"
    )
    assert "Principal Radar Architect" in set(app.dataframe[0].value["Title"])


def test_targeted_workspace_location_and_salary_filters_are_immediate():
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    app = AppTest.from_function(
        _targeted_workspace_app, args=(DEMO_WORKSPACE,)
    ).run(
        timeout=APP_TEST_TIMEOUT_SECONDS
    )
    geography = app.selectbox(key="preview_geography_fake-targeted-workspace")
    geography.set_value("all").run(timeout=APP_TEST_TIMEOUT_SECONDS)

    assert set(app.dataframe[0].value["Title"]) == {
        "Principal Radar Architect",
        "Remote RF Systems Engineer",
        "California Radar Director",
        "Systems Engineering Lead",
    }

    app.number_input(key="preview_minimum_pay_fake-targeted-workspace").set_value(
        260_000
    ).run(timeout=APP_TEST_TIMEOUT_SECONDS)
    assert set(app.dataframe[0].value["Title"]) == {
        "Principal Radar Architect",
        "California Radar Director",
    }

    app.selectbox(key="preview_sort_fake-targeted-workspace").set_value(
        "annual_ceiling_desc"
    ).run(timeout=APP_TEST_TIMEOUT_SECONDS)
    assert list(app.dataframe[0].value["Title"]) == [
        "California Radar Director",
        "Principal Radar Architect",
    ]


def test_page_module_import_does_not_import_app_shell():
    source_root = Path(__file__).resolve().parents[1] / "src"
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys; import career_intel.ui.pages.discovery; "
                "assert 'career_intel.ui.app' not in sys.modules"
            ),
        ],
        capture_output=True,
        env={
            **os.environ,
            "PYTHONPATH": os.pathsep.join(
                value
                for value in (str(source_root), os.environ.get("PYTHONPATH", ""))
                if value
            ),
        },
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_help_workflow_keeps_optional_pursuits_step():
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    def render_help_page():
        from career_intel.ui.pages.help import _render_help

        _render_help()

    app = AppTest.from_function(render_help_page).run()
    assert any(
        "optionally track them in Pursuits" in item.value
        for item in app.markdown
    )



def test_workbench_renders_in_order_without_network_or_mutation(monkeypatch):
    from career_intel.dashboard import OpportunityView
    from career_intel.opportunity_assessment import OpportunityAssessment
    from career_intel.ui.pages import opportunities

    calls = []

    class Display:
        def subheader(self, value):
            calls.append(("subheader", value))

        def markdown(self, value):
            calls.append(("markdown", value))

        def write(self, value):
            calls.append(("write", value))

        def caption(self, value):
            calls.append(("caption", value))

        def info(self, value):
            calls.append(("info", value))

    monkeypatch.setattr(opportunities, "st", Display())
    row = OpportunityView(
        candidate_id="fake-workbench",
        title="Fake Role",
        company="Example Defense",
        location="Laurel, Maryland",
        work_model="hybrid",
        relevance_band="strong_match",
        relevance_score=90.0,
        queue_status="new",
        source_url="",
        source_name="Example",
        opportunity_lane="personal_career",
        opportunity_type="W-2 job",
        compensation="Unknown",
        clearance="Not stated",
        public_preview="Fake public-safe posting.",
        assessment=OpportunityAssessment(
            strongest_capabilities=("Radar systems",),
            requirements=(),
            questions=("Verify public details.",),
            compensation="Unknown",
            compensation_position="Unknown",
            location_work_model="DMV hybrid commute tier",
            clearance_leverage="Candidate clearance: Verify.",
            listing_confidence="Medium: public listing",
        ),
    )

    opportunities._render_opportunity_workbench(row)

    headings = [value for kind, value in calls if kind == "markdown" and value.startswith("####")]
    assert headings == [
        "#### Why it matches",
        "#### Compensation",
        "#### Requirements / evidence",
        "#### Next human action",
    ]
    assert not hasattr(opportunities.st, "link_button")
    assert not hasattr(opportunities.st, "button")


def test_workbench_escapes_public_markdown_and_renders_via_apptest():
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    def render_workbench_page():
        from career_intel.dashboard import OpportunityView
        from career_intel.opportunity_assessment import (
            AssessmentRequirement,
            OpportunityAssessment,
            RequirementCoverageSummary,
        )
        from career_intel.ui.pages.opportunities import _render_opportunity_workbench

        row = OpportunityView(
            candidate_id="fake-workbench-apptest",
            title="Fake Radar Role",
            company="Example *Defense* $Corp$",
            location="Laurel, MD",
            work_model="hybrid",
            relevance_band="strong_match",
            relevance_score=90.0,
            queue_status="new",
            source_url="",
            source_name="Example",
            opportunity_lane="personal_career",
            opportunity_type="W-2 job",
            compensation="$250,000 - $280,000",
            clearance="Not stated",
            public_preview="Fake public-safe posting.",
            assessment=OpportunityAssessment(
                strongest_capabilities=("Radar *systems* for Example $Corp$",),
                requirements=(
                    AssessmentRequirement(
                        statement="Radar systems engineering",
                        requirement_type="required",
                        evidence_state="evidence_found",
                        evidence_label="Direct evidence",
                        capability_ids=("radar",),
                        capability_labels=("Radar systems",),
                        evidence_anchors=("PROFILE: radar systems",),
                    ),
                ),
                questions=("Verify whether a clearance is required.",),
                compensation="Annual $250,000–$280,000",
                compensation_position="Worthwhile relative to configured thresholds ($200,000/$240,000/$275,000)",
                location_work_model="Configured commute/work-model fit: DMV hybrid.",
                clearance_leverage="Posting clearance requirement: not stated. Candidate clearance: Verify; no current-clearance claim is established.",
                listing_confidence="Medium: public listing",
                required_coverage=RequirementCoverageSummary(total=1, direct=1),
                preferred_coverage=RequirementCoverageSummary(),
            ),
        )
        _render_opportunity_workbench(row)

    app = AppTest.from_function(render_workbench_page).run(
        timeout=APP_TEST_TIMEOUT_SECONDS
    )
    assert not app.exception
    markdown_values = [item.value for item in app.markdown]
    assert any(r"Radar \*systems\* for Example \$Corp\$" in value for value in markdown_values)
    # The header already shows company and location; the workbench does not repeat it.
    assert not any("Example" in value and "Laurel" in value for value in markdown_values)
    assert any(r"Annual \$250,000–\$280,000" in value for value in markdown_values)
    assert any("PROFILE: radar systems" in value for value in markdown_values)
    assert any(
        "Required (1): 1 direct, 0 adjacent, 0 verify" in item.value
        for item in app.caption
    )
    assert len(app.button) == 0


def test_opportunity_detail_shows_each_topic_once_in_tabs():
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    def render_detail_page():
        from career_intel.dashboard import OpportunityView
        from career_intel.opportunity_assessment import OpportunityAssessment
        from career_intel.ui.pages.opportunities import _render_opportunity_detail

        _render_opportunity_detail(
            OpportunityView(
                candidate_id="fake-detail-tabs",
                title="Fake Radar Role",
                company="Example Defense",
                location="Laurel, MD",
                work_model="hybrid",
                relevance_band="strong_match",
                relevance_score=90.0,
                queue_status="new",
                source_url="https://careers.example.com/jobs/fake",
                source_name="Example",
                opportunity_lane="personal_career",
                opportunity_type="W-2 job",
                compensation="$250,000 - $280,000",
                clearance="Not stated",
                public_preview="Fake public-safe posting.",
                annual_compensation_floor=250000.0,
                annual_compensation_ceiling=280000.0,
                relevance_reasons=("radar + rf/ew",),
                assessment=OpportunityAssessment(
                    strongest_capabilities=("Radar systems",),
                    requirements=(),
                    questions=("Verify public details.",),
                    compensation="Annual $250,000–$280,000",
                    compensation_position="Worthwhile relative to configured thresholds",
                    location_work_model="DMV hybrid",
                    clearance_leverage="Candidate clearance: Verify.",
                    listing_confidence="Medium: public listing",
                ),
            )
        )

    app = AppTest.from_function(render_detail_page).run(timeout=APP_TEST_TIMEOUT_SECONDS)
    assert not app.exception
    assert [tab.label for tab in app.tabs] == [
        "Summary",
        "Compensation",
        "Requirements",
        "Why ranked",
        "Posting",
        "Details",
    ]
    subheaders = [item.value for item in app.subheader]
    assert subheaders.count("Qualification evidence") == 1
    assert "Posted compensation" not in subheaders
    assert "Opportunity Workbench" not in subheaders
    captions = [item.value for item in app.caption]
    assert any(
        value.startswith("Raw posted text:") and r"\$250,000" in value
        for value in captions
    )
    assert sum("Worthwhile relative" in value for value in captions) == 1
