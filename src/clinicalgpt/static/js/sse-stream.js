// SPDX-License-Identifier: Apache-2.0
// ClinicalGPT Server-Sent Events (SSE) stream reader, event appliers, and chat transport.

import {
    ALLOWED_HISTORY_ROLES, MAX_HISTORY_SENT, apiFetch, canPersist, el, els, errorText,
    readErrorMessage, renderSafeMarkdown, resizeTextarea, scrollToBottom, setStatus,
    shouldPersistCurrentTurn, state,
} from './dom-safety.js';
import { fetchAndHighlightTerms, highlightTermsWithTreeWalker } from './terms-highlight.js';
import {
    appendStoppedNoteIfNeeded, appendUserMessage, createMessageShell, createTypingIndicator,
    renderCapabilityWarningsInto, renderCitationsInto, renderMetaLine, renderSafetyInto,
    renderTermsSummary, renderTurnStreamError,
} from './render-cards.js';

function parseSseLines(lines) {
    let eventName = 'message';
    const dataLines = [];
    for (const line of lines) {
        if (line.startsWith('event:')) {
            eventName = line.slice(6).trim();
        } else if (line.startsWith('data:')) {
            dataLines.push(line.slice(5).trimStart());
        }
    }
    return { eventName, dataLines };
}

export function parseSseEventBlock(block) {
    if (!block.trim()) {
        return null;
    }
    const { eventName, dataLines } = parseSseLines(block.split(/\r?\n/));
    if (dataLines.length === 0) {
        return null;
    }
    try {
        return { eventName, payload: JSON.parse(dataLines.join('\n')) };
    } catch {
        return null;
    }
}

function dispatchSseBlocks(blocks, handlers) {
    for (const block of blocks) {
        const parsed = parseSseEventBlock(block);
        if (parsed) {
            handlers.onEvent(parsed.eventName, parsed.payload);
        }
    }
}

async function processSseChunks(reader, handlers) {
    const decoder = new TextDecoder('utf-8');
    let buffer = '';
    for (let chunk = await reader.read(); !chunk.done; chunk = await reader.read()) {
        buffer += decoder.decode(chunk.value, { stream: true });
        const blocks = buffer.split(/\r?\n\r?\n/);
        buffer = blocks.pop() || '';
        dispatchSseBlocks(blocks, handlers);
    }
}

async function releaseSseReader(reader) {
    if (!reader) {
        return;
    }
    try {
        await reader.cancel();
    } catch {
        // Reader already closed or aborted
    }
    try {
        reader.releaseLock();
    } catch {
        // Ignore release failure
    }
}

export async function parseSseStream(response, handlers) {
    if (!response.body || typeof response.body.getReader !== 'function') {
        throw new Error('Streaming is not supported by this browser response.');
    }
    let reader = null;
    try {
        reader = response.body.getReader();
        await processSseChunks(reader, handlers);
    } catch (err) {
        throw err;
    } finally {
        await releaseSseReader(reader);
    }
}

export function extractStreamToken(data) {
    if (typeof data.text === 'string') {
        return data.text;
    }
    if (typeof data.delta === 'string') {
        return data.delta;
    }
    if (typeof data.token === 'string') {
        return data.token;
    }
    return '';
}

export function applyMetaEvent(turn, ui, data) {
    turn.meta = Object.assign({}, turn.meta, data);
    if (data.conversation_id) {
        state.currentConversationId = String(data.conversation_id);
    }
    if (typeof data.persisted === 'boolean') {
        state.currentConversationPersisted = data.persisted;
    }
    if (Array.isArray(data.capability_warnings)) {
        turn.capabilityWarnings = data.capability_warnings;
    }
    ui.metaLine.classList.remove('d-none');
    renderMetaLine(ui.metaLine, turn.meta);
}

export function applyDeltaEvent(turn, ui, data) {
    const piece = extractStreamToken(data);
    if (!piece) {
        return;
    }
    ui.typingEl.remove();
    turn.answerText += piece;
    renderSafeMarkdown(ui.markdownEl, turn.answerText);
    scrollToBottom();
}

export function applyCitationsEvent(turn, _ui, data) {
    if (Array.isArray(data.citations)) {
        turn.citations = data.citations;
    }
    if (Array.isArray(data.unverified_citation_ids)) {
        turn.unverifiedCitationIds = data.unverified_citation_ids;
    }
}

export function applySafetyEvent(turn, _ui, data) {
    turn.safety = data.safety && typeof data.safety === 'object' ? data.safety : data;
}

function applyDoneMetadata(turn, data) {
    if (typeof data.persisted === 'boolean') {
        turn.meta.persisted = data.persisted;
        state.currentConversationPersisted = data.persisted;
    }
    if (typeof data.latency_ms === 'number') {
        turn.meta.latency_ms = data.latency_ms;
    }
    if (data.conversation_id) {
        state.currentConversationId = String(data.conversation_id);
    }
}

export function applyDoneEvent(turn, _ui, data) {
    if (typeof data.answer === 'string' && !turn.answerText) {
        turn.answerText = data.answer;
    }
    if (Array.isArray(data.medical_terms)) {
        turn.medicalTerms = data.medical_terms;
    }
    if (Array.isArray(data.capability_warnings)) {
        turn.capabilityWarnings = data.capability_warnings;
    }
    applyDoneMetadata(turn, data);
}

export function applyErrorEvent(turn, _ui, data) {
    turn.streamError = typeof data.message === 'string' ? data.message : 'An error occurred during generation.';
}

export function setStreamingUi(isStreaming) {
    els.sendMessageBtn.disabled = isStreaming;
    els.sendMessageBtn.classList.toggle('d-none', isStreaming);
    els.stopStreamBtn.classList.toggle('d-none', !isStreaming);
}

export function abortActiveStream() {
    if (state.activeAbortController) {
        state.activeAbortController.abort();
        state.activeAbortController = null;
    }
    setStreamingUi(false);
}

function isSendableHistoryMessage(msg) {
    return Boolean(msg && typeof msg.content === 'string' && msg.content.length > 0 && ALLOWED_HISTORY_ROLES.has(msg.role));
}

export function buildHistoryPayload() {
    return state.messages
        .slice(-MAX_HISTORY_SENT)
        .filter(isSendableHistoryMessage)
        .map((msg) => ({ role: msg.role, content: msg.content.slice(0, 32000) }));
}

export function buildChatRequestPayload(query, historyBeforeTurn) {
    return {
        query,
        conversation_id: state.currentConversationId,
        history: historyBeforeTurn,
        search_web: Boolean(els.webSearchCheck.checked),
        persist: shouldPersistCurrentTurn(),
        stream: true,
        document_context: state.documentContext,
        document_is_ocr: Boolean(state.documentIsOcr),
    };
}

export function createInitialTurnState() {
    return {
        answerText: '',
        meta: {},
        citations: [],
        unverifiedCitationIds: [],
        medicalTerms: [],
        capabilityWarnings: [],
        safety: null,
        streamError: null,
        aborted: false,
    };
}

export function prepareChatTurnUI(query) {
    appendUserMessage(query, new Date());
    state.messages.push({ role: 'user', content: query, created_at: new Date().toISOString() });
    els.userInput.value = '';
    resizeTextarea(els.userInput);

    const { container: aiContainer, body: aiBody } = createMessageShell('ai', new Date());
    const metaLine = el('div', 'model-meta-line d-none');
    const markdownEl = el('div', 'markdown-content');
    const typingEl = createTypingIndicator();
    aiBody.append(metaLine, typingEl, markdownEl);
    els.chatMessages.appendChild(aiContainer);
    scrollToBottom();

    const controller = new AbortController();
    state.activeAbortController = controller;
    setStreamingUi(true);
    setStatus('Generating response...', false);
    return { aiContainer, aiBody, metaLine, markdownEl, typingEl, controller };
}

function applyJsonLists(turn, data) {
    turn.citations = Array.isArray(data.citations) ? data.citations : [];
    turn.unverifiedCitationIds = Array.isArray(data.unverified_citation_ids) ? data.unverified_citation_ids : [];
    turn.medicalTerms = Array.isArray(data.medical_terms) ? data.medical_terms : [];
    turn.capabilityWarnings = Array.isArray(data.capability_warnings) ? data.capability_warnings : [];
}

function applyJsonChatResponse(turn, ui, data) {
    ui.typingEl.remove();
    turn.answerText = typeof data.answer === 'string' ? data.answer : '';
    turn.meta = {
        model_id: data.model_id,
        backend_mode: data.backend_mode,
        latency_ms: data.latency_ms,
        persisted: Boolean(data.persisted),
    };
    if (data.conversation_id) {
        state.currentConversationId = String(data.conversation_id);
    }
    state.currentConversationPersisted = Boolean(data.persisted);
    applyJsonLists(turn, data);
    turn.safety = data.safety || null;
}

async function handleChatHttpResponse(response, turn, ui, sseHandlers, onUnauthorized) {
    if (response.status === 401) {
        ui.aiContainer.remove();
        onUnauthorized();
        return false;
    }
    if (!response.ok) {
        throw new Error(await readErrorMessage(response));
    }
    const contentType = (response.headers.get('content-type') || '').toLowerCase();
    if (contentType.includes('text/event-stream')) {
        await parseSseStream(response, sseHandlers);
    } else {
        applyJsonChatResponse(turn, ui, await response.json());
    }
    return true;
}

export async function executeChatTurnRequest(requestBody, turn, ui, sseHandlers, onUnauthorized) {
    try {
        const response = await apiFetch('/chat', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                Accept: 'text/event-stream, application/json',
            },
            body: JSON.stringify(requestBody),
            signal: ui.controller.signal,
        });
        return await handleChatHttpResponse(response, turn, ui, sseHandlers, onUnauthorized);
    } catch (err) {
        if (err && err.name === 'AbortError') {
            turn.aborted = true;
        } else {
            turn.streamError = errorText(err, 'Network error communicating with server.');
        }
        return true;
    } finally {
        ui.typingEl.remove();
        if (state.activeAbortController === ui.controller) {
            state.activeAbortController = null;
        }
        setStreamingUi(false);
    }
}

function shouldFetchMedicalTerms(turn) {
    if (!turn.answerText || turn.aborted || turn.capabilityWarnings.length > 0) {
        return false;
    }
    return !(turn.safety && turn.safety.is_emergency_red_flag);
}

async function finalizeTurnMedicalTerms(turn, ui, onUnauthorized) {
    if (turn.medicalTerms.length > 0) {
        highlightTermsWithTreeWalker(ui.markdownEl, turn.medicalTerms);
        renderTermsSummary(ui.aiBody, turn.medicalTerms);
        return;
    }
    if (!shouldFetchMedicalTerms(turn)) {
        return;
    }
    const detected = await fetchAndHighlightTerms(ui.markdownEl, turn.answerText, onUnauthorized);
    if (detected.length > 0) {
        renderTermsSummary(ui.aiBody, detected);
    }
}

export async function finalizeChatTurnUI(turn, ui, callbacks) {
    if (turn.streamError) {
        renderTurnStreamError(ui.aiBody, turn.streamError, Boolean(turn.answerText));
        setStatus('Error occurred', true);
        return;
    }
    if (Object.keys(turn.meta).length > 0) {
        ui.metaLine.classList.remove('d-none');
        renderMetaLine(ui.metaLine, turn.meta);
    }
    renderSafeMarkdown(ui.markdownEl, turn.answerText);
    appendStoppedNoteIfNeeded(ui.aiBody, turn.aborted);
    renderSafetyInto(ui.aiBody, turn.safety);
    renderCitationsInto(ui.aiBody, turn.citations, turn.unverifiedCitationIds);
    await finalizeTurnMedicalTerms(turn, ui, callbacks.onUnauthorized);
    renderCapabilityWarningsInto(ui.aiBody, turn.capabilityWarnings);
    if (turn.answerText) {
        state.messages.push({ role: 'assistant', content: turn.answerText, created_at: new Date().toISOString() });
    }
    if (turn.meta.persisted && canPersist()) {
        await callbacks.onReloadConversations();
    }
    setStatus(turn.aborted ? 'Stopped' : 'Ready', false);
    scrollToBottom();
}
