# SPDX-License-Identifier: Apache-2.0
"""Clinical safety guardrails: disclaimer, emergency red-flag filter, citation grounding."""

from __future__ import annotations

import re
from collections.abc import Iterable

from clinicalgpt.schemas.common import SafetyBanner

DEFAULT_CLINICAL_DISCLAIMER = (
    "Educational and research information only — not medical advice or diagnosis. "
    "Consult a qualified healthcare professional."
)

EMERGENCY_GUIDANCE = (
    "Potential medical emergency detected. Do not wait for AI output: call your local "
    "emergency services (e.g., 911 / 999 / 112) or go to the nearest emergency department "
    "immediately. If experiencing a mental health crisis, contact a local crisis helpline."
)

OCR_VERIFICATION_NOTICE = (
    "Verify all OCR-extracted numbers, decimal points, units, and medication dosages "
    "against the original document or image before making any decisions."
)

REMOTE_MODE_WARNING = (
    "Remote inference mode sends queries to external third-party providers. "
    "Do NOT submit real patient PHI unless covered by an approved BAA/DPA with Zero Data Retention."
)

_RED_FLAG_PATTERNS: dict[str, tuple[re.Pattern[str], ...]] = {
    "chest_pain_cardiac": (
        re.compile(r"\b(?:severe|crushing|tight(?:ness)?)\s+chest\s+pain\b", re.IGNORECASE),
        re.compile(r"\bchest\s+pain\b.{0,40}\b(?:left\s+arm|jaw|sweat|breath)\b", re.IGNORECASE),
        re.compile(r"\bheart\s+attack\b", re.IGNORECASE),
    ),
    "stroke_signs": (
        re.compile(r"\b(?:facial|face)\s+droop(?:ing)?\b", re.IGNORECASE),
        re.compile(r"\bslurred\s+speech\b", re.IGNORECASE),
        re.compile(r"\bsudden\s+(?:numbness|weakness|confusion|vision\s+loss)\b", re.IGNORECASE),
        re.compile(r"\bstroke\s+symptoms\b", re.IGNORECASE),
    ),
    "acute_dyspnea": (
        re.compile(r"\bcan(?:'t|not)\s+breathe\b", re.IGNORECASE),
        re.compile(r"\bsevere\s+shortness\s+of\s+breath\b", re.IGNORECASE),
        re.compile(r"\bgasping\s+for\s+air\b", re.IGNORECASE),
        re.compile(r"\bturning\s+blue\b", re.IGNORECASE),
    ),
    "anaphylaxis": (
        re.compile(r"\banaphylax(?:is|tic)\b", re.IGNORECASE),
        re.compile(r"\b(?:throat|tongue|lips?)\s+swelling\b", re.IGNORECASE),
    ),
    "severe_bleeding": (
        re.compile(r"\buncontrolled\s+bleeding\b", re.IGNORECASE),
        re.compile(r"\bsevere\s+bleeding\b", re.IGNORECASE),
        re.compile(r"\bcoughing\s+up\s+blood\b", re.IGNORECASE),
    ),
    "suicidal_ideation": (
        re.compile(r"\bsuicid(?:e|al)\b", re.IGNORECASE),
        re.compile(r"\b(?:kill|harm|hurt)\s+myself\b", re.IGNORECASE),
        re.compile(r"\bwant\s+to\s+die\b", re.IGNORECASE),
    ),
}

_CITATION_REF_RE = re.compile(
    r"\[(?:REF[:\s]+)?(PMID[:\s]*\d{1,12}|[A-Za-z0-9._:/-]{1,128})\]", re.IGNORECASE
)
_PMID_REF_RE = re.compile(r"PMID[:\s]*(\d{1,12})", re.IGNORECASE)

_PHI_MARKER_PATTERNS: dict[str, re.Pattern[str]] = {
    "ssn": re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
    "mrn": re.compile(
        r"\b(?:mrn|medical\s+record\s*(?:number|no|#)|patient\s+id)\s*"
        r"(?:[:=#]\s*[A-Za-z0-9-]{4,}|(?=[A-Za-z0-9-]*\d)[A-Za-z0-9-]{4,})",
        re.IGNORECASE,
    ),
    "dob": re.compile(r"\b(?:dob|date\s+of\s+birth)\s*[:=]\s*\d", re.IGNORECASE),
    "email": re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
    "phone": re.compile(
        r"\b(?:phone|tel(?:ephone)?|mobile|cell)"
        r"(?:\s*[:=#]\s*|\s+)(?:\+?\d|\(\d)[\d .()-]{5,24}\d\b",
        re.IGNORECASE,
    ),
}


def detect_obvious_phi_markers(text: str) -> list[str]:
    """Detect direct personal identifier markers (SSN, MRN, DOB, email, phone) in text."""
    return [name for name, pattern in _PHI_MARKER_PATTERNS.items() if pattern.search(text)]


def detect_emergency_red_flags(text: str) -> list[str]:
    """Deterministically detect emergency red-flag symptom categories in user text."""
    matched: list[str] = []
    for category, patterns in _RED_FLAG_PATTERNS.items():
        if any(pattern.search(text) for pattern in patterns):
            matched.append(category)
    return matched


def _citation_id(value: str) -> str:
    """Treat numeric and PMID-prefixed references as aliases, preserving other namespaces."""
    pmid = _PMID_REF_RE.fullmatch(value)
    return pmid.group(1) if pmid else value


def _build_allowed_citation_map(allowed_ids: Iterable[str]) -> dict[str, str]:
    """Index allowed citation identifiers by normalized lowercase alias."""
    return {_citation_id(cid.strip()).lower(): cid.strip() for cid in allowed_ids if cid.strip()}


def _is_trackable_citation_id(raw_id: str) -> bool:
    """Return True when raw_id uses a numeric or medical-namespace citation format."""
    return raw_id.isdigit() or raw_id.upper().startswith(("PMID", "PMC", "DOI"))


def verify_cited_ids(
    answer_text: str,
    allowed_ids: Iterable[str],
) -> tuple[list[str], list[str]]:
    """Compare bracketed citation references in answer_text against retrieved IDs.

    Returns (verified_ids, unverified_ids).
    """
    allowed = _build_allowed_citation_map(allowed_ids)
    verified: list[str] = []
    unverified: list[str] = []
    seen: set[str] = set()

    for match in _CITATION_REF_RE.finditer(answer_text):
        raw_id = _citation_id(match.group(1))
        key = raw_id.lower()
        if key in seen or key in {"educational", "note", "warning"}:
            continue
        seen.add(key)
        if key in allowed:
            verified.append(allowed[key])
        elif _is_trackable_citation_id(raw_id):
            unverified.append(raw_id)

    return verified, unverified


def build_safety_banner(
    query_text: str = "",
    *,
    ocr_used: bool = False,
    is_remote_mode: bool = False,
) -> SafetyBanner:
    """Build persistent safety banner payload for API responses."""
    red_flags = detect_emergency_red_flags(query_text) if query_text else []
    is_emergency = bool(red_flags)
    return SafetyBanner(
        disclaimer=DEFAULT_CLINICAL_DISCLAIMER,
        is_emergency_red_flag=is_emergency,
        red_flag_categories=red_flags,
        emergency_guidance=EMERGENCY_GUIDANCE if is_emergency else None,
        requires_ocr_verification=ocr_used,
        ocr_verification_notice=OCR_VERIFICATION_NOTICE if ocr_used else None,
        remote_mode_warning=REMOTE_MODE_WARNING if is_remote_mode else None,
    )
