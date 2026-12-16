"""Streamlit AppTest coverage for Slice E8.1 (signals, pay transparency, explainer & saved searches)."""

from __future__ import annotations

from pathlib import Path

from streamlit.testing.v1 import AppTest

from datetime import datetime, timedelta, timezone

from career_intel.dashboard import load_dashboard
from career_intel.discovery import DiscoveryCandidate, DiscoveryQueue, save_candidate
from career_intel.saved_searches import SavedSearch, SavedSearchStore, seen_key
from career_intel.ui.pages.opportunities import _freshness_for_row
from career_intel.starter_packs import initialize_workspace_from_pack


def _seed_workspace_with_jobs(tmp_path: Path) -> Path:
    ws = tmp_path / "ws_e81"
    initialize_workspace_from_pack("software_data", ws, confirmed=True)
    inbox_dir = ws / "data" / "discovery" / "inbox"
    for cand in (
        DiscoveryCandidate(
            candidate_id="cand_fresh_high",
            company="Cedar Cloud",
            title="Staff Platform Engineer",
            location="Remote (US)",
            work_model="remote",
            compensation_text="$195,000 - $230,000 base + equity",
            canonical_source_url="https://boards.greenhouse.io/cedarcloud/jobs/101",
            source_name="greenhouse",
            opportunity_type="W-2 job",
            public_content=(
                "We are hiring a Staff Platform Engineer with Python, Kubernetes, "
                "and distributed systems experience. Salary range $195,000 - $230,000."
            ),
            public_content_available=True,
        ),
        DiscoveryCandidate(
            candidate_id="cand_evergreen_nopay",
            company="Beacon Systems",
            title="General Application - Future Software Opportunities",
            location="Austin, TX",
            work_model="hybrid",
            compensation_text="",
            canonical_source_url="https://boards.greenhouse.io/beaconsystems/jobs/202",
            source_name="greenhouse",
            opportunity_type="W-2 job",
            public_content=(
                "This is an evergreen posting for our candidate pipeline and future "
                "opportunities across engineering teams."
            ),
            public_content_available=True,
        ),
    ):
        save_candidate(cand, inbox_dir / f"{cand.candidate_id}.json")
    return ws


def _run_app_on_page(ws: Path, page: str) -> AppTest:
    script = (
        "from pathlib import Path\n"
        "from career_intel.ui.app import run_workbench\n"
        f"run_workbench(root=Path({str(ws)!r}), hosted_mode=False)\n"
    )
    at = AppTest.from_string(script, default_timeout=20)
    at.run()
    assert not at.exception
    at.sidebar.radio[0].set_value(page).run()
    assert not at.exception
    return at


def test_opportunities_renders_signals_pay_transparency_explainer_and_saved_searches(tmp_path):
    ws = _seed_workspace_with_jobs(tmp_path)
    at = _run_app_on_page(ws, "Opportunities")

    metric_labels = {m.label: m.value for m in at.metric}
    assert "Pay transparency" in metric_labels
    assert metric_labels["Pay transparency"].endswith("% posted")
    assert "Ghost-job risk flags" in metric_labels
    assert int(metric_labels["Ghost-job risk flags"]) >= 1
    assert "Freshness" in metric_labels
    assert "Pay vs target" in metric_labels

    # Plain-language ranking explanation rendered inside Why ranked tab.
    all_markdown = "\n".join(md.value for md in at.markdown)
    assert "New since last visit:" in all_markdown
    assert "Pay transparency position:" in all_markdown
    assert "Posting freshness" in all_markdown

    # Confirm and mark current list as seen -> writes visit_state.json and drops new count to 0.
    confirm_seen = next(c for c in at.checkbox if "updating visit checkpoint" in c.label)
    confirm_seen.check().run()
    mark_btn = next(b for b in at.button if b.label == "Mark current list as seen")
    mark_btn.click().run()
    assert not at.exception

    store = SavedSearchStore(ws)
    visit_state = store.load_visit_state()
    assert visit_state.last_visit_at
    assert len(visit_state.seen_items) >= 2

    # Save a named search via confirmation form -> persists saved_searches.json.
    # Fill the whole form before submitting, as a browser does: newer Streamlit
    # AppTest drops form values when the script reruns without a submit.
    name_input = next(t for t in at.text_input if t.label == "Saved search name")
    name_input.set_value("Remote Python")
    confirm_save = next(c for c in at.checkbox if "saving this search" in c.label)
    confirm_save.check()
    save_btn = next(b for b in at.button if b.label == "Save search")
    save_btn.click().run()
    assert not at.exception

    saved = store.load_saved_searches()
    assert len(saved) == 1
    assert saved[0].name == "Remote Python"


def test_review_inbox_and_weekly_changes_surface_e81_widgets(tmp_path):
    ws = _seed_workspace_with_jobs(tmp_path)

    at_review = _run_app_on_page(ws, "Review Inbox")
    review_metrics = {m.label for m in at_review.metric}
    assert "Freshness" in review_metrics
    assert "Pay vs target" in review_metrics

    at_weekly = _run_app_on_page(ws, "Weekly Changes")
    weekly_metrics = {m.label for m in at_weekly.metric}
    assert "Saved searches" in weekly_metrics
    assert "Tracked seen postings" in weekly_metrics


def _saved_searches_path(ws: Path) -> Path:
    return ws / "data" / "discovery" / "saved_searches.json"


def test_malformed_saved_searches_file_renders_warning_and_is_not_overwritten(tmp_path):
    ws = _seed_workspace_with_jobs(tmp_path)
    path = _saved_searches_path(ws)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"{not valid json")

    at = _run_app_on_page(ws, "Opportunities")

    warnings = "\n".join(w.value for w in at.warning)
    assert "Saved searches are unavailable" in warnings
    assert "saving and deleting are disabled" in warnings
    assert not any(b.label == "Save search" for b in at.button)
    assert path.read_bytes() == b"{not valid json"


def test_explainer_is_labelled_preview_only_and_omits_second_pay_verdict(tmp_path):
    ws = _seed_workspace_with_jobs(tmp_path)
    at = _run_app_on_page(ws, "Opportunities")

    headlines = [md.value for md in at.markdown if "Preview-only re-score:" in md.value]
    assert headlines and headlines[0].startswith("#### Preview-only re-score:")
    captions = "\n".join(c.value for c in at.caption)
    assert "It is not the Relevance score above" in captions
    assert "Pay is judged by the Pay vs target badge." in captions
    rendered = "\n".join(md.value for md in at.markdown)
    assert "Pay is not posted in a usable form" not in rendered
    assert "Opportunity lane" in {m.label for m in at.metric}


def test_applying_saved_search_filters_rows(tmp_path):
    ws = _seed_workspace_with_jobs(tmp_path)
    SavedSearchStore(ws).save_saved_search(
        SavedSearch(search_id="cedar_only", name="Cedar only", companies=("Cedar Cloud",)),
        confirmed=True,
    )
    at = _run_app_on_page(ws, "Opportunities")
    at.selectbox(key="opportunities_active_saved_search").set_value("cedar_only").run()
    assert not at.exception

    assert any(c.value.startswith("Showing 1 of ") for c in at.caption)
    selected = next(s for s in at.selectbox if s.label == "Selected opportunity")
    assert len(selected.options) == 1
    assert "Cedar Cloud" in selected.options[0]


def test_deleting_saved_search(tmp_path):
    ws = _seed_workspace_with_jobs(tmp_path)
    store = SavedSearchStore(ws)
    store.save_saved_search(SavedSearch(search_id="to_delete", name="To delete"), confirmed=True)
    at = _run_app_on_page(ws, "Opportunities")

    next(c for c in at.checkbox if "deleting the selected" in c.label).check().run()
    next(b for b in at.button if b.label == "Delete search").click().run()
    assert not at.exception
    assert store.load_saved_searches() == ()


def test_saving_search_with_existing_name_requires_overwrite(tmp_path):
    ws = _seed_workspace_with_jobs(tmp_path)
    store = SavedSearchStore(ws)
    original = store.save_saved_search(
        SavedSearch(search_id="remote_python", name="Remote Python", keywords=("python",)),
        confirmed=True,
    )
    at = _run_app_on_page(ws, "Opportunities")

    next(t for t in at.text_input if t.label == "Saved search name").set_value("Remote Python")
    next(c for c in at.checkbox if "saving this search" in c.label).check()
    next(b for b in at.button if b.label == "Save search").click().run()
    assert not at.exception
    assert any("already exists" in w.value for w in at.warning)
    assert store.load_saved_searches() == (original,)

    next(c for c in at.checkbox if c.label.startswith("Overwrite an existing")).check()
    next(b for b in at.button if b.label == "Save search").click().run()
    assert not at.exception
    (replaced,) = store.load_saved_searches()
    assert replaced.keywords == ()


def test_mark_seen_checkpoints_only_filtered_rows(tmp_path):
    ws = _seed_workspace_with_jobs(tmp_path)
    at = _run_app_on_page(ws, "Opportunities")
    next(m for m in at.multiselect if m.label == "Company").set_value(["Cedar Cloud"]).run()
    next(c for c in at.checkbox if "updating visit checkpoint" in c.label).check().run()
    next(b for b in at.button if b.label == "Mark current list as seen").click().run()
    assert not at.exception

    seen = SavedSearchStore(ws).load_visit_state().seen_item_ids
    assert seen == frozenset({seen_key("cand_fresh_high")})


def test_freshness_age_uses_discovered_at_after_requeue(tmp_path):
    ws = tmp_path / "ws_age"
    initialize_workspace_from_pack("software_data", ws, confirmed=True)
    discovered = (datetime.now(timezone.utc) - timedelta(days=200)).replace(microsecond=0)
    cand = DiscoveryCandidate(
        candidate_id="cand_old_posting",
        company="Example Labs",
        title="Data Engineer",
        location="Remote (US)",
        work_model="remote",
        canonical_source_url="https://boards.greenhouse.io/examplelabs/jobs/303",
        source_name="greenhouse",
        opportunity_type="W-2 job",
        public_content="Synthetic public posting text for a data engineer role.",
        public_content_available=True,
        discovered_at=discovered.isoformat().replace("+00:00", "Z"),
    )
    save_candidate(cand, ws / "data" / "discovery" / "inbox" / f"{cand.candidate_id}.json")
    queue = DiscoveryQueue(ws)
    queue.move_candidate(cand.candidate_id, "deferred")
    queue.requeue_candidate(cand.candidate_id)

    (row,) = [r for r in load_dashboard(ws).opportunities if r.candidate_id == cand.candidate_id]
    assert row.candidate_updated_at > row.discovered_at
    report = _freshness_for_row(row)
    assert report.open_age_days is not None and report.open_age_days >= 199

def test_provider_update_date_is_not_treated_as_the_posting_date(tmp_path):
    ws = tmp_path / "ws_src"
    initialize_workspace_from_pack("software_data", ws, confirmed=True)
    now = datetime.now(timezone.utc).replace(microsecond=0)
    cand = DiscoveryCandidate(
        candidate_id="cand_stale_source",
        company="Example Labs",
        title="Platform Engineer",
        location="Remote (US)",
        work_model="remote",
        canonical_source_url="https://boards.greenhouse.io/examplelabs/jobs/404",
        source_name="greenhouse",
        opportunity_type="W-2 job",
        public_content="Synthetic public posting text for a platform engineer role.",
        public_content_available=True,
        discovered_at=(now - timedelta(days=2)).isoformat().replace("+00:00", "Z"),
        source_updated_at=(now - timedelta(days=300)).isoformat().replace("+00:00", "Z"),
    )
    save_candidate(cand, ws / "data" / "discovery" / "inbox" / f"{cand.candidate_id}.json")
    (row,) = [r for r in load_dashboard(ws).opportunities if r.candidate_id == cand.candidate_id]
    report = _freshness_for_row(row)
    flag_ids = {flag.flag_id for flag in report.flags}
    assert "stale_source_date" in flag_ids
    assert report.open_age_days is not None and report.open_age_days <= 3
