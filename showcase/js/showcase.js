// SPDX-License-Identifier: Apache-2.0
// ClinicalGPT Layer 1 Static Showcase — Zero-Storage, CSP-Safe ES2022 Module.

const MAX_INSPECTOR_BYTES = 1048576;
const MAX_INSPECTOR_CHARS = 20000;
const ALLOWED_INSPECTOR_EXTS = new Set(['.txt', '.csv', '.json']);
const FORBIDDEN_MARKDOWN_TAGS = [
    'script', 'iframe', 'style', 'object', 'embed', 'form', 'svg',
    'math', 'img', 'input', 'button', 'select', 'textarea', 'link', 'meta', 'base',
];
const FORBIDDEN_MARKDOWN_SELECTOR = FORBIDDEN_MARKDOWN_TAGS.join(', ');

const SAMPLE_SYNTHETIC_TEXT = [
    'Synthetic Study Note — Code ALPHA-47',
    'Assessment: Controlled hypertension, fasting glucose 138 mg/dL, HbA1c 7.4%.',
    'Plan: Educational review of lifestyle habits and repeat lab panel in 3 months.',
].join('\n');

const state = {
    dataset: null,
    activeCaseIndex: 0,
    activeProfileIndex: 0,
    activeDocIndex: 0,
    markedParser: null,
};

function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) {
        node.className = className;
    }
    if (text !== undefined && text !== null) {
        node.textContent = String(text);
    }
    return node;
}

function createIcon(classes) {
    const icon = el('i', classes);
    icon.setAttribute('aria-hidden', 'true');
    return icon;
}

function configureMarked() {
    if (!window.marked) {
        state.markedParser = null;
        return;
    }
    if (typeof window.marked.Marked === 'function') {
        state.markedParser = new window.marked.Marked({ breaks: true, gfm: true });
    } else if (typeof window.marked.parse === 'function') {
        state.markedParser = window.marked;
    }
}

function hasHttpOrRelativeScheme(trimmed) {
    if (trimmed.startsWith('//')) {
        return false;
    }
    const hasScheme = /^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(trimmed);
    return !hasScheme || /^https?:\/\//i.test(trimmed);
}

function safeUrl(rawUrl) {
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

function sanitizeRenderedLinks(container) {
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

function renderSafeMarkdown(container, markdownText) {
    const text = typeof markdownText === 'string' ? markdownText : '';
    const parser = state.markedParser || window.marked;
    const ready = Boolean(
        parser && typeof parser.parse === 'function' && window.DOMPurify && typeof window.DOMPurify.sanitize === 'function'
    );
    if (!ready) {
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

function renderStatGrid(container, items) {
    container.replaceChildren();
    items.forEach(([label, value]) => {
        const tile = el('div', 'doc-stat-tile');
        tile.append(el('div', 'doc-stat-label', label), el('div', 'doc-stat-value', value));
        container.appendChild(tile);
    });
}

function renderTermChips(container, terms, headingLabel) {
    container.replaceChildren();
    if (!Array.isArray(terms) || terms.length === 0) {
        return;
    }
    container.appendChild(el('div', 'small fw-semibold text-muted mb-1', headingLabel));
    const wrap = el('div', 'd-flex flex-wrap gap-1');
    terms.forEach((term) => {
        const label = term.label ? String(term.text) + ' (' + String(term.label) + ')' : String(term.text);
        wrap.appendChild(el('span', 'term-chip', label));
    });
    container.appendChild(wrap);
}

function renderCitations(container, citations) {
    container.replaceChildren();
    if (!Array.isArray(citations) || citations.length === 0) {
        return;
    }
    const heading = el('div', 'small fw-semibold text-muted mb-2');
    heading.append(createIcon('fas fa-book-medical text-primary me-1'), document.createTextNode('Verified Grounded Citations'));
    const list = el('div', 'd-flex flex-column gap-2');
    citations.forEach((cite) => {
        const card = el('div', 'citation-card');
        const linkHref = safeUrl(cite.url);
        if (linkHref) {
            const anchor = el('a', 'fw-semibold text-decoration-none', cite.title || cite.id);
            anchor.href = linkHref;
            anchor.target = '_blank';
            anchor.rel = 'noopener noreferrer';
            card.appendChild(anchor);
        } else {
            card.appendChild(el('span', 'fw-semibold', cite.title || cite.id));
        }
        const metaParts = [cite.source_type];
        if (cite.pmid) {
            metaParts.push('PMID: ' + cite.pmid);
        }
        if (cite.doi) {
            metaParts.push('DOI: ' + cite.doi);
        }
        metaParts.push(cite.verified ? 'Verified' : 'Unverified');
        card.appendChild(el('div', 'small text-muted mt-1', metaParts.join(' · ')));
        if (cite.excerpt) {
            card.appendChild(el('div', 'small mt-1', cite.excerpt));
        }
        list.appendChild(card);
    });
    container.append(heading, list);
}

function renderSafetyNotices(output) {
    const safety = output.safety || {};
    const emergencyEl = document.getElementById('active-output-emergency');
    const remoteEl = document.getElementById('active-output-remote-warn');
    if (safety.is_emergency_red_flag) {
        emergencyEl.replaceChildren(
            el('strong', 'd-block mb-1', 'Urgent Medical Red-Flag Escalation'),
            document.createTextNode(safety.emergency_guidance || 'Call local emergency services immediately.')
        );
        emergencyEl.classList.remove('d-none');
    } else {
        emergencyEl.classList.add('d-none');
    }
    if (safety.remote_mode_warning) {
        remoteEl.replaceChildren(
            createIcon('fas fa-globe me-1'),
            document.createTextNode(safety.remote_mode_warning)
        );
        remoteEl.classList.remove('d-none');
    } else {
        remoteEl.classList.add('d-none');
    }
}

function renderCapabilityWarnings(container, warnings) {
    container.replaceChildren();
    if (!Array.isArray(warnings) || warnings.length === 0) {
        return;
    }
    const box = el('div', 'alert alert-secondary small mb-0');
    const title = el('div', 'fw-semibold mb-1', 'Capability & Mode Notices');
    const list = el('ul', 'mb-0 ps-3');
    warnings.forEach((msg) => list.appendChild(el('li', '', msg)));
    box.append(title, list);
    container.appendChild(box);
}

function renderActiveOutput() {
    const cases = state.dataset.clinical_cases || [];
    const activeCase = cases[state.activeCaseIndex];
    if (!activeCase) {
        return;
    }
    const outputs = activeCase.recorded_outputs || [];
    const output = outputs[state.activeProfileIndex] || outputs[0];
    if (!output) {
        return;
    }
    renderSafetyNotices(output);

    const metaEl = document.getElementById('active-output-meta');
    metaEl.replaceChildren(
        el('span', 'model-meta-badge', output.model_id || 'ClinicalGPT'),
        el('span', '', 'Profile: ' + (output.profile || 'default')),
        el('span', '', 'Mode: ' + (output.mode || 'recorded')),
        el('span', '', 'Latency: ' + String(output.latency_ms || 0) + ' ms')
    );

    renderSafeMarkdown(document.getElementById('active-output-markdown'), output.answer_markdown || '');
    renderCapabilityWarnings(document.getElementById('active-output-warnings'), output.capability_warnings);
    renderTermChips(document.getElementById('active-output-terms'), output.medical_terms, 'Detected Biomedical Entities (BioNER)');
    renderCitations(document.getElementById('active-output-citations'), output.citations);
}

function renderProfileSwitcher(outputs) {
    const switcher = document.getElementById('profile-switcher');
    switcher.replaceChildren();
    outputs.forEach((out, idx) => {
        const isActive = idx === state.activeProfileIndex;
        const btn = el('button', isActive ? 'btn btn-primary' : 'btn btn-outline-primary', out.profile || 'output');
        btn.type = 'button';
        btn.addEventListener('click', () => {
            state.activeProfileIndex = idx;
            renderProfileSwitcher(outputs);
            renderActiveOutput();
        });
        switcher.appendChild(btn);
    });
}

function renderActiveCase() {
    const cases = state.dataset.clinical_cases || [];
    const activeCase = cases[state.activeCaseIndex];
    if (!activeCase) {
        return;
    }
    document.getElementById('active-case-category').textContent = activeCase.category || 'Scenario';
    document.getElementById('active-case-complexity').textContent = activeCase.complexity || 'Pipeline';
    document.getElementById('active-case-title').textContent = activeCase.title || '';
    document.getElementById('active-case-prompt').textContent = activeCase.prompt || '';
    document.getElementById('active-case-note').textContent = activeCase.synthetic_note || '';

    const outputs = activeCase.recorded_outputs || [];
    if (state.activeProfileIndex >= outputs.length) {
        state.activeProfileIndex = 0;
    }
    renderProfileSwitcher(outputs);
    renderActiveOutput();
}

function renderCaseSelector() {
    const list = document.getElementById('case-selector-list');
    list.replaceChildren();
    const cases = state.dataset.clinical_cases || [];
    cases.forEach((item, idx) => {
        const activeClass = idx === state.activeCaseIndex ? ' active' : '';
        const btn = el('button', 'list-group-item list-group-item-action case-btn' + activeClass);
        btn.type = 'button';
        btn.setAttribute('role', 'tab');
        btn.setAttribute('aria-selected', idx === state.activeCaseIndex ? 'true' : 'false');
        btn.append(
            el('div', 'fw-semibold small', item.title),
            el('div', 'small text-muted', item.category + ' · ' + item.complexity)
        );
        btn.addEventListener('click', () => {
            state.activeCaseIndex = idx;
            state.activeProfileIndex = 0;
            renderCaseSelector();
            renderActiveCase();
        });
        list.appendChild(btn);
    });
}

function renderDocumentTables(container, tables) {
    container.replaceChildren();
    if (!Array.isArray(tables) || tables.length === 0) {
        return;
    }
    tables.forEach((tbl) => {
        const header = el('div', 'small fw-semibold text-muted mb-1', 'Extracted Table (Page ' + String(tbl.page_number || 1) + ')');
        const wrap = el('div', 'table-responsive');
        const tableEl = el('table', 'table table-sm table-bordered bg-white small mb-2');
        const thead = document.createElement('thead');
        const headRow = document.createElement('tr');
        (tbl.headers || []).forEach((col) => headRow.appendChild(el('th', '', col)));
        thead.appendChild(headRow);
        const tbody = document.createElement('tbody');
        (tbl.rows || []).forEach((row) => {
            const tr = document.createElement('tr');
            row.forEach((cell) => tr.appendChild(el('td', '', cell)));
            tbody.appendChild(tr);
        });
        tableEl.append(thead, tbody);
        wrap.appendChild(tableEl);
        container.append(header, wrap);
    });
}

function renderDocumentChunks(container, chunks) {
    container.replaceChildren();
    if (!Array.isArray(chunks) || chunks.length === 0) {
        return;
    }
    container.appendChild(el('div', 'small fw-semibold text-muted mb-1', 'Chunk Metrics (' + String(chunks.length) + ' chunk(s))'));
    chunks.forEach((chunk) => {
        const box = el('div', 'p-2 rounded border bg-light small mb-1');
        box.append(
            el('div', 'fw-semibold text-primary', chunk.chunk_id + ' · ~' + String(chunk.token_estimate) + ' tokens'),
            el('div', 'text-body-secondary', chunk.text)
        );
        container.appendChild(box);
    });
}

function renderActiveDocumentDemo() {
    const demos = state.dataset.document_demos || [];
    const demo = demos[state.activeDocIndex];
    if (!demo) {
        return;
    }
    const analysis = demo.analysis || {};
    const meta = analysis.metadata || {};
    const safety = analysis.safety || {};

    const ocrBanner = document.getElementById('doc-demo-ocr-banner');
    if (safety.requires_ocr_verification) {
        ocrBanner.replaceChildren(
            createIcon('fas fa-exclamation-triangle me-1'),
            el('strong', 'me-1', 'requires_numeric_verification=true:'),
            document.createTextNode(safety.ocr_verification_notice || 'Verify all extracted numbers and units against the original document.')
        );
        ocrBanner.classList.remove('d-none');
    } else {
        ocrBanner.classList.add('d-none');
    }

    renderStatGrid(document.getElementById('doc-demo-stats'), [
        ['File', meta.file_name || demo.file_name],
        ['MIME Type', meta.mime_type || demo.mime_type],
        ['Size', String(meta.size_bytes || demo.size_bytes) + ' B'],
        ['OCR Used', meta.ocr_used ? 'Yes (Granite Docling)' : 'No (Direct Parser)'],
    ]);

    document.getElementById('doc-demo-summary').textContent = analysis.summary || '';
    renderCapabilityWarnings(document.getElementById('doc-demo-warnings'), meta.warnings || []);
    document.getElementById('doc-demo-preview').textContent = analysis.extracted_text || demo.raw_preview || '';
    renderDocumentTables(document.getElementById('doc-demo-table-wrap'), analysis.tables);
    renderDocumentChunks(document.getElementById('doc-demo-chunks'), analysis.chunks);
    renderTermChips(document.getElementById('doc-demo-terms'), analysis.medical_terms, 'Extracted Document Entities');
}

function renderDocumentTabs() {
    const tabs = document.getElementById('doc-demo-tabs');
    tabs.replaceChildren();
    const demos = state.dataset.document_demos || [];
    demos.forEach((demo, idx) => {
        const isActive = idx === state.activeDocIndex;
        const btn = el('button', isActive ? 'nav-link active small' : 'nav-link small', demo.file_name);
        btn.type = 'button';
        btn.setAttribute('role', 'tab');
        btn.setAttribute('aria-selected', isActive ? 'true' : 'false');
        btn.addEventListener('click', () => {
            state.activeDocIndex = idx;
            renderDocumentTabs();
            renderActiveDocumentDemo();
        });
        tabs.appendChild(btn);
    });
}

function renderArchitectureHighlights() {
    const grid = document.getElementById('arch-highlights-grid');
    grid.replaceChildren();
    const highlights = state.dataset.architecture_highlights || [];
    highlights.forEach((item) => {
        const col = el('div', 'col-md-6 col-lg-3');
        const card = el('div', 'card h-100 shadow-sm');
        const body = el('div', 'card-body small d-flex flex-column');
        body.append(
            el('h3', 'h6 fw-bold text-primary mb-2', item.title),
            el('p', 'text-body-secondary mb-2 flex-grow-1', item.summary),
            el('div', 'text-muted mb-1', 'Module: ' + item.module_path),
            el('div', 'badge text-bg-light border text-wrap text-start', item.invariant)
        );
        card.appendChild(body);
        col.appendChild(card);
        grid.appendChild(col);
    });
}

function detectObviousPhiMarkers(text) {
    const hits = [];
    if (/\b\d{3}-\d{2}-\d{4}\b/.test(text)) {
        hits.push('SSN pattern');
    }
    if (/\b(?:mrn|medical\s+record\s*(?:number|no|#)|patient\s+id)\s*(?:[:=#]\s*[A-Za-z0-9-]{4,}|(?=[A-Za-z0-9-]*\d)[A-Za-z0-9-]{4,})/i.test(text)) {
        hits.push('MRN / Patient ID pattern');
    }
    if (/\b(?:dob|date\s+of\s+birth)\s*[:=]\s*\d/i.test(text)) {
        hits.push('Explicit DOB pattern');
    }
    if (/\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b/.test(text)) {
        hits.push('Email address');
    }
    if (/\b(?:phone|tel(?:ephone)?|mobile|cell)\s*[:=#]?\s*(?:\+?\d|\(\d)[\d\s().-]{5,}\d\b/i.test(text)) {
        hits.push('Phone / Tel pattern');
    }
    return hits;
}

function inspectTextPayload(fileName, byteSize, rawText) {
    const truncated = rawText.slice(0, MAX_INSPECTOR_CHARS);
    const phiHits = detectObviousPhiMarkers(rawText);
    const phiAlert = document.getElementById('inspector-phi-alert');
    if (phiHits.length > 0) {
        phiAlert.textContent = 'Client-side PHI marker check triggered (' + phiHits.join(', ') + '). Layer 2 rejects real patient identifiers with HTTP 400.';
        phiAlert.classList.remove('d-none');
    } else {
        phiAlert.classList.add('d-none');
    }

    const lines = truncated ? truncated.split(/\r?\n/).length : 0;
    const words = truncated.trim() ? truncated.trim().split(/\s+/).length : 0;
    let jsonStatus = 'N/A';
    if (fileName.toLowerCase().endsWith('.json')) {
        try {
            JSON.parse(rawText);
            jsonStatus = 'Valid JSON';
        } catch {
            jsonStatus = 'Invalid JSON';
        }
    }

    document.getElementById('inspector-status').textContent = 'Inspected in tab memory only: ' + fileName;
    renderStatGrid(document.getElementById('inspector-metrics'), [
        ['Bytes', String(byteSize)],
        ['Lines', String(lines)],
        ['Words', String(words)],
        ['Format Check', jsonStatus],
    ]);
    document.getElementById('inspector-output').textContent = truncated || '(Empty file)';
}

function fileExtension(fileName) {
    const idx = fileName.lastIndexOf('.');
    return idx >= 0 ? fileName.slice(idx).toLowerCase() : '';
}

async function handleLocalFileChange(event) {
    const input = event.target;
    const file = input && input.files ? input.files[0] : null;
    if (!file) {
        return;
    }
    const ext = fileExtension(file.name);
    if (!ALLOWED_INSPECTOR_EXTS.has(ext)) {
        document.getElementById('inspector-status').textContent = 'Unsupported extension: only .txt, .csv, or .json are inspected here.';
        input.value = '';
        return;
    }
    if (file.size > MAX_INSPECTOR_BYTES) {
        document.getElementById('inspector-status').textContent = 'File exceeds 1 MiB showcase bound.';
        input.value = '';
        return;
    }
    const content = await file.text();
    inspectTextPayload(file.name, file.size, content);
}

function resetInspector() {
    const input = document.getElementById('local-file-input');
    input.value = '';
    document.getElementById('inspector-phi-alert').classList.add('d-none');
    document.getElementById('inspector-status').textContent = 'No file loaded in tab memory.';
    document.getElementById('inspector-metrics').replaceChildren();
    document.getElementById('inspector-output').textContent =
        'Select a synthetic .txt, .csv, or .json file to inspect bounds, structure, and client-side PHI marker checks.';
}

function bindInspectorEvents() {
    document.getElementById('local-file-input').addEventListener('change', (ev) => {
        void handleLocalFileChange(ev);
    });
    document.getElementById('load-sample-txt-btn').addEventListener('click', () => {
        inspectTextPayload('synthetic_ALPHA-47.txt', SAMPLE_SYNTHETIC_TEXT.length, SAMPLE_SYNTHETIC_TEXT);
    });
    document.getElementById('clear-inspector-btn').addEventListener('click', resetInspector);
}

async function loadDataset() {
    const statusEl = document.getElementById('dataset-meta-status');
    const errorEl = document.getElementById('cases-load-error');
    try {
        const resp = await fetch('./data/cases.json', { cache: 'no-store' });
        if (!resp.ok) {
            throw new Error('HTTP ' + String(resp.status));
        }
        state.dataset = await resp.json();
        const caseCount = (state.dataset.clinical_cases || []).length;
        const docCount = (state.dataset.document_demos || []).length;
        statusEl.textContent = 'Loaded ' + String(caseCount) + ' synthetic clinical cases and ' + String(docCount) + ' document demos.';
        renderCaseSelector();
        renderActiveCase();
        renderDocumentTabs();
        renderActiveDocumentDemo();
        renderArchitectureHighlights();
    } catch (err) {
        const msg = err && err.message ? err.message : 'Unable to load ./data/cases.json';
        statusEl.textContent = 'Dataset unavailable (' + msg + ').';
        errorEl.textContent = 'Could not load curated showcase dataset: ' + msg;
        errorEl.classList.remove('d-none');
    }
}

document.addEventListener('DOMContentLoaded', () => {
    configureMarked();
    bindInspectorEvents();
    void loadDataset();
});
