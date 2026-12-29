// SPDX-License-Identifier: Apache-2.0
// ClinicalGPT Layer 1 Static Showcase — Zero-Storage, CSP-Safe ES2022 Module.

import { createMarkedParser, renderSafeMarkdownWithParser, safeUrl } from './markdown-safety.js';
import { bindInspectorEvents, createIcon, el, renderStatGrid } from './inspector.js';

const state = {
    dataset: null,
    activeCaseIndex: 0,
    activeProfileIndex: 0,
    activeDocIndex: 0,
    markedParser: null,
};

function setElementText(elementId, value, fallback) {
    document.getElementById(elementId).textContent = value || fallback;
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

function buildCitationTitleNode(cite) {
    const label = cite.title || cite.id;
    const linkHref = safeUrl(cite.url);
    if (!linkHref) {
        return el('span', 'fw-semibold', label);
    }
    const anchor = el('a', 'fw-semibold text-decoration-none', label);
    anchor.href = linkHref;
    anchor.target = '_blank';
    anchor.rel = 'noopener noreferrer';
    return anchor;
}

function buildCitationMetaLine(cite) {
    const parts = [cite.source_type];
    if (cite.pmid) {
        parts.push('PMID: ' + cite.pmid);
    }
    if (cite.doi) {
        parts.push('DOI: ' + cite.doi);
    }
    parts.push(cite.verified ? 'Verified' : 'Unverified');
    return parts.join(' · ');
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
        card.append(buildCitationTitleNode(cite), el('div', 'small text-muted mt-1', buildCitationMetaLine(cite)));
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

function getActiveCase() {
    const cases = state.dataset.clinical_cases || [];
    return cases[state.activeCaseIndex] || null;
}

function getActiveOutput(activeCase) {
    const outputs = activeCase.recorded_outputs || [];
    return outputs[state.activeProfileIndex] || outputs[0] || null;
}

function renderOutputMeta(output) {
    const modelId = output.model_id || 'ClinicalGPT';
    const profile = output.profile || 'default';
    const mode = output.mode || 'recorded';
    const latency = String(output.latency_ms || 0) + ' ms';
    document.getElementById('active-output-meta').replaceChildren(
        el('span', 'model-meta-badge', modelId),
        el('span', '', 'Profile: ' + profile),
        el('span', '', 'Mode: ' + mode),
        el('span', '', 'Latency: ' + latency)
    );
}

function renderActiveOutput() {
    const activeCase = getActiveCase();
    const output = activeCase ? getActiveOutput(activeCase) : null;
    if (!output) {
        return;
    }
    renderSafetyNotices(output);
    renderOutputMeta(output);
    renderSafeMarkdownWithParser(
        document.getElementById('active-output-markdown'),
        output.answer_markdown || '',
        state.markedParser
    );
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
    const activeCase = getActiveCase();
    if (!activeCase) {
        return;
    }
    setElementText('active-case-category', activeCase.category, 'Scenario');
    setElementText('active-case-complexity', activeCase.complexity, 'Pipeline');
    setElementText('active-case-title', activeCase.title, '');
    setElementText('active-case-prompt', activeCase.prompt, '');
    setElementText('active-case-note', activeCase.synthetic_note, '');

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
        const isActive = idx === state.activeCaseIndex;
        const btn = el('button', 'list-group-item list-group-item-action case-btn' + (isActive ? ' active' : ''));
        btn.type = 'button';
        btn.setAttribute('role', 'tab');
        btn.setAttribute('aria-selected', isActive ? 'true' : 'false');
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

function renderDocOcrBanner(safety) {
    const ocrBanner = document.getElementById('doc-demo-ocr-banner');
    if (!safety.requires_ocr_verification) {
        ocrBanner.classList.add('d-none');
        return;
    }
    const notice = safety.ocr_verification_notice || 'Verify all extracted numbers and units against the original document.';
    ocrBanner.replaceChildren(
        createIcon('fas fa-exclamation-triangle me-1'),
        el('strong', 'me-1', 'requires_numeric_verification=true:'),
        document.createTextNode(notice)
    );
    ocrBanner.classList.remove('d-none');
}

function buildDocDemoStats(demo, meta) {
    return [
        ['File', meta.file_name || demo.file_name],
        ['MIME Type', meta.mime_type || demo.mime_type],
        ['Size', String(meta.size_bytes || demo.size_bytes) + ' B'],
        ['OCR Used', meta.ocr_used ? 'Yes (Granite Docling)' : 'No (Direct Parser)'],
    ];
}

function renderActiveDocumentDemo() {
    const demos = state.dataset.document_demos || [];
    const demo = demos[state.activeDocIndex];
    if (!demo) {
        return;
    }
    const analysis = demo.analysis || {};
    const meta = analysis.metadata || {};
    renderDocOcrBanner(analysis.safety || {});
    renderStatGrid(document.getElementById('doc-demo-stats'), buildDocDemoStats(demo, meta));
    setElementText('doc-demo-summary', analysis.summary, '');
    renderCapabilityWarnings(document.getElementById('doc-demo-warnings'), meta.warnings || []);
    setElementText('doc-demo-preview', analysis.extracted_text, demo.raw_preview || '');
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
    state.markedParser = createMarkedParser();
    bindInspectorEvents();
    void loadDataset();
});
