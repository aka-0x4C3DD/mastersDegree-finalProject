// SPDX-License-Identifier: Apache-2.0
// ClinicalGPT Medical Assistant - Hardened Privacy-First Client Entrypoint.

import {
    DEFAULT_DISCLAIMER, apiFetch, cacheElements, canPersist, canUpload, clearFormAndBadgeElements,
    configureMarked, createIcon, el, els, errorText, exportTranscript, fetchAuthorized, generateId,
    hideEmergencyBanner, hideFileUploadModal, hideSessionNotice, requireOk, resetAuthAndDocumentState,
    resizeTextarea, scrollToBottom, setOptionsMenuOpen, setStatus, setupAutoResizeTextarea,
    showSessionNotice, state, updateDocContextBar,
} from './dom-safety.js';
import {
    abortActiveStream, applyCitationsEvent, applyDeltaEvent, applyDoneEvent, applyErrorEvent,
    applyMetaEvent, applySafetyEvent, buildChatRequestPayload, buildHistoryPayload,
    createInitialTurnState, executeChatTurnRequest, finalizeChatTurnUI, prepareChatTurnUI,
} from './sse-stream.js';
import {
    appendDocumentCard, appendErrorMessage, appendSavedConversationMessage, appendUserMessage,
    createMessageShell, createTypingIndicator, openFileUploadModal, renderHistoryList,
    renderWelcomeMessage, storeUploadedDocumentContext, validateUploadFileSelection,
} from './render-cards.js';

const SSE_EVENT_APPLIERS = new Map([
    ['meta', applyMetaEvent],
    ['delta', applyDeltaEvent],
    ['citations', applyCitationsEvent],
    ['safety', applySafetyEvent],
    ['done', applyDoneEvent],
    ['error', applyErrorEvent],
]);

function wipeInMemoryState(noticeMessage) {
    abortActiveStream();
    resetAuthAndDocumentState();
    clearFormAndBadgeElements();
    setOptionsMenuOpen(false);
    hideFileUploadModal();
    updateDocContextBar();
    hideEmergencyBanner();
    renderWelcomeMessage();
    renderHistoryList(onSelectConversation);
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

function renderRoleBadges() {
    els.userDisplayName.textContent = state.auth.display_name || state.auth.user_id || 'Signed-in User';
    els.userRoles.replaceChildren();
    state.auth.roles.forEach((role) => els.userRoles.appendChild(el('span', 'badge text-bg-secondary role-badge', role)));
}

function applyHeaderAuthUI(isOidc, isAuth) {
    els.authModeBadge.textContent = isOidc ? 'OIDC' : 'Local';
    els.signInLink.classList.toggle('d-none', !(isOidc && !isAuth));
    els.userBadge.classList.toggle('d-none', !(isOidc && isAuth));
    els.userBadge.classList.toggle('d-flex', isOidc && isAuth);
    if (isOidc && isAuth) {
        renderRoleBadges();
    }
}

function applyUploadRoleUI(isOidc) {
    const uploadAllowed = canUpload();
    els.uploadFileBtn.disabled = !uploadAllowed;
    els.uploadFileBtn.classList.toggle('disabled', !uploadAllowed);
    els.attachFileBtn.disabled = !uploadAllowed;
    els.attachFileBtn.title = uploadAllowed ? 'Upload file for analysis' : 'Requires uploader or admin role';
    els.uploadRoleNote.classList.toggle('d-none', uploadAllowed || !isOidc);
}

function applyAuthAndRoleUI() {
    const isOidc = state.auth.auth_mode === 'oidc';
    applyHeaderAuthUI(isOidc, Boolean(state.auth.authenticated));
    const showPersistence = canPersist();
    els.persistencePanel.classList.toggle('d-none', !showPersistence);
    els.ephemeralNotice.classList.toggle('d-none', showPersistence);
    if (!showPersistence) {
        els.saveHistoryToggle.checked = false;
    }
    applyUploadRoleUI(isOidc);
}

function createChatSseHandlers(turn, ui) {
    return {
        onEvent(eventName, data) {
            if (!data || typeof data !== 'object') {
                return;
            }
            const applyEvent = SSE_EVENT_APPLIERS.get(eventName);
            if (applyEvent) {
                applyEvent(turn, ui, data);
            }
        },
    };
}

async function handleSendMessage() {
    if (state.activeAbortController) {
        return;
    }
    const query = els.userInput.value.trim();
    if (!query) {
        return;
    }
    const requestBody = buildChatRequestPayload(query, buildHistoryPayload());
    const ui = prepareChatTurnUI(query);
    const turn = createInitialTurnState();
    const shouldFinalize = await executeChatTurnRequest(
        requestBody, turn, ui, createChatSseHandlers(turn, ui), handleUnauthorized
    );
    if (shouldFinalize) {
        await finalizeChatTurnUI(turn, ui, {
            onUnauthorized: handleUnauthorized,
            onReloadConversations: loadConversations,
        });
    }
}

async function handleFileUpload() {
    const file = validateUploadFileSelection();
    if (!file) {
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
        const resp = await fetchAuthorized('/documents', { method: 'POST', body: formData }, handleUnauthorized);
        loadingEl.remove();
        if (!resp) {
            return;
        }
        await requireOk(resp);
        const data = await resp.json();
        appendDocumentCard(data);
        storeUploadedDocumentContext(data, file.name);
        setStatus('Document analyzed', false);
    } catch (err) {
        loadingEl.remove();
        appendErrorMessage(errorText(err, 'Error processing file.'));
        setStatus('Upload failed', true);
    } finally {
        els.fileUploadInput.value = '';
    }
}

function onSelectConversation(conversationId) {
    void loadConversation(conversationId);
}

async function loadConversations() {
    if (!canPersist()) {
        state.conversations = [];
        renderHistoryList(onSelectConversation);
        return;
    }
    try {
        const resp = await fetchAuthorized('/conversations', { method: 'GET' }, handleUnauthorized);
        if (!resp || !resp.ok) {
            return;
        }
        const list = await resp.json();
        state.conversations = Array.isArray(list) ? list : [];
        renderHistoryList(onSelectConversation);
    } catch {
        // Keep UI usable even if history list temporarily fails
    }
}

function applyLoadedConversation(detail, fallbackId) {
    state.currentConversationId = String(detail.conversation_id || fallbackId);
    state.currentConversationPersisted = true;
    state.messages = [];
    els.chatMessages.replaceChildren();
    const msgs = Array.isArray(detail.messages) ? detail.messages : [];
    msgs.forEach(appendSavedConversationMessage);
    if (msgs.length === 0) {
        renderWelcomeMessage();
    }
    renderHistoryList(onSelectConversation);
    scrollToBottom();
    setStatus('Loaded', false);
    if (window.innerWidth < 768) {
        els.sidebar.classList.remove('show');
    }
}

async function loadConversation(conversationId) {
    if (!canPersist()) {
        return;
    }
    abortActiveStream();
    setStatus('Loading conversation...', false);
    try {
        const resp = await fetchAuthorized('/conversations/' + encodeURIComponent(conversationId), { method: 'GET' }, handleUnauthorized);
        if (!resp) {
            return;
        }
        await requireOk(resp);
        applyLoadedConversation(await resp.json(), conversationId);
    } catch (err) {
        appendErrorMessage(errorText(err, 'Failed to load conversation.'));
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
    renderHistoryList(onSelectConversation);
    els.userInput.focus();
    setStatus('New chat', false);
}

async function deletePersistedConversation(convId) {
    try {
        const resp = await fetchAuthorized('/conversations/' + encodeURIComponent(convId), { method: 'DELETE' }, handleUnauthorized);
        if (!resp) {
            return false;
        }
        if (resp.status !== 404) {
            await requireOk(resp);
        }
        await loadConversations();
        return true;
    } catch (err) {
        appendErrorMessage(errorText(err, 'Failed to delete saved conversation on server.'));
        setStatus('Delete failed', true);
        return false;
    }
}

async function clearCurrentChat() {
    if (!window.confirm('Clear the current chat?')) {
        return;
    }
    abortActiveStream();
    const convId = state.currentConversationId;
    if (state.currentConversationPersisted && canPersist() && convId) {
        const deleted = await deletePersistedConversation(convId);
        if (!deleted) {
            return;
        }
    }
    startNewChat();
    setStatus('Chat cleared', false);
}

async function clearAllHistory() {
    if (!canPersist() || !window.confirm('Delete ALL saved encrypted conversations for your account? This cannot be undone.')) {
        return;
    }
    abortActiveStream();
    try {
        const resp = await fetchAuthorized('/conversations', { method: 'DELETE' }, handleUnauthorized);
        if (!resp) {
            return;
        }
        await requireOk(resp);
        state.conversations = [];
        startNewChat();
        renderHistoryList(onSelectConversation);
        setStatus('All history cleared', false);
    } catch (err) {
        appendErrorMessage(errorText(err, 'Could not clear history.'));
        setStatus('Clear failed', true);
    }
}

async function handleSignOut() {
    try {
        await apiFetch('/auth/logout', { method: 'POST' });
    } catch {
        // Wipe client state regardless of network result
    } finally {
        wipeInMemoryState('Signed out. All in-memory conversation data has been cleared.');
        setStatus('Signed out', false);
    }
}

function setServerStatusBadge(iconClasses, text) {
    els.serverStatus.replaceChildren(createIcon(iconClasses), document.createTextNode(text));
}

async function checkServerReadiness() {
    try {
        const readyResp = await apiFetch('/health/ready', { method: 'GET' });
        if (!readyResp.ok) {
            setServerStatusBadge('fas fa-circle text-danger me-1', 'Server Unavailable');
            return;
        }
        const ready = await readyResp.json();
        const isDegraded = ready && ready.status === 'degraded';
        setServerStatusBadge('fas fa-circle me-1 ' + (isDegraded ? 'text-warning' : 'text-success'), isDegraded ? 'Server Degraded' : 'Server Ready');
    } catch {
        setServerStatusBadge('fas fa-circle text-danger me-1', 'Server Disconnected');
    }
}

function updateShowcaseBanner(isShowcase, isSimulated) {
    if (!isShowcase || !els.remoteModeBanner) {
        return;
    }
    els.remoteModeBanner.classList.remove('d-none');
    const bannerText = document.getElementById('remote-mode-banner-text');
    if (bannerText) {
        bannerText.textContent = isSimulated
            ? 'Public showcase mode is active (simulated mock fallback; no live HF token). Ephemeral session — use synthetic non-PHI data only.'
            : 'Public showcase mode is active. Remote inference receives prompts and attached context. Ephemeral session — use synthetic non-PHI data only.';
    }
}

function formatRuntimeBadgeText(info) {
    const mode = String(info.execution_mode || 'local');
    const profile = String(info.model_profile || 'default');
    const suffix = info.simulated_fallback ? ' (simulated)' : '';
    return mode + ' · ' + profile + suffix;
}

function renderHealthBadges(info) {
    if (info.version) {
        els.appVersion.replaceChildren(
            createIcon('fas fa-info-circle me-1'),
            document.createTextNode('ClinicalGPT v' + String(info.version))
        );
    }
    if (info.execution_mode || info.model_profile) {
        els.runtimeInfo.replaceChildren(
            createIcon('fas fa-microchip me-1'),
            document.createTextNode(formatRuntimeBadgeText(info))
        );
    }
}

function updateHealthLabels(info) {
    renderHealthBadges(info);
    if (info.phi_safe_local === false || info.showcase_mode) {
        els.remoteModeBanner.classList.remove('d-none');
    }
    if (info.showcase_mode) {
        updateShowcaseBanner(true, Boolean(info.simulated_fallback));
    }
}

async function loadHealthInfo() {
    try {
        const infoResp = await apiFetch('/health/info', { method: 'GET' });
        if (!infoResp.ok) {
            return;
        }
        const info = await infoResp.json();
        state.capabilities = info;
        updateHealthLabels(info);
    } catch {
        // Optional metadata endpoint
    }
}

function applyLoadedAuthSession(data) {
    const isShowcase = Boolean(data.showcase_mode);
    state.auth = {
        authenticated: Boolean(data.authenticated),
        auth_mode: String(data.auth_mode || 'local_loopback'),
        user_id: data.user_id ? String(data.user_id) : null,
        display_name: data.display_name ? String(data.display_name) : null,
        roles: Array.isArray(data.roles) ? data.roles.map(String) : [],
        persistence_available: Boolean(data.persistence_available),
        persistence_opt_in: false,
        csrf_token: data.csrf_token ? String(data.csrf_token) : null,
        showcase_mode: isShowcase,
    };
    // Always keep Save History unchecked by default on boot.
    els.saveHistoryToggle.checked = false;
    applyAuthAndRoleUI();
    updateShowcaseBanner(isShowcase, Boolean(state.capabilities && state.capabilities.simulated_fallback));
}

function resetUnauthenticatedSession() {
    state.auth.authenticated = false;
    state.auth.auth_mode = 'oidc';
    state.auth.roles = [];
    state.auth.persistence_available = false;
    state.auth.csrf_token = null;
    applyAuthAndRoleUI();
    setStatus('Sign in required', false);
}

async function loadAuthSession() {
    try {
        const resp = await apiFetch('/auth/me', { method: 'GET' });
        if (resp.status === 401) {
            resetUnauthenticatedSession();
            return;
        }
        if (!resp.ok) {
            applyAuthAndRoleUI();
            return;
        }
        applyLoadedAuthSession(await resp.json());
        if (canPersist()) {
            await loadConversations();
        }
        setStatus('Ready', false);
    } catch {
        applyAuthAndRoleUI();
        setStatus('Offline', true);
    }
}

function bindOptionsDropdownEvents() {
    if (!els.optionsDropdownBtn || !els.optionsMenu) {
        return;
    }
    els.optionsDropdownBtn.addEventListener('click', (event) => {
        event.stopPropagation();
        setOptionsMenuOpen(!els.optionsMenu.classList.contains('show'));
    });
    els.optionsMenu.addEventListener('click', () => setOptionsMenuOpen(false));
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

function bindEvents() {
    setupAutoResizeTextarea(els.userInput);
    bindOptionsDropdownEvents();
    els.userInput.addEventListener('keydown', (event) => {
        if (event.key === 'Enter' && !event.shiftKey) {
            event.preventDefault();
            void handleSendMessage();
        }
    });
    els.detachDocBtn.addEventListener('click', () => {
        state.documentContext = null;
        state.documentIsOcr = false;
        state.documentFileName = null;
        updateDocContextBar();
    });
    [
        [els.sendMessageBtn, () => void handleSendMessage()],
        [els.stopStreamBtn, abortActiveStream],
        [els.newChatBtn, startNewChat],
        [els.clearChatBtn, () => void clearCurrentChat()],
        [els.exportChatBtn, exportTranscript],
        [els.clearHistoryBtn, () => void clearAllHistory()],
        [els.uploadFileBtn, openFileUploadModal],
        [els.attachFileBtn, openFileUploadModal],
        [els.uploadFileSubmit, () => void handleFileUpload()],
        [els.signOutBtn, () => void handleSignOut()],
        [els.dismissEmergencyBtn, hideEmergencyBanner],
        [els.dismissSessionNoticeBtn, hideSessionNotice],
        [els.toggleSidebarBtn, () => els.sidebar.classList.toggle('show')],
        [els.closeSidebarBtn, () => els.sidebar.classList.remove('show')],
    ].forEach(([button, handler]) => button.addEventListener('click', handler));
}

async function init() {
    cacheElements();
    configureMarked();
    els.webSearchCheck.checked = false;
    els.saveHistoryToggle.checked = false;
    els.persistentDisclaimerText.textContent = DEFAULT_DISCLAIMER;
    renderWelcomeMessage();
    bindEvents();
    await loadAuthSession();
    await checkServerReadiness();
    await loadHealthInfo();
}

if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', () => void init());
} else {
    void init();
}
