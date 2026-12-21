# SPDX-License-Identifier: Apache-2.0
"""Unit tests for bounded text, CSV, and JSON parsers."""

from __future__ import annotations

import pytest

from clinicalgpt.services.parsers import parse_csv_bytes, parse_json_bytes, parse_text_bytes
from clinicalgpt.services.parsers.text_parser import ParseError


def test_parse_text_bytes_utf8_and_truncation() -> None:
    parsed = parse_text_bytes(b"line1\r\nline2\nline3")
    assert parsed.text == "line1\nline2\nline3"
    assert not parsed.truncated

    capped = parse_text_bytes(b"a" * 50, max_chars=20)
    assert len(capped.text) == 20 and capped.truncated

    with pytest.raises(ParseError, match="Binary"):
        parse_text_bytes(b"abc\x00def")
    with pytest.raises(ParseError, match="UTF-8"):
        parse_text_bytes(b"\xff\xfe")


def test_parse_csv_bytes_enforces_row_and_col_caps() -> None:
    raw = b"a,b,c,d\n1,2,3,4\n5,6,7,8\n9,10,11,12\n"
    parsed = parse_csv_bytes(raw, max_rows=2, max_cols=3)
    assert parsed.headers == ["a", "b", "c"]
    assert parsed.row_count == 2
    assert parsed.column_count == 3
    assert parsed.truncated is True
    assert parsed.warnings


def test_parse_json_bytes_enforces_depth_and_handles_invalid() -> None:
    parsed = parse_json_bytes(b'{"a": {"b": [1, 2, 3]}}', max_depth=4)
    assert parsed.data == {"a": {"b": [1, 2, 3]}}

    deep = ('{"a":' * 10) + "1" + ("}" * 10)
    with pytest.raises(ParseError, match="depth"):
        parse_json_bytes(deep.encode("utf-8"), max_depth=4)

    with pytest.raises(ParseError, match="malformed"):
        parse_json_bytes(b"{not-json")
