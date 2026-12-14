"""Grounded drafting and rule-based claim verifier (Slice E4.4 / FR-4.4).

Verifies AI-assisted or edited draft sentences against explicitly cited
``source_id`` evidence entries. Guarantees detection of untraced numbers,
percentages, dollar amounts, dates/years, degrees, certifications, clearances,
job titles, employer names, and product/tool names; routes qualitative
rewordings to sentence-by-sentence human review; and provides a one-click
deterministic fallback to the rule-based draft.

Claim tokens are matched against evidence on token boundaries (``15`` never
matches inside ``2015``, ``Go`` never inside ``Google``). A sentence counts as
``verified_verbatim`` only when it equals a whole evidence sentence, so a
fragment that drops a qualifier or negation goes to human review.

Outbound AI boundary: this module never performs network calls itself. When a
``polisher_fn`` is supplied it receives ``json.dumps`` of
:func:`build_polish_prompt_payload` (approved evidence text plus the
rule-based draft sentences). Callers MUST route ``polisher_fn`` through
``ai_provider``'s outbound preview and approval gate (``build_outbound_preview``
followed by ``invoke_ai_request`` with ``preview_approved=True`` and the
approved payload SHA-256) so the user sees and approves the exact payload
before it leaves the machine. The payload's top-level keys (``workflow``,
``instruction``, ``approved_evidence_anchors``) are within ``ai_provider``'s
``ALLOWED_EVIDENCE_FIELDS`` allowlist.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

CLAIM_VERIFIER_SCHEMA_VERSION = "1"

GUARANTEED_CLAIM_TYPES = frozenset(
    {
        "dollar_amount",
        "percentage",
        "date_or_year",
        "number",
        "degree",
        "certification",
        "clearance",
        "job_title",
        "employer_name",
        "product_name",
        "unrecognized_acronym",
        "missing_citation",
    }
)

_DOLLAR_RE = re.compile(
    r"\$\s*\d[\d,]*(?:\.\d+)?(?:\s*[kKmMbB]\b|\s*(?:thousand|million|billion)\b)?"
)
_PERCENT_RE = re.compile(r"\b\d+(?:\.\d+)?\s*(?:%|percent\b)", re.IGNORECASE)
_DATE_RE = re.compile(
    r"\b(?:19\d{2}|20\d{2})\b|"
    r"\b(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
    r"Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
    r"\s+(?:19\d{2}|20\d{2})\b|"
    r"\b\d{1,2}/(?:19\d{2}|20\d{2})\b",
    re.IGNORECASE,
)
# Digits with optional grouping/decimals and an optional scale suffix
# ("3M", "10k", "1.5B", "3 million"), multiplier ("3x") or "+" ("15+").
_NUMBER_RE = re.compile(
    r"(?<![\w.$])\d+(?:[.,]\d+)*"
    r"(?:[kmb]\b|bn\b|\s*(?:thousand|million|billion)\b|x\b|\+)?"
    r"(?![\w])",
    re.IGNORECASE,
)
_NUMBER_WORD_RE = re.compile(
    r"\b(?:(?:twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)"
    r"(?:[- ](?:one|two|three|four|five|six|seven|eight|nine))?|"
    r"two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|"
    r"fifteen|sixteen|seventeen|eighteen|nineteen|"
    r"dozens?|hundreds?|thousands?|millions?|billions?)\b",
    re.IGNORECASE,
)
_DEGREE_RE = re.compile(
    r"\b(?:Ph\.?D\.?|M\.?S\.?|B\.?S\.?|M\.?B\.?A\.?|J\.?D\.?|M\.?D\.?|M\.?Eng\.?|B\.?Eng\.?|"
    r"M\.?A\.?|B\.?A\.?|Doctorate|Master(?:'s)?\s+degree|Bachelor(?:'s)?\s+degree|"
    r"Master\s+of\s+Science|Bachelor\s+of\s+Science)\b"
)
_CERT_RE = re.compile(
    r"\b(?:PMP|CAPM|PMI-ACP|CISSP|CISM|CISA|CRISC|CGEIT|CCSP|CSSLP|CEH|"
    r"OSCP|OSCE|OSWE|OSEP|GIAC|GSEC|GCIH|GPEN|GCIA|GCFA|"
    r"CKA|CKAD|CKS|CCNA|CCNP|CCIE|CCDA|CCDP|RHCSA|RHCE|RHCA|LPIC-\d|ITIL|TOGAF|"
    r"CSM|CSPO|PSM|SAFe|CPA|CFA|FRM|"
    r"AWS\s+Certified(?:\s+[A-Za-z0-9-]+){0,4}|"
    r"(?:Microsoft|Azure|Google\s+Cloud|Oracle|Salesforce)\s+Certified(?:\s+[A-Za-z0-9-]+){0,4}|"
    r"Certified\s+Kubernetes(?:\s+[A-Za-z0-9-]+){0,3}|Professional\s+Engineer|"
    r"CompTIA\s+[A-Za-z0-9+]+|Security\+|Network\+|CySA\+|PenTest\+|CASP\+|Linux\+|Cloud\+|"
    r"Six\s+Sigma(?:\s+(?:Black|Green)\s+Belt)?|ScrumMaster|Board\s+Certified)(?![\w])"
)
_CLEARANCE_RE = re.compile(
    r"\b(?:TS/SCI|Top\s+Secret(?:/SCI)?|Secret\s+clearance|Full[- ]Scope\s+Polygraph|"
    r"FS\s+Poly|CI\s+Poly|Polygraph|Q\s+clearance|L\s+clearance|Public\s+Trust|"
    r"NATO\s+Secret|DoD\s+clearance|Active\s+(?:Secret|TS))\b",
    re.IGNORECASE,
)
# Bare clearance abbreviations ("TS", "SCI") are case-sensitive to avoid noise.
_BARE_CLEARANCE_RE = re.compile(r"(?<![\w/])(?:TS|SCI)(?![\w/])")
# Any other all-caps 3-6 letter acronym is treated as a possible certification,
# credential, skill, or organisation and must appear in the cited evidence. An
# optional plural "s" is allowed ("FPGAs") and ignored when comparing.
_ACRONYM_RE = re.compile(r"(?<![\w/+-])[A-Z]{3,6}s?(?![\w/+-])")
# Only data-format / protocol words and all-caps English words are exempt; skill
# acronyms (RAG, LLM, SRE, IAM, RBAC, SSO, ...) still need evidence.
_GENERIC_ACRONYMS = frozenset(
    {
        "API", "REST", "HTTP", "HTTPS", "JSON", "YAML", "XML", "HTML", "CSS", "CSV",
        "SQL", "URL", "URI", "UUID", "PDF", "ASCII", "UTF", "TCP", "UDP", "DNS",
        "TLS", "SSL", "SSH",
        "THE", "AND", "FOR", "NOT", "ALL", "NEW", "ONLY",
    }
)
_TITLE_RE = re.compile(
    r"\b(?:Chief\s+(?:Technology|Executive|Operating|Financial|Information|Product|AI)\s+Officer|"
    r"CTO|CEO|COO|CFO|CIO|CISO|"
    r"(?:SVP|EVP|VP|Vice\s+President)\s+of\s+[A-Z][A-Za-z/& -]{1,30}|"
    r"(?:Senior\s+Principal|Principal|Staff|Lead|Senior|Engineering|Technical|Distinguished|Fellow)\s+"
    r"(?:Systems\s+|Software\s+|Platform\s+|Data\s+|Radar\s+|RF\s+|AI\s+|ML\s+|Solutions\s+|Cloud\s+)?"
    r"(?:Engineer|Architect|Director|Manager|Scientist|Lead|Consultant|Advisor)|"
    r"Director\s+of\s+[A-Z][A-Za-z/& -]{1,30}|"
    r"Head\s+of\s+[A-Z][A-Za-z/& -]{1,30})\b"
)
_EMPLOYER_AFTER_PREP_RE = re.compile(
    r"\b(?P<prep>at|for|with|joined|led\s+at)\s+"
    r"(?P<name>[A-Z][A-Za-z0-9&.-]*(?:\s+[A-Z][A-Za-z0-9&.-]*){0,4}"
    r"(?:\s+(?:Inc\.?|LLC|Corp\.?|Corporation|Systems|Labs|Technologies|Consulting|Partners|Group|Works|Avionics|Cloud))?)"
)
_EMPLOYER_SUFFIX_RE = re.compile(
    r"\b(?P<name>[A-Z][A-Za-z0-9&.-]+(?:\s+[A-Z][A-Za-z0-9&.-]+){0,3}\s+"
    r"(?:Inc\.?|LLC|Corp\.?|Corporation|Systems|Labs|Technologies|Consulting|Partners|Avionics|Works))\b"
)


def _acronym_singular(acronym: str) -> str:
    """Drop a lowercase plural "s" ("FPGAs" -> "FPGA"); keep uppercase S ("GPS")."""
    return acronym[:-1] if acronym.endswith("s") else acronym


_BRAND_TAIL_RE = re.compile(r"[A-Z][a-z]+$")


def _is_technical_word(word: str) -> bool:
    """Words with an inner capital or a digit ("GaN", "SysML", "TR", "X2") look technical.

    CamelCase words ending in a capitalised part ("McKinsey", "DeepMind",
    "PayPal", "JPMorgan") look like brand / employer names and are not technical.
    """
    looks_technical = any(c.isupper() for c in word[1:]) or any(c.isdigit() for c in word)
    return looks_technical and not _BRAND_TAIL_RE.search(word)


_KNOWN_PRODUCT_LEXICON = (
    "Python", "Go", "Golang", "Rust", "C++", "Java", "TypeScript", "JavaScript", "SQL",
    "PostgreSQL", "MySQL", "DuckDB", "Snowflake", "BigQuery", "Redshift", "Databricks",
    "Kafka", "Spark", "Airflow", "dbt", "Parquet", "Redis", "Elasticsearch",
    "Kubernetes", "Docker", "Terraform", "OpenTelemetry", "Prometheus", "Grafana", "Datadog",
    "AWS", "Azure", "GCP", "Google Cloud", "GitHub Actions",
    "PyTorch", "TensorFlow", "MATLAB", "Simulink", "HFSS", "Ansys HFSS", "SysML", "DOORS", "STK",
    "React", "Next.js", "Django", "FastAPI", "Streamlit", "SAP", "Salesforce", "Workday",
    "Google", "Amazon", "Microsoft", "Meta", "Apple", "OpenAI", "Anthropic", "NVIDIA",
    "Lockheed Martin", "Raytheon", "Northrop Grumman", "Boeing", "SpaceX", "Anduril",
)
_PRODUCT_RE = re.compile(
    r"(?<!\w)(" + "|".join(re.escape(term) for term in sorted(_KNOWN_PRODUCT_LEXICON, key=len, reverse=True)) + r")(?!\w)",
    re.IGNORECASE,
)
_COMMON_NON_EMPLOYERS = frozenset(
    {
        "the", "this", "that", "these", "those", "my", "our", "your", "their", "his", "her",
        "remote", "hybrid", "onsite", "scale", "production", "enterprise", "engineering",
        "leadership", "architecture", "systems", "platform", "software", "hardware", "team",
        "teams", "company", "organization", "projects", "programs", "clients", "customers",
    }
)


class ClaimVerifierError(ValueError):
    """Raised when grounded draft input or polisher output is malformed."""


@dataclass(frozen=True)
class EvidenceSource:
    """One verified workspace evidence entry addressable by ``source_id``."""

    source_id: str
    text: str


@dataclass(frozen=True)
class DraftSentence:
    """One sentence in an AI-assisted or rule-based draft with its cited ``source_id``s."""

    text: str
    cited_source_ids: tuple[str, ...]


@dataclass(frozen=True)
class ClaimViolation:
    """One untraced guaranteed claim type flagged by the rule-based verifier."""

    claim_type: str
    token: str
    sentence_index: int
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "claim_type": self.claim_type,
            "token": self.token,
            "sentence_index": self.sentence_index,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class SentenceVerification:
    """Verification outcome for one sentence in a draft."""

    sentence_index: int
    text: str
    cited_source_ids: tuple[str, ...]
    status: str  # verified_verbatim | human_review_required | flagged_unverified
    requires_human_review: bool
    violations: tuple[ClaimViolation, ...]
    review_note: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "sentence_index": self.sentence_index,
            "text": self.text,
            "cited_source_ids": list(self.cited_source_ids),
            "status": self.status,
            "requires_human_review": self.requires_human_review,
            "violations": [v.to_dict() for v in self.violations],
            "review_note": self.review_note,
        }


@dataclass(frozen=True)
class ClaimVerificationReport:
    """Full sentence-by-sentence verification report for a draft."""

    passed_strict: bool
    requires_human_review: bool
    flagged_count: int
    human_review_count: int
    verbatim_count: int
    sentences: tuple[SentenceVerification, ...]
    violations: tuple[ClaimViolation, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": CLAIM_VERIFIER_SCHEMA_VERSION,
            "passed_strict": self.passed_strict,
            "requires_human_review": self.requires_human_review,
            "flagged_count": self.flagged_count,
            "human_review_count": self.human_review_count,
            "verbatim_count": self.verbatim_count,
            "sentences": [s.to_dict() for s in self.sentences],
            "violations": [v.to_dict() for v in self.violations],
        }


@dataclass(frozen=True)
class GroundedDraftResult:
    """Result of optional AI polishing with verification and one-click rule-based fallback."""

    draft_sentences: tuple[DraftSentence, ...]
    fallback_sentences: tuple[DraftSentence, ...]
    verification: ClaimVerificationReport
    used_fallback: bool

    def apply_rule_based_fallback(
        self,
        evidence_sources: Sequence[EvidenceSource],
    ) -> GroundedDraftResult:
        """One-click fallback returning the deterministic rule-based draft."""
        report = verify_grounded_draft(self.fallback_sentences, evidence_sources)
        return GroundedDraftResult(
            draft_sentences=self.fallback_sentences,
            fallback_sentences=self.fallback_sentences,
            verification=report,
            used_fallback=True,
        )


def _norm_ws(text: str) -> str:
    return " ".join(str(text or "").split()).strip()


def _norm_compare(text: str) -> str:
    return _norm_ws(text).casefold()


_UNIT_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
    "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
    "nineteen": 19,
}
_TENS_WORDS = {
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
    "seventy": 70, "eighty": 80, "ninety": 90,
}
_NUMBER_WORD_TO_DIGIT_RE = re.compile(
    r"\b(?:(?P<tens>" + "|".join(_TENS_WORDS) + r")(?:[- ](?P<tens_unit>"
    + "|".join(w for w, v in _UNIT_WORDS.items() if v < 10)
    + r"))?|(?P<unit>" + "|".join(_UNIT_WORDS) + r"))\b"
)
_SCALE_SUFFIX = {"k": Decimal(1_000), "m": Decimal(1_000_000), "b": Decimal(1_000_000_000)}


def _number_word_to_digits(match: re.Match[str]) -> str:
    if match.group("tens"):
        value = _TENS_WORDS[match.group("tens")]
        if match.group("tens_unit"):
            value += _UNIT_WORDS[match.group("tens_unit")]
        return str(value)
    return str(_UNIT_WORDS[match.group("unit")])


def _expand_scale_suffix(match: re.Match[str]) -> str:
    value = Decimal(match.group(1)) * _SCALE_SUFFIX[match.group(2)[0]]
    if value == value.to_integral_value():
        return str(int(value))
    return format(value.normalize(), "f")


def _canonical_claim_text(text: str) -> str:
    """Casefold and canonicalise number formats so equivalent claims compare equal.

    ``30 percent`` -> ``30%``; ``fifty`` -> ``50``; ``$ 5`` -> ``$5``; and
    ``$2,500,000``, ``$2.5M`` and ``$2.5 million`` all -> ``$2500000``
    (likewise ``10,000`` == ``10k`` == ``10 thousand`` -> ``10000``).
    """
    out = _norm_compare(text)
    out = _NUMBER_WORD_TO_DIGIT_RE.sub(_number_word_to_digits, out)
    out = re.sub(r"\$\s+", "$", out)
    out = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", out)
    out = re.sub(r"(\d)\s*(?:%|percent\b)", r"\1%", out)
    out = re.sub(r"(\d)\s*thousand\b", r"\1k", out)
    out = re.sub(r"(\d)\s*million\b", r"\1m", out)
    out = re.sub(r"(\d)\s*(?:billion|bn)\b", r"\1b", out)
    out = re.sub(r"(\$\d[\d.]*)\s+([kmb])\b", r"\1\2", out)
    out = re.sub(r"(?<![\w.])(\d+(?:\.\d+)?)(k|m|bn|b)\b", _expand_scale_suffix, out)
    return out


def _token_in_text(token: str, text: str) -> bool:
    """Boundary-aware containment: ``15`` is not in ``2015``, ``50%`` not in ``150%``."""
    if not token:
        return False
    pattern = rf"(?<![\w.$]){re.escape(token)}(?![\w%])(?![.,]\d)"
    return re.search(pattern, text) is not None


# Evidence blocks break only at blank lines or at a line that starts a bullet
# ("-", "*", "•", "·", "1.", "1)"); single line breaks are joined into spaces.
_EVIDENCE_BLOCK_SPLIT_RE = re.compile(
    r"\n[ \t]*\n\s*|\n(?=[ \t]*(?:[-*•·]|\d+[.)])\s)"
)
_LEADING_BULLET_RE = re.compile(r"^\s*(?:[-*•·]|\d+[.)])\s+")
# Candidate sentence ends: terminal punctuation followed by whitespace. Semicolons
# never end a sentence ("Was not responsible for budgets; hiring").
_SENTENCE_END_RE = re.compile(r"[.!?]\s+")
# A block ending in a negation ("I have not", "Never:") continues into the next.
_TRAILING_NEGATION_RE = re.compile(
    r"\b(?:not|never|no|neither|nor|without|\w+n't)\s*[:\-–—]?\s*$", re.IGNORECASE
)
_NON_TERMINAL_ABBREVIATIONS = frozenset(
    {
        "u.s.", "u.k.", "e.g.", "i.e.", "etc.", "inc.", "corp.", "co.", "ltd.", "llc.",
        "ph.d.", "dr.", "mr.", "ms.", "mrs.", "jr.", "sr.", "st.", "vs.", "no.", "approx.",
    }
)


def _sentence_key(text: str) -> str:
    return _norm_compare(_LEADING_BULLET_RE.sub("", str(text or ""))).strip(" \t.!?;:,")


def _split_block_sentences(block: str) -> list[str]:
    """Split one evidence block into sentences without breaking at abbreviations."""
    parts: list[str] = []
    start = 0
    for match in _SENTENCE_END_RE.finditer(block):
        last_word = block[start : match.start() + 1].split()[-1:]
        word = last_word[0].casefold().lstrip("(\"'") if last_word else ""
        if word in _NON_TERMINAL_ABBREVIATIONS or re.fullmatch(r"(?:[a-z]\.){2,}", word):
            continue
        parts.append(block[start : match.start() + 1])
        start = match.end()
    parts.append(block[start:])
    return parts


def _evidence_sentence_keys(text: str) -> set[str]:
    """Whole sentences of one evidence entry (plus the full text), normalised.

    Single line breaks are joined so a wrapped sentence ("I have not\\nled a
    team") stays whole; colons never split, so "Not responsible for: Hiring"
    stays one sentence.
    """
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    blocks: list[str] = []
    for block in _EVIDENCE_BLOCK_SPLIT_RE.split(raw):
        cleaned = _norm_ws(_LEADING_BULLET_RE.sub("", block))
        if blocks and _TRAILING_NEGATION_RE.search(blocks[-1]):
            blocks[-1] = f"{blocks[-1]} {cleaned}"
        else:
            blocks.append(cleaned)
    keys: set[str] = set()
    for joined in blocks:
        for sentence in _split_block_sentences(joined):
            keys.add(_sentence_key(sentence))
    keys.add(_sentence_key(_norm_ws(raw)))
    keys.discard("")
    return keys


def _extract_claims(sentence: str) -> list[tuple[str, str]]:
    """Extract all guaranteed claim tokens (type, surface_text) from one sentence."""
    claims: list[tuple[str, str]] = []
    consumed_spans: list[tuple[int, int]] = []

    def _overlaps(span: tuple[int, int]) -> bool:
        return any(not (span[1] <= s or span[0] >= e) for s, e in consumed_spans)

    for claim_type, pattern in (
        ("dollar_amount", _DOLLAR_RE),
        ("percentage", _PERCENT_RE),
        ("date_or_year", _DATE_RE),
    ):
        for match in pattern.finditer(sentence):
            tok = _norm_ws(match.group(0))
            if tok:
                claims.append((claim_type, tok))
                consumed_spans.append(match.span())

    for pattern in (_NUMBER_RE, _NUMBER_WORD_RE):
        for match in pattern.finditer(sentence):
            if _overlaps(match.span()):
                continue
            tok = _norm_ws(match.group(0))
            if tok:
                claims.append(("number", tok))
                consumed_spans.append(match.span())

    for claim_type, pattern in (
        ("degree", _DEGREE_RE),
        ("certification", _CERT_RE),
        ("clearance", _CLEARANCE_RE),
        ("clearance", _BARE_CLEARANCE_RE),
        ("job_title", _TITLE_RE),
    ):
        for match in pattern.finditer(sentence):
            tok = _norm_ws(match.group(0))
            if tok:
                claims.append((claim_type, tok))

    for pattern in (_EMPLOYER_AFTER_PREP_RE, _EMPLOYER_SUFFIX_RE):
        for match in pattern.finditer(sentence):
            candidate = _norm_ws(match.group("name")).rstrip(".,;:")
            if not candidate:
                continue
            words = candidate.split()
            prep = match.groupdict().get("prep") or ""
            if prep.casefold() == "with" and all(
                _is_technical_word(w) or _PRODUCT_RE.fullmatch(w) for w in words
            ):
                continue
            if all(w.casefold() in _COMMON_NON_EMPLOYERS for w in words):
                continue
            if len(words) == 1 and words[0].casefold() in _COMMON_NON_EMPLOYERS:
                continue
            claims.append(("employer_name", candidate))

    for match in _PRODUCT_RE.finditer(sentence):
        tok = _norm_ws(match.group(1))
        if tok:
            claims.append(("product_name", tok))

    # Unknown all-caps acronyms (e.g. an unlisted certification) not already
    # covered by a recognised claim token.
    covered = [_norm_compare(tok) for _, tok in claims]
    for match in _ACRONYM_RE.finditer(sentence):
        acronym = match.group(0)
        singular = _acronym_singular(acronym)
        if singular in _GENERIC_ACRONYMS:
            continue
        if any(
            _token_in_text(form.casefold(), c)
            for form in (singular, singular + "s")
            for c in covered
        ):
            continue
        claims.append(("unrecognized_acronym", acronym))

    # Deduplicate while preserving order
    seen: set[tuple[str, str]] = set()
    unique: list[tuple[str, str]] = []
    for ctype, tok in claims:
        key = (ctype, tok.casefold())
        if key not in seen:
            seen.add(key)
            unique.append((ctype, tok))
    return unique


def _claim_present_in_evidence(claim_type: str, token: str, evidence_canonical: str) -> bool:
    """True when ``token`` appears in canonicalised evidence on token boundaries."""
    if claim_type == "unrecognized_acronym":
        singular = _acronym_singular(token).casefold()
        return any(
            _token_in_text(form, evidence_canonical) for form in (singular, singular + "s")
        )
    tok_c = _canonical_claim_text(token)
    if _token_in_text(tok_c, evidence_canonical):
        return True
    if claim_type == "degree":
        if _token_in_text(tok_c.replace(".", ""), evidence_canonical.replace(".", "")):
            return True
    return False


def verify_grounded_draft(
    sentences: Sequence[DraftSentence],
    evidence_sources: Sequence[EvidenceSource],
) -> ClaimVerificationReport:
    """Verify every sentence against its cited EvidenceSource entries."""
    source_map: dict[str, EvidenceSource] = {
        src.source_id.strip(): src for src in evidence_sources if src.source_id.strip()
    }

    results: list[SentenceVerification] = []
    all_violations: list[ClaimViolation] = []

    for idx, sent in enumerate(sentences, start=1):
        text_clean = _norm_ws(sent.text)
        cited_ids = tuple(cid.strip() for cid in sent.cited_source_ids if str(cid or "").strip())
        violations: list[ClaimViolation] = []

        valid_sources = [source_map[cid] for cid in cited_ids if cid in source_map]
        unknown_ids = [cid for cid in cited_ids if cid not in source_map]

        if not cited_ids:
            violations.append(
                ClaimViolation(
                    claim_type="missing_citation",
                    token="(none)",
                    sentence_index=idx,
                    reason="Sentence has no cited source_id.",
                )
            )
        for bad_id in unknown_ids:
            violations.append(
                ClaimViolation(
                    claim_type="missing_citation",
                    token=bad_id,
                    sentence_index=idx,
                    reason=f"Cited source_id {bad_id!r} does not exist in approved workspace evidence.",
                )
            )

        combined_evidence = " \n ".join(_canonical_claim_text(src.text) for src in valid_sources)
        if valid_sources:
            for claim_type, token in _extract_claims(text_clean):
                if not _claim_present_in_evidence(claim_type, token, combined_evidence):
                    violations.append(
                        ClaimViolation(
                            claim_type=claim_type,
                            token=token,
                            sentence_index=idx,
                            reason=(
                                f"Untraced {claim_type} {token!r} not found in cited evidence "
                                f"{list(cited_ids)}."
                            ),
                        )
                    )

        # Verbatim only when the draft equals a WHOLE evidence sentence; a fragment
        # can silently drop a qualifier or negation ("Never held ..." -> "held ...").
        draft_key = _sentence_key(text_clean)
        is_verbatim = bool(valid_sources) and bool(draft_key) and any(
            draft_key in _evidence_sentence_keys(src.text) for src in valid_sources
        )

        if violations:
            status = "flagged_unverified"
            requires_review = True
            note = f"{len(violations)} untraced claim(s) flagged; edit or revert to rule-based draft."
        elif is_verbatim:
            status = "verified_verbatim"
            requires_review = False
            note = "Matches a whole sentence of the cited source evidence."
        else:
            status = "human_review_required"
            requires_review = True
            note = (
                "Rewording or partial quote detected; rule-based checks cannot verify tone, scope, "
                "or dropped qualifiers/negations. Complete sentence-by-sentence human review "
                "against cited source_id(s)."
            )

        all_violations.extend(violations)
        results.append(
            SentenceVerification(
                sentence_index=idx,
                text=text_clean,
                cited_source_ids=cited_ids,
                status=status,
                requires_human_review=requires_review,
                violations=tuple(violations),
                review_note=note,
            )
        )

    flagged_count = sum(1 for r in results if r.status == "flagged_unverified")
    human_review_count = sum(1 for r in results if r.status == "human_review_required")
    verbatim_count = sum(1 for r in results if r.status == "verified_verbatim")

    return ClaimVerificationReport(
        passed_strict=(flagged_count == 0),
        requires_human_review=(flagged_count > 0 or human_review_count > 0),
        flagged_count=flagged_count,
        human_review_count=human_review_count,
        verbatim_count=verbatim_count,
        sentences=tuple(results),
        violations=tuple(all_violations),
    )


def _parse_polished_sentences_json(raw_json: str) -> tuple[DraftSentence, ...]:
    text = str(raw_json or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE).strip()
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ClaimVerifierError(f"AI polishing response was not valid JSON: {exc}") from exc
    if not isinstance(parsed, Mapping) or not isinstance(parsed.get("sentences"), list):
        raise ClaimVerifierError("AI polishing JSON must contain a 'sentences' list.")
    out: list[DraftSentence] = []
    for item in parsed["sentences"]:
        if not isinstance(item, Mapping):
            raise ClaimVerifierError("Each entry in 'sentences' must be an object.")
        s_text = _norm_ws(str(item.get("text", "")))
        cites = item.get("cited_source_ids") or []
        if not s_text:
            continue
        if not isinstance(cites, list) or any(not isinstance(c, str) for c in cites):
            raise ClaimVerifierError("cited_source_ids must be a list of source_id strings.")
        out.append(DraftSentence(text=s_text, cited_source_ids=tuple(cites)))
    if not out:
        raise ClaimVerifierError("AI polishing response contained zero sentences.")
    return tuple(out)


def build_polish_prompt_payload(
    evidence_sources: Sequence[EvidenceSource],
    rule_based_sentences: Sequence[DraftSentence],
) -> dict[str, Any]:
    """Build the polish payload for ``ai_provider``'s outbound preview.

    Top-level keys stay within ``ai_provider.ALLOWED_EVIDENCE_FIELDS``; the
    evidence entries and the draft sentences to polish are nested under
    ``approved_evidence_anchors``.
    """
    return {
        "workflow": "grounded_draft_polish",
        "instruction": (
            "Polish the sentences in approved_evidence_anchors.draft_sentences strictly using "
            "ONLY the entries in approved_evidence_anchors.evidence. Keep each sentence's "
            "cited_source_ids accurate. "
            "Return JSON {\"sentences\": [{\"text\": ..., \"cited_source_ids\": [...]}]}. "
            "Never invent numbers, percentages, dollars, dates, degrees, certifications, "
            "clearances, titles, employers, or products, and never drop qualifiers or negations."
        ),
        "approved_evidence_anchors": {
            "evidence": [{"source_id": s.source_id, "text": s.text} for s in evidence_sources],
            "draft_sentences": [
                {"text": d.text, "cited_source_ids": list(d.cited_source_ids)}
                for d in rule_based_sentences
            ],
        },
    }


def polish_and_verify_draft(
    evidence_sources: Sequence[EvidenceSource],
    rule_based_sentences: Sequence[DraftSentence],
    *,
    polisher_fn: Callable[[str], str] | None = None,
) -> GroundedDraftResult:
    """Optionally polish a draft with an AI callback and verify every sentence via FR-4.4.

    When ``polisher_fn`` is None, returns the deterministic rule-based draft
    immediately with zero network calls.

    ``polisher_fn`` receives the JSON-encoded :func:`build_polish_prompt_payload`
    and is called directly with no outbound filtering here, so callers MUST
    wrap it so the payload goes through ``ai_provider``'s
    ``build_outbound_preview`` and is sent only by ``invoke_ai_request`` after
    the user approves that exact preview.
    """
    fallback = tuple(rule_based_sentences)
    if polisher_fn is None:
        report = verify_grounded_draft(fallback, evidence_sources)
        return GroundedDraftResult(
            draft_sentences=fallback,
            fallback_sentences=fallback,
            verification=report,
            used_fallback=True,
        )

    prompt = json.dumps(
        build_polish_prompt_payload(evidence_sources, fallback),
        sort_keys=True,
    )
    polished = _parse_polished_sentences_json(polisher_fn(prompt))
    report = verify_grounded_draft(polished, evidence_sources)
    return GroundedDraftResult(
        draft_sentences=polished,
        fallback_sentences=fallback,
        verification=report,
        used_fallback=False,
    )
