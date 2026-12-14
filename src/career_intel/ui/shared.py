"""Shared Streamlit display helpers without application-shell side effects."""

from __future__ import annotations

from collections.abc import Iterable

import streamlit as st

from career_intel.compensation import format_annual_range, format_hourly_range
from career_intel.dashboard import DashboardNotice, OpportunityView, plain_label
from career_intel.qualification_evidence import QualificationRequirementResult


def _render_notices(notices: Iterable[DashboardNotice]) -> None:
    for notice in notices:
        if notice.severity == "error":
            st.error(notice.message)
        elif notice.severity == "warning":
            st.warning(notice.message)
        else:
            st.info(notice.message)


def _render_review_flash() -> None:
    flash = st.session_state.pop("career_review_flash", None)
    if not flash:
        return
    severity, message = flash
    if severity == "success":
        st.success(message)
    elif severity == "warning":
        st.warning(message)
    else:
        st.error(message)


def _set_review_flash(severity: str, message: str) -> None:
    st.session_state["career_review_flash"] = (severity, message)
    st.rerun()


def _decision_reason_placeholder(action: str) -> str:
    return {
        "accept_promote": "Why is this opportunity worth promoting into formal scoring?",
        "defer": "What needs to happen before you review it again?",
        "reject": "Why is this opportunity not worth pursuing?",
        "duplicate": "What evidence shows these are the same opportunity?",
        "requeue": "What changed that makes another review worthwhile?",
    }.get(action, "Explain this decision.")


def _opportunity_table_row(row: OpportunityView) -> dict[str, object]:
    return {
        "Title": row.title,
        "Company": row.company,
        "Location": row.location,
        "Work model": plain_label(row.work_model),
        "Annual range": format_annual_range(
            row.annual_compensation_floor,
            row.annual_compensation_ceiling,
        ),
        "Annual midpoint": format_annual_range(
            row.annual_compensation_midpoint,
            row.annual_compensation_midpoint,
        ),
        "Hourly range": format_hourly_range(
            row.hourly_compensation_floor,
            row.hourly_compensation_ceiling,
        ),
        "Additional pay": _additional_pay_label(
            row.compensation_has_bonus,
            row.compensation_has_equity,
        ),
        "Required": row.qualification_required_count,
        "Required needing review": row.qualification_unresolved_required_count,
        "Relevance band": plain_label(row.relevance_band),
        "Relevance score": row.relevance_score,
        "Queue status": plain_label(row.queue_status),
        "Opportunity lane": plain_label(row.opportunity_lane),
        "Source": row.source_url,
    }


def _additional_pay_label(has_bonus: bool, has_equity: bool) -> str:
    labels = []
    if has_bonus:
        labels.append("Bonus")
    if has_equity:
        labels.append("Equity")
    return " + ".join(labels) if labels else "Not stated"


def _render_review_sort_guidance(sort_by: str) -> None:
    if sort_by == "required_evidence_review":
        st.caption(
            "Review ordering only: available explicit required statements with "
            "fewer items needing review come first. A result with no extracted "
            "requirements or unavailable analysis stays unknown and sorts last; "
            "it is not zero gaps or a qualification decision."
        )
    elif sort_by == "annual_ceiling_evidence_desc":
        st.caption(
            "Review ordering only: posted annual ceiling comes first; required "
            "evidence breaks equal-ceiling ties. Unknown annual pay stays last. "
            "Hourly pay is not annualized, and this is not a total-compensation or "
            "qualification estimate."
        )


def _render_qualification_evidence(
    *,
    available: bool,
    required_count: int,
    preferred_count: int,
    unresolved_required_count: int,
    requirements: tuple[QualificationRequirementResult, ...],
    warnings: tuple[str, ...],
) -> None:
    st.subheader("Qualification evidence")
    st.info(
        "This maps explicit public requirements to public-safe resume anchors. "
        "It is not a qualified/unqualified decision, and every exact claim still "
        "requires human review."
    )
    if not available:
        st.warning("Qualification evidence is unavailable for this opportunity.")
        return
    with st.container(horizontal=True):
        st.metric("Required statements", required_count, border=True)
        st.metric("Preferred statements", preferred_count, border=True)
        st.metric(
            "Required needing review",
            unresolved_required_count,
            border=True,
        )
    for warning in warnings:
        st.warning(warning)
    if not requirements:
        st.caption(
            "No explicit required or preferred qualification statements were "
            "identified conservatively."
        )
        return
    st.dataframe(
        [
            {
                "Class": plain_label(item.requirement_type),
                "Public requirement": item.statement,
                "Evidence state": plain_label(item.evidence_state),
                "Relevant capabilities": "; ".join(item.capability_labels),
                "Public-safe anchors": " | ".join(item.evidence_anchors),
                "Cautions": " | ".join(item.cautions),
            }
            for item in requirements
        ],
        hide_index=True,
        width="stretch",
    )


def _escape_markdown(value: str) -> str:
    escaped = str(value or "")
    for character in (
        "\\",
        "`",
        "*",
        "_",
        "{",
        "}",
        "[",
        "]",
        "<",
        ">",
        "#",
        "+",
        "-",
        "!",
        "|",
    ):
        escaped = escaped.replace(character, f"\\{character}")
    return escaped
