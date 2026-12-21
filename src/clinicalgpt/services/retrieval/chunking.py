# SPDX-License-Identifier: Apache-2.0
"""Token-aware overlapping text chunker preserving sentence/line boundaries."""

from __future__ import annotations

import hashlib
import re

from clinicalgpt.schemas.documents import ChunkInfo

_WORD_RE = re.compile(r"\S+")


def estimate_tokens(text: str) -> int:
    """Fast dependency-free token estimate (~1.33 tokens per whitespace word)."""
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

    segments = _split_segments(cleaned)
    chunks: list[ChunkInfo] = []
    current_words: list[str] = []

    def _flush(word_slice: list[str]) -> None:
        chunk_body = " ".join(word_slice).strip()
        if not chunk_body:
            return
        idx = len(chunks) + 1
        page_tag = f"p{page_number}_" if page_number is not None else ""
        chunks.append(
            ChunkInfo(
                chunk_id=f"{prefix}_{page_tag}c{idx}",
                page_number=page_number,
                text=chunk_body,
                token_estimate=estimate_tokens(chunk_body),
            )
        )

    for seg in segments:
        seg_words = seg.split()
        # Handle single segment longer than max_tokens directly by sliding word window
        if len(seg_words) > max_tokens:
            if current_words:
                _flush(current_words)
                current_words = []
            step = max(1, max_tokens - overlap)
            for start in range(0, len(seg_words), step):
                window = seg_words[start : start + max_tokens]
                _flush(window)
                if start + max_tokens >= len(seg_words):
                    break
            continue

        if current_words and len(current_words) + len(seg_words) > max_tokens:
            _flush(current_words)
            current_words = current_words[-overlap:] if overlap > 0 else []
        current_words.extend(seg_words)

    if current_words:
        _flush(current_words)
    return chunks
