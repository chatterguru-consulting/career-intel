"""Conservative public qualification extraction and resume-evidence review."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml

from .simple_yaml import safe_load_yaml
from .discovery import DiscoveryCandidate

QUALIFICATION_EVIDENCE_SCHEMA_VERSION = "1"
EVIDENCE_STATES = (
    "evidence_found",
    "partial_evidence",
    "verification_required",
    "no_configured_evidence",
)
CATALOG_EVIDENCE_STATES = EVIDENCE_STATES[:3]
REQUIREMENT_TYPES = ("required", "preferred")

MAX_ANALYSIS_CONTENT = 60_000
MAX_REQUIREMENTS_PER_TYPE = 20
MAX_REQUIREMENT_LENGTH = 500
MAX_CAPABILITIES = 64
MAX_MATCH_TERMS = 24
MAX_EVIDENCE_ANCHORS = 6
MAX_CAUTIONS = 6
MAX_CATALOG_TEXT = 500
MAX_CATALOG_BYTES = 128_000

_CAPABILITY_ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_UNSAFE_ANCHOR_RE = re.compile(
    r"(?:https?://|www\.|[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}|"
    r"(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}|"
    r"\b(?:classified|CUI|ITAR|EAR|private note|non-public)\b)",
    re.IGNORECASE,
)
_ALLOWED_ANCHOR_PREFIXES = ("MASTER_RESUME:", "PROFILE:", "resume_angles:")
_CATALOG_FIELDS = frozenset(("schema_version", "capabilities"))
_CAPABILITY_FIELDS = frozenset(
    (
        "id",
        "display_name",
        "evidence_state",
        "match_terms",
        "evidence_anchors",
        "cautions",
    )
)

_BULLET_RE = re.compile(r"^\s*(?:[-*•◦▪‣]|\d{1,2}[.)])\s+")
_SPACE_RE = re.compile(r"\s+")
_SENTENCE_SPLIT_RE = re.compile(r"(?:[;•]\s+|(?<=[.!?])\s+(?=[A-Z0-9]))")
_YEAR_AMOUNT_PATTERN = (
    r"(?:\d{1,3}(?:\s*(?:[-–—]|to)\s*\d{1,3})?\+?|"
    r"one|two|three|four|five|six|seven|eight|nine|ten|"
    r"eleven|twelve|thirteen|fourteen|fifteen|sixteen|"
    r"seventeen|eighteen|nineteen|twenty)"
)
_QUANTIFIED_YEARS_PATTERN = rf"{_YEAR_AMOUNT_PATTERN}\s+(?:or\s+more\s+)?years?"
_SCOPED_YEARS_PATTERN = (
    rf"{_QUANTIFIED_YEARS_PATTERN}(?:'|\s+of)?\s+"
    r"(?:(?:[A-Za-z][A-Za-z0-9+/#.-]*\s+){0,5}experience|using|with|in)"
)
_REQUIRED_SIGNAL_RE = re.compile(
    r"\b(?:required|requires?|must\s+(?:have|possess|hold|be)|"
    rf"minimum\s+(?:of|qualification)|at\s+least\s+{_YEAR_AMOUNT_PATTERN}"
    rf"\s+years?|{_SCOPED_YEARS_PATTERN}|shall\s+have)\b",
    re.IGNORECASE,
)
_PREFERRED_SIGNAL_RE = re.compile(
    r"\b(?:preferred|desired|nice\s+to\s+have|a\s+plus|bonus\s+points)\b",
    re.IGNORECASE,
)
_NON_QUALIFICATION_REQUIRED_RE = re.compile(
    r"\brequired\s+by\s+(?:law|regulation|statute)\b|"
    r"\b(?:salary|pay|compensation)(?:\s+range)?\s+"
    r"(?:disclosure|reporting)\b.{0,80}\brequired\b",
    re.IGNORECASE,
)
_QUANTIFIED_YEARS_RE = re.compile(
    rf"\b{_QUANTIFIED_YEARS_PATTERN}\b",
    re.IGNORECASE,
)
_SCOPED_YEARS_RE = re.compile(
    rf"\b{_SCOPED_YEARS_PATTERN}\b",
    re.IGNORECASE,
)
_EMPLOYER_CONTEXT_RE = re.compile(
    r"\b(?:company|employer|firm|organization|our|team|we)\b",
    re.IGNORECASE,
)
_APPLICANT_CONTEXT_RE = re.compile(
    r"\b(?:applicant|candidate|individual|professional|you|your)\b",
    re.IGNORECASE,
)
_MANDATE_RE = re.compile(
    r"\b(?:required|requires?|must|minimum|shall)\b",
    re.IGNORECASE,
)
_COMPOUND_RE = re.compile(r"(?:,|/|\b(?:and|or)\b)", re.IGNORECASE)
_CLAUSE_CONTENT_RE = re.compile(r"[A-Za-z0-9+#]")
_HEADING_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9'’+&/-]*")
_HEADING_CONNECTORS = frozenset(
    ("a", "an", "and", "at", "for", "in", "of", "on", "or", "the", "to", "with")
)

_REQUIRED_HEADINGS = (
    "required qualifications",
    "required skills",
    "required skills and experience",
    "required experience",
    "minimum qualifications",
    "minimum requirements",
    "basic qualifications",
    "basic requirements",
    "security clearance requirements",
    "security clearance",
    "clearance requirements",
    "citizenship requirements",
    "export control requirements",
    "education and experience",
    "experience and education",
    "education requirements",
    "qualifications and experience",
    "qualifications you must have",
    "required education, experience, and skills",
    "required education, experience, & skills",
    "knowledge, skills, and abilities",
    "must have",
    "must-have qualifications",
    "what you will need",
    "what you'll need",
    "what you need to be successful",
    "what you bring",
    "what you'll bring",
    "who you are",
    "requirements",
    "qualifications",
)
_PREFERRED_HEADINGS = (
    "preferred qualifications",
    "preferred experience",
    "preferred skills and experience",
    "desired qualifications",
    "desired skills",
    "desired experience",
    "qualifications we prefer",
    "preferred education, experience, and skills",
    "preferred education, experience, & skills",
    "what sets you apart",
    "nice to have",
    "nice-to-have qualifications",
    "preferred skills",
    "bonus qualifications",
    "what we would like",
    "what we'd like",
)
_IGNORE_HEADINGS = (
    "responsibilities",
    "key responsibilities",
    "roles and responsibilities",
    "essential functions",
    "what you will do",
    "what you'll do",
    "duties",
    "about the role",
    "about us",
    "about the team",
    "company overview",
    "our culture",
    "our team",
    "our values",
    "why join us",
    "working here",
    "benefits",
    "benefits and perks",
    "what we offer",
    "additional information",
    "compensation",
    "compensation and benefits",
    "salary",
    "salary range",
    "pay range",
    "equal opportunity",
    "equal employment opportunity",
    "physical requirements",
    "physical demands",
    "working conditions",
    "work environment",
    "travel",
    "location",
)


class QualificationEvidenceError(RuntimeError):
    """Controlled qualification evidence configuration or analysis error."""


@dataclass(frozen=True)
class QualificationCapability:
    capability_id: str
    display_name: str
    evidence_state: str
    match_terms: tuple[str, ...]
    evidence_anchors: tuple[str, ...]
    cautions: tuple[str, ...]


@dataclass(frozen=True)
class QualificationEvidenceCatalog:
    schema_version: str
    capabilities: tuple[QualificationCapability, ...]

    def capability(self, capability_id: str) -> QualificationCapability | None:
        return next(
            (
                capability
                for capability in self.capabilities
                if capability.capability_id == capability_id
            ),
            None,
        )


_DEFAULT_CATALOG: QualificationEvidenceCatalog | None = None


@dataclass(frozen=True)
class QualificationRequirementResult:
    requirement_type: str
    statement: str
    evidence_state: str
    capability_ids: tuple[str, ...] = ()
    capability_labels: tuple[str, ...] = ()
    evidence_anchors: tuple[str, ...] = ()
    cautions: tuple[str, ...] = ()


@dataclass(frozen=True)
class QualificationEvidenceAnalysis:
    requirements: tuple[QualificationRequirementResult, ...] = ()
    warnings: tuple[str, ...] = ()

    @property
    def required(self) -> tuple[QualificationRequirementResult, ...]:
        return tuple(
            item for item in self.requirements if item.requirement_type == "required"
        )

    @property
    def preferred(self) -> tuple[QualificationRequirementResult, ...]:
        return tuple(
            item for item in self.requirements if item.requirement_type == "preferred"
        )

    @property
    def unresolved_required_count(self) -> int:
        return sum(item.evidence_state != "evidence_found" for item in self.required)


def qualification_review_order_key(
    *,
    analysis_available: bool,
    required_count: int,
    unresolved_required_count: int,
) -> tuple[bool, int, int]:
    """Order known requirement evidence without treating missing analysis as zero gaps."""
    required = max(0, int(required_count))
    unresolved = min(required, max(0, int(unresolved_required_count)))
    known = bool(analysis_available and required)
    if not known:
        return True, 0, 0
    evidence_found = required - unresolved
    return False, unresolved, -evidence_found


def load_qualification_evidence_catalog(
    path: Path,
) -> QualificationEvidenceCatalog:
    """Load and strictly validate the public-safe evidence catalog."""
    path = Path(path)
    try:
        if path.stat().st_size > MAX_CATALOG_BYTES:
            raise QualificationEvidenceError(
                "Qualification evidence catalog is oversized."
            )
        parsed = safe_load_yaml(path.read_text(encoding="utf-8"))
    except QualificationEvidenceError:
        raise
    except FileNotFoundError as exc:
        raise QualificationEvidenceError(
            "Qualification evidence catalog is missing."
        ) from exc
    except yaml.YAMLError as exc:
        raise QualificationEvidenceError(
            "Qualification evidence catalog is malformed YAML."
        ) from exc
    except OSError as exc:
        raise QualificationEvidenceError(
            "Qualification evidence catalog could not be read."
        ) from exc
    if not isinstance(parsed, Mapping):
        raise QualificationEvidenceError(
            "Qualification evidence catalog must be a YAML mapping."
        )
    if set(parsed) != _CATALOG_FIELDS:
        raise QualificationEvidenceError(
            "Qualification evidence catalog has missing or unsupported fields."
        )
    if str(parsed.get("schema_version", "")).strip() != (
        QUALIFICATION_EVIDENCE_SCHEMA_VERSION
    ):
        raise QualificationEvidenceError(
            "Qualification evidence catalog schema version is unsupported."
        )
    raw_capabilities = parsed.get("capabilities")
    if not isinstance(raw_capabilities, list) or not raw_capabilities:
        raise QualificationEvidenceError(
            "Qualification evidence catalog needs a nonempty capabilities list."
        )
    if len(raw_capabilities) > MAX_CAPABILITIES:
        raise QualificationEvidenceError(
            f"Qualification evidence catalog exceeds {MAX_CAPABILITIES} capabilities."
        )

    capabilities: list[QualificationCapability] = []
    seen_ids: set[str] = set()
    for index, raw in enumerate(raw_capabilities, start=1):
        if not isinstance(raw, Mapping):
            raise QualificationEvidenceError(
                f"Qualification capability {index} must be a mapping."
            )
        if set(raw) != _CAPABILITY_FIELDS:
            raise QualificationEvidenceError(
                f"Qualification capability {index} has missing or unsupported fields."
            )
        capability_id = _catalog_text(
            raw.get("id"),
            field=f"capability {index} id",
            max_length=64,
        )
        if not _CAPABILITY_ID_RE.fullmatch(capability_id):
            raise QualificationEvidenceError(
                f"Qualification capability {index} has an invalid id."
            )
        if capability_id in seen_ids:
            raise QualificationEvidenceError(
                f"Qualification capability id is duplicated: {capability_id}."
            )
        seen_ids.add(capability_id)
        display_name = _catalog_text(
            raw.get("display_name"),
            field=f"{capability_id} display_name",
            max_length=120,
        )
        evidence_state = _catalog_text(
            raw.get("evidence_state"),
            field=f"{capability_id} evidence_state",
            max_length=40,
        )
        if evidence_state not in CATALOG_EVIDENCE_STATES:
            raise QualificationEvidenceError(
                f"Qualification capability {capability_id} has an invalid evidence state."
            )
        match_terms = _catalog_text_list(
            raw.get("match_terms"),
            field=f"{capability_id} match_terms",
            limit=MAX_MATCH_TERMS,
            max_length=120,
        )
        evidence_anchors = _catalog_text_list(
            raw.get("evidence_anchors"),
            field=f"{capability_id} evidence_anchors",
            limit=MAX_EVIDENCE_ANCHORS,
            max_length=MAX_CATALOG_TEXT,
        )
        cautions = _catalog_text_list(
            raw.get("cautions"),
            field=f"{capability_id} cautions",
            limit=MAX_CAUTIONS,
            max_length=MAX_CATALOG_TEXT,
        )
        if not match_terms or not evidence_anchors:
            raise QualificationEvidenceError(
                f"Qualification capability {capability_id} needs match terms and evidence anchors."
            )
        if evidence_state != "evidence_found" and not cautions:
            raise QualificationEvidenceError(
                f"Qualification capability {capability_id} needs a caution."
            )
        for value in (display_name, *match_terms, *cautions):
            if _UNSAFE_ANCHOR_RE.search(value):
                raise QualificationEvidenceError(
                    f"Qualification capability {capability_id} has unsafe catalog text."
                )
        for anchor in evidence_anchors:
            if _UNSAFE_ANCHOR_RE.search(anchor):
                raise QualificationEvidenceError(
                    f"Qualification capability {capability_id} has an unsafe evidence anchor."
                )
            if not anchor.startswith(_ALLOWED_ANCHOR_PREFIXES):
                raise QualificationEvidenceError(
                    f"Qualification capability {capability_id} has an ungrounded evidence anchor."
                )
        capabilities.append(
            QualificationCapability(
                capability_id=capability_id,
                display_name=display_name,
                evidence_state=evidence_state,
                match_terms=tuple(_unique_casefold(match_terms)),
                evidence_anchors=tuple(evidence_anchors),
                cautions=tuple(cautions),
            )
        )
    if "quantified_experience" not in seen_ids:
        raise QualificationEvidenceError(
            "Qualification evidence catalog needs quantified_experience safeguards."
        )
    return QualificationEvidenceCatalog(
        schema_version=QUALIFICATION_EVIDENCE_SCHEMA_VERSION,
        capabilities=tuple(capabilities),
    )


def default_qualification_evidence_catalog() -> QualificationEvidenceCatalog:
    """Load the repository catalog once for callers without a root override.

    Without a repository catalog the default is empty: no approved evidence.
    It never falls back to the fictional demo workspace, whose evidence
    belongs to a made-up person and must not be matched against a real user.
    """
    global _DEFAULT_CATALOG
    if _DEFAULT_CATALOG is None:
        path = Path(__file__).resolve().parents[2] / "config" / "qualification_evidence.yaml"
        _DEFAULT_CATALOG = (
            load_qualification_evidence_catalog(path)
            if path.exists()
            else QualificationEvidenceCatalog(
                schema_version=QUALIFICATION_EVIDENCE_SCHEMA_VERSION,
                capabilities=(),
            )
        )
    return _DEFAULT_CATALOG


def analyze_candidate_qualifications(
    candidate: DiscoveryCandidate,
    catalog: QualificationEvidenceCatalog,
) -> QualificationEvidenceAnalysis:
    """Extract explicit public requirements and map only configured evidence."""
    if not isinstance(candidate, DiscoveryCandidate):
        raise QualificationEvidenceError("Qualification candidate is invalid.")
    if not isinstance(catalog, QualificationEvidenceCatalog):
        raise QualificationEvidenceError("Qualification evidence catalog is invalid.")
    raw_content = str(candidate.public_content or candidate.short_excerpt or "")
    content = raw_content.replace("\x00", "")
    warnings: list[str] = []
    if len(content) > MAX_ANALYSIS_CONTENT:
        content = content[:MAX_ANALYSIS_CONTENT]
        warnings.append(
            "Public posting text was truncated before qualification analysis."
        )
    extracted, extraction_warnings = _extract_requirements(content)
    warnings.extend(extraction_warnings)
    results = tuple(
        _analyze_requirement(requirement_type, statement, catalog)
        for requirement_type, statement in extracted
    )
    return QualificationEvidenceAnalysis(
        requirements=results,
        warnings=tuple(_unique_casefold(warnings)),
    )


def _extract_requirements(
    content: str,
) -> tuple[tuple[tuple[str, str], ...], tuple[str, ...]]:
    if not content.strip():
        return (), ()
    output: list[tuple[str, str]] = []
    warnings: list[str] = []
    mode = ""
    counts = {name: 0 for name in REQUIREMENT_TYPES}
    limit_noted: set[str] = set()

    for raw_line in re.split(r"[\r\n]+", content):
        line = raw_line.strip()
        if not line:
            continue
        heading_mode, tail = _heading_mode(line)
        if heading_mode:
            mode = heading_mode
            if tail and mode in REQUIREMENT_TYPES:
                _append_statements(
                    output,
                    counts,
                    limit_noted,
                    warnings,
                    mode,
                    tail,
                )
            continue
        if mode == "ignore":
            continue

        was_bullet = bool(_BULLET_RE.match(line))
        statement_line = _BULLET_RE.sub("", line).strip()
        if mode in REQUIREMENT_TYPES:
            _append_statements(
                output,
                counts,
                limit_noted,
                warnings,
                mode,
                statement_line,
            )
            continue
        for statement in _statement_parts(statement_line):
            explicit_type = _explicit_requirement_type(statement)
            if explicit_type:
                _append_statement(
                    output,
                    counts,
                    limit_noted,
                    warnings,
                    explicit_type,
                    statement,
                )
            elif was_bullet:
                continue

    return tuple(output), tuple(_unique_casefold(warnings))


def _heading_mode(line: str) -> tuple[str, str]:
    was_bullet = bool(_BULLET_RE.match(line))
    candidate = (
        _BULLET_RE.sub("", line)
        .replace("’", "'")
        .replace("“", '"')
        .replace("”", '"')
        .strip()
    )
    for mode, headings in (
        ("preferred", _PREFERRED_HEADINGS),
        ("required", _REQUIRED_HEADINGS),
        ("ignore", _IGNORE_HEADINGS),
    ):
        for heading in headings:
            matched = re.match(
                rf"^{re.escape(heading)}"
                rf"(?:\s*[:\-–—]\s*(?P<tail>.*)|\s*)$",
                candidate,
                flags=re.IGNORECASE,
            )
            if matched:
                return mode, (matched.group("tail") or "").strip()
    if not was_bullet and _looks_like_unrecognized_heading(candidate):
        return "ignore", ""
    return "", ""


def _looks_like_unrecognized_heading(candidate: str) -> bool:
    if not candidate or len(candidate) > 120:
        return False
    if candidate.endswith(":"):
        return True
    if candidate.endswith((".", "!", "?", ";")):
        return False
    words = _HEADING_WORD_RE.findall(candidate)
    if not 2 <= len(words) <= 10:
        return False
    return all(
        word.casefold() in _HEADING_CONNECTORS or word.isupper() or word.istitle()
        for word in words
    )


def _append_statements(
    output: list[tuple[str, str]],
    counts: dict[str, int],
    limit_noted: set[str],
    warnings: list[str],
    requirement_type: str,
    value: str,
) -> None:
    for statement in _statement_parts(value):
        _append_statement(
            output,
            counts,
            limit_noted,
            warnings,
            requirement_type,
            statement,
        )


def _append_statement(
    output: list[tuple[str, str]],
    counts: dict[str, int],
    limit_noted: set[str],
    warnings: list[str],
    requirement_type: str,
    statement: str,
) -> None:
    cleaned = _SPACE_RE.sub(" ", statement).strip(" -–—•\t")
    if not cleaned:
        return
    if counts[requirement_type] >= MAX_REQUIREMENTS_PER_TYPE:
        if requirement_type not in limit_noted:
            warnings.append(
                f"{requirement_type.title()} qualification results were capped at "
                f"{MAX_REQUIREMENTS_PER_TYPE}."
            )
            limit_noted.add(requirement_type)
        return
    if len(cleaned) > MAX_REQUIREMENT_LENGTH:
        cleaned = cleaned[: MAX_REQUIREMENT_LENGTH - 1].rstrip() + "…"
        warnings.append(f"A {requirement_type} qualification statement was truncated.")
    key = (requirement_type, cleaned.casefold())
    if any(
        existing_type == key[0] and existing.casefold() == key[1]
        for existing_type, existing in output
    ):
        return
    output.append((requirement_type, cleaned))
    counts[requirement_type] += 1


def _statement_parts(value: str) -> tuple[str, ...]:
    return tuple(
        part.strip() for part in _SENTENCE_SPLIT_RE.split(value) if part.strip()
    )


def _explicit_requirement_type(statement: str) -> str:
    if _PREFERRED_SIGNAL_RE.search(statement):
        return "preferred"
    if _NON_QUALIFICATION_REQUIRED_RE.search(statement):
        return ""
    years_match = _SCOPED_YEARS_RE.search(statement)
    if years_match:
        prefix = statement[: years_match.start()]
        if (
            _EMPLOYER_CONTEXT_RE.search(prefix)
            and not _APPLICANT_CONTEXT_RE.search(prefix)
            and not _MANDATE_RE.search(statement)
        ):
            return ""
    if _REQUIRED_SIGNAL_RE.search(statement):
        return "required"
    return ""


def _analyze_requirement(
    requirement_type: str,
    statement: str,
    catalog: QualificationEvidenceCatalog,
) -> QualificationRequirementResult:
    matched = [
        capability
        for capability in catalog.capabilities
        if any(_term_in_text(term, statement) for term in capability.match_terms)
    ]
    if _QUANTIFIED_YEARS_RE.search(statement):
        quantified = catalog.capability("quantified_experience")
        if quantified is not None and quantified not in matched:
            matched.append(quantified)
    if not matched:
        return QualificationRequirementResult(
            requirement_type=requirement_type,
            statement=statement,
            evidence_state="no_configured_evidence",
            cautions=(
                (
                    "No configured public-safe resume anchor matched; do not infer either "
                    "qualification or lack of experience."
                ),
            ),
        )

    states = {capability.evidence_state for capability in matched}
    has_unmatched_compound_clause = _has_unmatched_compound_clause(
        statement,
        matched,
    )
    if "verification_required" in states:
        evidence_state = "verification_required"
    elif "partial_evidence" in states or has_unmatched_compound_clause:
        evidence_state = "partial_evidence"
    else:
        evidence_state = "evidence_found"
    cautions = [caution for capability in matched for caution in capability.cautions]
    if evidence_state == "partial_evidence" and has_unmatched_compound_clause:
        cautions.append(
            "This compound requirement has clauses without separate configured "
            "evidence matches; verify every clause independently."
        )
    return QualificationRequirementResult(
        requirement_type=requirement_type,
        statement=statement,
        evidence_state=evidence_state,
        capability_ids=tuple(capability.capability_id for capability in matched),
        capability_labels=tuple(capability.display_name for capability in matched),
        evidence_anchors=tuple(
            _unique_casefold(
                anchor
                for capability in matched
                for anchor in capability.evidence_anchors
            )[:MAX_EVIDENCE_ANCHORS]
        ),
        cautions=tuple(_unique_casefold(cautions)[:MAX_CAUTIONS]),
    )


def _term_in_text(term: str, text: str) -> bool:
    return bool(_term_match_spans(term, text))


def _term_match_spans(term: str, text: str) -> tuple[tuple[int, int], ...]:
    normalized_term = _normalized_for_match(term).strip()
    normalized_text = _normalized_for_match(text)
    if not normalized_term:
        return ()
    spans: list[tuple[int, int]] = []
    start = 0
    while True:
        index = normalized_text.find(normalized_term, start)
        if index < 0:
            return tuple(spans)
        before = normalized_text[index - 1] if index else ""
        after_index = index + len(normalized_term)
        after = (
            normalized_text[after_index] if after_index < len(normalized_text) else ""
        )
        before_ok = (
            not normalized_term[0].isalnum() or not before or not before.isalnum()
        )
        after_ok = not normalized_term[-1].isalnum() or not after or not after.isalnum()
        if before_ok and after_ok:
            spans.append((index, after_index))
        start = index + 1


@lru_cache(maxsize=4096)
def _normalized_for_match(value: str) -> str:
    # Each requirement statement is checked against every catalog term, so the
    # same statement and terms are normalized many times per load.
    return _SPACE_RE.sub(" ", value).casefold()


def _has_unmatched_compound_clause(
    statement: str,
    matched: list[QualificationCapability],
) -> bool:
    normalized = _SPACE_RE.sub(" ", statement).casefold()
    separators = tuple(_COMPOUND_RE.finditer(normalized))
    if not separators:
        return False

    clauses: list[tuple[int, int]] = []
    start = 0
    for separator in separators:
        if _CLAUSE_CONTENT_RE.search(normalized[start : separator.start()]):
            clauses.append((start, separator.start()))
        start = separator.end()
    if _CLAUSE_CONTENT_RE.search(normalized[start:]):
        clauses.append((start, len(normalized)))
    if len(clauses) < 2:
        return False

    evidence_spans = [
        span
        for capability in matched
        for term in capability.match_terms
        for span in _term_match_spans(term, normalized)
    ]
    evidence_spans.extend(
        (match.start(), match.end())
        for match in _QUANTIFIED_YEARS_RE.finditer(normalized)
    )
    return any(
        not any(
            max(clause_start, evidence_start) < min(clause_end, evidence_end)
            for evidence_start, evidence_end in evidence_spans
        )
        for clause_start, clause_end in clauses
    )


def _catalog_text(
    value: object,
    *,
    field: str,
    max_length: int,
) -> str:
    if not isinstance(value, str):
        raise QualificationEvidenceError(
            f"Qualification evidence {field} must be text."
        )
    cleaned = _SPACE_RE.sub(" ", value).strip()
    if not cleaned or len(cleaned) > max_length or _CONTROL_RE.search(cleaned):
        raise QualificationEvidenceError(
            f"Qualification evidence {field} is empty, oversized, or unsafe."
        )
    return cleaned


def _catalog_text_list(
    value: object,
    *,
    field: str,
    limit: int,
    max_length: int,
) -> list[str]:
    if not isinstance(value, list) or len(value) > limit:
        raise QualificationEvidenceError(
            f"Qualification evidence {field} must be a bounded list."
        )
    return [_catalog_text(item, field=field, max_length=max_length) for item in value]


def _unique_casefold(values: Iterable[str]) -> list[str]:
    output: list[str] = []
    seen: set[str] = set()
    for value in values:
        key = value.casefold()
        if key not in seen:
            output.append(value)
            seen.add(key)
    return output
