"""Plain-language copy, first-run empty states, and WCAG 2.2 AA accessibility tests (Slice E2.5)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from career_intel.dashboard import load_dashboard

REPO_ROOT = Path(__file__).resolve().parents[1]
APP_CSS_PATH = REPO_ROOT / "src" / "career_intel" / "ui" / "app.py"
APP_TEST_TIMEOUT_SECONDS = 30


def _relative_luminance(hex_color: str) -> float:
    cleaned = hex_color.lstrip("#")
    r, g, b = (int(cleaned[i : i + 2], 16) / 255.0 for i in (0, 2, 4))

    def _linear(channel: float) -> float:
        return channel / 12.92 if channel <= 0.03928 else ((channel + 0.055) / 1.055) ** 2.4

    return 0.2126 * _linear(r) + 0.7152 * _linear(g) + 0.0722 * _linear(b)


def _contrast_ratio(fg_hex: str, bg_hex: str) -> float:
    l1 = _relative_luminance(fg_hex)
    l2 = _relative_luminance(bg_hex)
    lighter, darker = max(l1, l2), min(l1, l2)
    return (lighter + 0.05) / (darker + 0.05)


def test_app_theme_meets_wcag_22_aa_contrast_focus_and_mobile_targets():
    source = APP_CSS_PATH.read_text(encoding="utf-8")

    # Verify WCAG 2.2 AA contrast ratios (>= 4.5:1 for normal text) across palette tokens.
    tokens = dict(re.findall(r"(--cg-[a-z-]+):\s*(#[0-9a-fA-F]{6})", source))
    assert tokens["--cg-ink"]
    assert tokens["--cg-muted"]
    assert tokens["--cg-teal"]
    assert tokens["--cg-amber"]
    assert tokens["--cg-surface"]
    assert tokens["--cg-canvas"]

    assert _contrast_ratio(tokens["--cg-ink"], tokens["--cg-surface"]) >= 7.0
    assert _contrast_ratio(tokens["--cg-ink"], tokens["--cg-canvas"]) >= 7.0
    assert _contrast_ratio(tokens["--cg-muted"], tokens["--cg-surface"]) >= 4.5
    assert _contrast_ratio(tokens["--cg-muted"], tokens["--cg-canvas"]) >= 4.5
    assert _contrast_ratio(tokens["--cg-teal"], tokens["--cg-surface"]) >= 4.5
    assert _contrast_ratio(tokens["--cg-amber"], tokens["--cg-surface"]) >= 4.5
    assert _contrast_ratio("#f4f6f5", "#14202b") >= 7.0
    assert _contrast_ratio(tokens["--cg-teal-focus"], "#14202b") >= 7.0

    # Verify keyboard focus-visible rings and 390px mobile breakpoint + 44px touch targets.
    assert ":focus-visible" in source
    assert "outline:" in source
    assert "@media (max-width: 900px)" in source
    assert "@media (max-width: 480px)" in source
    assert "min-height: 44px" in source


def test_no_defense_specific_search_placeholder_jargon_in_ui_pages():
    pages_dir = REPO_ROOT / "src" / "career_intel" / "ui" / "pages"
    for page_file in pages_dir.glob("*.py"):
        text = page_file.read_text(encoding="utf-8")
        assert "radar remote secret" not in text.casefold(), (
            f"Defense-specific search example left in {page_file.name}"
        )


def test_apptest_help_page_consolidates_quick_start_and_safety_guardrails():
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    def _help_app():
        from career_intel.ui.pages.help import _render_help

        _render_help()

    app = AppTest.from_function(_help_app).run(timeout=APP_TEST_TIMEOUT_SECONDS)
    assert not app.exception
    assert any("Help & Safety" in t.value for t in app.title)
    subheaders = [s.value for s in app.subheader]
    assert "Quick start (under 15 minutes)" in subheaders
    assert "Safety, privacy & guardrails" in subheaders
    assert "Terms" in subheaders
    body = "\n".join(m.value for m in app.markdown)
    assert "Your data stays local" in body
    assert "Official sources only" in body
    assert "Human in the loop" in body


def test_apptest_first_run_empty_states_are_actionable_and_plain_language(tmp_path):
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    def _empty_pages_app(root_str: str):
        from pathlib import Path

        from career_intel.dashboard import load_dashboard
        from career_intel.ui.pages.opportunities import _render_opportunities
        from career_intel.ui.pages.overview import _render_overview
        from career_intel.ui.pages.review import _render_review_inbox
        from career_intel.ui.pages.weekly import _render_weekly_changes

        root = Path(root_str)
        model = load_dashboard(root)
        _render_overview(model, root)
        _render_opportunities(model)
        _render_review_inbox(root, model)
        _render_weekly_changes(model)

    app = AppTest.from_function(_empty_pages_app, args=(str(tmp_path),)).run(
        timeout=APP_TEST_TIMEOUT_SECONDS
    )
    assert not app.exception

    subheaders = [s.value for s in app.subheader]
    assert "No saved jobs yet" in subheaders
    assert "Nothing waiting in your Review Inbox" in subheaders
    assert "No weekly changes recorded yet" in subheaders

    all_info = "\n".join(i.value for i in app.info)
    assert "Find Jobs" in all_info
    assert "Discover Companies" in all_info
