// SPDX-License-Identifier: Apache-2.0
// ClinicalGPT Layer 1 Static Showcase — Shared DOM helpers and in-memory file inspector.

const MAX_INSPECTOR_BYTES = 1048576;
const MAX_INSPECTOR_CHARS = 20000;
const ALLOWED_INSPECTOR_EXTS = new Set(['.txt', '.csv', '.json']);

const SAMPLE_SYNTHETIC_TEXT = [
    'Synthetic Study Note — Code ALPHA-47',
    'Assessment: Controlled hypertension, fasting glucose 138 mg/dL, HbA1c 7.4%.',
    'Plan: Educational review of lifestyle habits and repeat lab panel in 3 months.',
].join('\n');

const PHI_MARKER_RULES = [
    [/\b\d{3}-\d{2}-\d{4}\b/, 'SSN pattern'],
    [
        /\b(?:mrn|medical\s+record\s*(?:number|no|#)|patient\s+id)\s*(?:[:=#]\s*[A-Za-z0-9-]{4,}|(?=[A-Za-z0-9-]*\d)[A-Za-z0-9-]{4,})/i,
        'MRN / Patient ID pattern',
    ],
    [/\b(?:dob|date\s+of\s+birth)\s*[:=]\s*\d/i, 'Explicit DOB pattern'],
    [/\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b/, 'Email address'],
    [
        /\b(?:phone|tel(?:ephone)?|mobile|cell)(?:\s*[:=#]\s*|\s+)(?:\+?\d|\(\d)[\d .()-]{5,24}\d\b/i,
        'Phone / Tel pattern',
    ],
];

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

export function renderStatGrid(container, items) {
    container.replaceChildren();
    items.forEach(([label, value]) => {
        const tile = el('div', 'doc-stat-tile');
        tile.append(el('div', 'doc-stat-label', label), el('div', 'doc-stat-value', value));
        container.appendChild(tile);
    });
}

function detectObviousPhiMarkers(text) {
    return PHI_MARKER_RULES.filter(([pattern]) => pattern.test(text)).map(([, label]) => label);
}

function checkJsonValidity(fileName, rawText) {
    if (!fileName.toLowerCase().endsWith('.json')) {
        return 'N/A';
    }
    try {
        JSON.parse(rawText);
        return 'Valid JSON';
    } catch {
        return 'Invalid JSON';
    }
}

function updatePhiAlert(phiHits) {
    const phiAlert = document.getElementById('inspector-phi-alert');
    if (phiHits.length === 0) {
        phiAlert.classList.add('d-none');
        return;
    }
    phiAlert.textContent =
        'Client-side PHI marker check triggered (' +
        phiHits.join(', ') +
        '). Layer 2 rejects real patient identifiers with HTTP 400.';
    phiAlert.classList.remove('d-none');
}

export function inspectTextPayload(fileName, byteSize, rawText) {
    const truncated = rawText.slice(0, MAX_INSPECTOR_CHARS);
    updatePhiAlert(detectObviousPhiMarkers(rawText));

    const lines = truncated ? truncated.split(/\r?\n/).length : 0;
    const words = truncated.trim() ? truncated.trim().split(/\s+/).length : 0;
    const jsonStatus = checkJsonValidity(fileName, rawText);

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

function rejectLocalFile(input, reason) {
    document.getElementById('inspector-status').textContent = reason;
    input.value = '';
}

async function handleLocalFileChange(event) {
    const input = event.target;
    const file = input && input.files ? input.files[0] : null;
    if (!file) {
        return;
    }
    if (!ALLOWED_INSPECTOR_EXTS.has(fileExtension(file.name))) {
        rejectLocalFile(input, 'Unsupported extension: only .txt, .csv, or .json are inspected here.');
        return;
    }
    if (file.size > MAX_INSPECTOR_BYTES) {
        rejectLocalFile(input, 'File exceeds 1 MiB showcase bound.');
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

export function bindInspectorEvents() {
    document.getElementById('local-file-input').addEventListener('change', (ev) => {
        void handleLocalFileChange(ev);
    });
    document.getElementById('load-sample-txt-btn').addEventListener('click', () => {
        inspectTextPayload('synthetic_ALPHA-47.txt', SAMPLE_SYNTHETIC_TEXT.length, SAMPLE_SYNTHETIC_TEXT);
    });
    document.getElementById('clear-inspector-btn').addEventListener('click', resetInspector);
}
