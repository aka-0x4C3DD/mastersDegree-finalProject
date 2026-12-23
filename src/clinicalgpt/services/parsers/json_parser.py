# SPDX-License-Identifier: Apache-2.0
"""Bounded safe JSON parser enforcing UTF-8, nesting depth, and output character limits."""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from clinicalgpt.services.parsers.text_parser import ParseError


@dataclass(frozen=True)
class ParsedJSON:
    """Validated bounded JSON payload."""

    data: object
    text: str
    truncated: bool = False
    warnings: list[str] = field(default_factory=list)


def _check_depth(value: object, max_depth: int) -> None:
    """Iteratively enforce a maximum container nesting depth on parsed JSON."""
    stack: list[tuple[object, int]] = [(value, 0)]
    while stack:
        current, depth = stack.pop()
        if depth > max_depth:
            raise ParseError(f"JSON nesting exceeds maximum depth of {max_depth}")
        if isinstance(current, dict):
            stack.extend(
                (child, depth + 1) for child in current.values() if isinstance(child, (dict, list))
            )
        elif isinstance(current, list):
            stack.extend((child, depth + 1) for child in current if isinstance(child, (dict, list)))


def parse_json_bytes(
    data: bytes,
    *,
    max_depth: int = 16,
    max_chars: int = 200_000,
) -> ParsedJSON:
    """Decode and parse UTF-8 JSON with iterative depth enforcement."""
    try:
        decoded = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ParseError("JSON file must be valid UTF-8") from exc

    try:
        parsed: object = json.loads(decoded)
    except (ValueError, RecursionError) as exc:
        raise ParseError("JSON file is malformed") from exc

    _check_depth(parsed, max_depth)
    pretty = json.dumps(parsed, indent=2, ensure_ascii=False)
    if len(pretty) > max_chars:
        return ParsedJSON(
            data=parsed,
            text=pretty[:max_chars],
            truncated=True,
            warnings=[f"JSON text preview truncated to {max_chars} characters."],
        )
    return ParsedJSON(data=parsed, text=pretty)
