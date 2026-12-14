"""Markdown report generation for weekly career intel."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import List, Optional, Sequence

from .models import BUSINESS_TYPES, ScoredOpportunity
from .pilot import calibration_result, validate_opportunity_capture
from .resume_tailoring import load_resume_angle_config
from .score import parse_opportunity_file, score_opportunity
from .target_companies import load_target_companies, merge_target_companies_into_scoring_config
from .workspace_config import workspace_career_preferences, workspace_scoring_config


def build_report(
    root: Path,
    week: str = "current",
    output_path: Optional[Path] = None,
    generated_date: Optional[date] = None,
) -> str:
    root = Path(root)
    output = output_path or root / "reports" / "weekly_report.md"
    config = workspace_scoring_config(root)
    config["career_preferences"] = workspace_career_preferences(root)
    profile_text = _read_optional(root / "PROFILE.md")
    master_resume_text = _read_optional(root / "resumes" / "source" / "MASTER_RESUME.md")
    resume_angle_config = load_resume_angle_config(root / "config" / "resume_angles.yaml")
    target_config = load_target_companies(
        root / "config" / "target_companies.yaml",
        profile_text=profile_text,
        local_path=root / "data" / "profile" / "company_lists" / "target_companies.md",
    )
    config = merge_target_companies_into_scoring_config(config, target_config)
    opportunities = load_opportunities(root)
    scored = [
        score_opportunity(
            opportunity=opportunity,
            config=config,
            profile_text=profile_text,
            master_resume_text=master_resume_text,
            resume_angle_config=resume_angle_config,
        )
        for opportunity in opportunities
    ]
    scored.sort(key=lambda item: item.score.total, reverse=True)
    report = render_report(scored, week=week, generated_date=generated_date or date.today())
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(report, encoding="utf-8")
    return report


def load_opportunities(root: Path) -> List:
    job_dir = root / "data" / "raw" / "job_posts"
    contracting_dir = root / "data" / "raw" / "contracting_opportunities"
    opportunities = []

    for path in sorted(job_dir.glob("*.md")):
        opportunities.append(parse_opportunity_file(path, default_type="W-2 job"))
    for path in sorted(contracting_dir.glob("*.md")):
        opportunities.append(parse_opportunity_file(path, default_type="prime subcontracting lead"))

    return opportunities


def render_report(scored: Sequence[ScoredOpportunity], week: str, generated_date: date) -> str:
    career = [item for item in scored if not is_business_opportunity(item)]
    business = [item for item in scored if is_business_opportunity(item)]
    skipped = [item for item in scored if item.recommended_action == "skip"]
    action_items = [item for item in scored if item.recommended_action not in {"skip", "save for later"}]
    pilot_results = _pilot_results(scored, generated_date)
    pilot_counts = _pilot_counts(pilot_results)

    lines = [
        "# Weekly Career & ChatterGuru Opportunity Intelligence",
        "",
        f"Generated: {generated_date.isoformat()}",
        f"Week: {week}",
        "",
        "## Executive Summary",
        "",
        f"- Opportunities reviewed: {len(scored)} total, {len(career)} career, {len(business)} ChatterGuru business",
        f"- Inputs with validation warnings/errors: {pilot_counts['validation_attention']}",
        f"- Opportunities awaiting human decision: {pilot_counts['awaiting_human_decision']}",
        f"- Machine/human mismatches: {pilot_counts['mismatches']}",
        f"- Conflict reviews needing attention: {pilot_counts['conflict_attention']}",
        f"- Expired deadlines: {pilot_counts['expired_deadlines']}",
        f"- Highest-priority next action: {_best_action(action_items)}",
        f"- Best W-2 fit: {_best_label(career, preferred_type='W-2 job')}",
        f"- Best remote fit: {_best_remote(scored)}",
        f"- Best DC/MD/VA fit: {_best_regional(scored)}",
        f"- Best ChatterGuru lead: {_best_label(business)}",
        f"- Highest compensation/value signal: {_best_by_dimension(scored, 'compensation_fit')}",
        f"- Best strategic long-term fit: {_best_by_dimension(scored, 'strategic_career')}",
        "",
        "## Manual Pilot Calibration",
        "",
        "| Rank | Company / Role | Machine Score | Machine Action | Human Decision | Agreement | Employer Quality Review | Validation |",
        "|---:|---|---:|---|---|---|---|---|",
    ]

    if pilot_results:
        for rank, item, validation, calibration in pilot_results:
            opp = item.opportunity
            lines.append(
                "| {rank} | {label} | {score:.1f} | {machine} | {human} | {agreement} | {quality} | {status} |".format(
                    rank=rank,
                    label=_cell(f"{opp.company} / {opp.title}"),
                    score=item.score.total,
                    machine=_cell(calibration.machine_action),
                    human=_cell(calibration.human_decision),
                    agreement=_cell(calibration.agreement),
                    quality=_cell(_short_text(opp.fields.get("employer_quality_review", "None"), 80)),
                    status=_cell(validation.status),
                )
            )
    else:
        lines.append("| - | No opportunities found | - | - | - | - | - | - |")

    lines.extend(["", "## Input Quality / Review Queue", ""])
    lines.extend(_input_quality_queue_lines(pilot_results))
    lines.extend(
        [
            "",
            "## Career Opportunities",
            "",
            "| Rank | Score | Company | Role | Location | Remote | Salary | Clearance | Action | Rationale |",
            "|---:|---:|---|---|---|---|---:|---|---|---|",
        ]
    )

    if career:
        for rank, item in enumerate(career[:10], start=1):
            opp = item.opportunity
            lines.append(
                "| {rank} | {score:.1f} | {company} | {title} | {location} | {remote} | {salary} | {clearance} | {action} | {rationale} |".format(
                    rank=rank,
                    score=item.score.total,
                    company=_cell(opp.company),
                    title=_cell(opp.title),
                    location=_cell(opp.location),
                    remote=_cell(opp.remote_status),
                    salary=_cell(opp.salary_range),
                    clearance=_cell(opp.clearance),
                    action=_cell(item.recommended_action),
                    rationale=_cell(_short_rationale(item)),
                )
            )
    else:
        lines.append("| - | - | No career opportunities found | - | - | - | - | - | - | - |")

    lines.extend(
        [
            "",
            "## ChatterGuru Business Opportunities",
            "",
            "| Rank | Score | Customer/Prime | Opportunity | Vehicle | Location | BD Fit | Est. Value | Next Step | Rationale |",
            "|---:|---:|---|---|---|---|---:|---:|---|---|",
        ]
    )

    if business:
        for rank, item in enumerate(business[:5], start=1):
            opp = item.opportunity
            vehicle = opp.fields.get("vehicle", opp.opportunity_type)
            lines.append(
                "| {rank} | {score:.1f} | {company} | {title} | {vehicle} | {location} | {fit:.1f} | {value} | {action} | {rationale} |".format(
                    rank=rank,
                    score=item.score.total,
                    company=_cell(opp.company),
                    title=_cell(opp.title),
                    vehicle=_cell(vehicle),
                    location=_cell(opp.location),
                    fit=item.score.business_development,
                    value=_cell(opp.salary_range),
                    action=_cell(item.recommended_action),
                    rationale=_cell(_short_rationale(item)),
                )
            )
    else:
        lines.append("| - | - | No ChatterGuru business opportunities found | - | - | - | - | - | - | - |")

    lines.extend(["", "## Opportunity Details", ""])
    if scored:
        for rank, item in enumerate(scored, start=1):
            opp = item.opportunity
            validation = validate_opportunity_capture(opp, today=generated_date)
            calibration = calibration_result(item)
            lines.extend(
                [
                    f"### {rank}. {opp.title} - {opp.company}",
                    "",
                    f"- Type: {opp.opportunity_type}",
                    f"- Recommended action: {item.recommended_action}",
                    f"- Source path: `{opp.source_path.as_posix()}`",
                    f"- Total score: {item.score.total:.1f}",
                    f"- Target company match: {_target_company_match_label(item)}",
                    f"- Strongest match: {item.strongest_match}",
                    f"- Missing/weak areas: {item.weak_areas}",
                    f"- Compensation/value target: {opp.salary_range}",
                    f"- Compensation assessment: {item.score.compensation_assessment or 'None'}",
                    f"- Technical assessment: {item.score.technical_assessment or 'None'}",
                    f"- Hard requirement signals: {_list_label(item.score.hard_requirement_signals)}",
                    f"- Potential hard gaps: {_list_label(item.score.potential_hard_gaps)}",
                    f"- Hard gap review required: {_yes_no(item.score.hard_gap_review_required)}",
                    f"- Commute / lifestyle fit: {item.score.location_fit:.1f}",
                    f"- Commute tier: {item.commute_preference.commute_tier}",
                    f"- Work model: {item.commute_preference.work_model}",
                    f"- Career path: {item.commute_preference.career_path}",
                    f"- Relocation support offered: {_yes_no(item.commute_preference.relocation_support_offered)}",
                    f"- Matched location signals: {_list_label(item.commute_preference.matched_location_signals)}",
                    f"- Preference rationale: {_list_label(item.commute_preference.reasons)}",
                    f"- Preference human-review notes: {_list_label(item.commute_preference.human_review_notes)}",
                    f"- Pilot validation status: {validation.status}",
                    f"- Machine/human agreement: {calibration.agreement}",
                    _pilot_capture_lines(item),
                    "",
                    "| Score Dimension | Score |",
                    "|---|---:|",
                    f"| Technical match | {item.score.technical_match:.1f} |",
                    f"| Compensation/value fit | {item.score.compensation_fit:.1f} |",
                    f"| Commute / Lifestyle Fit | {item.score.location_fit:.1f} |",
                    f"| Clearance leverage | {item.score.clearance_leverage:.1f} |",
                    f"| ChatterGuru BD potential | {item.score.business_development:.1f} |",
                    f"| Strategic career value | {item.score.strategic_career:.1f} |",
                    f"| Application effort/friction | {item.score.application_effort:.1f} |",
                    "",
                    "**Rationale**",
                    "",
                    _rationale_lines(item),
                    "",
                    "**Resume Tailoring**",
                    "",
                    _tailoring_lines(item),
                    "",
                ]
            )
    else:
        lines.extend(
            [
                "No opportunity markdown files were found in `data/raw/job_posts` or `data/raw/contracting_opportunities`.",
                "",
            ]
        )

    lines.extend(["## Resume Tailoring Queue", ""])
    tailoring = [item for item in scored if item.recommended_action in {"apply now", "tailor resume", "network first"}]
    if tailoring:
        for item in tailoring[:5]:
            secondary = f" / {item.tailoring.secondary_angle}" if item.tailoring.secondary_angle else ""
            lines.append(
                f"- {item.opportunity.title}: {item.tailoring.primary_angle}{secondary} "
                f"({item.tailoring.contact_profile})"
            )
    else:
        lines.append("- No resume tailoring actions this week.")

    lines.extend(["", "## Outreach Actions", ""])
    outreach = [item for item in scored if item.recommended_action in {"network first", "ChatterGuru lead"}]
    if outreach:
        for item in outreach[:5]:
            lines.append(f"- {item.opportunity.company}: {item.recommended_action} for {item.opportunity.title}")
    else:
        lines.append("- No outreach actions identified from current inputs.")

    lines.extend(["", "## Archive / Review Queue", ""])
    archive = skipped or [item for item in scored if item.score.total < 55]
    if archive:
        for item in archive:
            lines.append(f"- {item.opportunity.title} - {item.opportunity.company}: {item.weak_areas}")
    else:
        lines.append("- No rejected or low-fit opportunities this week.")

    lines.append("")
    return "\n".join(lines)


def is_business_opportunity(item: ScoredOpportunity) -> bool:
    if item.opportunity.opportunity_type in BUSINESS_TYPES:
        return True
    if item.commute_preference.career_path in {"personal_w2", "personal_contract"}:
        return False
    return item.score.business_development >= 85


def _pilot_results(scored: Sequence[ScoredOpportunity], generated_date: date):
    return [
        (rank, item, validate_opportunity_capture(item.opportunity, today=generated_date), calibration_result(item))
        for rank, item in enumerate(scored, start=1)
    ]


def _pilot_counts(pilot_results) -> dict[str, int]:
    return {
        "validation_attention": sum(1 for _, _, validation, _ in pilot_results if validation.status != "ok"),
        "awaiting_human_decision": sum(
            1 for _, _, _, calibration in pilot_results if calibration.agreement == "not reviewed"
        ),
        "mismatches": sum(1 for _, _, _, calibration in pilot_results if calibration.agreement == "mismatch"),
        "conflict_attention": sum(
            1
            for _, _, validation, _ in pilot_results
            if _has_issue(validation, {"missing_conflict_review", "conflict_review_needs_attention"})
        ),
        "expired_deadlines": sum(
            1 for _, _, validation, _ in pilot_results if _has_issue(validation, {"expired_deadline"})
        ),
    }


def _input_quality_queue_lines(pilot_results) -> List[str]:
    lines: List[str] = []
    for _, item, validation, calibration in pilot_results:
        notes = [
            issue.message
            for issue in validation.issues
            if issue.severity in {"error", "warning"} or issue.code == "awaiting_human_decision"
        ]
        if calibration.agreement == "mismatch":
            notes.append(
                f"Machine action `{calibration.machine_action}` differs from human decision `{calibration.human_decision}`."
            )
        if notes:
            lines.append(
                "- {title} - {company}: {notes}".format(
                    title=item.opportunity.title,
                    company=item.opportunity.company,
                    notes="; ".join(_short_text(note, 120) for note in notes[:4]),
                )
            )
    if not lines:
        return ["- No input-quality or calibration issues surfaced."]
    return lines


def _has_issue(validation, codes: set[str]) -> bool:
    return any(issue.code in codes for issue in validation.issues)


def _read_optional(path: Path) -> str:
    if path.exists():
        return path.read_text(encoding="utf-8")
    return ""


def _best_label(items: Sequence[ScoredOpportunity], preferred_type: Optional[str] = None) -> str:
    candidates = list(items)
    if preferred_type:
        preferred = [item for item in candidates if item.opportunity.opportunity_type == preferred_type]
        if preferred:
            candidates = preferred
    if not candidates:
        return "None found"
    item = max(candidates, key=lambda value: value.score.total)
    return f"{item.opportunity.title} at {item.opportunity.company} ({item.score.total:.1f})"


def _best_remote(items: Sequence[ScoredOpportunity]) -> str:
    remote = [item for item in items if item.opportunity.remote_status == "remote"]
    return _best_label(remote)


def _best_regional(items: Sequence[ScoredOpportunity]) -> str:
    regional = [item for item in items if _has_specific_regional_signal(item)]
    return _best_label(regional)


def _has_specific_regional_signal(item: ScoredOpportunity) -> bool:
    broad_only = {"maryland", "virginia"}
    signals = {signal.lower() for signal in item.commute_preference.matched_location_signals}
    specific_signals = signals - broad_only
    if not specific_signals:
        return False
    return item.commute_preference.commute_tier in {"remote", "very_short", "nearby", "moderate"}


def _best_by_dimension(items: Sequence[ScoredOpportunity], dimension: str) -> str:
    if not items:
        return "None found"
    item = max(items, key=lambda value: getattr(value.score, dimension))
    return f"{item.opportunity.title} at {item.opportunity.company} ({getattr(item.score, dimension):.1f})"


def _best_action(items: Sequence[ScoredOpportunity]) -> str:
    if not items:
        return "No immediate action"
    item = max(items, key=lambda value: value.score.total)
    return f"{item.recommended_action} - {item.opportunity.title} at {item.opportunity.company}"


def _short_rationale(item: ScoredOpportunity) -> str:
    if item.score.reasons:
        return item.score.reasons[0]
    return item.strongest_match


def _rationale_lines(item: ScoredOpportunity) -> str:
    if not item.score.reasons:
        return "- No automated rationale available from public-safe fields."
    return "\n".join(f"- {reason}" for reason in item.score.reasons)


def _tailoring_lines(item: ScoredOpportunity) -> str:
    tailoring = item.tailoring
    lines = [
        f"- Primary resume angle: {tailoring.primary_angle}",
    ]
    if tailoring.secondary_angle:
        lines.append(f"- Secondary angle: {tailoring.secondary_angle}")
    lines.extend(
        [
            f"- Contact profile: {tailoring.contact_profile}",
            f"- Suggested headline: {tailoring.suggested_headline}",
            f"- Opening positioning summary: {tailoring.opening_summary}",
            f"- Evidence strength: {tailoring.evidence_strength}",
            f"- Key themes to emphasize: {_list_label(tailoring.capability_themes_to_emphasize)}",
            f"- Evidence anchors: {_list_label(tailoring.evidence_anchors)}",
            f"- Areas to de-emphasize: {_list_label(tailoring.areas_to_deemphasize)}",
            f"- Human-review notes: {_list_label(tailoring.human_review_notes)}",
        ]
    )
    return "\n".join(lines)


def _pilot_capture_lines(item: ScoredOpportunity) -> str:
    fields = item.opportunity.fields
    pilot_fields = [
        ("Source URL", "source_url"),
        ("Saved date", "saved_date"),
        ("Posted date", "posted_date"),
        ("Deadline", "deadline"),
        ("Contact", "contact"),
        ("Conflict review", "conflict_review"),
        ("Human decision", "human_decision"),
        ("Human fit notes", "human_fit_notes"),
        ("Employer quality review", "employer_quality_review"),
        ("Employer review source", "employer_review_source"),
    ]
    lines = [f"- {label}: {fields[key]}" for label, key in pilot_fields if fields.get(key)]
    if not lines:
        return "- Pilot capture notes: None"
    return "\n".join(["- Pilot capture notes:"] + [f"  - {line[2:]}" for line in lines])


def _target_company_match_label(item: ScoredOpportunity) -> str:
    if not item.score.target_company_matches:
        return "None"
    return ", ".join(item.score.target_company_matches)


def _cell(value: object) -> str:
    text = str(value).replace("\n", " ").strip()
    return text.replace("|", "/")


def _short_text(value: object, limit: int) -> str:
    text = str(value).replace("\n", " ").strip()
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 3)].rstrip() + "..."


def _list_label(values: Sequence[str]) -> str:
    if not values:
        return "None"
    return "; ".join(str(value).replace("\n", " ").strip() for value in values)


def _yes_no(value: bool) -> str:
    return "yes" if value else "no"
