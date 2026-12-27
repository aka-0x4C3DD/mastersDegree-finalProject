// SPDX-License-Identifier: Apache-2.0
// ClinicalGPT DOM safety, shared ephemeral state, markdown sanitization, and API fetch helpers.

export const API_BASE = '/api/v1';
export const CSRF_HEADER = 'X-CSRF-Token';
export const MAX_HISTORY_SENT = 40;
export const MAX_DOC_CONTEXT_CHARS = 20000;
export const MAX_HIGHLIGHT_TERMS = 100;
export const MAX_TEXTAREA_ROWS = 8;
export const ALLOWED_EXTENSIONS = new Set(['.pdf', '.png', '.jpg', '.jpeg', '.txt', '.csv', '.json']);
export const DEFAULT_DISCLAIMER =
    'Educational and research information only — not medical advice, diagnosis, or treatment. ' +
    'Always consult a qualified healthcare professional. In an emergency, call local emergency services immediately.';
export const SAMPLE_QUERIES = [
    'What are the symptoms of type 2 diabetes?',
    'How is hypertension diagnosed according to current guidelines?',
    'What are common side effects and monitoring needs for metformin?',
    'Can you explain the key differences between Type 1 and Type 2 diabetes?',
];
export const SKIP_HIGHLIGHT_TAGS = new Set(['MARK', 'CODE', 'PRE', 'A', 'SCRIPT', 'STYLE', 'TEXTAREA', 'INPUT']);
export const ALLOWED_HISTORY_ROLES = new Set(['user', 'assistant', 'system']);

const MUTATION_METHODS = new Set(['POST', 'PUT', 'PATCH', 'DELETE']);
const FORBIDDEN_MARKDOWN_TAGS = [
    'script', 'iframe', 'style', 'object', 'embed', 'form', 'svg',
    'math', 'img', 'input', 'button', 'select', 'textarea', 'link', 'meta', 'base',
];
const FORBIDDEN_MARKDOWN_SELECTOR = FORBIDDEN_MARKDOWN_TAGS.join(', ');

export function generateId() {
    if (window.crypto && typeof window.crypto.randomUUID === 'function') {
        return window.crypto.randomUUID();
    }
    const bytes = new Uint8Array(16);
    window.crypto.getRandomValues(bytes);
    bytes[6] = (bytes[6] & 0x0f) | 0x40;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, '0'));
    return [hex.slice(0, 4).join(''), hex.slice(4, 6).join(''), hex.slice(6, 8).join(''), hex.slice(8, 10).join(''), hex.slice(10, 16).join('')].join('-');
}

// Strictly ephemeral in-memory state (wiped on logout or 401).
let markedParser = null;
export const state = {
    auth: {
        authenticated: false,
        auth_mode: 'local_loopback',
        user_id: null,
        display_name: null,
        roles: [],
        persistence_available: false,
        persistence_opt_in: false,
        csrf_token: null,
    },
    capabilities: null,
    currentConversationId: generateId(),
    currentConversationPersisted: false,
    messages: [],
    conversations: [],
    documentContext: null,
    documentIsOcr: false,
    documentFileName: null,
    activeAbortController: null,
    textareaResizeBound: false,
};

// Cached DOM references populated during boot.
export const els = {};

function cacheLayoutElements() {
    els.sidebar = document.querySelector('.sidebar');
    els.toggleSidebarBtn = document.getElementById('toggle-sidebar-btn');
    els.closeSidebarBtn = document.getElementById('close-sidebar-btn');
    els.newChatBtn = document.getElementById('new-chat-btn');
    els.clearChatBtn = document.getElementById('clear-chat-btn');
    els.exportChatBtn = document.getElementById('export-chat-btn');
    els.clearHistoryBtn = document.getElementById('clear-history-btn');
    els.ephemeralNotice = document.getElementById('ephemeral-notice');
    els.persistencePanel = document.getElementById('persistence-panel');
    els.saveHistoryToggle = document.getElementById('save-history-toggle');
    els.historyList = document.getElementById('history-list');
    els.noHistoryMessage = document.getElementById('no-history-message');
    els.serverStatus = document.getElementById('server-status');
    els.runtimeInfo = document.getElementById('runtime-info');
    els.appVersion = document.getElementById('app-version');
    els.statusMessage = document.getElementById('status-message');
}

function cacheControlElements() {
    els.authModeBadge = document.getElementById('auth-mode-badge');
    els.signInLink = document.getElementById('sign-in-link');
    els.userBadge = document.getElementById('user-badge');
    els.userDisplayName = document.getElementById('user-display-name');
    els.userRoles = document.getElementById('user-roles');
    els.signOutBtn = document.getElementById('sign-out-btn');
    els.persistentDisclaimerText = document.getElementById('persistent-disclaimer-text');
    els.remoteModeBanner = document.getElementById('remote-mode-banner');
    els.emergencyBanner = document.getElementById('emergency-banner');
    els.emergencyBannerText = document.getElementById('emergency-banner-text');
    els.dismissEmergencyBtn = document.getElementById('dismiss-emergency-btn');
    els.sessionNoticeBanner = document.getElementById('session-notice-banner');
    els.sessionNoticeText = document.getElementById('session-notice-text');
    els.dismissSessionNoticeBtn = document.getElementById('dismiss-session-notice-btn');
    els.optionsDropdown = document.getElementById('options-dropdown');
    els.optionsDropdownBtn = document.getElementById('optionsDropdown');
    els.optionsMenu = document.getElementById('options-menu');
}

export function cacheElements() {
    cacheLayoutElements();
    cacheControlElements();
    els.chatMessages = document.getElementById('chat-messages');
    els.uploadFileBtn = document.getElementById('upload-file-btn');
    els.attachFileBtn = document.getElementById('attach-file-btn');
    els.uploadRoleNote = document.getElementById('upload-role-note');
    els.fileUploadModal = document.getElementById('fileUploadModal');
    els.fileUploadInput = document.getElementById('file-upload');
    els.uploadFileSubmit = document.getElementById('upload-file-submit');
    els.uploadModalError = document.getElementById('upload-modal-error');
    els.docContextBar = document.getElementById('doc-context-bar');
    els.docContextLabel = document.getElementById('doc-context-label');
    els.docContextOcrBadge = document.getElementById('doc-context-ocr-badge');
    els.detachDocBtn = document.getElementById('detach-doc-btn');
    els.webSearchCheck = document.getElementById('web-search-check');
    els.userInput = document.getElementById('user-input');
    els.sendMessageBtn = document.getElementById('send-message-btn');
    els.stopStreamBtn = document.getElementById('stop-stream-btn');
}

function readCookie(name) {
    const prefix = name + '=';
    const parts = document.cookie ? document.cookie.split(';') : [];
    for (const raw of parts) {
        const part = raw.trim();
        if (part.startsWith(prefix)) {
            return decodeURIComponent(part.slice(prefix.length));
        }
    }
    return null;
}

function getCsrfToken() {
    if (state.auth && state.auth.csrf_token) {
        return state.auth.csrf_token;
    }
    return readCookie('__Host-clinicalgpt_csrf') || readCookie('clinicalgpt_csrf') || '';
}

function buildHeaders(extra, includeCsrf) {
    const headers = new Headers(extra || {});
    if (includeCsrf) {
        const csrfToken = getCsrfToken();
        if (csrfToken) {
            headers.set(CSRF_HEADER, csrfToken);
        }
    }
    return headers;
}

function resolveApiUrl(path) {
    if (typeof path !== 'string' || !path.startsWith('/') || path.startsWith('//')) {
        throw new Error('Invalid API request path.');
    }
    return new URL(API_BASE + path, window.location.origin);
}

export async function apiFetch(path, options) {
    const targetUrl = resolveApiUrl(path);
    const allowedOrigins = new Set([window.location.origin]);
    if (allowedOrigins.has(targetUrl.origin)) {
        const opts = Object.assign({ credentials: 'same-origin' }, options || {});
        const method = String(opts.method || 'GET').toUpperCase();
        opts.headers = buildHeaders(opts.headers, MUTATION_METHODS.has(method));
        return fetch(targetUrl.href, opts);
    }
    throw new Error('Cross-origin API request blocked.');
}

export function errorText(err, fallback) {
    return err && err.message ? String(err.message) : fallback;
}

export async function readErrorMessage(response) {
    try {
        const payload = await response.json();
        if (payload && typeof payload.message === 'string') {
            return payload.message;
        }
        if (payload && typeof payload.detail === 'string') {
            return payload.detail;
        }
    } catch {
        // Fall through to generic status text
    }
    return 'Request failed (HTTP ' + response.status + ')';
}

export async function fetchAuthorized(path, options, onUnauthorized) {
    const resp = await apiFetch(path, options);
    if (resp.status === 401) {
        if (typeof onUnauthorized === 'function') {
            onUnauthorized();
        }
        return null;
    }
    return resp;
}

export async function requireOk(response) {
    if (!response.ok) {
        throw new Error(await readErrorMessage(response));
    }
    return response;
}

export function canPersist() {
    return Boolean(state.auth.authenticated && state.auth.persistence_available);
}

export function canUpload() {
    if (state.auth.auth_mode !== 'oidc') {
        return true;
    }
    return Boolean(
        state.auth.authenticated && (state.auth.roles.includes('uploader') || state.auth.roles.includes('admin'))
    );
}

export function shouldPersistCurrentTurn() {
    return Boolean(canPersist() && els.saveHistoryToggle.checked);
}

export function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) {
        node.className = className;
    }
    if (text !== undefined && text !== null) {
        node.textContent = String(text);
    }
    return node;
}

export function createIcon(classes) {
    const icon = el('i', classes);
    icon.setAttribute('aria-hidden', 'true');
    return icon;
}

export function setStatus(message, isError) {
    els.statusMessage.textContent = message;
    els.statusMessage.classList.toggle('is-error', Boolean(isError));
}

export function showSessionNotice(message) {
    els.sessionNoticeText.textContent = message;
    els.sessionNoticeBanner.classList.remove('d-none');
}

export function hideSessionNotice() {
    els.sessionNoticeBanner.classList.add('d-none');
    els.sessionNoticeText.textContent = '';
}

export function showEmergencyBanner(guidance) {
    els.emergencyBannerText.textContent =
        guidance || 'Potential medical emergency detected. Call local emergency services immediately.';
    els.emergencyBanner.classList.remove('d-none');
}

export function hideEmergencyBanner() {
    els.emergencyBanner.classList.add('d-none');
    els.emergencyBannerText.textContent = '';
}

export function scrollToBottom() {
    els.chatMessages.scrollTop = els.chatMessages.scrollHeight;
}

export function resizeTextarea(textarea) {
    if (!textarea) {
        return;
    }
    const value = textarea.value || '';
    const rows = Math.max(1, value.split('\n').length, Math.ceil(value.length / 72));
    textarea.rows = Math.min(MAX_TEXTAREA_ROWS, rows);
}

export function setupAutoResizeTextarea(textarea) {
    if (!textarea || state.textareaResizeBound) {
        return;
    }
    textarea.addEventListener('input', () => resizeTextarea(textarea));
    state.textareaResizeBound = true;
}

export function setOptionsMenuOpen(isOpen) {
    if (!els.optionsMenu || !els.optionsDropdownBtn) {
        return;
    }
    els.optionsMenu.classList.toggle('show', Boolean(isOpen));
    els.optionsDropdownBtn.setAttribute('aria-expanded', isOpen ? 'true' : 'false');
}

export function updateDocContextBar() {
    const hasDoc = Boolean(state.documentContext);
    els.docContextBar.classList.toggle('d-none', !hasDoc);
    els.docContextLabel.textContent = hasDoc ? 'Document attached: ' + (state.documentFileName || 'uploaded file') : '';
    els.docContextOcrBadge.classList.toggle('d-none', !(hasDoc && state.documentIsOcr));
}

export function hideFileUploadModal() {
    if (window.bootstrap && window.bootstrap.Modal) {
        const modal = window.bootstrap.Modal.getInstance(els.fileUploadModal);
        if (modal) {
            modal.hide();
        }
    }
}

export function resetAuthAndDocumentState() {
    state.messages = [];
    state.conversations = [];
    state.currentConversationId = generateId();
    state.currentConversationPersisted = false;
    state.documentContext = null;
    state.documentIsOcr = false;
    state.documentFileName = null;
    state.capabilities = null;
    state.auth = {
        authenticated: false,
        auth_mode: state.auth.auth_mode || 'oidc',
        user_id: null,
        display_name: null,
        roles: [],
        persistence_available: false,
        persistence_opt_in: false,
        csrf_token: null,
    };
}

function resetInputValue(inputEl) {
    if (inputEl) {
        inputEl.value = '';
    }
}

export function clearFormAndBadgeElements() {
    if (els.saveHistoryToggle) {
        els.saveHistoryToggle.checked = false;
    }
    resetInputValue(els.userInput);
    resizeTextarea(els.userInput);
    resetInputValue(els.fileUploadInput);
    if (els.uploadModalError) {
        els.uploadModalError.textContent = '';
        els.uploadModalError.classList.add('d-none');
    }
    if (els.userDisplayName) {
        els.userDisplayName.textContent = '';
    }
    if (els.userRoles) {
        els.userRoles.replaceChildren();
    }
    if (els.sidebar) {
        els.sidebar.classList.remove('show');
    }
}

function formatTranscriptRole(role) {
    if (role === 'user') {
        return 'You';
    }
    return role === 'assistant' ? 'ClinicalGPT' : 'System';
}

export function exportTranscript() {
    if (state.messages.length === 0) {
        showSessionNotice('No messages to export.');
        return;
    }
    const lines = [
        'ClinicalGPT Chat Transcript',
        'Disclaimer: ' + (els.persistentDisclaimerText.textContent || DEFAULT_DISCLAIMER),
        '===========================',
        '',
    ];
    state.messages.forEach((msg) => {
        lines.push('[' + (msg.created_at || '') + '] ' + formatTranscriptRole(msg.role) + ':', msg.content, '');
    });
    const url = URL.createObjectURL(new Blob([lines.join('\n')], { type: 'text/plain;charset=utf-8' }));
    const anchor = document.createElement('a');
    anchor.href = url;
    anchor.download = 'clinicalgpt-transcript.txt';
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    URL.revokeObjectURL(url);
}

export function configureMarked() {
    if (!window.marked) {
        markedParser = null;
        return;
    }
    if (typeof window.marked.Marked === 'function') {
        markedParser = new window.marked.Marked({ breaks: true, gfm: true });
    } else if (typeof window.marked.parse === 'function') {
        markedParser = window.marked;
    }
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

export function sanitizeRenderedLinks(container) {
    container.querySelectorAll('a').forEach((anchor) => {
        const validated = safeUrl(anchor.getAttribute('href'));
        anchor.removeAttribute('target');
        anchor.removeAttribute('rel');
        if (!validated) {
            anchor.removeAttribute('href');
        } else {
            anchor.setAttribute('href', validated);
            anchor.setAttribute('target', '_blank');
            anchor.setAttribute('rel', 'noopener noreferrer');
        }
    });
    container.querySelectorAll(FORBIDDEN_MARKDOWN_SELECTOR).forEach((node) => node.remove());
    container.querySelectorAll('*').forEach((node) => {
        node.removeAttribute('style');
        for (const attr of Array.from(node.attributes)) {
            if (attr.name.toLowerCase().startsWith('on')) {
                node.removeAttribute(attr.name);
            }
        }
    });
}

function canSanitizeMarkdown(parser) {
    return Boolean(parser && typeof parser.parse === 'function' && window.DOMPurify && typeof window.DOMPurify.sanitize === 'function');
}

export function renderSafeMarkdown(container, markdownText) {
    const text = typeof markdownText === 'string' ? markdownText : '';
    const parser = markedParser || window.marked;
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
