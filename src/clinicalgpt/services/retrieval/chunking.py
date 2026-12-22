# SPDX-License-Identifier: Apache-2.0
"""Token-aware overlapping text chunker preserving sentence/line boundaries."""

from __future__ import annotations

import hashlib
import re

from clinicalgpt.schemas.documents import ChunkInfo

_WORD_RE = re.compile(r"\S+")


def estimate_tokens(text: str) -> int:
    """Estimate one token per word or four characters, whichever yields more tokens."""
    words = len(_WORD_RE.findall(text))
    chars = len(text)
    if words == 0:
        return 0
    return max(words, (chars + 3) // 4)


def _split_segments(text: str) -> list[str]:
    """Split text into paragraph/sentence segments preserving order."""
    paragraphs = [p.strip() for p in re.split(r"\n{2,}", text) if p.strip()]
    segments: list[str] = []
    for para in paragraphs:
        if estimate_tokens(para) <= 160:
            segments.append(para)
        else:
            sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", para) if s.strip()]
            segments.extend(sentences if sentences else [para])
    return segments


def chunk_text(
    text: str,
    *,
    max_tokens: int = 384,
    overlap_tokens: int = 64,
    page_number: int | None = None,
    doc_prefix: str | None = None,
) -> list[ChunkInfo]:
    """Split text into overlapping token-bounded ChunkInfo items."""
    cleaned = text.strip()
    if not cleaned:
        return []
    if max_tokens < 16:
        raise ValueError("max_tokens must be >= 16")
    overlap = max(0, min(overlap_tokens, max_tokens // 2))
    prefix = doc_prefix or hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:8]

    # Enforce both terms of estimate_tokens, including a long, unspaced OCR run.
    max_chars = max_tokens * 4
    words: list[str] = []
    boundaries: set[int] = set()
    for segment in _split_segments(cleaned):
        for word in segment.split():
            words.extend(word[i : i + max_chars] for i in range(0, len(word), max_chars))
        boundaries.add(len(words))

    chunks: list[ChunkInfo] = []
    page_tag = f"p{page_number}_" if page_number is not None else ""
    start = previous_end = 0
    while True:
        end = start
        last_boundary = start
        chars = 0
        for word in words[start : start + max_tokens]:
            needed = len(word) + int(end > start)
            if chars + needed > max_chars:
                break
            chars += needed
            end += 1
            if end in boundaries:
                last_boundary = end

        # Prefer a sentence/paragraph break, but never emit overlap as a new passage.
        if last_boundary > previous_end:
            end = last_boundary
        if end <= previous_end:
            start = previous_end
            continue

        chunk_body = " ".join(words[start:end])
        chunks.append(
            ChunkInfo(
                chunk_id=f"{prefix}_{page_tag}c{len(chunks) + 1}",
                page_number=page_number,
                text=chunk_body,
                token_estimate=estimate_tokens(chunk_body),
            )
        )
        if end == len(words):
            return chunks
        previous_end = end
        start = max(start + 1, end - overlap)
