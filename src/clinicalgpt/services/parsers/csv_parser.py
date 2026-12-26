# SPDX-License-Identifier: Apache-2.0
"""Streaming bounded CSV parser enforcing row, column, and character limits."""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field

from clinicalgpt.services.parsers.text_parser import ParseError


@dataclass(frozen=True)
class ParsedCSV:
    """Structured CSV preview with headers, bounded rows, and rendered text."""

    headers: list[str]
    rows: list[list[str]]
    row_count: int
    column_count: int
    text: str
    truncated: bool = False
    warnings: list[str] = field(default_factory=list)


def _decode_utf8_csv(data: bytes) -> str:
    """Validate non-binary CSV payload and decode UTF-8 (stripping optional BOM)."""
    if b"\x00" in data:
        raise ParseError("Binary content is not valid CSV")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ParseError("CSV file must be valid UTF-8") from exc


def _truncate_csv_row(
    raw_row: list[str],
    *,
    max_cols: int,
    warnings: list[str],
) -> tuple[list[str], bool]:
    """Clamp row width to max_cols, recording a single column-truncation warning if needed."""
    if len(raw_row) <= max_cols:
        return [cell.strip() for cell in raw_row], False
    if not any("columns" in w for w in warnings):
        warnings.append(f"CSV columns truncated to {max_cols}.")
    return [cell.strip() for cell in raw_row[:max_cols]], True


def _append_csv_preview_line(
    cleaned: list[str],
    rendered_lines: list[str],
    char_budget: int,
    max_chars: int,
    warnings: list[str],
) -> tuple[int, bool]:
    """Append a pipe-delimited CSV preview line when remaining character budget permits."""
    if char_budget < 0:
        return char_budget, False
    line = " | ".join(cleaned)
    needed = len(line) + int(bool(rendered_lines))
    if needed <= char_budget:
        rendered_lines.append(line)
        return char_budget - needed, False
    warnings.append(f"CSV text preview truncated to {max_chars} characters.")
    return -1, True


def parse_csv_bytes(
    data: bytes,
    *,
    max_rows: int = 5000,
    max_cols: int = 100,
    max_chars: int = 200_000,
) -> ParsedCSV:
    """Parse UTF-8 CSV streaming row-by-row with strict row/col/byte caps."""
    decoded = _decode_utf8_csv(data)
    warnings: list[str] = []
    truncated = False
    headers: list[str] = []
    rows: list[list[str]] = []
    char_budget = max_chars
    rendered_lines: list[str] = []
    max_seen_cols = 0

    try:
        reader = csv.reader(io.StringIO(decoded, newline=""))
        for idx, raw_row in enumerate(reader):
            cleaned, col_truncated = _truncate_csv_row(
                raw_row, max_cols=max_cols, warnings=warnings
            )
            truncated = truncated or col_truncated
            max_seen_cols = max(max_seen_cols, len(cleaned))
            if idx == 0:
                headers = cleaned
            elif len(rows) >= max_rows:
                truncated = True
                warnings.append(f"CSV rows truncated to {max_rows}.")
                break
            else:
                rows.append(cleaned)
            char_budget, text_truncated = _append_csv_preview_line(
                cleaned,
                rendered_lines,
                char_budget,
                max_chars,
                warnings,
            )
            truncated = truncated or text_truncated
    except csv.Error as exc:
        raise ParseError("CSV file is malformed") from exc

    return ParsedCSV(
        headers=headers,
        rows=rows,
        row_count=len(rows),
        column_count=max_seen_cols,
        text="\n".join(rendered_lines),
        truncated=truncated,
        warnings=warnings,
    )
