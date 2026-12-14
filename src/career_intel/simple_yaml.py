"""Minimal YAML subset reader shared by the scoring, preference, and tailoring configs.

These configs use only nested mappings, scalars, and inline ``[a, b]`` lists, so
they are read without the PyYAML dependency. Previously three modules each kept
an identical private copy of this reader.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Dict, List, Tuple

import yaml

# libyaml's C parser is several times faster than the pure-Python one and
# builds the same objects through the same safe constructor.
_SAFE_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def load_simple_yaml(path: Path) -> Dict[str, Any]:
    root: Dict[str, Any] = {}
    stack: List[Tuple[int, Dict[str, Any]]] = [(-1, root)]

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        if not raw_line.strip() or raw_line.lstrip().startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        content = raw_line.strip()
        if ":" not in content:
            continue
        key, raw_value = content.split(":", 1)
        key = key.strip()
        raw_value = raw_value.strip()

        while stack and indent <= stack[-1][0]:
            stack.pop()
        parent = stack[-1][1]
        if raw_value == "":
            child: Dict[str, Any] = {}
            parent[key] = child
            stack.append((indent, child))
        else:
            parent[key] = parse_scalar(raw_value)

    return root


def parse_scalar(value: str) -> Any:
    value = value.strip()
    if value.startswith("[") and value.endswith("]"):
        inner = value[1:-1].strip()
        if not inner:
            return []
        return _split_flow_items(inner)
    if value.lower() in {"true", "false"}:
        return value.lower() == "true"
    try:
        if "." in value:
            return float(value)
        return int(value)
    except ValueError:
        return value.strip('"').strip("'")


def _split_flow_items(inner: str) -> List[str]:
    """Split the inside of an inline ``[a, b]`` list into string items.

    A comma ends an item only outside quotes, so ``["Keep A, B, and C."]`` is
    one item. Quoted items follow YAML: in double quotes ``\\"`` and ``\\\\``
    are escapes; in single quotes ``''`` is a literal quote. Unquoted items
    keep the original behaviour (trimmed, stray outer quotes stripped).
    """
    items: List[str] = []
    i, n = 0, len(inner)
    while i < n:
        while i < n and inner[i] in " \t":
            i += 1
        if i < n and inner[i] in "\"'":
            start = i
            quote = inner[i]
            i += 1
            chars: List[str] = []
            closed = False
            while i < n:
                ch = inner[i]
                if quote == '"' and ch == "\\" and i + 1 < n:
                    nxt = inner[i + 1]
                    chars.append(_DOUBLE_QUOTE_ESCAPES.get(nxt, "\\" + nxt))
                    i += 2
                    continue
                if ch == quote:
                    if quote == "'" and i + 1 < n and inner[i + 1] == "'":
                        chars.append("'")
                        i += 2
                        continue
                    closed = True
                    i += 1
                    break
                chars.append(ch)
                i += 1
            comma = inner.find(",", i) if closed else -1
            tail = inner[i:] if comma < 0 else inner[i:comma]
            if not closed or tail.strip():
                # Not valid YAML: an unclosed quote, or text after the closing
                # quote (``'90s radar, it's ok``). Use the old comma split on
                # the raw text for the rest rather than guessing.
                items.extend(_plain_items(inner[start:]))
                return items
            # A trailing comma after a quoted last item adds nothing, as in YAML.
            items.append("".join(chars))
            i = n if comma < 0 else comma + 1
            continue
        comma = inner.find(",", i)
        raw = inner[i:] if comma < 0 else inner[i:comma]
        items.extend(_plain_items(raw))
        if comma < 0:
            break
        i = comma + 1
        if i >= n:
            # Trailing comma ("[a, b,]") used to yield an empty last item.
            items.append("")
    return items


_DOUBLE_QUOTE_ESCAPES = {'"': '"', "\\": "\\", "n": "\n", "t": "\t", "/": "/"}


def _plain_items(raw: str) -> List[str]:
    return [item.strip().strip('"').strip("'") for item in raw.split(",")]


def deep_merge(base: Dict[str, Any], override: Mapping[str, Any]) -> Dict[str, Any]:
    merged = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, Mapping) and isinstance(merged.get(key), Mapping):
            merged[key] = deep_merge(dict(merged[key]), value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def safe_load_yaml(text: str) -> Any:
    """``yaml.safe_load`` using the C parser when PyYAML was built with libyaml."""
    return yaml.load(text, Loader=_SAFE_LOADER)  # noqa: S506 - always a safe loader.
