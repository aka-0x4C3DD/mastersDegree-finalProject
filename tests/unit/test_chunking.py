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


def test_document_boundary_mixed_paragraph_sizes_and_no_overlap() -> None:
    assert chunk_text(" \n\t ") == []
    paragraphs = ["First paragraph", " ".join(f"w{i}" for i in range(47)), "Last paragraph"]
    chunks = chunk_text("\n\n".join(paragraphs), max_tokens=16, overlap_tokens=0)
    assert " ".join(c.text for c in chunks) == " ".join(paragraphs)
    assert all(c.token_estimate <= 16 for c in chunks)


@pytest.mark.parametrize("overlap", [0, 4, 64])
def test_chunker_bounds_long_terms_and_overlapping_sections(overlap: int) -> None:
    words = [f"synthetic-term-{i}" for i in range(30)]
    text = "\n\n".join([" ".join(words[:8]), " ".join(words[8:19]), " ".join(words[19:])])
    chunks = chunk_text(text, max_tokens=16, overlap_tokens=overlap)
    assert all(c.token_estimate <= 16 for c in chunks)
    assert list(dict.fromkeys(w for c in chunks for w in c.text.split())) == words
    assert len(chunks) <= len(words)


def test_unspaced_text_is_split_without_losing_characters_or_repeating_the_tail() -> None:
    digest = "例" * 198
    chunks = chunk_text("two words\n\n" + digest, max_tokens=16, overlap_tokens=8)
    assert all(0 < c.token_estimate <= 16 for c in chunks)
    assert "".join(c.text.replace("two words", "").strip() for c in chunks) == digest
    assert chunks[-1].text == "例" * 6


def test_long_abstract_keeps_complete_sentences_when_possible() -> None:
    sentences = [f"Observation number {i} ends here." for i in range(60)]
    text = " ".join(sentences)
    chunks = chunk_text(text, max_tokens=32, overlap_tokens=0)
    assert all(c.text.endswith(".") and c.token_estimate <= 32 for c in chunks)
    assert " ".join(c.text for c in chunks) == text
