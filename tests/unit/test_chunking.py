# SPDX-License-Identifier: Apache-2.0
"""Unit tests for token-aware overlapping chunker."""

from __future__ import annotations

import pytest

from clinicalgpt.services.retrieval.chunking import chunk_text, estimate_tokens


def test_estimate_tokens_basic() -> None:
    assert estimate_tokens("") == 0
    assert estimate_tokens("hypertension treatment guideline") >= 3


def test_chunk_text_overlap_and_page_tag() -> None:
    text = " ".join(f"word{i}" for i in range(120))
    chunks = chunk_text(text, max_tokens=40, overlap_tokens=10, page_number=2, doc_prefix="doc1")
    assert len(chunks) >= 3
    assert chunks[0].chunk_id == "doc1_p2_c1"
    assert chunks[0].page_number == 2
    # Confirm overlap between consecutive chunks
    tail_tokens = set(chunks[0].text.split()[-10:])
    head_tokens = set(chunks[1].text.split()[:10])
    assert tail_tokens == head_tokens


def test_chunk_text_rejects_tiny_max_tokens() -> None:
    with pytest.raises(ValueError, match="max_tokens"):
        chunk_text("hello world", max_tokens=4)
