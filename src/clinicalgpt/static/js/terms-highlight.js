// SPDX-License-Identifier: Apache-2.0
// ClinicalGPT biomedical term extraction and pure substring DOM highlighting.

import {
    MAX_DOC_CONTEXT_CHARS,
    MAX_HIGHLIGHT_TERMS,
    SKIP_HIGHLIGHT_TAGS,
    apiFetch,
} from './dom-safety.js';

function isAsciiRange(code, min, max) {
    return code >= min && code <= max;
}

function isWordChar(ch) {
    if (!ch) {
        return false;
    }
    const code = ch.charCodeAt(0);
    return (
        isAsciiRange(code, 97, 122) ||
        isAsciiRange(code, 65, 90) ||
        isAsciiRange(code, 48, 57) ||
        code === 95
    );
}

function hasWordBoundaries(lowerText, matchStart, matchLength) {
    const firstChar = lowerText.charAt(matchStart);
    const prevChar = matchStart > 0 ? lowerText.charAt(matchStart - 1) : '';
    if (isWordChar(prevChar) === isWordChar(firstChar)) {
        return false;
    }
    const endPos = matchStart + matchLength;
    const lastChar = lowerText.charAt(endPos - 1);
    const nextChar = endPos < lowerText.length ? lowerText.charAt(endPos) : '';
    return isWordChar(lastChar) !== isWordChar(nextChar);
}

function findTermOccurrence(lowerText, termLower, startPos) {
    let pos = lowerText.indexOf(termLower, startPos);
    while (pos !== -1) {
        if (hasWordBoundaries(lowerText, pos, termLower.length)) {
            return pos;
        }
        pos = lowerText.indexOf(termLower, pos + 1);
    }
    return -1;
}

function findEarliestTermMatch(lowerText, orderedTerms, startPos) {
    let best = null;
    for (const term of orderedTerms) {
        const pos = findTermOccurrence(lowerText, term.lowerText, startPos);
        if (pos !== -1 && (!best || pos < best.index)) {
            best = { index: pos, length: term.lowerText.length };
        }
    }
    return best;
}

function termClassForLabel(label) {
    const lower = String(label || '').toLowerCase();
    if (lower.includes('drug') || lower.includes('pharma') || lower.includes('med')) {
        return 'medical-term term-drug';
    }
    if (lower.includes('symptom') || lower.includes('sign')) {
        return 'medical-term term-symptom';
    }
    return 'medical-term';
}

function extractEntityEntry(entity, minLength, maxLength) {
    if (!entity || typeof entity.text !== 'string') {
        return null;
    }
    const clean = entity.text.trim();
    if (clean.length < minLength || clean.length > maxLength) {
        return null;
    }
    return {
        text: clean,
        lowerText: clean.toLowerCase(),
        displayText: entity.text,
        label: entity.label ? String(entity.label) : '',
    };
}

export function collectUniqueEntities(entities, minLength, maxLength, maxCount) {
    const unique = new Map();
    for (const entity of entities) {
        const entry = extractEntityEntry(entity, minLength, maxLength);
        if (!entry) {
            continue;
        }
        if (!unique.has(entry.lowerText)) {
            unique.set(entry.lowerText, entry);
        }
        if (unique.size >= maxCount) {
            break;
        }
    }
    return unique;
}

function normalizeHighlightEntities(entities) {
    // Deduplicate, sanitize length, and collect up to MAX_HIGHLIGHT_TERMS.
    return collectUniqueEntities(entities, 2, 80, MAX_HIGHLIGHT_TERMS);
}

function hasSkippedHighlightAncestor(node, container) {
    let parent = node.parentNode;
    while (parent && parent !== container) {
        if (parent.nodeType === Node.ELEMENT_NODE && SKIP_HIGHLIGHT_TAGS.has(parent.tagName)) {
            return true;
        }
        parent = parent.parentNode;
    }
    return false;
}

function collectEligibleTextNodes(container) {
    const walker = document.createTreeWalker(container, NodeFilter.SHOW_TEXT, {
        acceptNode(node) {
            if (!node.nodeValue || !node.nodeValue.trim()) {
                return NodeFilter.FILTER_REJECT;
            }
            return hasSkippedHighlightAncestor(node, container)
                ? NodeFilter.FILTER_REJECT
                : NodeFilter.FILTER_ACCEPT;
        },
    });

    const textNodes = [];
    let current = walker.nextNode();
    while (current) {
        textNodes.push(current);
        current = walker.nextNode();
    }
    return textNodes;
}

function createHighlightMark(matchedText, termMap) {
    const info = termMap.get(matchedText.toLowerCase());
    const label = info && info.label ? info.label : 'medical';
    const mark = document.createElement('mark');
    mark.className = termClassForLabel(label);
    mark.textContent = matchedText;
    mark.title = label;
    return mark;
}

function replaceTextNodeWithHighlights(textNode, orderedTerms, termMap) {
    const raw = textNode.nodeValue;
    const parent = textNode.parentNode;
    if (!raw || !parent) {
        return;
    }
    const lowerText = raw.toLowerCase();
    let match = findEarliestTermMatch(lowerText, orderedTerms, 0);
    if (!match) {
        return;
    }

    const fragment = document.createDocumentFragment();
    let lastIndex = 0;
    while (match) {
        if (match.index > lastIndex) {
            fragment.appendChild(document.createTextNode(raw.slice(lastIndex, match.index)));
        }
        const matchedText = raw.slice(match.index, match.index + match.length);
        fragment.appendChild(createHighlightMark(matchedText, termMap));
        lastIndex = match.index + match.length;
        match = findEarliestTermMatch(lowerText, orderedTerms, lastIndex);
    }
    if (lastIndex < raw.length) {
        fragment.appendChild(document.createTextNode(raw.slice(lastIndex)));
    }
    parent.replaceChild(fragment, textNode);
}

export function highlightTermsWithTreeWalker(container, entities) {
    if (!container || !Array.isArray(entities) || entities.length === 0) {
        return;
    }
    const termMap = normalizeHighlightEntities(entities);
    if (termMap.size === 0) {
        return;
    }
    // Sort longest-first so longer phrases match before shorter substrings.
    const orderedTerms = Array.from(termMap.values()).sort((a, b) => b.text.length - a.text.length);
    for (const textNode of collectEligibleTextNodes(container)) {
        replaceTextNodeWithHighlights(textNode, orderedTerms, termMap);
    }
}

async function requestMedicalTerms(rawText, onUnauthorized) {
    const resp = await apiFetch('/terms', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
            text: rawText.slice(0, MAX_DOC_CONTEXT_CHARS),
            include_llm_fallback: false,
        }),
    });
    if (resp.status === 401 && typeof onUnauthorized === 'function') {
        onUnauthorized();
        return [];
    }
    if (!resp.ok) {
        return [];
    }
    const data = await resp.json();
    return Array.isArray(data.entities) ? data.entities : [];
}

export async function fetchAndHighlightTerms(container, rawText, onUnauthorized) {
    if (!rawText || !rawText.trim() || !container) {
        return [];
    }
    try {
        const entities = await requestMedicalTerms(rawText, onUnauthorized);
        highlightTermsWithTreeWalker(container, entities);
        return entities;
    } catch {
        return [];
    }
}
