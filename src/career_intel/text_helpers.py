"""Small text and URL helpers shared by discovery modules and source adapters.

Each function here replaced byte-identical private copies that had been pasted
into several adapters. Modules import them under their old private names, so
call sites (and any test monkeypatching) are unchanged.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from collections.abc import Iterable, Sequence
from typing import Any, TypeVar

T = TypeVar("T")


def now_iso() -> str:
    return utc_iso_seconds()


def collapse_text(value: str) -> str:
    text = str(value).replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t\f\v]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def truncate(value: str, limit: int) -> tuple[str, bool]:
    text = str(value or "")
    if len(text) <= limit:
        return text, False
    return text[:limit].rstrip(), True


def bounded_text(value: Any, limit: int) -> str:
    if value is None:
        return ""
    return collapse_text(str(value))[:limit]


def search_text(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").casefold()).strip()


def term_in_search_text(term: str, text: str) -> bool:
    escaped = re.escape(term).replace(r"\ ", r"\s+")
    return re.search(rf"(?<![a-z0-9]){escaped}(?![a-z0-9])", text) is not None


def matches_source_hint(evidence: str, hints: list[str]) -> bool:
    return any(
        term_in_search_text(search_text(hint), evidence)
        for hint in hints
        if search_text(hint)
    )


def unsafe_url_path(path: str) -> bool:
    lowered = str(path or "").lower()
    return (
        "\\" in lowered
        or "%2f" in lowered
        or "%5c" in lowered
        or ".." in lowered.split("/")
    )


def norm_space(value: Any) -> str:
    """Casefold and collapse whitespace; ``None`` becomes an empty string."""
    return " ".join(str(value or "").casefold().split())


def alnum_words(value: Any) -> str:
    """Lowercase and keep only ASCII letters and digits, separated by single spaces."""
    return re.sub(r"[^a-z0-9]+", " ", str(value).lower()).strip()


def utc_iso_seconds(value: datetime | None = None) -> str:
    """UTC timestamp at second precision with a ``Z`` suffix; naive input is treated as UTC."""
    current = value or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return current.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def interleave(primary: Sequence[T], secondary: Sequence[T]) -> list[T]:
    """Alternate items from two sequences, then append the longer one's remainder."""
    result: list[T] = []
    for index in range(max(len(primary), len(secondary))):
        if index < len(primary):
            result.append(primary[index])
        if index < len(secondary):
            result.append(secondary[index])
    return result


def unique_lower(values: Iterable[str]) -> list[str]:
    """Keep the first of values that are equal ignoring case (``str.lower``)."""
    seen = set()
    output = []
    for value in values:
        key = value.lower()
        if key not in seen:
            seen.add(key)
            output.append(value)
    return output


def list_value(value: Any) -> list[str]:
    """Normalize a config scalar, list, or tuple to a list of non-empty stripped strings."""
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    return [str(value).strip()] if str(value).strip() else []


def controlled_message(exc: object, *, fallback: str, root: Any = None) -> str:
    """One-line, bounded error text with the repository path replaced.

    The root is not substituted when it is empty or ``"."``, which would
    otherwise replace every period in the message.
    """
    message = str(exc or fallback).replace("\r", " ").replace("\n", " ").strip()
    if root is not None:
        root_text = str(root)
        if root_text and root_text != ".":
            message = message.replace(root_text, "<repository>")
    return message[:500] or fallback
