from __future__ import annotations

import json
import socket
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from career_intel.discovery import DiscoveryCandidate, save_candidate
from career_intel.pursuits import PursuitStore

APP_TEST_TIMEOUT_SECONDS = 15


def _pursuits_app(root: str) -> None:
    from pathlib import Path

    from career_intel.ui.pursuits import render_pursuits_page

    render_pursuits_page(Path(root))


def _write_accepted_candidate(
    root: Path,
    candidate_id: str,
    *,
    title: str = "Principal Radar Systems Engineer",
    company: str = "Example Defense Systems",
) -> None:
    stamp = "2026-07-31T12:00:00Z"
    candidate = DiscoveryCandidate(
        candidate_id=candidate_id,
        source_external_id=candidate_id,
        source_name="Fake Public Source",
        source_type="structured_public_api",
        canonical_source_name=f"{company} careers",
        canonical_source_url=f"https://jobs.example/{candidate_id}",
        adapter_name="fake_ui_pursuit_adapter",
        adapter_version="1",
        discovered_at=stamp,
        retrieved_at=stamp,
        source_policy="approved_structured_public",
        title=title,
        company=company,
        location="Rockville, Maryland",
        work_model="Hybrid",
        opportunity_type="W-2 job",
        short_excerpt="Fake public-safe radar role.",
        public_content="Fake public-safe radar and RF role.",
        public_content_available=True,
        conflict_review_status="clear",
        discovery_status="accepted",
        created_at=stamp,
        updated_at=stamp,
    )
    save_candidate(
        candidate,
        root / "data" / "discovery" / "accepted" / f"{candidate_id}.json",
    )


def test_pursuits_navigation_is_read_only_and_makes_no_network_request(
    tmp_path,
    monkeypatch,
):
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    _write_accepted_candidate(tmp_path, "cand-ui-read-only")
    before = {
        path.relative_to(tmp_path): path.read_bytes()
        for path in tmp_path.rglob("*")
        if path.is_file()
    }

    def blocked_network(*args, **kwargs):
        raise AssertionError("Pursuits navigation must not use the network")

    monkeypatch.setattr(socket, "create_connection", blocked_network)
    monkeypatch.setattr(urllib.request, "urlopen", blocked_network)
    app = AppTest.from_function(
        _pursuits_app,
        args=(str(tmp_path),),
    ).run(timeout=APP_TEST_TIMEOUT_SECONDS)

    after = {
        path.relative_to(tmp_path): path.read_bytes()
        for path in tmp_path.rglob("*")
        if path.is_file()
    }
    assert not app.exception
    assert before == after
    assert app.button(key="pursuit_start_submit_cand-ui-read-only").disabled is True
    assert any("local only" in item.value for item in app.info)


def test_pursuits_ui_requires_confirmation_to_start_and_update(tmp_path):
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    candidate_id = "cand-ui-mutate"
    _write_accepted_candidate(tmp_path, candidate_id)
    app = AppTest.from_function(
        _pursuits_app,
        args=(str(tmp_path),),
    ).run(timeout=APP_TEST_TIMEOUT_SECONDS)

    start_button = app.button(key=f"pursuit_start_submit_{candidate_id}")
    assert start_button.disabled is True
    app.checkbox(key=f"pursuit_start_confirm_{candidate_id}").check().run(
        timeout=APP_TEST_TIMEOUT_SECONDS
    )
    assert app.button(key=f"pursuit_start_submit_{candidate_id}").disabled is False
    app.button(key=f"pursuit_start_submit_{candidate_id}").click().run(
        timeout=APP_TEST_TIMEOUT_SECONDS
    )

    path = PursuitStore(tmp_path).record_path(candidate_id)
    assert path.exists()
    assert any("Started local pursuit tracking" in item.value for item in app.success)

    app.selectbox(key=f"pursuit_update_stage_{candidate_id}").set_value("applied")
    app.text_area(key=f"pursuit_update_action_{candidate_id}").input(
        "Prepare two fake public-safe radar leadership examples."
    )
    app.text_input(key=f"pursuit_update_due_{candidate_id}").input("2026-08-05")
    app.button(key=f"pursuit_update_submit_{candidate_id}").click().run(
        timeout=APP_TEST_TIMEOUT_SECONDS
    )

    unconfirmed = json.loads(path.read_text(encoding="utf-8"))
    assert unconfirmed["stage"] == "preparing"
    assert any("Confirm the pursuit update" in item.value for item in app.error)

    app.selectbox(key=f"pursuit_update_stage_{candidate_id}").set_value("applied")
    app.text_area(key=f"pursuit_update_action_{candidate_id}").input(
        "Prepare two fake public-safe radar leadership examples."
    )
    app.text_input(key=f"pursuit_update_due_{candidate_id}").input("2026-08-05")
    app.checkbox(key=f"pursuit_update_confirm_{candidate_id}").check()
    app.button(key=f"pursuit_update_submit_{candidate_id}").click().run(
        timeout=APP_TEST_TIMEOUT_SECONDS
    )

    updated = json.loads(path.read_text(encoding="utf-8"))
    assert updated["stage"] == "applied"
    assert updated["outcome"] == ""
    assert updated["next_action_due"] == "2026-08-05"
    assert "radar leadership examples" in updated["next_action"]
    assert any("Updated Principal Radar" in item.value for item in app.success)


def test_pursuits_ui_orders_due_work_and_filters_stage(tmp_path):
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    current = datetime.now(timezone.utc).astimezone().date()
    values = (
        (
            "cand-ui-overdue",
            "Overdue Radar",
            "Zulu Systems",
            current - timedelta(days=1),
            "screening",
        ),
        (
            "cand-ui-upcoming",
            "Upcoming RF",
            "Alpha Systems",
            current + timedelta(days=1),
            "applied",
        ),
        ("cand-ui-no-due", "No Due Systems", "Beta Systems", None, "preparing"),
    )
    store = PursuitStore(tmp_path)
    for candidate_id, title, company, due, stage in values:
        _write_accepted_candidate(
            tmp_path,
            candidate_id,
            title=title,
            company=company,
        )
        record = store.start(candidate_id, confirmed=True)
        store.update(
            candidate_id,
            stage=stage,
            next_action="Fake next action",
            next_action_due=due.isoformat() if due else "",
            confirmed=True,
            expected_updated_at=record.updated_at,
        )

    app = AppTest.from_function(
        _pursuits_app,
        args=(str(tmp_path),),
    ).run(timeout=APP_TEST_TIMEOUT_SECONDS)

    assert not app.exception
    assert list(app.dataframe[0].value["Title"]) == [
        "Overdue Radar",
        "Upcoming RF",
        "No Due Systems",
    ]
    assert app.dataframe[0].value.iloc[0]["Due"].startswith("Overdue:")

    app.selectbox(key="pursuit_stage_filter").set_value("applied").run(
        timeout=APP_TEST_TIMEOUT_SECONDS
    )
    assert list(app.dataframe[0].value["Title"]) == ["Upcoming RF"]


def test_pursuits_ui_isolates_malformed_record_warning(tmp_path):
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    _write_accepted_candidate(
        tmp_path,
        "cand-ui-valid",
        title="Valid Radar Pursuit",
    )
    store = PursuitStore(tmp_path)
    store.start("cand-ui-valid", confirmed=True)
    (store.records_dir / "malformed.json").write_text("{not json", encoding="utf-8")

    app = AppTest.from_function(
        _pursuits_app,
        args=(str(tmp_path),),
    ).run(timeout=APP_TEST_TIMEOUT_SECONDS)

    assert not app.exception
    assert list(app.dataframe[0].value["Title"]) == ["Valid Radar Pursuit"]
    assert any(
        "malformed.json" in item.value and "valid UTF-8 JSON" in item.value
        for item in app.warning
    )
