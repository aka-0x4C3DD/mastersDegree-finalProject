// SPDX-License-Identifier: Apache-2.0
// ClinicalGPT Medical Assistant - Hardened Privacy-First Client

(function () {
    'use strict';

    const API_BASE = '/api/v1';
    const CSRF_HEADER = 'X-CSRF-Token';
    const MAX_HISTORY_SENT = 40;
    const MAX_DOC_CONTEXT_CHARS = 20000;
    const MAX_HIGHLIGHT_TERMS = 100;
    const MAX_TEXTAREA_ROWS = 8;

    const ALLOWED_EXTENSIONS = new Set(['.pdf', '.png', '.jpg', '.jpeg', '.txt', '.csv', '.json']);
    const DEFAULT_DISCLAIMER =
        'Educational and research information only — not medical advice, diagnosis, or treatment. ' +
        'Always consult a qualified healthcare professional. In an emergency, call local emergency services immediately.';

    const SAMPLE_QUERIES = [
        'What are the symptoms of type 2 diabetes?',
        'How is hypertension diagnosed according to current guidelines?',
        'What are common side effects and monitoring needs for metformin?',
        'Can you explain the key differences between Type 1 and Type 2 diabetes?',
    ];

    const SKIP_HIGHLIGHT_TAGS = new Set(['MARK', 'CODE', 'PRE', 'A', 'SCRIPT', 'STYLE', 'TEXTAREA', 'INPUT']);

    // Strictly ephemeral in-memory state (wiped on logout or 401).
    let markedParser = null;
    const state = {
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

    // DOM references
    const els = {};

    function cacheElements() {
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

    function generateId() {
        if (window.crypto && typeof window.crypto.randomUUID === 'function') {
            return window.crypto.randomUUID();
        }
        const bytes = new Uint8Array(16);
        window.crypto.getRandomValues(bytes);
        bytes[6] = (bytes[6] & 0x0f) | 0x40;
        bytes[8] = (bytes[8] & 0x3f) | 0x80;
        const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, '0'));
        return (
            hex.slice(0, 4).join('') + '-' +
            hex.slice(4, 6).join('') + '-' +
            hex.slice(6, 8).join('') + '-' +
            hex.slice(8, 10).join('') + '-' +
            hex.slice(10, 16).join('')
        );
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
            const token = getCsrfToken();
            if (token) {
                headers.set(CSRF_HEADER, token);
            }
        }
        return headers;
    }

    async function apiFetch(path, options) {
        const opts = Object.assign({ credentials: 'same-origin' }, options || {});
        const method = String(opts.method || 'GET').toUpperCase();
        const isMutation = method === 'POST' || method === 'PUT' || method === 'PATCH' || method === 'DELETE';
        opts.headers = buildHeaders(opts.headers, isMutation);
        return fetch(API_BASE + path, opts);
    }

    function createIcon(classes) {
        const icon = document.createElement('i');
        icon.className = classes;
        icon.setAttribute('aria-hidden', 'true');
        return icon;
    }

    function setStatus(message, isError) {
        els.statusMessage.textContent = message;
        els.statusMessage.classList.toggle('is-error', Boolean(isError));
    }

    function showSessionNotice(message) {
        els.sessionNoticeText.textContent = message;
        els.sessionNoticeBanner.classList.remove('d-none');
    }

    function hideSessionNotice() {
        els.sessionNoticeBanner.classList.add('d-none');
        els.sessionNoticeText.textContent = '';
    }

    function showEmergencyBanner(guidance) {
        els.emergencyBannerText.textContent = guidance || 'Potential medical emergency detected. Call local emergency services immediately.';
        els.emergencyBanner.classList.remove('d-none');
    }

    function hideEmergencyBanner() {
        els.emergencyBanner.classList.add('d-none');
        els.emergencyBannerText.textContent = '';
    }

    function canPersist() {
        return Boolean(state.auth.authenticated && state.auth.persistence_available);
    }

    function canUpload() {
        if (state.auth.auth_mode !== 'oidc') {
            return true;
        }
        if (!state.auth.authenticated) {
            return false;
        }
        return state.auth.roles.includes('uploader') || state.auth.roles.includes('admin');
    }

    function shouldPersistCurrentTurn() {
        return Boolean(canPersist() && els.saveHistoryToggle.checked);
    }

    function wipeInMemoryState(noticeMessage) {
        abortActiveStream();
        state.messages = [];
        state.conversations = [];
        state.currentConversationId = generateId();
        state.currentConversationPersisted = false;
        state.documentContext = null;
        state.documentIsOcr = false;
        state.documentFileName = null;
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
        if (els.saveHistoryToggle) {
            els.saveHistoryToggle.checked = false;
        }
        if (els.userInput) {
            els.userInput.value = '';
            resizeTextarea(els.userInput);
        }
        if (els.fileUploadInput) {
            els.fileUploadInput.value = '';
        }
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
        setOptionsMenuOpen(false);
        hideFileUploadModal();
        state.capabilities = null;
        updateDocContextBar();
        hideEmergencyBanner();
        renderWelcomeMessage();
        renderHistoryList();
        applyAuthAndRoleUI();
        if (noticeMessage) {
            showSessionNotice(noticeMessage);
        }
    }

    function handleUnauthorized(reason) {
        state.auth.auth_mode = state.auth.auth_mode === 'local_loopback' ? 'oidc' : state.auth.auth_mode;
        wipeInMemoryState(reason || 'Your session has expired. In-memory messages were cleared — please sign in again.');
        setStatus('Session expired', true);
    }

    function applyAuthAndRoleUI() {
        const isOidc = state.auth.auth_mode === 'oidc';
        const isAuth = Boolean(state.auth.authenticated);

        els.authModeBadge.textContent = isOidc ? 'OIDC' : 'Local';
        els.signInLink.classList.toggle('d-none', !(isOidc && !isAuth));
        els.userBadge.classList.toggle('d-none', !(isOidc && isAuth));
        els.userBadge.classList.toggle('d-flex', isOidc && isAuth);

        if (isOidc && isAuth) {
            els.userDisplayName.textContent = state.auth.display_name || state.auth.user_id || 'Signed-in User';
            els.userRoles.replaceChildren();
            state.auth.roles.forEach((role) => {
                const badge = document.createElement('span');
                badge.className = 'badge text-bg-secondary role-badge';
                badge.textContent = String(role);
                els.userRoles.appendChild(badge);
            });
        }

        // Persistence opt-in toggle and sidebar history list
        const showPersistence = canPersist();
        els.persistencePanel.classList.toggle('d-none', !showPersistence);
        els.ephemeralNotice.classList.toggle('d-none', showPersistence);
        if (!showPersistence) {
            els.saveHistoryToggle.checked = false;
        }

        // Upload RBAC gating
        const uploadAllowed = canUpload();
        els.uploadFileBtn.disabled = !uploadAllowed;
        els.uploadFileBtn.classList.toggle('disabled', !uploadAllowed);
        els.attachFileBtn.disabled = !uploadAllowed;
        els.attachFileBtn.title = uploadAllowed
            ? 'Upload file for analysis'
            : 'Requires uploader or admin role';
        els.uploadRoleNote.classList.toggle('d-none', uploadAllowed || !isOidc);
    }

    function configureMarked() {
        if (!window.marked) {
            markedParser = null;
            return;
        }
        if (typeof window.marked.Marked === 'function') {
            markedParser = new window.marked.Marked({
                breaks: true,
                gfm: true,
            });
        } else if (typeof window.marked.parse === 'function') {
            markedParser = window.marked;
        }
    }

    function safeUrl(rawUrl) {
        if (typeof rawUrl !== 'string') {
            return null;
        }
        const trimmed = rawUrl.trim();
        if (!trimmed) {
            return null;
        }
        // Explicitly reject non-http(s) schemes and protocol-relative URLs.
        if (trimmed.startsWith('//') || /^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(trimmed) && !/^https?:\/\//i.test(trimmed)) {
            return null;
        }
        try {
            const parsed = new URL(trimmed, window.location.origin);
            if (parsed.protocol === 'https:' || parsed.protocol === 'http:') {
                return parsed.href;
            }
            return null;
        } catch (_err) {
            return null;
        }
    }

    function sanitizeRenderedLinks(container) {
        const anchors = container.querySelectorAll('a');
        anchors.forEach((anchor) => {
            const rawHref = anchor.getAttribute('href');
            const validated = safeUrl(rawHref);
            if (!validated) {
                anchor.removeAttribute('href');
                anchor.removeAttribute('target');
                anchor.removeAttribute('rel');
            } else {
                anchor.setAttribute('href', validated);
                anchor.setAttribute('target', '_blank');
                anchor.setAttribute('rel', 'noopener noreferrer');
            }
        });

        const forbiddenNodes = container.querySelectorAll(
            'svg, math, img, iframe, object, embed, form, style, script, input, button, select, textarea, link, meta, base'
        );
        forbiddenNodes.forEach((node) => {
            node.remove();
        });

        container.querySelectorAll('*').forEach((node) => {
            node.removeAttribute('style');
            for (const attr of Array.from(node.attributes)) {
                if (attr.name.toLowerCase().startsWith('on')) {
                    node.removeAttribute(attr.name);
                }
            }
        });
    }

    function renderSafeMarkdown(container, markdownText) {
        const text = typeof markdownText === 'string' ? markdownText : '';
        const parser = markedParser || window.marked;
        if (!parser || typeof parser.parse !== 'function' || !window.DOMPurify || typeof window.DOMPurify.sanitize !== 'function') {
            container.textContent = text;
            return;
        }
        const parsedHtml = parser.parse(text);
        const cleanHtml = window.DOMPurify.sanitize(parsedHtml, {
            USE_PROFILES: { html: true },
            ALLOWED_URI_REGEXP: /^https?:\/\//i,
            FORBID_TAGS: [
                'script', 'iframe', 'style', 'object', 'embed', 'form',
                'svg', 'math', 'img', 'input', 'button', 'select', 'textarea',
                'link', 'meta', 'base',
            ],
            FORBID_ATTR: ['style', 'srcset', 'formaction', 'xlink:href'],
        });
        container.innerHTML = cleanHtml;
        sanitizeRenderedLinks(container);
    }

    function escapeRegExp(value) {
        return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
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

    function highlightTermsWithTreeWalker(container, entities) {
        if (!container || !Array.isArray(entities) || entities.length === 0) {
            return;
        }

        // Deduplicate, sanitize length, and sort longest-first so longer phrases match before substrings.
        const termMap = new Map();
        for (const entity of entities) {
            if (!entity || typeof entity.text !== 'string') {
                continue;
            }
            const clean = entity.text.trim();
            if (clean.length < 2 || clean.length > 80) {
                continue;
            }
            const key = clean.toLowerCase();
            if (!termMap.has(key)) {
                termMap.set(key, {
                    text: clean,
                    label: String(entity.label || 'medical'),
                });
            }
            if (termMap.size >= MAX_HIGHLIGHT_TERMS) {
                break;
            }
        }
        if (termMap.size === 0) {
            return;
        }

        const ordered = Array.from(termMap.values()).sort((a, b) => b.text.length - a.text.length);
        const pattern = new RegExp('\\b(' + ordered.map((t) => escapeRegExp(t.text)).join('|') + ')\\b', 'gi');

        const walker = document.createTreeWalker(container, NodeFilter.SHOW_TEXT, {
            acceptNode(node) {
                if (!node.nodeValue || !node.nodeValue.trim()) {
                    return NodeFilter.FILTER_REJECT;
                }
                let parent = node.parentNode;
                while (parent && parent !== container) {
                    if (parent.nodeType === Node.ELEMENT_NODE && SKIP_HIGHLIGHT_TAGS.has(parent.tagName)) {
                        return NodeFilter.FILTER_REJECT;
                    }
                    parent = parent.parentNode;
                }
                return NodeFilter.FILTER_ACCEPT;
            },
        });

        const textNodes = [];
        let current = walker.nextNode();
        while (current) {
            textNodes.push(current);
            current = walker.nextNode();
        }

        for (const textNode of textNodes) {
            const raw = textNode.nodeValue;
            pattern.lastIndex = 0;
            let match = pattern.exec(raw);
            if (!match) {
                continue;
            }

            const fragment = document.createDocumentFragment();
            let lastIndex = 0;

            while (match) {
                const start = match.index;
                const matchedText = match[0];
                if (start > lastIndex) {
                    fragment.appendChild(document.createTextNode(raw.slice(lastIndex, start)));
                }
                const info = termMap.get(matchedText.toLowerCase());
                const mark = document.createElement('mark');
                mark.className = termClassForLabel(info ? info.label : 'medical');
                mark.textContent = matchedText;
                if (info && info.label) {
                    mark.title = info.label;
                }
                fragment.appendChild(mark);
                lastIndex = start + matchedText.length;
                if (matchedText.length === 0) {
                    pattern.lastIndex += 1;
                }
                match = pattern.exec(raw);
            }

            if (lastIndex < raw.length) {
                fragment.appendChild(document.createTextNode(raw.slice(lastIndex)));
            }
            if (textNode.parentNode) {
                textNode.parentNode.replaceChild(fragment, textNode);
            }
        }
    }

    async function fetchAndHighlightTerms(container, rawText) {
        if (!rawText || !rawText.trim() || !container) {
            return [];
        }
        try {
            const resp = await apiFetch('/terms', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    text: rawText.slice(0, MAX_DOC_CONTEXT_CHARS),
                    include_llm_fallback: false,
                }),
            });
            if (resp.status === 401) {
                handleUnauthorized();
                return [];
            }
            if (!resp.ok) {
                return [];
            }
            const data = await resp.json();
            const entities = Array.isArray(data.entities) ? data.entities : [];
            highlightTermsWithTreeWalker(container, entities);
            return entities;
        } catch (_err) {
            return [];
        }
    }

    function createMessageShell(type, timestamp) {
        const container = document.createElement('div');
        container.className = 'message-container ' + type + '-message';
        container.dataset.messageId = generateId();

        const content = document.createElement('div');
        content.className = 'message-content';

        const header = document.createElement('div');
        header.className = 'message-header';

        const iconWrap = document.createElement('div');
        iconWrap.className = 'message-icon';
        if (type === 'user') {
            iconWrap.appendChild(createIcon('fas fa-user'));
        } else if (type === 'ai') {
            iconWrap.appendChild(createIcon('fas fa-robot'));
        } else {
            iconWrap.appendChild(createIcon('fas fa-info-circle'));
        }

        const sender = document.createElement('div');
        sender.className = 'message-sender';
        sender.textContent = type === 'user' ? 'You' : type === 'ai' ? 'ClinicalGPT' : 'System';

        const ts = document.createElement('div');
        ts.className = 'message-timestamp';
        const dateObj = timestamp instanceof Date ? timestamp : new Date(timestamp || Date.now());
        ts.textContent = Number.isNaN(dateObj.getTime())
            ? ''
            : dateObj.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });

        header.appendChild(iconWrap);
        header.appendChild(sender);
        header.appendChild(ts);

        const body = document.createElement('div');
        body.className = 'message-body';

        content.appendChild(header);
        content.appendChild(body);
        container.appendChild(content);

        return { container, body };
    }

    function renderWelcomeMessage() {
        els.chatMessages.replaceChildren();
        const { container, body } = createMessageShell('system', new Date());

        const intro = document.createElement('p');
        intro.textContent =
            'Ask evidence-based medical questions or upload a supported clinical document for analysis. ' +
            'Chats remain ephemeral in memory unless you sign in and opt into encrypted history.';
        body.appendChild(intro);

        const note = document.createElement('p');
        note.className = 'small text-muted mb-2';
        note.textContent = 'Sample prompts:';
        body.appendChild(note);

        const grid = document.createElement('div');
        grid.className = 'sample-queries';
        SAMPLE_QUERIES.forEach((queryText) => {
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'sample-query';
            btn.appendChild(createIcon('fas fa-comment-medical me-2 text-primary'));
            btn.appendChild(document.createTextNode(queryText));
            btn.addEventListener('click', () => {
                els.userInput.value = queryText;
                resizeTextarea(els.userInput);
                els.userInput.focus();
            });
            grid.appendChild(btn);
        });
        body.appendChild(grid);

        els.chatMessages.appendChild(container);
    }

    function clearWelcomeIfOnlyMessage() {
        const items = els.chatMessages.querySelectorAll('.message-container');
        if (items.length === 1 && items[0].classList.contains('system-message')) {
            els.chatMessages.replaceChildren();
        }
    }

    function appendUserMessage(text, timestamp) {
        clearWelcomeIfOnlyMessage();
        const { container, body } = createMessageShell('user', timestamp || new Date());
        const p = document.createElement('p');
        p.className = 'user-text mb-0';
        p.textContent = text;
        body.appendChild(p);
        els.chatMessages.appendChild(container);
        scrollToBottom();
    }

    function appendErrorMessage(text) {
        clearWelcomeIfOnlyMessage();
        const { container, body } = createMessageShell('ai', new Date());
        const box = document.createElement('div');
        box.className = 'error-message';
        box.appendChild(createIcon('fas fa-exclamation-circle me-2'));
        box.appendChild(document.createTextNode(text));
        body.appendChild(box);
        els.chatMessages.appendChild(container);
        scrollToBottom();
    }

    function createTypingIndicator() {
        const indicator = document.createElement('div');
        indicator.className = 'typing-indicator';
        for (let i = 0; i < 3; i += 1) {
            indicator.appendChild(document.createElement('span'));
        }
        return indicator;
    }

    function renderSafetyInto(body, safety) {
        if (!safety || typeof safety !== 'object') {
            return;
        }
        if (safety.disclaimer) {
            els.persistentDisclaimerText.textContent = String(safety.disclaimer);
        }
        if (safety.is_emergency_red_flag) {
            const guidance = safety.emergency_guidance || 'Potential emergency detected. Call local emergency services immediately.';
            showEmergencyBanner(guidance);
            const alertBox = document.createElement('div');
            alertBox.className = 'red-flag-inline';
            const title = document.createElement('strong');
            title.className = 'd-block mb-1';
            title.textContent = 'Emergency Red-Flag Guidance';
            alertBox.appendChild(title);
            alertBox.appendChild(document.createTextNode(guidance));
            body.insertBefore(alertBox, body.firstChild);
        }
        if (safety.requires_ocr_verification) {
            const warn = document.createElement('div');
            warn.className = 'ocr-warning-box';
            const strong = document.createElement('strong');
            strong.className = 'me-1';
            strong.textContent = 'Verify Numbers & Dosages:';
            warn.appendChild(createIcon('fas fa-exclamation-triangle me-1'));
            warn.appendChild(strong);
            warn.appendChild(
                document.createTextNode(
                    safety.ocr_verification_notice ||
                        'Verify all OCR-extracted numbers, decimal points, units, and medication dosages against the original document.'
                )
            );
            body.appendChild(warn);
        }
        if (safety.remote_mode_warning) {
            els.remoteModeBanner.classList.remove('d-none');
        }
    }

    function renderCitationsInto(body, citations, unverifiedIds) {
        const list = Array.isArray(citations) ? citations : [];
        const unverified = Array.isArray(unverifiedIds) ? unverifiedIds : [];
        if (list.length === 0 && unverified.length === 0) {
            return;
        }

        const wrap = document.createElement('div');
        wrap.className = 'web-results';

        const heading = document.createElement('div');
        heading.className = 'web-results-title';
        heading.appendChild(createIcon('fas fa-book-medical me-1 text-primary'));
        heading.appendChild(document.createTextNode('Grounded Sources'));
        wrap.appendChild(heading);

        if (list.length > 0) {
            const ul = document.createElement('ul');
            ul.className = 'citation-list';

            list.forEach((cite) => {
                if (!cite || typeof cite !== 'object') {
                    return;
                }
                const li = document.createElement('li');
                li.className = 'citation-item';

                const validatedUrl = safeUrl(cite.url);
                const titleText = String(cite.title || cite.id || 'Medical Source');
                if (validatedUrl) {
                    const link = document.createElement('a');
                    link.className = 'citation-link';
                    link.href = validatedUrl;
                    link.target = '_blank';
                    link.rel = 'noopener noreferrer';
                    link.textContent = titleText;
                    li.appendChild(link);
                } else {
                    const span = document.createElement('span');
                    span.className = 'fw-semibold';
                    span.textContent = titleText;
                    li.appendChild(span);
                }

                const meta = document.createElement('div');
                meta.className = 'citation-meta';
                if (cite.source_type) {
                    const src = document.createElement('span');
                    src.textContent = String(cite.source_type);
                    meta.appendChild(src);
                }
                if (cite.pmid) {
                    const pmid = document.createElement('span');
                    pmid.textContent = 'PMID: ' + String(cite.pmid);
                    meta.appendChild(pmid);
                }
                if (cite.doi) {
                    const doi = document.createElement('span');
                    doi.textContent = 'DOI: ' + String(cite.doi);
                    meta.appendChild(doi);
                }
                const badge = document.createElement('span');
                if (cite.verified) {
                    badge.className = 'citation-badge-verified';
                    badge.textContent = 'Verified';
                } else {
                    badge.className = 'citation-badge-unverified';
                    badge.textContent = 'Unverified';
                }
                meta.appendChild(badge);
                li.appendChild(meta);

                if (cite.excerpt) {
                    const excerpt = document.createElement('div');
                    excerpt.className = 'citation-excerpt';
                    excerpt.textContent = String(cite.excerpt);
                    li.appendChild(excerpt);
                }

                ul.appendChild(li);
            });
            wrap.appendChild(ul);
        }

        if (unverified.length > 0) {
            const warn = document.createElement('div');
            warn.className = 'small text-danger mt-2';
            warn.textContent = 'Unverified citation references flagged: ' + unverified.map(String).join(', ');
            wrap.appendChild(warn);
        }

        body.appendChild(wrap);
    }

    function renderMetaLine(metaEl, meta) {
        metaEl.replaceChildren();
        const badge = document.createElement('span');
        badge.className = 'model-meta-badge';
        badge.textContent = meta.model_id ? String(meta.model_id) : 'ClinicalGPT';
        metaEl.appendChild(badge);

        if (meta.backend_mode) {
            const modeSpan = document.createElement('span');
            modeSpan.textContent = String(meta.backend_mode);
            metaEl.appendChild(modeSpan);
        }
        if (typeof meta.latency_ms === 'number' && meta.latency_ms > 0) {
            const latency = document.createElement('span');
            latency.textContent = (meta.latency_ms / 1000).toFixed(2) + 's';
            metaEl.appendChild(latency);
        }
        if (meta.persisted) {
            const saved = document.createElement('span');
            saved.className = 'text-success';
            saved.appendChild(createIcon('fas fa-lock me-1'));
            saved.appendChild(document.createTextNode('Saved (Encrypted)'));
            metaEl.appendChild(saved);
        }
    }

    function renderTermsSummary(body, entities) {
        if (!Array.isArray(entities) || entities.length === 0) {
            return;
        }
        const unique = new Map();
        for (const entity of entities) {
            if (!entity || typeof entity.text !== 'string') {
                continue;
            }
            const clean = entity.text.trim();
            if (!clean) {
                continue;
            }
            const key = clean.toLowerCase();
            if (!unique.has(key)) {
                unique.set(key, entity);
            }
            if (unique.size >= 15) {
                break;
            }
        }
        if (unique.size === 0) {
            return;
        }
        const row = document.createElement('div');
        row.className = 'terms-summary';
        const label = document.createElement('span');
        label.className = 'small text-muted me-1';
        label.textContent = 'Detected terms:';
        row.appendChild(label);
        unique.forEach((entity) => {
            const chip = document.createElement('span');
            chip.className = 'term-chip';
            chip.textContent = String(entity.text) + (entity.label ? ' (' + String(entity.label) + ')' : '');
            row.appendChild(chip);
        });
        body.appendChild(row);
    }

    function renderCapabilityWarningsInto(container, warnings) {
        if (!container || !Array.isArray(warnings)) {
            return;
        }
        const cleaned = warnings
            .filter((item) => typeof item === 'string' && item.trim().length > 0)
            .map((item) => item.trim());
        if (cleaned.length === 0) {
            return;
        }
        const box = document.createElement('div');
        box.className = 'capability-warning-box';
        box.setAttribute('role', 'note');

        const title = document.createElement('div');
        title.className = 'fw-semibold';
        title.appendChild(createIcon('fas fa-info-circle me-1'));
        title.appendChild(document.createTextNode('Optional Capability Notices'));
        box.appendChild(title);

        const list = document.createElement('ul');
        cleaned.forEach((msg) => {
            const li = document.createElement('li');
            li.textContent = msg;
            list.appendChild(li);
        });
        box.appendChild(list);
        container.appendChild(box);
    }

    function scrollToBottom() {
        els.chatMessages.scrollTop = els.chatMessages.scrollHeight;
    }

    function resizeTextarea(textarea) {
        if (!textarea) {
            return;
        }
        const value = textarea.value || '';
        const newlineRows = value.split('\n').length;
        const wrappedEstimate = Math.ceil(value.length / 72);
        const targetRows = Math.min(MAX_TEXTAREA_ROWS, Math.max(1, newlineRows, wrappedEstimate));
        textarea.rows = targetRows;
    }

    function setupAutoResizeTextarea(textarea) {
        if (!textarea || state.textareaResizeBound) {
            return;
        }
        textarea.addEventListener('input', () => resizeTextarea(textarea));
        state.textareaResizeBound = true;
    }

    function setStreamingUi(isStreaming) {
        els.sendMessageBtn.disabled = isStreaming;
        els.sendMessageBtn.classList.toggle('d-none', isStreaming);
        els.stopStreamBtn.classList.toggle('d-none', !isStreaming);
    }

    function abortActiveStream() {
        if (state.activeAbortController) {
            state.activeAbortController.abort();
            state.activeAbortController = null;
        }
        setStreamingUi(false);
    }

    function buildHistoryPayload() {
        return state.messages
            .slice(-MAX_HISTORY_SENT)
            .filter((msg) => msg && (msg.role === 'user' || msg.role === 'assistant' || msg.role === 'system') && typeof msg.content === 'string' && msg.content.length > 0)
            .map((msg) => ({
                role: msg.role,
                content: msg.content.slice(0, 32000),
            }));
    }

    async function readErrorMessage(response) {
        try {
            const payload = await response.json();
            if (payload && typeof payload.message === 'string') {
                return payload.message;
            }
            if (payload && typeof payload.detail === 'string') {
                return payload.detail;
            }
        } catch (_err) {
            // Fall through to generic status text
        }
        return 'Request failed (HTTP ' + response.status + ')';
    }

    async function parseSseStream(response, handlers) {
        if (!response.body || typeof response.body.getReader !== 'function') {
            throw new Error('Streaming is not supported by this browser response.');
        }
        let reader = null;
        try {
            reader = response.body.getReader();
            const decoder = new TextDecoder('utf-8');
            let buffer = '';

            while (true) {
                const chunk = await reader.read();
                if (chunk.done) {
                    break;
                }
                buffer += decoder.decode(chunk.value, { stream: true });
                const blocks = buffer.split(/\r?\n\r?\n/);
                buffer = blocks.pop() || '';

                for (const block of blocks) {
                    if (!block.trim()) {
                        continue;
                    }
                    let eventName = 'message';
                    const dataLines = [];
                    for (const line of block.split(/\r?\n/)) {
                        if (line.startsWith(':')) {
                            continue;
                        }
                        if (line.startsWith('event:')) {
                            eventName = line.slice(6).trim();
                        } else if (line.startsWith('data:')) {
                            dataLines.push(line.slice(5).trimStart());
                        }
                    }
                    if (dataLines.length === 0) {
                        continue;
                    }
                    let payload;
                    try {
                        payload = JSON.parse(dataLines.join('\n'));
                    } catch (_err) {
                        continue;
                    }
                    handlers.onEvent(eventName, payload);
                }
            }
        } finally {
            if (reader) {
                try {
                    await reader.cancel();
                } catch (_err) {
                    // Reader already closed or aborted
                }
                try {
                    reader.releaseLock();
                } catch (_err) {
                    // Ignore release failure
                }
            }
        }
    }

    async function handleSendMessage() {
        if (state.activeAbortController) {
            return;
        }
        const query = els.userInput.value.trim();
        if (!query) {
            return;
        }

        const historyBeforeTurn = buildHistoryPayload();
        appendUserMessage(query, new Date());
        state.messages.push({ role: 'user', content: query, created_at: new Date().toISOString() });

        els.userInput.value = '';
        resizeTextarea(els.userInput);

        // Prepare live assistant message container
        const { container: aiContainer, body: aiBody } = createMessageShell('ai', new Date());
        const metaLine = document.createElement('div');
        metaLine.className = 'model-meta-line d-none';
        const markdownEl = document.createElement('div');
        markdownEl.className = 'markdown-content';
        const typingEl = createTypingIndicator();
        aiBody.appendChild(metaLine);
        aiBody.appendChild(typingEl);
        aiBody.appendChild(markdownEl);
        els.chatMessages.appendChild(aiContainer);
        scrollToBottom();

        const controller = new AbortController();
        state.activeAbortController = controller;
        setStreamingUi(true);
        setStatus('Generating response...', false);

        const requestBody = {
            query,
            conversation_id: state.currentConversationId,
            history: historyBeforeTurn,
            search_web: Boolean(els.webSearchCheck.checked),
            persist: shouldPersistCurrentTurn(),
            stream: true,
            document_context: state.documentContext,
            document_is_ocr: Boolean(state.documentIsOcr),
        };

        let answerText = '';
        let meta = {};
        let citations = [];
        let unverifiedCitationIds = [];
        let medicalTerms = [];
        let capabilityWarnings = [];
        let safety = null;
        let streamError = null;
        let aborted = false;

        try {
            const response = await apiFetch('/chat', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    Accept: 'text/event-stream, application/json',
                },
                body: JSON.stringify(requestBody),
                signal: controller.signal,
            });

            if (response.status === 401) {
                aiContainer.remove();
                handleUnauthorized();
                return;
            }
            if (!response.ok) {
                throw new Error(await readErrorMessage(response));
            }

            const contentType = (response.headers.get('content-type') || '').toLowerCase();
            if (contentType.includes('text/event-stream')) {
                await parseSseStream(response, {
                    onEvent(eventName, data) {
                        if (!data || typeof data !== 'object') {
                            return;
                        }
                        if (eventName === 'meta') {
                            meta = Object.assign({}, meta, data);
                            if (data.conversation_id) {
                                state.currentConversationId = String(data.conversation_id);
                            }
                            if (typeof data.persisted === 'boolean') {
                                state.currentConversationPersisted = data.persisted;
                            }
                            if (Array.isArray(data.capability_warnings)) {
                                capabilityWarnings = data.capability_warnings;
                            }
                            metaLine.classList.remove('d-none');
                            renderMetaLine(metaLine, meta);
                        } else if (eventName === 'delta') {
                            const piece =
                                typeof data.text === 'string'
                                    ? data.text
                                    : typeof data.delta === 'string'
                                      ? data.delta
                                      : typeof data.token === 'string'
                                        ? data.token
                                        : '';
                            if (piece) {
                                typingEl.remove();
                                answerText += piece;
                                renderSafeMarkdown(markdownEl, answerText);
                                scrollToBottom();
                            }
                        } else if (eventName === 'citations') {
                            if (Array.isArray(data.citations)) {
                                citations = data.citations;
                            }
                            if (Array.isArray(data.unverified_citation_ids)) {
                                unverifiedCitationIds = data.unverified_citation_ids;
                            }
                        } else if (eventName === 'safety') {
                            safety = data.safety && typeof data.safety === 'object' ? data.safety : data;
                        } else if (eventName === 'done') {
                            if (typeof data.answer === 'string' && !answerText) {
                                answerText = data.answer;
                            }
                            if (Array.isArray(data.medical_terms)) {
                                medicalTerms = data.medical_terms;
                            }
                            if (Array.isArray(data.capability_warnings)) {
                                capabilityWarnings = data.capability_warnings;
                            }
                            if (typeof data.persisted === 'boolean') {
                                meta.persisted = data.persisted;
                                state.currentConversationPersisted = data.persisted;
                            }
                            if (typeof data.latency_ms === 'number') {
                                meta.latency_ms = data.latency_ms;
                            }
                            if (data.conversation_id) {
                                state.currentConversationId = String(data.conversation_id);
                            }
                        } else if (eventName === 'error') {
                            streamError = typeof data.message === 'string' ? data.message : 'An error occurred during generation.';
                        }
                    },
                });
            } else {
                const data = await response.json();
                typingEl.remove();
                answerText = typeof data.answer === 'string' ? data.answer : '';
                meta = {
                    model_id: data.model_id,
                    backend_mode: data.backend_mode,
                    latency_ms: data.latency_ms,
                    persisted: Boolean(data.persisted),
                };
                if (data.conversation_id) {
                    state.currentConversationId = String(data.conversation_id);
                }
                state.currentConversationPersisted = Boolean(data.persisted);
                citations = Array.isArray(data.citations) ? data.citations : [];
                unverifiedCitationIds = Array.isArray(data.unverified_citation_ids) ? data.unverified_citation_ids : [];
                medicalTerms = Array.isArray(data.medical_terms) ? data.medical_terms : [];
                capabilityWarnings = Array.isArray(data.capability_warnings) ? data.capability_warnings : [];
                safety = data.safety || null;
            }
        } catch (err) {
            if (err && err.name === 'AbortError') {
                aborted = true;
            } else {
                streamError = err && err.message ? String(err.message) : 'Network error communicating with server.';
            }
        } finally {
            typingEl.remove();
            if (state.activeAbortController === controller) {
                state.activeAbortController = null;
            }
            setStreamingUi(false);
        }

        if (streamError) {
            if (!answerText) {
                const box = document.createElement('div');
                box.className = 'error-message';
                box.textContent = streamError;
                aiBody.appendChild(box);
            } else {
                const note = document.createElement('div');
                note.className = 'error-message mt-2';
                note.textContent = streamError;
                aiBody.appendChild(note);
            }
            setStatus('Error occurred', true);
            scrollToBottom();
            return;
        }

        if (Object.keys(meta).length > 0) {
            metaLine.classList.remove('d-none');
            renderMetaLine(metaLine, meta);
        }

        renderSafeMarkdown(markdownEl, answerText);
        if (aborted) {
            const stopped = document.createElement('div');
            stopped.className = 'streaming-note';
            stopped.textContent = 'Generation stopped by user.';
            aiBody.appendChild(stopped);
        }

        renderSafetyInto(aiBody, safety);
        renderCitationsInto(aiBody, citations, unverifiedCitationIds);

        if (medicalTerms.length > 0) {
            highlightTermsWithTreeWalker(markdownEl, medicalTerms);
            renderTermsSummary(aiBody, medicalTerms);
        } else if (
            answerText
            && !aborted
            && capabilityWarnings.length === 0
            && !(safety && safety.is_emergency_red_flag)
        ) {
            const detected = await fetchAndHighlightTerms(markdownEl, answerText);
            if (detected.length > 0) {
                renderTermsSummary(aiBody, detected);
            }
        }

        renderCapabilityWarningsInto(aiBody, capabilityWarnings);

        if (answerText) {
            state.messages.push({ role: 'assistant', content: answerText, created_at: new Date().toISOString() });
        }

        if (meta.persisted && canPersist()) {
            await loadConversations();
        }

        setStatus(aborted ? 'Stopped' : 'Ready', false);
        scrollToBottom();
    }

    function openFileUploadModal() {
        if (!canUpload()) {
            showSessionNotice('File upload requires the uploader or admin role.');
            return;
        }
        els.uploadModalError.classList.add('d-none');
        els.uploadModalError.textContent = '';
        if (window.bootstrap && window.bootstrap.Modal) {
            const modal = window.bootstrap.Modal.getOrCreateInstance(els.fileUploadModal);
            modal.show();
        }
    }

    function hideFileUploadModal() {
        if (window.bootstrap && window.bootstrap.Modal) {
            const modal = window.bootstrap.Modal.getInstance(els.fileUploadModal);
            if (modal) {
                modal.hide();
            }
        }
    }

    function getFileExtension(name) {
        const idx = String(name || '').lastIndexOf('.');
        return idx >= 0 ? name.slice(idx).toLowerCase() : '';
    }

    function updateDocContextBar() {
        const hasDoc = Boolean(state.documentContext);
        els.docContextBar.classList.toggle('d-none', !hasDoc);
        if (hasDoc) {
            els.docContextLabel.textContent = 'Document attached: ' + (state.documentFileName || 'uploaded file');
            els.docContextOcrBadge.classList.toggle('d-none', !state.documentIsOcr);
        } else {
            els.docContextLabel.textContent = '';
            els.docContextOcrBadge.classList.add('d-none');
        }
    }

    function appendDocumentCard(data) {
        clearWelcomeIfOnlyMessage();
        const { container, body } = createMessageShell('ai', new Date());
        const meta = data && data.metadata && typeof data.metadata === 'object' ? data.metadata : {};
        const tables = Array.isArray(data && data.tables) ? data.tables : [];
        const chunks = Array.isArray(data && data.chunks) ? data.chunks : [];
        const medicalTerms = Array.isArray(data && data.medical_terms) ? data.medical_terms : [];
        const ocrWarnings = Array.isArray(meta.warnings) ? meta.warnings : [];
        const ocrUsed = Boolean(meta.ocr_used || (data && data.safety && data.safety.requires_ocr_verification));
        const hasNumericTables = tables.some((t) => t && t.requires_numeric_verification);

        const card = document.createElement('div');
        card.className = 'doc-meta-card';

        const header = document.createElement('div');
        header.className = 'doc-meta-header';
        header.appendChild(createIcon('fas fa-file-medical text-primary'));
        header.appendChild(document.createTextNode(String(meta.file_name || 'Analyzed Document')));
        card.appendChild(header);

        const grid = document.createElement('div');
        grid.className = 'doc-meta-grid';
        const stats = [
            { label: 'File Type', value: meta.mime_type || 'Unknown' },
            { label: 'Pages', value: meta.page_count != null ? String(meta.page_count) : 'N/A' },
            { label: 'Tables', value: String(tables.length) },
            { label: 'Medical Terms', value: String(medicalTerms.length) },
            { label: 'Chunks Processed', value: String(chunks.length) },
            { label: 'OCR Used', value: ocrUsed ? 'Yes (verify)' : 'No' },
        ];
        if (meta.dimensions && Array.isArray(meta.dimensions) && meta.dimensions.length === 2) {
            stats.push({ label: 'Dimensions', value: meta.dimensions[0] + ' × ' + meta.dimensions[1] });
        }
        if (data && data.modality && data.modality.label) {
            const pct = typeof data.modality.confidence === 'number'
                ? ' (' + Math.round(data.modality.confidence * 100) + '%)'
                : '';
            stats.push({ label: 'Modality', value: String(data.modality.label) + pct });
        }
        stats.forEach((item) => {
            const box = document.createElement('div');
            box.className = 'doc-stat';
            const lbl = document.createElement('div');
            lbl.className = 'doc-stat-label';
            lbl.textContent = item.label;
            const val = document.createElement('div');
            val.className = 'doc-stat-value';
            val.textContent = item.value;
            box.appendChild(lbl);
            box.appendChild(val);
            grid.appendChild(box);
        });
        card.appendChild(grid);

        if (ocrUsed || hasNumericTables) {
            const warnBox = document.createElement('div');
            warnBox.className = 'ocr-warning-box';
            const title = document.createElement('div');
            title.className = 'fw-bold mb-1';
            title.appendChild(createIcon('fas fa-exclamation-triangle me-1'));
            title.appendChild(document.createTextNode('Dosage & Lab Decimal Verification Required'));
            warnBox.appendChild(title);

            const baseMsg = document.createElement('p');
            baseMsg.className = 'mb-1 small';
            baseMsg.textContent =
                (data && data.safety && data.safety.ocr_verification_notice) ||
                'OCR and table extraction can misread decimal points, units, or digits. Verify every medication dosage and lab value against the original file.';
            warnBox.appendChild(baseMsg);

            if (ocrWarnings.length > 0) {
                const list = document.createElement('ul');
                list.className = 'small mb-0 ps-3';
                ocrWarnings.forEach((w) => {
                    const li = document.createElement('li');
                    li.textContent = String(w);
                    list.appendChild(li);
                });
                warnBox.appendChild(list);
            }
            card.appendChild(warnBox);
        } else if (ocrWarnings.length > 0) {
            renderCapabilityWarningsInto(card, ocrWarnings);
        }

        if (data && data.summary) {
            const sumWrap = document.createElement('div');
            sumWrap.className = 'markdown-content mt-2';
            renderSafeMarkdown(sumWrap, String(data.summary));
            if (medicalTerms.length > 0) {
                highlightTermsWithTreeWalker(sumWrap, medicalTerms);
            }
            card.appendChild(sumWrap);
        }

        if (tables.length > 0) {
            const firstTable = tables[0];
            if (firstTable && (Array.isArray(firstTable.headers) || Array.isArray(firstTable.rows))) {
                const tableTitle = document.createElement('div');
                tableTitle.className = 'small fw-semibold mt-2';
                tableTitle.textContent =
                    'Extracted Table Preview (Page ' + String(firstTable.page_number || 1) + '):';
                card.appendChild(tableTitle);

                const wrap = document.createElement('div');
                wrap.className = 'doc-table-wrap';
                const table = document.createElement('table');
                if (Array.isArray(firstTable.headers) && firstTable.headers.length > 0) {
                    const thead = document.createElement('thead');
                    const tr = document.createElement('tr');
                    firstTable.headers.forEach((h) => {
                        const th = document.createElement('th');
                        th.textContent = String(h);
                        tr.appendChild(th);
                    });
                    thead.appendChild(tr);
                    table.appendChild(thead);
                }
                if (Array.isArray(firstTable.rows) && firstTable.rows.length > 0) {
                    const tbody = document.createElement('tbody');
                    firstTable.rows.slice(0, 10).forEach((row) => {
                        if (!Array.isArray(row)) {
                            return;
                        }
                        const tr = document.createElement('tr');
                        row.forEach((cell) => {
                            const td = document.createElement('td');
                            td.textContent = String(cell);
                            tr.appendChild(td);
                        });
                        tbody.appendChild(tr);
                    });
                    table.appendChild(tbody);
                }
                wrap.appendChild(table);
                card.appendChild(wrap);
            }
        }

        if (data && typeof data.extracted_text === 'string' && data.extracted_text.trim()) {
            const details = document.createElement('details');
            details.className = 'mt-2';
            const summary = document.createElement('summary');
            summary.className = 'small fw-semibold';
            summary.textContent = 'View extracted text preview';
            const pre = document.createElement('pre');
            pre.className = 'doc-excerpt-pre mt-1';
            pre.textContent = data.extracted_text.slice(0, 3000);
            details.appendChild(summary);
            details.appendChild(pre);
            card.appendChild(details);
        }

        renderTermsSummary(card, medicalTerms);
        body.appendChild(card);

        if (data && data.safety && data.safety.is_emergency_red_flag) {
            renderSafetyInto(body, data.safety);
        }

        els.chatMessages.appendChild(container);
        scrollToBottom();
    }

    async function handleFileUpload() {
        if (!canUpload()) {
            els.uploadModalError.textContent = 'File upload requires the uploader or admin role.';
            els.uploadModalError.classList.remove('d-none');
            return;
        }
        const file = els.fileUploadInput.files && els.fileUploadInput.files[0];
        if (!file) {
            els.uploadModalError.textContent = 'Please select a file before uploading.';
            els.uploadModalError.classList.remove('d-none');
            return;
        }
        const ext = getFileExtension(file.name);
        if (!ALLOWED_EXTENSIONS.has(ext)) {
            els.uploadModalError.textContent = 'Unsupported file type. Allowed: .pdf, .png, .jpg, .jpeg, .txt, .csv, .json';
            els.uploadModalError.classList.remove('d-none');
            return;
        }

        hideFileUploadModal();
        appendUserMessage('Uploaded file for analysis: ' + file.name, new Date());

        const { container: loadingEl, body: loadingBody } = createMessageShell('ai', new Date());
        loadingBody.appendChild(createTypingIndicator());
        els.chatMessages.appendChild(loadingEl);
        scrollToBottom();
        setStatus('Analyzing document...', false);

        const formData = new FormData();
        formData.append('file', file);

        try {
            const response = await apiFetch('/documents', {
                method: 'POST',
                body: formData,
            });
            loadingEl.remove();
            if (response.status === 401) {
                handleUnauthorized();
                return;
            }
            if (!response.ok) {
                throw new Error(await readErrorMessage(response));
            }
            const data = await response.json();
            appendDocumentCard(data);

            if (typeof data.extracted_text === 'string' && data.extracted_text.trim()) {
                state.documentContext = data.extracted_text.slice(0, MAX_DOC_CONTEXT_CHARS);
                state.documentIsOcr = Boolean(
                    (data.metadata && data.metadata.ocr_used) ||
                        (data.safety && data.safety.requires_ocr_verification)
                );
                state.documentFileName =
                    (data.metadata && data.metadata.file_name) ? String(data.metadata.file_name) : file.name;
                updateDocContextBar();
            }
            setStatus('Document analyzed', false);
        } catch (err) {
            loadingEl.remove();
            appendErrorMessage(err && err.message ? String(err.message) : 'Error processing file.');
            setStatus('Upload failed', true);
        } finally {
            els.fileUploadInput.value = '';
        }
    }

    async function loadConversations() {
        if (!canPersist()) {
            state.conversations = [];
            renderHistoryList();
            return;
        }
        try {
            const response = await apiFetch('/conversations', { method: 'GET' });
            if (response.status === 401) {
                handleUnauthorized();
                return;
            }
            if (!response.ok) {
                return;
            }
            const list = await response.json();
            state.conversations = Array.isArray(list) ? list : [];
            renderHistoryList();
        } catch (_err) {
            // Keep UI usable even if history list temporarily fails
        }
    }

    function renderHistoryList() {
        els.historyList.querySelectorAll('.history-item').forEach((node) => node.remove());
        if (!Array.isArray(state.conversations) || state.conversations.length === 0) {
            els.noHistoryMessage.classList.remove('d-none');
            return;
        }
        els.noHistoryMessage.classList.add('d-none');

        state.conversations.forEach((conv) => {
            if (!conv || !conv.conversation_id) {
                return;
            }
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'history-item';
            if (conv.conversation_id === state.currentConversationId) {
                btn.classList.add('active');
            }

            const icon = createIcon('fas fa-comment-medical history-item-icon');
            const content = document.createElement('div');
            content.className = 'history-item-content';

            const title = document.createElement('div');
            title.className = 'history-item-title';
            title.textContent = String(conv.title || 'Untitled Conversation');

            const date = document.createElement('div');
            date.className = 'history-item-date';
            const parsedDate = conv.updated_at ? new Date(conv.updated_at) : null;
            date.textContent = parsedDate && !Number.isNaN(parsedDate.getTime())
                ? parsedDate.toLocaleDateString()
                : '';

            content.appendChild(title);
            content.appendChild(date);
            btn.appendChild(icon);
            btn.appendChild(content);

            btn.addEventListener('click', () => loadConversation(String(conv.conversation_id)));
            els.historyList.appendChild(btn);
        });
    }

    async function loadConversation(conversationId) {
        if (!canPersist()) {
            return;
        }
        abortActiveStream();
        setStatus('Loading conversation...', false);
        try {
            const response = await apiFetch('/conversations/' + encodeURIComponent(conversationId), {
                method: 'GET',
            });
            if (response.status === 401) {
                handleUnauthorized();
                return;
            }
            if (!response.ok) {
                throw new Error(await readErrorMessage(response));
            }
            const detail = await response.json();
            state.currentConversationId = String(detail.conversation_id || conversationId);
            state.currentConversationPersisted = true;
            state.messages = [];
            els.chatMessages.replaceChildren();

            const msgs = Array.isArray(detail.messages) ? detail.messages : [];
            for (const msg of msgs) {
                if (!msg || typeof msg.content !== 'string') {
                    continue;
                }
                if (msg.role === 'user') {
                    appendUserMessage(msg.content, msg.created_at);
                    state.messages.push({ role: 'user', content: msg.content, created_at: msg.created_at });
                } else if (msg.role === 'assistant') {
                    const { container, body } = createMessageShell('ai', msg.created_at);
                    const md = document.createElement('div');
                    md.className = 'markdown-content';
                    renderSafeMarkdown(md, msg.content);
                    body.appendChild(md);
                    els.chatMessages.appendChild(container);
                    state.messages.push({ role: 'assistant', content: msg.content, created_at: msg.created_at });
                }
            }
            if (msgs.length === 0) {
                renderWelcomeMessage();
            }
            renderHistoryList();
            scrollToBottom();
            setStatus('Loaded', false);
            if (window.innerWidth < 768) {
                els.sidebar.classList.remove('show');
            }
        } catch (err) {
            appendErrorMessage(err && err.message ? String(err.message) : 'Failed to load conversation.');
            setStatus('Load failed', true);
        }
    }

    function startNewChat() {
        abortActiveStream();
        state.currentConversationId = generateId();
        state.currentConversationPersisted = false;
        state.messages = [];
        state.documentContext = null;
        state.documentIsOcr = false;
        state.documentFileName = null;
        updateDocContextBar();
        hideEmergencyBanner();
        els.userInput.value = '';
        resizeTextarea(els.userInput);
        renderWelcomeMessage();
        renderHistoryList();
        els.userInput.focus();
        setStatus('New chat', false);
    }

    async function clearCurrentChat() {
        if (!window.confirm('Clear the current chat?')) {
            return;
        }
        abortActiveStream();
        const convId = state.currentConversationId;
        const wasPersisted = state.currentConversationPersisted && canPersist();

        if (wasPersisted && convId) {
            try {
                const resp = await apiFetch('/conversations/' + encodeURIComponent(convId), {
                    method: 'DELETE',
                });
                if (resp.status === 401) {
                    handleUnauthorized();
                    return;
                }
                if (!resp.ok && resp.status !== 404) {
                    throw new Error(await readErrorMessage(resp));
                }
            } catch (err) {
                appendErrorMessage(
                    err && err.message ? String(err.message) : 'Failed to delete saved conversation on server.'
                );
                setStatus('Delete failed', true);
                return;
            }
            await loadConversations();
        }
        startNewChat();
        setStatus('Chat cleared', false);
    }

    async function clearAllHistory() {
        if (!canPersist()) {
            return;
        }
        if (!window.confirm('Delete ALL saved encrypted conversations for your account? This cannot be undone.')) {
            return;
        }
        abortActiveStream();
        try {
            const resp = await apiFetch('/conversations', { method: 'DELETE' });
            if (resp.status === 401) {
                handleUnauthorized();
                return;
            }
            if (!resp.ok) {
                throw new Error(await readErrorMessage(resp));
            }
            state.conversations = [];
            startNewChat();
            renderHistoryList();
            setStatus('All history cleared', false);
        } catch (err) {
            appendErrorMessage(err && err.message ? String(err.message) : 'Could not clear history.');
            setStatus('Clear failed', true);
        }
    }

    async function handleSignOut() {
        try {
            await apiFetch('/auth/logout', { method: 'POST' });
        } catch (_err) {
            // Wipe client state regardless of network result
        } finally {
            wipeInMemoryState('Signed out. All in-memory conversation data has been cleared.');
            setStatus('Signed out', false);
        }
    }

    function exportTranscript() {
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
            const roleLabel = msg.role === 'user' ? 'You' : msg.role === 'assistant' ? 'ClinicalGPT' : 'System';
            lines.push('[' + (msg.created_at || '') + '] ' + roleLabel + ':');
            lines.push(msg.content);
            lines.push('');
        });
        const blob = new Blob([lines.join('\n')], { type: 'text/plain;charset=utf-8' });
        const url = URL.createObjectURL(blob);
        const anchor = document.createElement('a');
        anchor.href = url;
        anchor.download = 'clinicalgpt-transcript.txt';
        document.body.appendChild(anchor);
        anchor.click();
        anchor.remove();
        URL.revokeObjectURL(url);
    }

    async function checkHealthAndCapabilities() {
        try {
            const readyResp = await apiFetch('/health/ready', { method: 'GET' });
            els.serverStatus.replaceChildren();
            if (readyResp.ok) {
                const ready = await readyResp.json();
                const isDegraded = ready && ready.status === 'degraded';
                els.serverStatus.appendChild(createIcon('fas fa-circle me-1 ' + (isDegraded ? 'text-warning' : 'text-success')));
                els.serverStatus.appendChild(document.createTextNode(isDegraded ? 'Server Degraded' : 'Server Ready'));
            } else {
                els.serverStatus.appendChild(createIcon('fas fa-circle text-danger me-1'));
                els.serverStatus.appendChild(document.createTextNode('Server Unavailable'));
            }
        } catch (_err) {
            els.serverStatus.replaceChildren();
            els.serverStatus.appendChild(createIcon('fas fa-circle text-danger me-1'));
            els.serverStatus.appendChild(document.createTextNode('Server Disconnected'));
        }

        try {
            const infoResp = await apiFetch('/health/info', { method: 'GET' });
            if (infoResp.status === 401) {
                return;
            }
            if (!infoResp.ok) {
                return;
            }
            const info = await infoResp.json();
            state.capabilities = info;
            if (info.version) {
                els.appVersion.replaceChildren();
                els.appVersion.appendChild(createIcon('fas fa-info-circle me-1'));
                els.appVersion.appendChild(document.createTextNode('ClinicalGPT v' + String(info.version)));
            }
            if (info.execution_mode || info.model_profile) {
                els.runtimeInfo.replaceChildren();
                els.runtimeInfo.appendChild(createIcon('fas fa-microchip me-1'));
                els.runtimeInfo.appendChild(
                    document.createTextNode(
                        String(info.execution_mode || 'local') + ' · ' + String(info.model_profile || 'default')
                    )
                );
            }
            if (info.phi_safe_local === false) {
                els.remoteModeBanner.classList.remove('d-none');
            }
        } catch (_err) {
            // Optional metadata endpoint
        }
    }

    async function loadAuthSession() {
        try {
            const resp = await apiFetch('/auth/me', { method: 'GET' });
            if (resp.status === 401) {
                state.auth.authenticated = false;
                state.auth.auth_mode = 'oidc';
                state.auth.roles = [];
                state.auth.persistence_available = false;
                state.auth.csrf_token = null;
                applyAuthAndRoleUI();
                setStatus('Sign in required', false);
                return;
            }
            if (!resp.ok) {
                applyAuthAndRoleUI();
                return;
            }
            const data = await resp.json();
            state.auth = {
                authenticated: Boolean(data.authenticated),
                auth_mode: String(data.auth_mode || 'local_loopback'),
                user_id: data.user_id ? String(data.user_id) : null,
                display_name: data.display_name ? String(data.display_name) : null,
                roles: Array.isArray(data.roles) ? data.roles.map(String) : [],
                persistence_available: Boolean(data.persistence_available),
                persistence_opt_in: false,
                csrf_token: data.csrf_token ? String(data.csrf_token) : null,
            };
            // Always keep Save History unchecked by default on boot.
            els.saveHistoryToggle.checked = false;
            applyAuthAndRoleUI();
            if (canPersist()) {
                await loadConversations();
            }
            setStatus('Ready', false);
        } catch (_err) {
            applyAuthAndRoleUI();
            setStatus('Offline', true);
        }
    }

    function setOptionsMenuOpen(isOpen) {
        if (!els.optionsMenu || !els.optionsDropdownBtn) {
            return;
        }
        els.optionsMenu.classList.toggle('show', Boolean(isOpen));
        els.optionsDropdownBtn.setAttribute('aria-expanded', isOpen ? 'true' : 'false');
    }

    function bindEvents() {
        els.sendMessageBtn.addEventListener('click', handleSendMessage);
        els.stopStreamBtn.addEventListener('click', abortActiveStream);
        els.userInput.addEventListener('keydown', (event) => {
            if (event.key === 'Enter' && !event.shiftKey) {
                event.preventDefault();
                handleSendMessage();
            }
        });
        setupAutoResizeTextarea(els.userInput);

        if (els.optionsDropdownBtn && els.optionsMenu) {
            els.optionsDropdownBtn.addEventListener('click', (event) => {
                event.stopPropagation();
                setOptionsMenuOpen(!els.optionsMenu.classList.contains('show'));
            });
            els.optionsMenu.addEventListener('click', () => {
                setOptionsMenuOpen(false);
            });
            document.addEventListener('click', (event) => {
                if (els.optionsDropdown && !els.optionsDropdown.contains(event.target)) {
                    setOptionsMenuOpen(false);
                }
            });
            document.addEventListener('keydown', (event) => {
                if (event.key === 'Escape') {
                    setOptionsMenuOpen(false);
                }
            });
        }

        els.newChatBtn.addEventListener('click', startNewChat);
        els.clearChatBtn.addEventListener('click', clearCurrentChat);
        els.exportChatBtn.addEventListener('click', exportTranscript);
        els.clearHistoryBtn.addEventListener('click', clearAllHistory);

        els.uploadFileBtn.addEventListener('click', openFileUploadModal);
        els.attachFileBtn.addEventListener('click', openFileUploadModal);
        els.uploadFileSubmit.addEventListener('click', handleFileUpload);
        els.detachDocBtn.addEventListener('click', () => {
            state.documentContext = null;
            state.documentIsOcr = false;
            state.documentFileName = null;
            updateDocContextBar();
        });

        els.signOutBtn.addEventListener('click', handleSignOut);
        els.dismissEmergencyBtn.addEventListener('click', hideEmergencyBanner);
        els.dismissSessionNoticeBtn.addEventListener('click', hideSessionNotice);

        els.toggleSidebarBtn.addEventListener('click', () => els.sidebar.classList.toggle('show'));
        els.closeSidebarBtn.addEventListener('click', () => els.sidebar.classList.remove('show'));
    }

    async function boot() {
        cacheElements();
        configureMarked();
        els.webSearchCheck.checked = false;
        els.saveHistoryToggle.checked = false;
        els.persistentDisclaimerText.textContent = DEFAULT_DISCLAIMER;
        renderWelcomeMessage();
        bindEvents();
        await loadAuthSession();
        await checkHealthAndCapabilities();
    }

    document.addEventListener('DOMContentLoaded', boot);
})();
