"""Optional Criteria Coach Q&A turning fuzzy goals into a confirmed profile.yaml diff (Slice E4.2).

Accepts an optional model callback returning strict JSON conforming to the
coach schema, or falls back deterministically to an offline rule-based goal
parser when no model is configured. Never writes ``profile.yaml`` without
explicit user confirmation of the generated diff, and refuses to write when
``profile.yaml`` changed on disk after the diff was proposed.

Outbound AI boundary: this module never performs network calls itself. When a
``model_fn`` is supplied, it receives ``json.dumps`` of
:func:`build_coach_prompt_payload`, which includes the user's free-text goals
verbatim. Callers MUST route ``model_fn`` through ``ai_provider``'s outbound
preview and approval gate (``build_outbound_preview`` followed by
``invoke_ai_request`` with ``preview_approved=True`` and the approved payload
SHA-256) so the user sees and approves the exact payload before it leaves the
machine. The payload's top-level keys (``workflow``, ``instruction``,
``approved_profile_summary``) are all within ``ai_provider``'s
``ALLOWED_EVIDENCE_FIELDS`` allowlist so the payload passes that firewall
unchanged.
"""

from __future__ import annotations

import difflib
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from .workspace_profile import (
    VALID_RELOCATION_POLICIES,
    VALID_REMOTE_PREFERENCES,
    WorkspaceProfile,
    WorkspaceProfileError,
    find_profile_yaml,
    load_workspace_profile,
    save_workspace_profile,
    validate_workspace_profile_data,
)

COACH_SCHEMA_VERSION = "1"
MAX_GOAL_CHARS = 4000
MAX_LIST_SUGGESTIONS = 20
MAX_RATIONALE_CHARS = 1000
_NEGATION_WINDOW_WORDS = 3

_ALLOWED_COACH_KEYS = frozenset(
    {
        "target_role_families",
        "domains",
        "dealbreakers",
        "remote_preference",
        "relocation_policy",
        "home_zones",
        "w2_min",
        "w2_target",
        "rationale",
    }
)

_OFFLINE_DOMAIN_KEYWORDS: tuple[tuple[str, str], ...] = (
    ("climate", "Climate & Clean Energy"),
    ("energy", "Energy Systems"),
    ("space", "Space Systems"),
    ("satcom", "SATCOM"),
    ("robotics", "Robotics & Autonomy"),
    ("autonomy", "Autonomy"),
    ("radar", "Radar & Sensor Systems"),
    ("ai", "Applied AI / ML"),
    ("data", "Data Platforms"),
    ("distributed", "Distributed Systems"),
    ("platform", "Platform Engineering"),
    ("health", "Healthcare / Clinical"),
    ("fintech", "Fintech"),
    ("security", "Security Engineering"),
)
_OFFLINE_ROLE_KEYWORDS: tuple[tuple[str, str], ...] = (
    ("technical leadership", "Principal / Staff Technical Lead"),
    ("tech lead", "Staff Technical Lead"),
    ("staff", "Staff Engineer"),
    ("principal", "Principal Engineer"),
    ("architect", "Systems / Solutions Architect"),
    ("director", "Engineering Director"),
    ("manager", "Engineering Manager"),
    ("advisor", "Technical Advisor"),
    ("consult", "Independent Consultant"),
)
_OFFLINE_DEALBREAKER_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bburned\s+out\s+on\s+lab\s+work\b|\bno\s+lab\s+work\b", re.I), "Mandatory on-site lab work"),
    (re.compile(r"\bno\s+(?:24/7\s+)?on[- ]?call\b", re.I), "24/7 primary on-call"),
    (re.compile(r"\bno\s+travel\b|\bminimal\s+travel\b", re.I), "Heavy travel (>25%)"),
    (re.compile(r"\bno\s+relocation\b|\bcannot\s+relocate\b", re.I), "Mandatory relocation"),
)

# Clause boundaries: sentence punctuation, every comma, "and", "toward(s)", and
# contrastive conjunctions ("but" is kept inside "anything but").
_CLAUSE_BOUNDARY = re.compile(
    r"[.;:!?,\n]|\b(?:and|towards?|however|although|though|whereas|instead|"
    r"(?<!anything )(?<!nothing )(?<!everything )but)\b"
)
# Negation cues that flip a following keyword within the same clause. Input is
# casefolded with curly apostrophes normalised before matching.
_NEGATION_CUE = re.compile(
    r"\b(?:not|no|never|nor|neither|avoid|avoiding|without|except|cannot|"
    r"\w+n't|dont|doesnt|didnt|isnt|wont|cant|wouldnt|shouldnt|couldnt|"
    r"hate[sd]?|hating|other\s+than|anything\s+but|everything\s+but|zero\s+interest|rather\s+than|instead\s+of|"
    r"away\s+from|no\s+longer|tired\s+of|sick\s+of|done\s+with|fed\s+up\s+with|"
    r"prefer(?:red|s)?\s+over)\b"
)
# Negations that follow the keyword ("remote not required", "isn't important").
_TRAILING_NEGATION = re.compile(
    r"^\s*(?:\S+\s+){0,2}?(?:is\s+not|isn't|not|is\s+no\s+longer)\s+"
    r"(?:required|needed|necessary|important|essential|a\s+must)\b"
)
# List continuation: a negation carries across bare list items within a strong
# clause ("No crypto, fintech or gambling"), but not into a new clause.
_LIST_STRONG_BOUNDARY = re.compile(
    r"[.;:!?\n]|\b(?:towards?|however|although|though|whereas|instead|"
    r"(?<!anything )(?<!nothing )(?<!everything )but)\b"
)
_LIST_WEAK_BOUNDARY = re.compile(r"(,|\b(?:and|or|nor)\b)")
_LIST_ITEM_FILLER = frozenset(
    {"a", "an", "the", "either", "neither", "any", "roles", "role", "work", "jobs", "job", "positions"}
)
# A segment containing one of these is a fresh clause, not a bare list item.
_LIST_CLAUSE_OPENER = re.compile(
    r"\b(?:i|i'd|i'm|i've|me|my|want\w*|prefer\w*|like|love|please|looking|interested|"
    r"keen|focus\w*|open|happy|great|fine|ideal|ok|okay|welcome|in|for|at|with|to|is|are|"
    r"be|would|will|can|need|seek\w*|anymore|again)\b"
)
_LIST_POSITIVE_TAIL = re.compile(
    r"\b(?:please|great|fine|ideal|welcome|preferred|ok|okay|good|love)\b"
)
# Words that do not count toward the negation window ("never want to be a manager").
_NEGATION_FILLER_WORDS = frozenset(
    {
        "a", "an", "the", "to", "be", "being", "been", "become", "becoming", "want",
        "wanted", "wanting", "would", "like", "any", "more", "of", "in", "on", "at",
        "for", "or", "nor", "i", "i'd", "i'm", "me", "my", "really", "ever", "again",
        "have", "has", "had", "do", "doing", "get", "go", "into", "as", "interested",
        "work", "working", "role", "roles", "job", "jobs", "position", "positions",
    }
)


class CriteriaCoachError(ValueError):
    """Raised when coach input, model JSON schema, or diff confirmation fails."""


@dataclass(frozen=True)
class CoachProposal:
    """Validated structured criteria proposal returned by AI or offline fallback."""

    target_role_families: tuple[str, ...] = ()
    domains: tuple[str, ...] = ()
    dealbreakers: tuple[str, ...] = ()
    remote_preference: str | None = None
    relocation_policy: str | None = None
    home_zones: tuple[str, ...] = ()
    w2_min: int | None = None
    w2_target: int | None = None
    rationale: str = ""
    source_mode: str = "offline_rule_based"  # offline_rule_based | ai_assisted


@dataclass(frozen=True)
class ProfileFieldDiff:
    """One single-field before/after change in a proposed WorkspaceProfile diff."""

    field_path: str
    before_value: Any
    after_value: Any

    def to_dict(self) -> dict[str, Any]:
        return {
            "field_path": self.field_path,
            "before_value": self.before_value,
            "after_value": self.after_value,
        }


@dataclass(frozen=True)
class CriteriaCoachDiff:
    """Reviewable WorkspaceProfile diff requiring explicit approval before saving."""

    source_mode: str
    rationale: str
    before_profile: WorkspaceProfile
    after_profile: WorkspaceProfile
    field_diffs: tuple[ProfileFieldDiff, ...]
    unified_yaml_diff: str
    warnings: tuple[str, ...] = ()

    @property
    def has_changes(self) -> bool:
        return bool(self.field_diffs)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": COACH_SCHEMA_VERSION,
            "source_mode": self.source_mode,
            "rationale": self.rationale,
            "has_changes": self.has_changes,
            "field_diffs": [d.to_dict() for d in self.field_diffs],
            "unified_yaml_diff": self.unified_yaml_diff,
            "warnings": list(self.warnings),
        }


def _clean_str_list(raw: Any, field_name: str) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list) or any(not isinstance(item, str) for item in raw):
        raise CriteriaCoachError(f"Coach field '{field_name}' must be a list of strings.")
    seen: set[str] = set()
    out: list[str] = []
    for item in raw:
        cleaned = " ".join(item.split()).strip()
        if not cleaned:
            continue
        key = cleaned.casefold()
        if key not in seen:
            seen.add(key)
            out.append(cleaned[:120])
    if len(out) > MAX_LIST_SUGGESTIONS:
        raise CriteriaCoachError(
            f"Coach field '{field_name}' exceeds maximum of {MAX_LIST_SUGGESTIONS} items."
        )
    return tuple(out)


def _clean_optional_int(raw: Any, field_name: str) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        raise CriteriaCoachError(
            f"Coach field '{field_name}' must be a non-negative integer or null."
        )
    return raw


def _cap_rationale(text: str) -> str:
    if len(text) <= MAX_RATIONALE_CHARS:
        return text
    return text[: MAX_RATIONALE_CHARS - 1].rstrip() + "…"


def parse_coach_response_json(raw_json: str) -> CoachProposal:
    """Strictly validate a JSON response string from an optional AI model."""
    text = str(raw_json or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE).strip()
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise CriteriaCoachError(f"Criteria coach response was not valid JSON: {exc}") from exc

    if not isinstance(parsed, Mapping):
        raise CriteriaCoachError("Criteria coach JSON root must be an object.")

    unknown = sorted(set(str(k) for k in parsed.keys()) - _ALLOWED_COACH_KEYS)
    if unknown:
        raise CriteriaCoachError(
            f"Criteria coach JSON contained unsupported keys: {', '.join(unknown)}."
        )

    remote_pref = parsed.get("remote_preference")
    if remote_pref is not None:
        if not isinstance(remote_pref, str) or remote_pref not in VALID_REMOTE_PREFERENCES:
            raise CriteriaCoachError(
                f"remote_preference must be one of {sorted(VALID_REMOTE_PREFERENCES)}."
            )

    reloc_policy = parsed.get("relocation_policy")
    if reloc_policy is not None:
        if not isinstance(reloc_policy, str) or reloc_policy not in VALID_RELOCATION_POLICIES:
            raise CriteriaCoachError(
                f"relocation_policy must be one of {sorted(VALID_RELOCATION_POLICIES)}."
            )

    w2_min = _clean_optional_int(parsed.get("w2_min"), "w2_min")
    w2_target = _clean_optional_int(parsed.get("w2_target"), "w2_target")
    if w2_min is not None and w2_target is not None and w2_min > w2_target:
        raise CriteriaCoachError("Coach w2_min cannot exceed w2_target.")

    rationale_raw = parsed.get("rationale", "")
    if rationale_raw is not None and not isinstance(rationale_raw, str):
        raise CriteriaCoachError("Coach field 'rationale' must be a string.")

    return CoachProposal(
        target_role_families=_clean_str_list(
            parsed.get("target_role_families"), "target_role_families"
        ),
        domains=_clean_str_list(parsed.get("domains"), "domains"),
        dealbreakers=_clean_str_list(parsed.get("dealbreakers"), "dealbreakers"),
        remote_preference=remote_pref,
        relocation_policy=reloc_policy,
        home_zones=_clean_str_list(parsed.get("home_zones"), "home_zones"),
        w2_min=w2_min,
        w2_target=w2_target,
        rationale=_cap_rationale(" ".join(str(rationale_raw or "").split()).strip()),
        source_mode="ai_assisted",
    )


def _is_negated_in_clause(lower: str, start: int, end: int) -> bool:
    """True when the keyword at ``lower[start:end]`` is negated in its clause.

    Negated when a negation cue precedes it in the same clause with at most
    ``_NEGATION_WINDOW_WORDS`` content (non-filler) words in between, or when it
    is directly followed by "not required" / "isn't important" and similar.
    """
    prefix = lower[:start]
    clause_start = 0
    for boundary in _CLAUSE_BOUNDARY.finditer(prefix):
        clause_start = boundary.end()
    clause = prefix[clause_start:]
    cues = list(_NEGATION_CUE.finditer(clause))
    if cues:
        between = clause[cues[-1].end():].split()
        content = [w for w in between if w.strip("'\"()") not in _NEGATION_FILLER_WORDS]
        if len(content) <= _NEGATION_WINDOW_WORDS:
            return True

    suffix = lower[end:]
    boundary_after = _CLAUSE_BOUNDARY.search(suffix)
    after_clause = suffix[: boundary_after.start()] if boundary_after else suffix
    return bool(_TRAILING_NEGATION.search(after_clause))


def _is_bare_list_item(segment: str) -> bool:
    """A short list item ("fintech", "the data roles") with no new verb or subject."""
    tokens = [t for t in segment.split() if t not in _LIST_ITEM_FILLER]
    return len(tokens) <= 2 and not _LIST_CLAUSE_OPENER.search(segment)


def _is_negated_list_item(lower: str, start: int, end: int) -> bool:
    """True when the keyword continues a negated list ("no crypto, fintech or gambling").

    Walks back over bare list items separated by commas / and / or / nor until
    it finds the negation that opened the list. Any segment that reads as a new
    clause ("I want ...", "staff roles in ..."), or a positive tail ("... please"),
    stops the negation from carrying over.
    """
    prefix = lower[:start]
    clause_start = 0
    for boundary in _LIST_STRONG_BOUNDARY.finditer(prefix):
        clause_start = boundary.end()
    parts = _LIST_WEAK_BOUNDARY.split(prefix[clause_start:])  # [seg, sep, seg, ..., own]
    segments, separators = parts[0::2], parts[1::2]
    if len(segments) < 2:
        return False

    suffix = lower[end:]
    strong_after = _LIST_STRONG_BOUNDARY.search(suffix)
    list_tail = suffix[: strong_after.start()] if strong_after else suffix
    if _LIST_POSITIVE_TAIL.search(list_tail):
        return False
    weak_after = _LIST_WEAK_BOUNDARY.search(list_tail)
    own_item = (
        segments[-1]
        + lower[start:end]
        + (list_tail[: weak_after.start()] if weak_after else list_tail)
    )
    if not _is_bare_list_item(own_item):
        return False
    has_conjunction = any(sep.strip() in ("or", "and", "nor") for sep in separators) or bool(
        re.match(
            r"\s*(?:,\s*)?(?:or|and|nor)\b",
            list_tail[weak_after.start():] if weak_after else "",
        )
    )
    for segment in reversed(segments[:-1]):
        cues = list(_NEGATION_CUE.finditer(segment))
        if cues:
            after_cue = segment[cues[-1].end():]
            if re.search(r"\b(?:anymore|again|keen)\b", after_cue):
                return False
            content = [
                w for w in after_cue.split() if w.strip("'\"()") not in _NEGATION_FILLER_WORDS
            ]
            return has_conjunction and 1 <= len(content) <= _NEGATION_WINDOW_WORDS
        if not _is_bare_list_item(segment):
            return False
    return False


def _is_negated(lower: str, start: int, end: int) -> bool:
    """Negated in its own clause, or as a later item of a negated list."""
    return _is_negated_in_clause(lower, start, end) or _is_negated_list_item(lower, start, end)


def _has_affirmed_match(pattern: str, lower: str) -> bool:
    """True when ``pattern`` occurs at least once without a negation."""
    return any(not _is_negated(lower, m.start(), m.end()) for m in re.finditer(pattern, lower))


def _offline_parse_goals(user_goals: str) -> CoachProposal:
    lower = user_goals.casefold().replace("’", "'")
    domains = [
        label
        for kw, label in _OFFLINE_DOMAIN_KEYWORDS
        if _has_affirmed_match(rf"\b{re.escape(kw)}\b", lower)
    ]
    roles = [
        label for kw, label in _OFFLINE_ROLE_KEYWORDS if _has_affirmed_match(re.escape(kw), lower)
    ]
    # Dealbreaker patterns are already phrased as negations ("no travel"), so they
    # are matched as-is rather than suppressed by the negation check.
    dealbreakers = [label for pat, label in _OFFLINE_DEALBREAKER_PATTERNS if pat.search(user_goals)]

    remote_pref: str | None = None
    if _has_affirmed_match(
        r"\bremote[- ]only\b|\bfully\s+remote\b|\bremote\s+technical\b|\bwant\s+remote\b|"
        r"\bonly\s+remote\b|\bnothing\s+but\s+remote\b",
        lower,
    ):
        remote_pref = "remote_only"
    elif _has_affirmed_match(r"remote", lower):
        remote_pref = "remote_first"
    elif _has_affirmed_match(r"hybrid", lower):
        remote_pref = "hybrid_preferred"

    reloc_policy: str | None = None
    if re.search(r"\bno\s+relocation\b|\bcannot\s+relocate\b|\bavoid\s+relocation\b", lower):
        reloc_policy = "avoid"

    return CoachProposal(
        target_role_families=tuple(dict.fromkeys(roles)),
        domains=tuple(dict.fromkeys(domains)),
        dealbreakers=tuple(dict.fromkeys(dealbreakers)),
        remote_preference=remote_pref,
        relocation_policy=reloc_policy,
        rationale="Derived deterministically offline from your stated career goals.",
        source_mode="offline_rule_based",
    )


def _merge_unique(existing: tuple[str, ...], additions: tuple[str, ...]) -> tuple[str, ...]:
    seen = {item.casefold() for item in existing}
    merged = list(existing)
    for item in additions:
        if item.casefold() not in seen:
            seen.add(item.casefold())
            merged.append(item)
    return tuple(merged)


def build_coach_prompt_payload(current_profile: WorkspaceProfile, user_goals: str) -> dict[str, Any]:
    """Build the structured coach payload for ``ai_provider``'s outbound preview.

    Top-level keys stay within ``ai_provider.ALLOWED_EVIDENCE_FIELDS``. The
    user's free-text goals are included verbatim under
    ``approved_profile_summary.user_goals``; this function does not filter them,
    which is why the payload must be shown to and approved by the user via
    ``build_outbound_preview`` before any model call.
    """
    goals = " ".join(str(user_goals or "").split()).strip()
    if not goals:
        raise CriteriaCoachError("Describe your career goals or preferences before running the coach.")
    if len(goals) > MAX_GOAL_CHARS:
        raise CriteriaCoachError(f"Career goals text exceeds {MAX_GOAL_CHARS} characters.")
    return {
        "workflow": "criteria_coach",
        "instruction": (
            "Return strict JSON with keys from "
            "target_role_families, domains, dealbreakers, remote_preference, "
            "relocation_policy, home_zones, w2_min, w2_target, rationale."
        ),
        "approved_profile_summary": {
            "target_role_families": list(current_profile.target_role_families),
            "domains": list(current_profile.domains),
            "dealbreakers": list(current_profile.dealbreakers),
            "remote_preference": current_profile.geography.remote_preference,
            "user_goals": goals,
        },
    }


def propose_criteria_coach_diff(
    current_profile: WorkspaceProfile,
    user_goals: str,
    *,
    model_fn: Callable[[str], str] | None = None,
) -> CriteriaCoachDiff:
    """Turn natural-language goals into a reviewable WorkspaceProfile diff without writing disk.

    ``model_fn`` receives the JSON-encoded :func:`build_coach_prompt_payload`
    (including the user's free-text goals, unfiltered) and must return strict
    coach JSON. It is called directly with no outbound filtering here, so
    callers MUST wrap it so the payload goes through ``ai_provider``'s
    ``build_outbound_preview`` and is sent only by ``invoke_ai_request`` after
    the user approves that exact preview. Pass ``None`` for the offline
    rule-based parser (zero network calls).
    """
    prompt_payload = build_coach_prompt_payload(current_profile, user_goals)

    if model_fn is not None:
        raw_response = model_fn(json.dumps(prompt_payload, sort_keys=True))
        proposal = parse_coach_response_json(raw_response)
    else:
        proposal = _offline_parse_goals(user_goals)

    new_roles = _merge_unique(current_profile.target_role_families, proposal.target_role_families)
    new_domains = _merge_unique(current_profile.domains, proposal.domains)
    new_dealbreakers = _merge_unique(current_profile.dealbreakers, proposal.dealbreakers)
    new_home_zones = _merge_unique(current_profile.geography.home_zones, proposal.home_zones)
    new_remote = proposal.remote_preference or current_profile.geography.remote_preference
    new_reloc = proposal.relocation_policy or current_profile.geography.relocation_policy

    new_w2_min = (
        proposal.w2_min if proposal.w2_min is not None else current_profile.compensation.w2_min
    )
    new_w2_target = (
        proposal.w2_target
        if proposal.w2_target is not None
        else current_profile.compensation.w2_target
    )
    if new_w2_min is not None and new_w2_target is not None and new_w2_min > new_w2_target:
        new_w2_target = new_w2_min

    candidate_after = replace(
        current_profile,
        target_role_families=new_roles,
        domains=new_domains,
        dealbreakers=new_dealbreakers,
        geography=replace(
            current_profile.geography,
            home_zones=new_home_zones,
            remote_preference=new_remote,
            relocation_policy=new_reloc,
        ),
        compensation=replace(
            current_profile.compensation,
            w2_min=new_w2_min,
            w2_target=new_w2_target,
        ),
    )

    try:
        validated_after = validate_workspace_profile_data(
            candidate_after.to_dict(), source_kind="profile_yaml"
        )
    except WorkspaceProfileError as exc:
        raise CriteriaCoachError(str(exc)) from exc

    diffs: list[ProfileFieldDiff] = []
    comparisons = (
        ("target_role_families", list(current_profile.target_role_families), list(validated_after.target_role_families)),
        ("domains", list(current_profile.domains), list(validated_after.domains)),
        ("dealbreakers", list(current_profile.dealbreakers), list(validated_after.dealbreakers)),
        ("geography.home_zones", list(current_profile.geography.home_zones), list(validated_after.geography.home_zones)),
        ("geography.remote_preference", current_profile.geography.remote_preference, validated_after.geography.remote_preference),
        ("geography.relocation_policy", current_profile.geography.relocation_policy, validated_after.geography.relocation_policy),
        ("compensation.w2_min", current_profile.compensation.w2_min, validated_after.compensation.w2_min),
        ("compensation.w2_target", current_profile.compensation.w2_target, validated_after.compensation.w2_target),
    )
    warnings: list[str] = []
    for field_path, before, after in comparisons:
        if before != after:
            diffs.append(ProfileFieldDiff(field_path=field_path, before_value=before, after_value=after))
            if (
                field_path.startswith("compensation.")
                and isinstance(before, int)
                and isinstance(after, int)
                and after < before
            ):
                warnings.append(
                    f"Pay decrease: {field_path} would go down from {before} to {after}. "
                    "Confirm this lower figure is intended before approving."
                )

    unified = "".join(
        difflib.unified_diff(
            current_profile.to_yaml().splitlines(keepends=True),
            validated_after.to_yaml().splitlines(keepends=True),
            fromfile="profile.yaml (before)",
            tofile="profile.yaml (proposed)",
        )
    )

    return CriteriaCoachDiff(
        source_mode=proposal.source_mode,
        rationale=proposal.rationale,
        before_profile=current_profile,
        after_profile=validated_after,
        field_diffs=tuple(diffs),
        unified_yaml_diff=unified,
        warnings=tuple(warnings),
    )


def apply_criteria_coach_diff(
    workspace_root: Path,
    diff: CriteriaCoachDiff,
    *,
    confirmed: bool = False,
) -> WorkspaceProfile:
    """Atomically write an approved CriteriaCoachDiff to profile.yaml.

    Requires explicit ``confirmed=True``; writes zero bytes without confirmation.
    Refuses to write when the workspace profile on disk no longer matches
    ``diff.before_profile`` (it was edited after the diff was proposed), so an
    approval never silently overwrites newer changes. Writes to the existing
    profile location (``profile.yaml`` or ``config/profile.yaml``), defaulting
    to ``<root>/profile.yaml`` when none exists yet.
    """
    if confirmed is not True:
        raise CriteriaCoachError(
            "Explicit diff approval (confirmed=True) is required before saving profile.yaml."
        )
    root = Path(workspace_root)
    try:
        on_disk = load_workspace_profile(root)
    except WorkspaceProfileError as exc:
        raise CriteriaCoachError(
            f"Could not re-read the current profile before saving: {exc}"
        ) from exc
    if on_disk.to_dict() != diff.before_profile.to_dict():
        raise CriteriaCoachError(
            "profile.yaml changed on disk after this diff was proposed; nothing was written. "
            "Re-run the coach against the current profile and review the new diff."
        )
    target_path = find_profile_yaml(root) or root / "profile.yaml"
    try:
        validated = validate_workspace_profile_data(
            diff.after_profile.to_dict(), source_kind="profile_yaml"
        )
        save_workspace_profile(validated, target_path)
    except WorkspaceProfileError as exc:
        raise CriteriaCoachError(str(exc)) from exc
    return load_workspace_profile(root)
