// SPDX-License-Identifier: Apache-2.0
// ClinicalGPT message shell, safety banners, citations, history, and document card renderers.

import {
    ALLOWED_EXTENSIONS, MAX_DOC_CONTEXT_CHARS, SAMPLE_QUERIES, canUpload, createIcon,
    el, els, generateId, renderSafeMarkdown, resizeTextarea, safeUrl, scrollToBottom,
    showEmergencyBanner, showSessionNotice, state, updateDocContextBar,
} from './dom-safety.js';
import { collectUniqueEntities, highlightTermsWithTreeWalker } from './terms-highlight.js';

const MESSAGE_SHELL_META = new Map([
    ['user', { icon: 'fas fa-user', sender: 'You' }],
    ['ai', { icon: 'fas fa-robot', sender: 'ClinicalGPT' }],
    ['system', { icon: 'fas fa-info-circle', sender: 'System' }],
]);

export function createMessageShell(type, timestamp) {
    const container = el('div', 'message-container ' + type + '-message');
    container.dataset.messageId = generateId();
    const content = el('div', 'message-content');
    const header = el('div', 'message-header');
    const shellMeta = MESSAGE_SHELL_META.get(type) || MESSAGE_SHELL_META.get('system');
    const iconWrap = el('div', 'message-icon');
    iconWrap.appendChild(createIcon(shellMeta.icon));
    const dateObj = timestamp instanceof Date ? timestamp : new Date(timestamp || Date.now());
    const timeStr = Number.isNaN(dateObj.getTime()) ? '' : dateObj.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    header.append(iconWrap, el('div', 'message-sender', shellMeta.sender), el('div', 'message-timestamp', timeStr));
    const body = el('div', 'message-body');
    content.append(header, body);
    container.appendChild(content);
    return { container, body };
}

export function renderWelcomeMessage() {
    els.chatMessages.replaceChildren();
    const { container, body } = createMessageShell('system', new Date());
    const intro = el(
        'p', '',
        'Ask a medical education question or attach a synthetic document. Select a sample prompt below to get started. Always check the answer against the original sources.'
    );
    const grid = el('div', 'sample-queries');
    SAMPLE_QUERIES.forEach((queryText) => {
        const btn = el('button', 'sample-query');
        btn.type = 'button';
        btn.append(createIcon('fas fa-comment-medical me-2 text-primary'), document.createTextNode(queryText));
        btn.addEventListener('click', () => {
            els.userInput.value = queryText;
            resizeTextarea(els.userInput);
            els.userInput.focus();
        });
        grid.appendChild(btn);
    });
    body.append(intro, el('p', 'small text-muted mb-2', 'Sample prompts:'), grid);
    els.chatMessages.appendChild(container);
}

export function clearWelcomeIfOnlyMessage() {
    const items = els.chatMessages.querySelectorAll('.message-container');
    if (items.length === 1 && items[0].classList.contains('system-message')) {
        els.chatMessages.replaceChildren();
    }
}

function appendBodyMessage(type, timestamp, node) {
    clearWelcomeIfOnlyMessage();
    const { container, body } = createMessageShell(type, timestamp);
    body.appendChild(node);
    els.chatMessages.appendChild(container);
    scrollToBottom();
}

export function appendUserMessage(text, timestamp) {
    appendBodyMessage('user', timestamp || new Date(), el('p', 'user-text mb-0', text));
}

export function appendErrorMessage(text) {
    const box = el('div', 'error-message');
    box.append(createIcon('fas fa-exclamation-circle me-2'), document.createTextNode(text));
    appendBodyMessage('ai', new Date(), box);
}

export function createTypingIndicator() {
    const indicator = el('div', 'typing-indicator');
    indicator.append(el('span'), el('span'), el('span'));
    return indicator;
}

export function renderTurnStreamError(aiBody, streamError, hasAnswerText) {
    aiBody.appendChild(el('div', hasAnswerText ? 'error-message mt-2' : 'error-message', streamError));
    scrollToBottom();
}

export function appendStoppedNoteIfNeeded(aiBody, aborted) {
    if (aborted) {
        aiBody.appendChild(el('div', 'streaming-note', 'Generation stopped by user.'));
    }
}

function appendRedFlagInline(body, safety) {
    const guidance = safety.emergency_guidance || 'Potential emergency detected. Call local emergency services immediately.';
    showEmergencyBanner(guidance);
    const alertBox = el('div', 'red-flag-inline');
    alertBox.append(el('strong', 'd-block mb-1', 'Emergency Red-Flag Guidance'), document.createTextNode(guidance));
    body.insertBefore(alertBox, body.firstChild);
}

function appendOcrWarningBox(body, safety) {
    const warn = el('div', 'ocr-warning-box');
    const fallback = 'Verify all OCR-extracted numbers, decimal points, units, and medication dosages against the original document.';
    warn.append(createIcon('fas fa-exclamation-triangle me-1'), el('strong', 'me-1', 'Verify Numbers & Dosages:'), document.createTextNode(safety.ocr_verification_notice || fallback));
    body.appendChild(warn);
}

export function renderSafetyInto(body, safety) {
    if (!safety || typeof safety !== 'object') {
        return;
    }
    if (safety.disclaimer) {
        els.persistentDisclaimerText.textContent = String(safety.disclaimer);
    }
    if (safety.is_emergency_red_flag) {
        appendRedFlagInline(body, safety);
    }
    if (safety.requires_ocr_verification) {
        appendOcrWarningBox(body, safety);
    }
    if (safety.remote_mode_warning) {
        els.remoteModeBanner.classList.remove('d-none');
    }
}

function createCitationMetaElement(cite) {
    const meta = el('div', 'citation-meta');
    for (const [prefix, val] of [['', cite.source_type], ['PMID: ', cite.pmid], ['DOI: ', cite.doi]]) {
        if (val) {
            meta.appendChild(el('span', '', prefix + String(val)));
        }
    }
    meta.appendChild(el('span', cite.verified ? 'citation-badge-verified' : 'citation-badge-unverified', cite.verified ? 'Verified' : 'Unverified'));
    return meta;
}

function createCitationListItem(cite) {
    const li = el('li', 'citation-item');
    const validatedUrl = safeUrl(cite.url);
    const titleText = String(cite.title || cite.id || 'Medical Source');
    if (validatedUrl) {
        const link = el('a', 'citation-link', titleText);
        link.href = validatedUrl;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        li.appendChild(link);
    } else {
        li.appendChild(el('span', 'fw-semibold', titleText));
    }
    li.appendChild(createCitationMetaElement(cite));
    if (cite.excerpt) {
        li.appendChild(el('div', 'citation-excerpt', cite.excerpt));
    }
    return li;
}

function appendCitationList(wrap, list) {
    if (list.length === 0) {
        return;
    }
    const ul = el('ul', 'citation-list');
    list.forEach((cite) => {
        if (cite && typeof cite === 'object') {
            ul.appendChild(createCitationListItem(cite));
        }
    });
    wrap.appendChild(ul);
}

export function renderCitationsInto(body, citations, unverifiedIds) {
    const list = Array.isArray(citations) ? citations : [];
    const unverified = Array.isArray(unverifiedIds) ? unverifiedIds : [];
    if (list.length === 0 && unverified.length === 0) {
        return;
    }
    const wrap = el('div', 'web-results');
    const heading = el('div', 'web-results-title');
    heading.append(createIcon('fas fa-book-medical me-1 text-primary'), document.createTextNode('Grounded Sources'));
    wrap.appendChild(heading);
    appendCitationList(wrap, list);
    if (unverified.length > 0) {
        wrap.appendChild(el('div', 'small text-danger mt-2', 'Unverified citation references flagged: ' + unverified.map(String).join(', ')));
    }
    body.appendChild(wrap);
}

export function renderMetaLine(metaEl, meta) {
    metaEl.replaceChildren(el('span', 'model-meta-badge', meta.model_id || 'ClinicalGPT'));
    if (meta.backend_mode) {
        metaEl.appendChild(el('span', '', meta.backend_mode));
    }
    if (typeof meta.latency_ms === 'number' && meta.latency_ms > 0) {
        metaEl.appendChild(el('span', '', (meta.latency_ms / 1000).toFixed(2) + 's'));
    }
    if (meta.persisted) {
        const saved = el('span', 'text-success');
        saved.append(createIcon('fas fa-lock me-1'), document.createTextNode('Saved (Encrypted)'));
        metaEl.appendChild(saved);
    }
}

export function renderTermsSummary(body, entities) {
    if (!Array.isArray(entities) || entities.length === 0) {
        return;
    }
    const unique = collectUniqueEntities(entities, 1, Infinity, 15);
    if (unique.size === 0) {
        return;
    }
    const row = el('div', 'terms-summary');
    row.appendChild(el('span', 'small text-muted me-1', 'Detected terms:'));
    unique.forEach((entity) => row.appendChild(el('span', 'term-chip', entity.displayText + (entity.label ? ' (' + entity.label + ')' : ''))));
    body.appendChild(row);
}

export function renderCapabilityWarningsInto(container, warnings) {
    if (!container || !Array.isArray(warnings)) {
        return;
    }
    const cleaned = warnings.filter((item) => typeof item === 'string' && item.trim().length > 0).map((item) => item.trim());
    if (cleaned.length === 0) {
        return;
    }
    const box = el('div', 'capability-warning-box');
    box.setAttribute('role', 'note');
    const title = el('div', 'fw-semibold');
    title.append(createIcon('fas fa-info-circle me-1'), document.createTextNode('Optional Capability Notices'));
    const list = document.createElement('ul');
    cleaned.forEach((msg) => list.appendChild(el('li', '', msg)));
    box.append(title, list);
    container.appendChild(box);
}

function appendDocModalityBadge(stats, payload) {
    if (!payload.modality || !payload.modality.label) {
        return;
    }
    const pct = typeof payload.modality.confidence === 'number' ? ' (' + Math.round(payload.modality.confidence * 100) + '%)' : '';
    stats.push(['Modality', String(payload.modality.label) + pct]);
}

function formatPageCount(count) {
    return count !== null && count !== undefined ? String(count) : 'N/A';
}

function appendDocMetadataPills(card, payload, meta, counts) {
    const grid = el('div', 'doc-meta-grid');
    const stats = [
        ['File Type', meta.mime_type || 'Unknown'],
        ['Pages', formatPageCount(meta.page_count)],
        ['Tables', String(counts.tableCount)],
        ['Medical Terms', String(counts.termCount)],
        ['Chunks Processed', String(counts.chunkCount)],
        ['OCR Used', counts.ocrUsed ? 'Yes (verify)' : 'No'],
    ];
    if (Array.isArray(meta.dimensions) && meta.dimensions.length === 2) {
        stats.push(['Dimensions', meta.dimensions[0] + ' × ' + meta.dimensions[1]]);
    }
    appendDocModalityBadge(stats, payload);
    stats.forEach(([label, value]) => {
        const box = el('div', 'doc-stat');
        box.append(el('div', 'doc-stat-label', label), el('div', 'doc-stat-value', value));
        grid.appendChild(box);
    });
    card.appendChild(grid);
}

function appendDocWarnings(card, payload, ocrWarnings, needsVerification) {
    if (!needsVerification) {
        if (ocrWarnings.length > 0) {
            renderCapabilityWarningsInto(card, ocrWarnings);
        }
        return;
    }
    const warnBox = el('div', 'ocr-warning-box');
    const title = el('div', 'fw-bold mb-1');
    title.append(createIcon('fas fa-exclamation-triangle me-1'), document.createTextNode('Dosage & Lab Decimal Verification Required'));
    const fallback = 'OCR and table extraction can misread decimal points, units, or digits. Verify every medication dosage and lab value against the original file.';
    warnBox.append(title, el('p', 'mb-1 small', (payload.safety && payload.safety.ocr_verification_notice) || fallback));
    if (ocrWarnings.length > 0) {
        const list = el('ul', 'small mb-0 ps-3');
        ocrWarnings.forEach((w) => list.appendChild(el('li', '', w)));
        warnBox.appendChild(list);
    }
    card.appendChild(warnBox);
}

function appendDocSummary(card, payload, medicalTerms) {
    if (!payload.summary) {
        return;
    }
    const sumWrap = el('div', 'markdown-content mt-2');
    renderSafeMarkdown(sumWrap, String(payload.summary));
    if (medicalTerms.length > 0) {
        highlightTermsWithTreeWalker(sumWrap, medicalTerms);
    }
    card.appendChild(sumWrap);
}

function appendTableSection(table, sectionTag, cellTag, rowList) {
    if (rowList.length === 0) {
        return;
    }
    const section = document.createElement(sectionTag);
    rowList.forEach((row) => {
        if (Array.isArray(row)) {
            const tr = document.createElement('tr');
            row.forEach((cell) => tr.appendChild(el(cellTag, '', cell)));
            section.appendChild(tr);
        }
    });
    table.appendChild(section);
}

function buildDocTableElement(tableData) {
    const headers = Array.isArray(tableData.headers) ? tableData.headers : [];
    const rows = Array.isArray(tableData.rows) ? tableData.rows : [];
    if (!headers.length && !rows.length) {
        return null;
    }
    const table = document.createElement('table');
    appendTableSection(table, 'thead', 'th', headers.length ? [headers] : []);
    appendTableSection(table, 'tbody', 'td', rows.slice(0, 10));
    return table;
}

function appendDocTables(card, tables) {
    const tableEl = tables.length > 0 && tables[0] ? buildDocTableElement(tables[0]) : null;
    if (!tableEl) {
        return;
    }
    const title = 'Extracted Table Preview (Page ' + String(tables[0].page_number || 1) + '):';
    const wrap = el('div', 'doc-table-wrap');
    wrap.appendChild(tableEl);
    card.append(el('div', 'small fw-semibold mt-2', title), wrap);
}

function appendDocTextPreview(card, payload) {
    if (typeof payload.extracted_text !== 'string' || !payload.extracted_text.trim()) {
        return;
    }
    const details = el('details', 'mt-2');
    details.append(el('summary', 'small fw-semibold', 'View extracted text preview'), el('pre', 'doc-excerpt-pre mt-1', payload.extracted_text.slice(0, 3000)));
    card.appendChild(details);
}

function extractDocLists(payload, meta) {
    return {
        tables: Array.isArray(payload.tables) ? payload.tables : [],
        chunks: Array.isArray(payload.chunks) ? payload.chunks : [],
        medicalTerms: Array.isArray(payload.medical_terms) ? payload.medical_terms : [],
        ocrWarnings: Array.isArray(meta.warnings) ? meta.warnings : [],
    };
}

function detectOcrNeed(payload, meta, tables) {
    const safetyOcr = Boolean(payload.safety && payload.safety.requires_ocr_verification);
    const ocrUsed = Boolean(meta.ocr_used) || safetyOcr;
    const hasNumeric = tables.some((t) => Boolean(t && t.requires_numeric_verification));
    return { ocrUsed, needsVerification: ocrUsed || hasNumeric };
}

function normalizeDocumentPayload(data) {
    const payload = data && typeof data === 'object' ? data : {};
    const meta = payload.metadata && typeof payload.metadata === 'object' ? payload.metadata : {};
    const lists = extractDocLists(payload, meta);
    return { payload, meta, ...lists, ...detectOcrNeed(payload, meta, lists.tables) };
}

export function appendDocumentCard(data) {
    clearWelcomeIfOnlyMessage();
    const { container, body } = createMessageShell('ai', new Date());
    const doc = normalizeDocumentPayload(data);
    const card = el('div', 'doc-meta-card');
    const header = el('div', 'doc-meta-header');
    header.append(createIcon('fas fa-file-medical text-primary'), document.createTextNode(String(doc.meta.file_name || 'Analyzed Document')));
    card.appendChild(header);
    appendDocMetadataPills(card, doc.payload, doc.meta, {
        tableCount: doc.tables.length, termCount: doc.medicalTerms.length, chunkCount: doc.chunks.length, ocrUsed: doc.ocrUsed,
    });
    appendDocWarnings(card, doc.payload, doc.ocrWarnings, doc.needsVerification);
    appendDocSummary(card, doc.payload, doc.medicalTerms);
    appendDocTables(card, doc.tables);
    appendDocTextPreview(card, doc.payload);
    renderTermsSummary(card, doc.medicalTerms);
    body.appendChild(card);
    if (doc.payload.safety && doc.payload.safety.is_emergency_red_flag) {
        renderSafetyInto(body, doc.payload.safety);
    }
    els.chatMessages.appendChild(container);
    scrollToBottom();
}

function setUploadModalError(message) {
    els.uploadModalError.textContent = message || '';
    els.uploadModalError.classList.toggle('d-none', !message);
    return null;
}

export function openFileUploadModal() {
    if (!canUpload()) {
        showSessionNotice('File upload requires the uploader or admin role.');
        return;
    }
    setUploadModalError('');
    if (window.bootstrap && window.bootstrap.Modal) {
        window.bootstrap.Modal.getOrCreateInstance(els.fileUploadModal).show();
    }
}

export function validateUploadFileSelection() {
    if (!canUpload()) {
        return setUploadModalError('File upload requires the uploader or admin role.');
    }
    const file = els.fileUploadInput.files && els.fileUploadInput.files[0];
    if (!file) {
        return setUploadModalError('Please select a file before uploading.');
    }
    const dotIdx = String(file.name || '').lastIndexOf('.');
    const ext = dotIdx >= 0 ? file.name.slice(dotIdx).toLowerCase() : '';
    if (!ALLOWED_EXTENSIONS.has(ext)) {
        return setUploadModalError('Unsupported file type. Allowed: .pdf, .png, .jpg, .jpeg, .txt, .csv, .json');
    }
    return file;
}

export function storeUploadedDocumentContext(data, fallbackName) {
    if (typeof data.extracted_text !== 'string' || !data.extracted_text.trim()) {
        return;
    }
    const meta = data.metadata || {};
    const safety = data.safety || {};
    state.documentContext = data.extracted_text.slice(0, MAX_DOC_CONTEXT_CHARS);
    state.documentIsOcr = Boolean(meta.ocr_used || safety.requires_ocr_verification);
    state.documentFileName = meta.file_name ? String(meta.file_name) : fallbackName;
    updateDocContextBar();
}

function createHistoryItemButton(conv, onSelectConversation) {
    const btn = el('button', 'history-item');
    btn.type = 'button';
    if (conv.conversation_id === state.currentConversationId) {
        btn.classList.add('active');
    }
    const parsedDate = conv.updated_at ? new Date(conv.updated_at) : null;
    const dateText = parsedDate && !Number.isNaN(parsedDate.getTime()) ? parsedDate.toLocaleDateString() : '';
    const content = el('div', 'history-item-content');
    content.append(el('div', 'history-item-title', conv.title || 'Untitled Conversation'), el('div', 'history-item-date', dateText));
    btn.append(createIcon('fas fa-comment-medical history-item-icon'), content);
    btn.addEventListener('click', () => onSelectConversation(String(conv.conversation_id)));
    return btn;
}

export function renderHistoryList(onSelectConversation) {
    els.historyList.querySelectorAll('.history-item').forEach((node) => node.remove());
    if (!Array.isArray(state.conversations) || state.conversations.length === 0) {
        els.noHistoryMessage.classList.remove('d-none');
        return;
    }
    els.noHistoryMessage.classList.add('d-none');
    state.conversations.forEach((conv) => {
        if (conv && conv.conversation_id) {
            els.historyList.appendChild(createHistoryItemButton(conv, onSelectConversation));
        }
    });
}

export function appendSavedConversationMessage(msg) {
    if (!msg || typeof msg.content !== 'string' || (msg.role !== 'user' && msg.role !== 'assistant')) {
        return;
    }
    if (msg.role === 'user') {
        appendUserMessage(msg.content, msg.created_at);
    } else {
        const md = el('div', 'markdown-content');
        renderSafeMarkdown(md, msg.content);
        appendBodyMessage('ai', msg.created_at, md);
    }
    state.messages.push({ role: msg.role, content: msg.content, created_at: msg.created_at });
}
