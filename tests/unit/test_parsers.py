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


def test_short_csv_budget_keeps_a_contiguous_preview_and_warns_once() -> None:
    long_header = parse_csv_bytes(b"long_header\n1\n", max_chars=5)
    assert long_header.truncated and long_header.text == "" and long_header.rows == [["1"]]
    preview = parse_csv_bytes(b"name\noversized\n1\n2", max_chars=7)
    assert preview.text == "name" and preview.truncated and len(preview.warnings) == 1
    assert parse_csv_bytes(b"name\nab", max_chars=7).text == "name\nab"


@pytest.mark.parametrize("data", [b"ab\x00", b"\xff", b"a" * 4096 + b"\x00", b"a" * 150000])
def test_invalid_or_oversized_csv_field(data: bytes) -> None:
    with pytest.raises(ParseError):
        parse_csv_bytes(data)


def test_json_preview_and_nested_list() -> None:
    with pytest.raises(ParseError, match="UTF-8"):
        parse_json_bytes(b"\xff")
    parsed = parse_json_bytes(b'[[1,{"x":2}]]', max_chars=5)
    assert isinstance(parsed.data, list)
    assert parsed.data[0][1] == {"x": 2}
    assert parsed.truncated and parsed.warnings and len(parsed.text) == 5


def test_json_primitive_root() -> None:
    assert parse_json_bytes(b"42").data == 42
