"""Existing Streamlit page rendering extracted from the app shared."""

from __future__ import annotations

import streamlit as st

from career_intel.dashboard import (
    HELP_GLOSSARY,
)


def _render_help() -> None:
    st.title("Help & Safety")
    st.caption("Plain-language guide, privacy guardrails, and term glossary.")

    with st.container(border=True):
        st.subheader("Quick start (under 15 minutes)")
        st.markdown(
            "1. **Set Up Workspace:** Pick a starter pack, set your target roles, region or remote preference, and pay targets.\n"
            "2. **Discover Companies & Find Jobs:** Browse curated employers offline, add favorites to your watchlist, or preview openings from approved job boards.\n"
            "3. **Review Inbox & Pursuits:** Rate fit, decide which openings to accept, optionally track them in Pursuits, and generate a scored report.\n"
            "4. **Resume Studio:** Generate tailored Markdown and DOCX drafts grounded strictly in your verified background."
        )

    with st.container(border=True):
        st.subheader("Safety, privacy & guardrails")
        st.markdown(
            "- **Your data stays local:** Profiles, resumes, notes, and pursuits live in your workspace folder on your machine.\n"
            "- **Official sources only:** Career Intel checks official employer career pages and documented public job boards — never logged-in aggregator scraping.\n"
            "- **Nothing runs behind your back:** Browsing and filtering make zero network calls. Live refreshes and file saves always require your explicit confirmation.\n"
            "- **Human in the loop:** Feedback and queue decisions are separate, no action contacts an employer or submits an application, and Resume Studio never invents experience, degrees, or metrics."
        )

    with st.container(border=True):
        st.subheader("Terms")
        for item in HELP_GLOSSARY:
            st.markdown(f"**{item.term}**")
            st.write(item.definition)
