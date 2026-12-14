"""Conservative, read-only normalization of public posted compensation."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from .discovery import DiscoveryCandidate

MAX_COMPENSATION_SOURCE_TEXT = 4000
MAX_COMPENSATION_CONTEXTS = 8

STATUS_POSTED = "posted"
STATUS_UNKNOWN = "unknown"
SOURCE_COMPENSATION_TEXT = "compensation_text"
SOURCE_PUBLIC_CONTENT = "public_content"

WARNING_AMBIGUOUS_UNIT = (
    "A pay amount could not be assigned safely to annual or hourly units."
)
WARNING_MIXED_UNITS = (
    "Annual and hourly pay are both posted; they remain separate and are not converted."
)
WARNING_MULTIPLE_ANNUAL = (
    "Multiple annual pay ranges were found; normalized values span the posted ranges."
)
WARNING_MULTIPLE_HOURLY = (
    "Multiple hourly pay ranges were found; normalized values span the posted ranges."
)
WARNING_NON_USD = "A non-USD or ambiguous-currency range was not normalized."
WARNING_REVERSED_RANGE = "A reversed pay range was normalized in ascending order."
WARNING_UNSUPPORTED_PERIOD = (
    "A daily, weekly, or monthly pay amount was not normalized."
)

_UNKNOWN_TEXT = {
    "",
    "competitive",
    "competitive compensation",
    "not applicable",
    "not available",
    "not disclosed",
    "not provided",
    "not stated",
    "tbd",
    "unknown",
}
_AMOUNT = r"(?:\d{1,3}(?:,\d{3})+|\d{1,7})(?:\.\d+)?"
_CURRENCY = r"(?:USD[ \t]*|\$[ \t]*)"
_RANGE_RE = re.compile(
    rf"(?P<currency1>{_CURRENCY})?"
    rf"(?P<amount1>{_AMOUNT})[ \t]*(?P<suffix1>[kKmM])?[ \t]*"
    rf"(?:-|–|—|\bto\b)[ \t]*"
    rf"(?P<currency2>{_CURRENCY})?"
    rf"(?P<amount2>{_AMOUNT})[ \t]*(?P<suffix2>[kKmM])?",
    re.IGNORECASE,
)
_SINGLE_RE = re.compile(
    rf"(?P<currency>{_CURRENCY})?"
    rf"(?P<amount>{_AMOUNT})[ \t]*(?P<suffix>[kKmM])?",
    re.IGNORECASE,
)
_MONEY_CONTEXT_RE = re.compile(
    r"\b(?:annual salary|base compensation|base pay|base salary|compensation range|"
    r"hourly rate|pay range|salary range|salary|compensation|pay)\b|"
    r"(?:/\s*(?:hr|hour|yr|year)\b)|"
    r"\bper\s+(?:hour|year|annum)\b",
    re.IGNORECASE,
)
_HOURLY_RE = re.compile(
    r"(?:/\s*(?:hr|hour)\b)|\b(?:per\s+hour|hourly|hourly\s+rate)\b",
    re.IGNORECASE,
)
_ANNUAL_RE = re.compile(
    r"(?:/\s*(?:yr|year)\b)|\b(?:per\s+year|per\s+annum|annual|annually|"
    r"yearly|base\s+salary|salary\s+range)\b",
    re.IGNORECASE,
)
_UNSUPPORTED_PERIOD_RE = re.compile(
    r"(?:/\s*(?:day|week|month)\b)|\bper\s+(?:day|week|month)\b|"
    r"\b(?:daily|weekly|monthly)\b",
    re.IGNORECASE,
)
_NON_USD_RE = re.compile(
    r"(?:\b(?:CAD|AUD|EUR|GBP|JPY|INR)\b|[£€¥])",
    re.IGNORECASE,
)
_USD_RE = re.compile(r"\b(?:USD|US\s+dollars?)\b", re.IGNORECASE)
_BONUS_RE = re.compile(
    r"\b(?:annual\s+)?(?:cash\s+|performance\s+|target\s+)?bonus(?:es)?\b|"
    r"\bincentive\s+(?:compensation|plan|pay)\b",
    re.IGNORECASE,
)
_PUBLIC_BONUS_RE = re.compile(
    r"\b(?:annual|cash|performance|target|sign[- ]?on|signing)\s+bonus(?:es)?\b|"
    r"\b(?:bonus\s+eligible|eligible\s+for\s+(?:a\s+)?bonus|plus\s+(?:a\s+)?bonus)\b|"
    r"\bincentive\s+(?:compensation|plan|pay)\b",
    re.IGNORECASE,
)
_EQUITY_RE = re.compile(
    r"\b(?:equity|stock\s+options?|restricted\s+stock|RSUs?|ownership\s+interest)\b",
    re.IGNORECASE,
)
_PUBLIC_EQUITY_RE = re.compile(
    r"\b(?:equity\s+(?:awards?|compensation|grants?|incentive)|"
    r"(?:eligible\s+for|includes?|plus)\s+equity|stock\s+options?|"
    r"restricted\s+stock|RSUs?|ownership\s+interest)\b",
    re.IGNORECASE,
)
_NON_BASE_AMOUNT_RE = re.compile(
    r"\b(?:bonus|sign[- ]?on|signing|equity|stock|RSUs?|relocation)\b",
    re.IGNORECASE,
)
_TRAILING_NON_BASE_AMOUNT_RE = re.compile(
    r"^[ \t]*(?:sign[- ]?on|signing|bonus|equity|stock|RSUs?|relocation)\b",
    re.IGNORECASE,
)
_TRAILING_EXTRAS_RE = re.compile(
    r"^[ \t]*(?:plus\b|and\b|eligible\s+for\b|\+)",
    re.IGNORECASE,
)
_BASE_PAY_RE = re.compile(
    r"\b(?:annual\s+salary|base\s+(?:compensation|pay|salary)|pay\s+range|"
    r"salary\s+range|salary|compensation\s+range)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class CompensationAnalysis:
    """Derived public compensation facts that never replace the source text."""

    status: str = STATUS_UNKNOWN
    source_field: str = ""
    source_text: str = ""
    annual_floor: float | None = None
    annual_midpoint: float | None = None
    annual_ceiling: float | None = None
    hourly_floor: float | None = None
    hourly_midpoint: float | None = None
    hourly_ceiling: float | None = None
    has_bonus: bool = False
    has_equity: bool = False
    warnings: tuple[str, ...] = ()

    @property
    def has_annual_range(self) -> bool:
        return self.annual_floor is not None and self.annual_ceiling is not None

    @property
    def has_hourly_range(self) -> bool:
        return self.hourly_floor is not None and self.hourly_ceiling is not None


@dataclass(frozen=True)
class _ParsedRange:
    floor: float
    ceiling: float
    unit: str


def analyze_candidate_compensation(
    candidate: DiscoveryCandidate,
) -> CompensationAnalysis:
    """Derive comparable USD ranges from one normalized public candidate."""
    explicit = _clean_text(candidate.compensation_text)
    source_field = ""
    source_text = ""
    parsed: tuple[_ParsedRange, ...] = ()
    warnings: tuple[str, ...] = ()

    if explicit.casefold() not in _UNKNOWN_TEXT:
        parsed, warnings = _parse_ranges(explicit)
        source_field = SOURCE_COMPENSATION_TEXT
        source_text = explicit[:MAX_COMPENSATION_SOURCE_TEXT]

    if not parsed:
        contexts = _compensation_contexts(candidate.public_content)
        if contexts:
            context_text = "\n".join(contexts)
            context_parsed, context_warnings = _parse_ranges(context_text)
            if context_parsed:
                parsed = context_parsed
                warnings = context_warnings
                source_field = SOURCE_PUBLIC_CONTENT
                source_text = context_text[:MAX_COMPENSATION_SOURCE_TEXT]

    annual = tuple(item for item in parsed if item.unit == "annual")
    hourly = tuple(item for item in parsed if item.unit == "hourly")
    warning_list = list(warnings)
    if len(annual) > 1:
        warning_list.append(WARNING_MULTIPLE_ANNUAL)
    if len(hourly) > 1:
        warning_list.append(WARNING_MULTIPLE_HOURLY)
    if annual and hourly:
        warning_list.append(WARNING_MIXED_UNITS)

    annual_values = _range_envelope(annual)
    hourly_values = _range_envelope(hourly)
    public_content = _clean_text(candidate.public_content)
    return CompensationAnalysis(
        status=STATUS_POSTED if annual_values or hourly_values else STATUS_UNKNOWN,
        source_field=source_field,
        source_text=source_text,
        annual_floor=annual_values[0] if annual_values else None,
        annual_midpoint=annual_values[1] if annual_values else None,
        annual_ceiling=annual_values[2] if annual_values else None,
        hourly_floor=hourly_values[0] if hourly_values else None,
        hourly_midpoint=hourly_values[1] if hourly_values else None,
        hourly_ceiling=hourly_values[2] if hourly_values else None,
        has_bonus=bool(
            _BONUS_RE.search(explicit)
            or _PUBLIC_BONUS_RE.search(public_content)
        ),
        has_equity=bool(
            _EQUITY_RE.search(explicit)
            or _PUBLIC_EQUITY_RE.search(public_content)
        ),
        warnings=tuple(_unique(warning_list)),
    )


def format_annual_range(floor: float | None, ceiling: float | None) -> str:
    """Format a normalized annual range without implying unposted precision."""
    if floor is None or ceiling is None:
        return "Unknown"
    if floor == ceiling:
        return f"${_format_number(floor)}"
    return f"${_format_number(floor)}–${_format_number(ceiling)}"


def format_hourly_range(floor: float | None, ceiling: float | None) -> str:
    """Format a normalized hourly range without annualizing it."""
    if floor is None or ceiling is None:
        return "Unknown"
    if floor == ceiling:
        return f"${_format_number(floor)}/hr"
    return f"${_format_number(floor)}–${_format_number(ceiling)}/hr"


def _parse_ranges(text: str) -> tuple[tuple[_ParsedRange, ...], tuple[str, ...]]:
    parsed: list[_ParsedRange] = []
    warnings: list[str] = []
    occupied: list[tuple[int, int]] = []

    for match in _RANGE_RE.finditer(text):
        occupied.append(match.span())
        window = _context_window(text, match.start(), match.end())
        if not _has_money_context(match, window):
            continue
        if _is_non_base_amount(
            text,
            match.start(),
            match.end(),
            range_amount=True,
        ):
            continue
        if _NON_USD_RE.search(window):
            warnings.append(WARNING_NON_USD)
            continue
        unit = _pay_unit(text, match.start(), match.end())
        if unit == "unsupported":
            warnings.append(WARNING_UNSUPPORTED_PERIOD)
            continue
        suffix1 = match.group("suffix1") or ""
        suffix2 = match.group("suffix2") or ""
        if not suffix1 and suffix2 and _raw_amount(match.group("amount1")) < 1000:
            suffix1 = suffix2
        if not suffix2 and suffix1 and _raw_amount(match.group("amount2")) < 1000:
            suffix2 = suffix1
        first = _scaled_amount(match.group("amount1"), suffix1)
        second = _scaled_amount(match.group("amount2"), suffix2)
        if unit is None and (
            _direct_money_signal(match) or _USD_RE.search(window)
        ):
            unit = _default_unit(first, second)
        if unit is None or not _plausible(first, unit) or not _plausible(second, unit):
            warnings.append(WARNING_AMBIGUOUS_UNIT)
            continue
        if first > second:
            first, second = second, first
            warnings.append(WARNING_REVERSED_RANGE)
        parsed.append(_ParsedRange(first, second, unit))

    for match in _SINGLE_RE.finditer(text):
        if any(_overlaps(match.span(), span) for span in occupied):
            continue
        window = _context_window(text, match.start(), match.end())
        if not _has_money_context(match, window):
            continue
        if _is_non_base_amount(text, match.start(), match.end()):
            continue
        if _NON_USD_RE.search(window):
            warnings.append(WARNING_NON_USD)
            continue
        unit = _pay_unit(text, match.start(), match.end())
        if unit == "unsupported":
            warnings.append(WARNING_UNSUPPORTED_PERIOD)
            continue
        value = _scaled_amount(match.group("amount"), match.group("suffix") or "")
        if unit is None and (
            _direct_money_signal(match) or _USD_RE.search(window)
        ):
            unit = _default_unit(value)
        if unit is None or not _plausible(value, unit):
            if _direct_money_signal(match):
                warnings.append(WARNING_AMBIGUOUS_UNIT)
            continue
        parsed.append(_ParsedRange(value, value, unit))

    return tuple(parsed), tuple(_unique(warnings))


def _compensation_contexts(public_content: str) -> tuple[str, ...]:
    text = _clean_text(public_content)
    if not text:
        return ()
    contexts: list[str] = []
    for match in _MONEY_CONTEXT_RE.finditer(text):
        start = max(
            text.rfind("\n", 0, match.start()) + 1,
            match.start() - 220,
        )
        next_break = text.find("\n", match.end())
        end = min(
            len(text) if next_break < 0 else next_break,
            match.end() + 420,
        )
        context = text[start:end].strip()
        if context and context.casefold() not in {item.casefold() for item in contexts}:
            contexts.append(context)
        if len(contexts) >= MAX_COMPENSATION_CONTEXTS:
            break
    return tuple(contexts)


def _has_money_context(match: re.Match[str], window: str) -> bool:
    groups = match.groupdict()
    currency = any(
        value and ("$" in value or "usd" in value.casefold())
        for key, value in groups.items()
        if key.startswith("currency")
    )
    suffix = any(
        value and value.casefold() in {"k", "m"}
        for key, value in groups.items()
        if key.startswith("suffix")
    )
    return currency or suffix or bool(_MONEY_CONTEXT_RE.search(window))


def _direct_money_signal(match: re.Match[str]) -> bool:
    return any(
        value
        and (
            ("currency" in key and ("$" in value or "usd" in value.casefold()))
            or ("suffix" in key and value.casefold() in {"k", "m"})
        )
        for key, value in match.groupdict().items()
    )


def _is_non_base_amount(
    text: str,
    start: int,
    end: int,
    *,
    range_amount: bool = False,
) -> bool:
    if range_amount:
        line_start = text.rfind("\n", 0, start) + 1
        before = text[line_start:start]
        non_base_matches = tuple(_NON_BASE_AMOUNT_RE.finditer(before))
        if not non_base_matches:
            line_end = text.find("\n", end)
            if line_end < 0:
                line_end = len(text)
            return bool(
                _TRAILING_NON_BASE_AMOUNT_RE.search(text[end:line_end])
            )
        non_base_distance = start - non_base_matches[-1].end()
        base_distance = _nearest_signal_distance(_BASE_PAY_RE, text, start, end)
        return base_distance is None or non_base_distance <= base_distance
    line_end = text.find("\n", end)
    if line_end < 0:
        line_end = len(text)
    line_start = text.rfind("\n", 0, start) + 1
    nearby_before = text[max(line_start, start - 55) : start]
    if (
        _TRAILING_EXTRAS_RE.search(text[end:line_end])
        and not _NON_BASE_AMOUNT_RE.search(nearby_before)
    ):
        return False
    non_base_distance = _nearest_signal_distance(
        _NON_BASE_AMOUNT_RE,
        text,
        start,
        end,
    )
    if non_base_distance is None:
        return False
    base_distance = _nearest_signal_distance(_BASE_PAY_RE, text, start, end)
    return base_distance is None or non_base_distance < base_distance


def _pay_unit(text: str, start: int, end: int) -> str | None:
    hourly_distance = _nearest_signal_distance(_HOURLY_RE, text, start, end)
    annual_distance = _nearest_signal_distance(_ANNUAL_RE, text, start, end)
    unsupported_distance = _nearest_signal_distance(
        _UNSUPPORTED_PERIOD_RE,
        text,
        start,
        end,
    )
    known_distances = tuple(
        value
        for value in (hourly_distance, annual_distance)
        if value is not None
    )
    if unsupported_distance is not None and (
        not known_distances or unsupported_distance <= min(known_distances)
    ):
        return "unsupported"
    if hourly_distance is None:
        return "annual" if annual_distance is not None else None
    if annual_distance is None:
        return "hourly"
    if hourly_distance < annual_distance:
        return "hourly"
    if annual_distance < hourly_distance:
        return "annual"
    return None


def _nearest_signal_distance(
    pattern: re.Pattern[str],
    text: str,
    start: int,
    end: int,
) -> int | None:
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", end)
    if line_end < 0:
        line_end = len(text)
    nearest: int | None = None
    for signal in pattern.finditer(text, line_start, line_end):
        if signal.end() <= start:
            distance = start - signal.end()
        elif signal.start() >= end:
            distance = signal.start() - end
        else:
            distance = 0
        nearest = distance if nearest is None else min(nearest, distance)
    return nearest


def _default_unit(*values: float) -> str | None:
    return "annual" if values and all(value >= 10_000 for value in values) else None


def _plausible(value: float, unit: str) -> bool:
    if unit == "annual":
        return 10_000 <= value <= 2_000_000
    return 5 <= value <= 5_000


def _range_envelope(
    ranges: Iterable[_ParsedRange],
) -> tuple[float, float, float] | None:
    values = tuple(ranges)
    if not values:
        return None
    floor = min(item.floor for item in values)
    ceiling = max(item.ceiling for item in values)
    return floor, (floor + ceiling) / 2, ceiling


def _context_window(text: str, start: int, end: int) -> str:
    left_break = text.rfind("\n", 0, start)
    right_break = text.find("\n", end)
    left = max(left_break + 1, start - 100)
    right = min(len(text) if right_break < 0 else right_break, end + 100)
    return text[left:right]


def _raw_amount(value: str) -> float:
    return float(value.replace(",", ""))


def _scaled_amount(value: str, suffix: str) -> float:
    amount = _raw_amount(value)
    if suffix.casefold() == "k":
        return amount * 1000
    if suffix.casefold() == "m":
        return amount * 1_000_000
    return amount


def _overlaps(first: tuple[int, int], second: tuple[int, int]) -> bool:
    return first[0] < second[1] and second[0] < first[1]


def _clean_text(value: object) -> str:
    if not isinstance(value, str):
        return ""
    return value.replace("\x00", "").strip()


def _format_number(value: float) -> str:
    if value.is_integer():
        return f"{int(value):,}"
    return f"{value:,.2f}".rstrip("0").rstrip(".")


def _unique(values: Iterable[str]) -> list[str]:
    output: list[str] = []
    seen: set[str] = set()
    for value in values:
        if value not in seen:
            output.append(value)
            seen.add(value)
    return output
