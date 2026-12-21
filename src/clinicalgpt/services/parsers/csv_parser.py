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


def parse_csv_bytes(
    data: bytes,
    *,
    max_rows: int = 5000,
    max_cols: int = 100,
    max_chars: int = 200_000,
) -> ParsedCSV:
    """Parse UTF-8 CSV streaming row-by-row with strict row/col/byte caps."""
    if b"\x00" in data[:4096]:
        raise ParseError("Binary content is not valid CSV")
    try:
        decoded = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ParseError("CSV file must be valid UTF-8") from exc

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
            if len(raw_row) > max_cols:
                raw_row = raw_row[:max_cols]
                truncated = True
                if not any("columns" in w for w in warnings):
                    warnings.append(f"CSV columns truncated to {max_cols}.")
            max_seen_cols = max(max_seen_cols, len(raw_row))
            if idx == 0:
                headers = [cell.strip() for cell in raw_row]
                line = " | ".join(headers)
                if len(line) <= char_budget:
                    rendered_lines.append(line)
                    char_budget -= len(line) + 1
                continue
            if len(rows) >= max_rows:
                truncated = True
                warnings.append(f"CSV rows truncated to {max_rows}.")
                break
            cleaned = [cell.strip() for cell in raw_row]
            rows.append(cleaned)
            line = " | ".join(cleaned)
            if len(line) + 1 <= char_budget:
                rendered_lines.append(line)
                char_budget -= len(line) + 1
            elif not any("characters" in w for w in warnings):
                truncated = True
                warnings.append(f"CSV text preview truncated to {max_chars} characters.")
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
