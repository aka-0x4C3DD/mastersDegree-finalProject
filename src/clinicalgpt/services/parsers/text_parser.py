# SPDX-License-Identifier: Apache-2.0
"""Bounded UTF-8 safe plain-text parser."""

from __future__ import annotations

from dataclasses import dataclass, field


class ParseError(ValueError):
    """Sanitized parse failure safe to expose via API error mapping."""


@dataclass(frozen=True)
class ParsedText:
    """Decoded bounded plain-text payload."""

    text: str
    truncated: bool = False
    warnings: list[str] = field(default_factory=list)


def parse_text_bytes(data: bytes, *, max_chars: int = 200_000) -> ParsedText:
    """Decode UTF-8 bytes strictly and enforce character cap without leaking raw errors."""
    if b"\x00" in data[:4096]:
        raise ParseError("Binary content is not valid plain text")
    try:
        decoded = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ParseError("Text file must be valid UTF-8") from exc

    normalized = decoded.replace("\r\n", "\n").replace("\r", "\n")
    if len(normalized) > max_chars:
        return ParsedText(
            text=normalized[:max_chars],
            truncated=True,
            warnings=[f"Text truncated to {max_chars} characters."],
        )
    return ParsedText(text=normalized)
