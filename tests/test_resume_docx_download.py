"""Download of a confirmed DOCX export from Resume Studio."""

from __future__ import annotations

import pytest

from career_intel.resume_docx_export import export_reviewed_draft_to_docx, read_exported_docx
from test_resume_docx_export import APP_TEST_TIMEOUT_SECONDS, _seed_reviewed_draft


def test_only_a_confirmed_export_with_matching_hash_is_downloadable(tmp_path):
    _seed_reviewed_draft(tmp_path, slug="fake_reviewed_radar")
    tailored = tmp_path / "resumes" / "tailored"

    assert read_exported_docx(tmp_path, "fake_reviewed_radar") is None  # nothing exported yet

    export_reviewed_draft_to_docx(tmp_path, "fake_reviewed_radar", confirmed=True)
    payload = read_exported_docx(tmp_path, "fake_reviewed_radar")
    assert payload == (tailored / "fake_reviewed_radar.docx").read_bytes()
    assert payload[:2] == b"PK"

    # A file changed after export no longer matches its manifest.
    (tailored / "fake_reviewed_radar.docx").write_bytes(payload + b"tampered")
    assert read_exported_docx(tmp_path, "fake_reviewed_radar") is None

    # Unsafe slugs and a missing manifest are refused.
    assert read_exported_docx(tmp_path, "../secret") is None
    (tailored / "fake_reviewed_radar.docx").write_bytes(payload)
    (tailored / "fake_reviewed_radar.export.json").unlink()
    assert read_exported_docx(tmp_path, "fake_reviewed_radar") is None


def _render(root_text: str):
    from pathlib import Path as _Path

    from career_intel.ui.pages.resume_studio import _render_resume_studio

    _render_resume_studio(_Path(root_text))


def test_download_button_appears_after_export_and_persists_on_rerun(tmp_path):
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    _seed_reviewed_draft(tmp_path, slug="fake_reviewed_radar")
    app = AppTest.from_function(_render, args=(str(tmp_path),)).run(timeout=APP_TEST_TIMEOUT_SECONDS)
    assert not app.exception
    assert len(app.get("download_button")) == 0  # no download before a confirmed export

    app.checkbox(key="resume_studio_export_confirm_fake_reviewed_radar").check().run(
        timeout=APP_TEST_TIMEOUT_SECONDS
    )
    app.button(key="resume_studio_export_submit_fake_reviewed_radar").click().run(
        timeout=APP_TEST_TIMEOUT_SECONDS
    )
    assert not app.exception
    labels = [item.proto.label for item in app.get("download_button")]
    assert labels == ["Download fake_reviewed_radar.docx"]

    app.run(timeout=APP_TEST_TIMEOUT_SECONDS)  # e.g. after the download click reruns the page
    assert [item.proto.label for item in app.get("download_button")] == labels
