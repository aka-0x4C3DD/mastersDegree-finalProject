// SPDX-License-Identifier: Apache-2.0
// Shared CSP-safe Markdown sanitization and URL validation for ClinicalGPT UI and static showcase.

export const FORBIDDEN_MARKDOWN_TAGS = [
    'script', 'iframe', 'style', 'object', 'embed', 'form', 'svg',
    'math', 'img', 'input', 'button', 'select', 'textarea', 'link', 'meta', 'base',
];
export const FORBIDDEN_MARKDOWN_SELECTOR = FORBIDDEN_MARKDOWN_TAGS.join(', ');

export function createMarkedParser() {
    if (!window.marked) {
        return null;
    }
    if (typeof window.marked.Marked === 'function') {
        return new window.marked.Marked({ breaks: true, gfm: true });
    }
    if (typeof window.marked.parse === 'function') {
        return window.marked;
    }
    return null;
}

function hasHttpOrRelativeScheme(trimmed) {
    if (trimmed.startsWith('//')) {
        return false;
    }
    const hasScheme = /^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(trimmed);
    return !hasScheme || /^https?:\/\//i.test(trimmed);
}

export function safeUrl(rawUrl) {
    const trimmed = typeof rawUrl === 'string' ? rawUrl.trim() : '';
    if (!trimmed || !hasHttpOrRelativeScheme(trimmed)) {
        return null;
    }
    try {
        const parsed = new URL(trimmed, window.location.origin);
        return parsed.protocol === 'https:' || parsed.protocol === 'http:' ? parsed.href : null;
    } catch {
        return null;
    }
}

function sanitizeAnchorElement(anchor) {
    const validated = safeUrl(anchor.getAttribute('href'));
    anchor.removeAttribute('target');
    anchor.removeAttribute('rel');
    if (!validated) {
        anchor.removeAttribute('href');
        return;
    }
    anchor.setAttribute('href', validated);
    anchor.setAttribute('target', '_blank');
    anchor.setAttribute('rel', 'noopener noreferrer');
}

function stripUnsafeElementAttributes(node) {
    node.removeAttribute('style');
    for (const attr of Array.from(node.attributes)) {
        if (attr.name.toLowerCase().startsWith('on')) {
            node.removeAttribute(attr.name);
        }
    }
}

export function sanitizeRenderedLinks(container) {
    container.querySelectorAll('a').forEach(sanitizeAnchorElement);
    container.querySelectorAll(FORBIDDEN_MARKDOWN_SELECTOR).forEach((node) => node.remove());
    container.querySelectorAll('*').forEach(stripUnsafeElementAttributes);
}

function canSanitizeMarkdown(parser) {
    return Boolean(
        parser &&
        typeof parser.parse === 'function' &&
        window.DOMPurify &&
        typeof window.DOMPurify.sanitize === 'function'
    );
}

export function renderSafeMarkdownWithParser(container, markdownText, activeParser) {
    const text = typeof markdownText === 'string' ? markdownText : '';
    const parser = activeParser || window.marked;
    if (!canSanitizeMarkdown(parser)) {
        container.textContent = text;
        return;
    }
    const parsedMarkup = parser.parse(text);
    const cleanFragment = window.DOMPurify.sanitize(parsedMarkup, {
        USE_PROFILES: { html: true },
        ALLOWED_URI_REGEXP: /^https?:\/\//i,
        FORBID_TAGS: FORBIDDEN_MARKDOWN_TAGS,
        FORBID_ATTR: ['style', 'srcset', 'formaction', 'xlink:href'],
        RETURN_DOM_FRAGMENT: true,
    });
    container.replaceChildren(cleanFragment);
    sanitizeRenderedLinks(container);
}
