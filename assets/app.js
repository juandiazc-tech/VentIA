// SPDX-FileCopyrightText: Copyright (C) Arduino s.r.l. and/or its affiliated companies
//
// SPDX-License-Identifier: MPL-2.0

const socket = io(`http://${window.location.host}`);

let thinkingMessageElement = null; // To keep track of the thinking message element
let sendButton;
let sendButtonImg;
let quickActionButtonsContainer;
let customPlaceholder;
let lastUserPrompt = ''; // To store the last user prompt

function showError(message) {
    console.log(message);
    const errorBanner = document.getElementById('error-banner');
    const errorMessage = document.getElementById('error-message');
    if (errorBanner && errorMessage) {
        errorMessage.textContent = message;
        errorBanner.style.display = 'block';
    }
}

function hideError() {
    const errorBanner = document.getElementById('error-banner');
    if (errorBanner) {
        errorBanner.style.display = 'none';
    }
}

function removeThinkingMessage() {
    if (thinkingMessageElement && thinkingMessageElement.parentNode) {
        thinkingMessageElement.parentNode.removeChild(thinkingMessageElement);
        thinkingMessageElement = null;
    }
}

function handleResponse(data) {
    const ai_msg = document.getElementById('active-ai-response');
    if (thinkingMessageElement) {
        // First chunk of stream
        const textContent = thinkingMessageElement.querySelector('.text-content');
        if (textContent) {
            textContent.innerHTML = '';
        }
        thinkingMessageElement.classList.remove('thinking-message');
        thinkingMessageElement.dataset.rawText = '';
        thinkingMessageElement = null;
    }

    if (ai_msg) {
        ai_msg.dataset.rawText += data;
        const textContent = ai_msg.querySelector('.text-content');
        if (textContent) {
            textContent.innerHTML = marked.parse(ai_msg.dataset.rawText);
        }
    }
}

function handleStreamEnd() {
    removeThinkingMessage(); // Ensure it's removed if stream ends
    ai_msg = document.getElementById('active-ai-response');
    if (ai_msg) {
        ai_msg.id = '';
    }
    if (sendButton) {
        sendButton.classList.remove('sending-state');
        if (sendButtonImg) {
            sendButtonImg.src = 'img/send.svg';
        }
    }
    updateSendButtonState(); // Update button state after stream ends
    updateClearChatButtonState(); // Update clear chat button state after stream ends
}

function handleCompletedCommand(data) {
    console.log(`Command completed: ${data.command}`);
    const userInput = document.getElementById('user-input'); // Get it once

    if (data.command === 'stop_stream'){
        handleStreamEnd();
        const disclaimer = document.createElement('div');
        disclaimer.className = 'stop-disclaimer';
        disclaimer.textContent = 'You stopped this response';
        document.getElementById('messages').appendChild(disclaimer);

        if (userInput) {
            userInput.value = lastUserPrompt;
            autoExpandInput(userInput);
            updateSendButtonState();
            updatePlaceholderVisibility();
            userInput.focus();
        }
    } else if (data.command === 'clear_chat') {
        document.getElementById('messages').innerHTML = '';
        document.getElementById('empty-chat-container').style.display = 'flex';
        const mainContent = document.querySelector('.main-content');
        if (mainContent) {
            mainContent.classList.remove('chat-active');
        }
        if (userInput) {
            userInput.value = '';
            userInput.style.height = '32px';
        }
        if (quickActionButtonsContainer) {
            quickActionButtonsContainer.style.display = 'none'; // Hide quick action buttons
        }
        lastUserPrompt = '';
        updateSendButtonState();
        updateClearChatButtonState();
        updatePlaceholderVisibility();
        if (userInput) {
            userInput.focus();
        }
    }
}

function handleCommandError(data) {
    const message = `Command error: ${data.command} - ${data.error}`;
    showError(message);
}

function sendClearChatCommand() {
    socket.emit('commands', { command: 'clear_chat' });
}



function handleLLMError(data) {
    const message = `LLM error: ${data.error}`;
    showError(message);
    removeThinkingMessage(); // Ensure it's removed if an error occurs
    if (quickActionButtonsContainer) {
        quickActionButtonsContainer.style.display = 'none'; // Hide quick action buttons
    }
    handleStreamEnd();
}

// --- Fan control ---

function sendFanCommand(cmd, extra) {
    socket.emit('fan_command', Object.assign({ cmd }, extra));
}

function flashFanButton(cmd, result) {
    const cls = result === 'ok' ? 'fan-btn-ok' : 'fan-btn-err';
    document.querySelectorAll(`[data-fan="${cmd}"]`).forEach(btn => {
        btn.classList.add(cls);
        setTimeout(() => btn.classList.remove(cls), 900);
    });
}

function setFanStatus(online) {
    const el = document.getElementById('fan-status');
    if (!el) return;
    el.textContent = online ? 'online' : 'offline';
    el.className = 'fan-status ' + (online ? 'fan-status-online' : '');
}

// --- Estado y archivos del ventilador ---

let lastFanFiles = [];
let lastFreshTs = 0;   // timestamp del último dato fresco recibido del fan
let loopActive = false;

function updateLoopToggle(active) {
    loopActive = !!active;
    const btn = document.getElementById('loop-toggle');
    const lbl = document.getElementById('loop-toggle-label');
    if (!btn || !lbl) return;
    lbl.textContent = loopActive ? 'ON' : 'OFF';
    btn.classList.toggle('fan-btn-active', loopActive);
}

function setVal(id, text, state) {
    const el = document.getElementById(id);
    if (!el) return;
    el.textContent = text;
    el.className = 'fan-state-val' + (state ? ' ' + state : '');
}

function renderFanFiles(files, currentIndex) {
    const list = document.getElementById('fan-files');
    if (!list) return;
    if (!files || files.length === 0) {
        list.innerHTML = '<div class="fan-files-empty">Sin archivos</div>';
        return;
    }
    list.innerHTML = '';
    let playingItem = null;
    files.forEach((name, idx) => {
        const item = document.createElement('div');
        const isPlaying = idx === currentIndex;
        item.className = 'fan-file-item' + (isPlaying ? ' playing' : '');
        item.title = `Reproducir: ${name}`;
        item.innerHTML =
            `<span class="fan-file-idx">${idx}</span>` +
            `<span class="fan-file-name"></span>` +
            `<span class="fan-file-play">&#9654;</span>`;
        item.querySelector('.fan-file-name').textContent = name;
        item.addEventListener('click', () => sendFanCommand('play_index', { index: idx }));
        list.appendChild(item);
        if (isPlaying) playingItem = item;
    });
    if (playingItem) setTimeout(() => playingItem.scrollIntoView({ block: 'nearest', behavior: 'smooth' }), 50);
}

function renderFanState(data) {
    setFanStatus(!!data.connected);
    if (data.connected) {
        lastFreshTs = Date.now();
    }

    const hasStatus = data.power !== undefined;
    setVal('st-power',  hasStatus ? (data.power === 'on' ? 'encendido' : 'standby') : '—',
                        hasStatus ? (data.power === 'on' ? 'on' : 'off') : '');
    setVal('st-play',   hasStatus ? (data.playing ? 'reproduciendo' : 'pausado') : '—',
                        hasStatus ? (data.playing ? 'on' : 'off') : '');
    setVal('st-loop',   hasStatus ? (data.loop ? 'activado' : 'desactivado') : '—',
                        hasStatus ? (data.loop ? 'on' : 'off') : '');
    if (hasStatus) updateLoopToggle(data.loop);
    setVal('st-bright', hasStatus ? data.brightness : '—');

    const files = data.files || [];
    const idx = data.current_index;
    const currentName = (idx !== undefined && files[idx] !== undefined) ? files[idx] : '—';
    setVal('st-file', currentName);

    lastFanFiles = files;
    renderFanFiles(files, idx);
    updateFreshness();
}

function updateFreshness() {
    const el = document.getElementById('st-freshness');
    if (!el) return;
    if (!lastFreshTs) {
        el.textContent = 'sin datos del ventilador';
        el.className = 'fan-freshness';
        return;
    }
    const secs = Math.round((Date.now() - lastFreshTs) / 1000);
    el.textContent = `actualizado hace ${secs}s`;
    el.className = 'fan-freshness' + (secs > 30 ? ' stale' : '');
}

function requestFanRefresh() {
    socket.emit('fan_refresh', {});
    const btn = document.getElementById('fan-files-refresh');
    if (btn) {
        btn.classList.add('spinning');
        setTimeout(() => btn.classList.remove('spinning'), 600);
    }
}

function initFanDrawer() {
    const toggle   = document.getElementById('fan-drawer-toggle');
    const panel    = document.getElementById('fan-panel');
    const backdrop = document.getElementById('fan-drawer-backdrop');
    const closeBtn = document.getElementById('fan-drawer-close');

    function openDrawer() {
        panel.classList.add('open');
        backdrop.classList.add('open');
        toggle && toggle.classList.add('active');
    }
    function closeDrawer() {
        panel.classList.remove('open');
        backdrop.classList.remove('open');
        toggle && toggle.classList.remove('active');
    }

    if (toggle)   toggle.addEventListener('click', () => panel.classList.contains('open') ? closeDrawer() : openDrawer());
    if (backdrop) backdrop.addEventListener('click', closeDrawer);
    if (closeBtn) closeBtn.addEventListener('click', closeDrawer);
    document.addEventListener('keydown', e => { if (e.key === 'Escape') closeDrawer(); });
}

function initFanPanel() {
    document.querySelectorAll('[data-fan]').forEach(btn => {
        btn.addEventListener('click', () => {
            const cmd = btn.dataset.fan;
            const extra = {};
            if (cmd === 'duration') extra.secs  = parseInt(document.getElementById('duration-slider').value, 10);
            sendFanCommand(cmd, extra);
        });
    });

    const loopToggle = document.getElementById('loop-toggle');
    if (loopToggle) {
        loopToggle.addEventListener('click', () => {
            sendFanCommand(loopActive ? 'loop_all' : 'loop_one', {});
        });
    }

    const slider = document.getElementById('duration-slider');
    if (slider) {
        slider.addEventListener('input', () => {
            document.getElementById('duration-display').textContent = slider.value;
        });
    }

    const refreshBtn = document.getElementById('fan-files-refresh');
    if (refreshBtn) {
        refreshBtn.addEventListener('click', requestFanRefresh);
    }

    // Refrescar el contador de "frescura" cada segundo aunque no lleguen datos nuevos.
    setInterval(updateFreshness, 1000);
}

// --- Socket.IO ---

function initSocketIO() {
    socket.on('response', handleResponse);
    socket.on('stream_end', handleStreamEnd);
    socket.on('remote_prompt', handleRemotePrompt);
    socket.on('llm_error', handleLLMError);
    socket.on('command_ok', handleCompletedCommand);
    socket.on('command_error', handleCommandError);

    socket.on('fan_status', data => {
        setFanStatus(data.connected);
    });

    socket.on('fan_state', renderFanState);

    socket.on('fan_ok', data => {
        flashFanButton(data.cmd, 'ok');
        setFanStatus(true);
        if (data.cmd === 'loop_one') updateLoopToggle(true);
        if (data.cmd === 'loop_all') updateLoopToggle(false);
    });

    socket.on('fan_error', data => {
        flashFanButton(data.cmd, 'err');
        setFanStatus(false);
        showError(`Fan error (${data.cmd}): ${data.error}`);
    });

    socket.on('connect', () => {
        console.log("Connected to backend");
    });

    socket.on('disconnect', () => {
        showError("Connection to backend lost. Please refresh the page or check the backend server.");
    });

    socket.on('log', data => {
        const entries = document.getElementById('console-entries');
        if (!entries) return;

        const line = document.createElement('div');
        line.className = 'console-entry console-lvl-' + (data.level || 'INFO').toLowerCase();
        line.textContent = data.msg;
        entries.appendChild(line);

        while (entries.children.length > 300) {
            entries.removeChild(entries.firstChild);
        }

        const panel = document.getElementById('console-panel');
        if (panel && panel.classList.contains('console-collapsed')) {
            const badge = document.getElementById('console-badge');
            if (badge) {
                const n = parseInt(badge.textContent || '0', 10) + 1;
                badge.textContent = n;
                badge.style.display = 'inline-block';
            }
        } else {
            entries.scrollTop = entries.scrollHeight;
        }
    });
}

function autoExpandInput(field) {
    field.style.height = 'auto';
    field.style.height = field.scrollHeight + 'px';
}

function updateSendButtonState() {
    const userInput = document.getElementById('user-input');
    if (userInput && sendButton) {
        if (sendButton.classList.contains('sending-state')) {
            sendButton.classList.remove('disabled');
            sendButton.removeAttribute('disabled');
            return;
        }

        if (userInput.value.trim() === '') {
            sendButton.classList.add('disabled');
            sendButton.setAttribute('disabled', 'disabled');
        } else {
            sendButton.classList.remove('disabled');
            sendButton.removeAttribute('disabled');
        }
    }
}

function updateClearChatButtonState() {
    const messagesContainer = document.getElementById('messages');
    const clearChatButton = document.getElementById('clear-chat-button-header');
    if (messagesContainer && clearChatButton) {
        if (messagesContainer.children.length === 0) {
            clearChatButton.classList.add('disabled');
            clearChatButton.setAttribute('disabled', 'disabled');
        } else {
            clearChatButton.classList.remove('disabled');
            clearChatButton.removeAttribute('disabled');
        }
    }
}

// Pinta en el chat la burbuja del usuario + la burbuja "pensando…" del bot,
// dejando la UI en el mismo estado que tras enviar un prompt. NO emite nada al
// backend: lo usan tanto sendMessage() (que sí emite después) como el handler
// de 'remote_prompt' (cuyo prompt ya lo mandó el cliente de voz).
function renderPromptBubbles(text) {
    hideError();
    document.getElementById('empty-chat-container').style.display = 'none';
    const mainContent = document.querySelector('.main-content');
    if (mainContent) {
        mainContent.classList.add('chat-active');
    }
    lastUserPrompt = text; // Store the prompt

    if (sendButton) {
        sendButton.classList.add('sending-state');
        if (sendButtonImg) {
            sendButtonImg.src = 'img/stop.svg';
        }
    }
    updateSendButtonState();

    if (quickActionButtonsContainer) {
        quickActionButtonsContainer.style.display = 'flex';
    }

    const userMessageDiv = document.createElement('div');
    userMessageDiv.className = 'user-message';
    userMessageDiv.textContent = text;
    document.getElementById('messages').appendChild(userMessageDiv);

    thinkingMessageElement = document.createElement('div');
    thinkingMessageElement.className = 'ai-response thinking-message';
    thinkingMessageElement.id = 'active-ai-response';

    const icon = document.createElement('img');
    icon.src = 'img/ArmonIA-Cara.webp';
    icon.className = 'ai-icon';
    thinkingMessageElement.appendChild(icon);

    const textContent = document.createElement('div');
    textContent.className = 'text-content';
    textContent.innerHTML = '<span class="circular-loader"></span>Thinking<span class="dot-1">.</span><span class="dot-2">.</span><span class="dot-3">.</span>';
    thinkingMessageElement.appendChild(textContent);

    document.getElementById('messages').appendChild(thinkingMessageElement);
    updateClearChatButtonState();
}

function sendMessage(text) {
    const userInput = document.getElementById('user-input');
    if (!text) {
        text = userInput.value;
    }

    userInput.value = '';
    userInput.style.height = '32px';
    updatePlaceholderVisibility();

    renderPromptBubbles(text);

    socket.emit('prompt', { prompt: text });
    userInput.focus();
}

// El cliente de voz (voice_client.py) mandó un prompt; el backend nos avisa
// para que el chat web lo refleje igual que si lo hubieras escrito.
function handleRemotePrompt(data) {
    // Si ya hay una respuesta en curso en esta pestaña, ciérrala antes de
    // empezar la nueva para no dejar una burbuja "pensando…" huérfana.
    if (thinkingMessageElement) {
        removeThinkingMessage();
    }
    renderPromptBubbles(data.prompt || '');
}

function updatePlaceholderVisibility() {
    const userInput = document.getElementById('user-input');
    if (customPlaceholder) {
        if (userInput.value.trim() === '') {
            customPlaceholder.style.display = 'flex';
        } else {
            customPlaceholder.style.display = 'none';
        }
    }
}

document.addEventListener('DOMContentLoaded', () => {
    initSocketIO();
    initFanDrawer();
    initFanPanel();

    const userInput = document.getElementById('user-input');
    sendButton = document.getElementById('send-button');
    sendButtonImg = sendButton ? sendButton.querySelector('img') : null;
    quickActionButtonsContainer = document.getElementById('quick-action-buttons');
    customPlaceholder = document.querySelector('.custom-placeholder');
    const clearChatButton = document.getElementById('clear-chat-button-header');

    // Initial state
    updateSendButtonState();
    updateClearChatButtonState();
    updatePlaceholderVisibility();
    userInput.focus(); // Set initial focus

    // Mic button — Web Speech API
    const micButton = document.getElementById('mic-button');
    if (micButton) {
        const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
        if (SpeechRecognition) {
            const recognition = new SpeechRecognition();
            recognition.lang = 'es-ES';
            recognition.continuous = false;
            recognition.interimResults = false;
            recognition.onresult = (event) => {
                const transcript = event.results[0][0].transcript;
                userInput.value = transcript;
                autoExpandInput(userInput);
                updateSendButtonState();
                updatePlaceholderVisibility();
                sendMessage();
            };
            recognition.onend = () => micButton.classList.remove('listening');
            recognition.onerror = () => micButton.classList.remove('listening');
            micButton.addEventListener('click', () => {
                if (micButton.classList.contains('listening')) {
                    recognition.stop();
                    micButton.classList.remove('listening');
                } else {
                    recognition.start();
                    micButton.classList.add('listening');
                }
            });
        } else {
            micButton.style.opacity = '0.35';
            micButton.title = 'Tu navegador no soporta reconocimiento de voz';
        }
    }

    // Listen for input changes
    userInput.addEventListener('input', () => {
        autoExpandInput(userInput);
        updateSendButtonState();
        updatePlaceholderVisibility();
    });

    // Listen for Enter key press in the input field
    userInput.addEventListener('keydown', (event) => {
        if (event.key === 'Enter' && !event.shiftKey) {
            event.preventDefault();
            // Ensure the send button is not disabled before sending
            if (!sendButton.classList.contains('disabled')) {
                sendMessage();
            }
        }
    });

    // Use a single click handler for the send button, acting as send or stop
    if (sendButton) {
        sendButton.addEventListener('click', (event) => {
            event.preventDefault(); // Prevent default form submission if any
            if (sendButton.classList.contains('disabled')) {
                return;
            } else if (sendButton.classList.contains('sending-state')) {
                socket.emit('commands', { command: 'stop_stream' });
            } else {
                sendMessage();
            }
        });
    }

    clearChatButton.addEventListener('click', (event) => {
        if (clearChatButton.classList.contains('disabled')) {
            event.preventDefault(); // Prevent action if disabled
        } else {
            sendClearChatCommand();
        }
    });

    // Add event listeners for quick action buttons
    if (quickActionButtonsContainer) {
        const quickButtons = quickActionButtonsContainer.querySelectorAll('.quick-action-button');
        quickButtons.forEach(button => {
            button.addEventListener('click', () => {
                if (userInput.value.length > 0 && userInput.value.slice(-1) !== ' ') {
                    userInput.value += ' ';
                }
                userInput.value += button.textContent;
                autoExpandInput(userInput);
                updateSendButtonState();
                updatePlaceholderVisibility();
                userInput.focus();
            });
        });
    }

    document.getElementById('card-1').addEventListener('click', () => sendMessage(document.getElementById('card-1').querySelector('p').textContent));
    document.getElementById('card-2').addEventListener('click', () => sendMessage(document.getElementById('card-2').querySelector('p').textContent));
    document.getElementById('card-3').addEventListener('click', () => sendMessage(document.getElementById('card-3').querySelector('p').textContent));
    document.getElementById('card-4').addEventListener('click', () => sendMessage(document.getElementById('card-4').querySelector('p').textContent));

    const consoleToggle = document.getElementById('console-toggle');
    const consolePanel  = document.getElementById('console-panel');
    const consoleBadge  = document.getElementById('console-badge');
    const consoleIcon   = consoleToggle ? consoleToggle.querySelector('.console-toggle-icon') : null;

    if (consolePanel) consolePanel.classList.add('console-collapsed');

    if (consoleToggle) {
        consoleToggle.addEventListener('click', () => {
            const collapsed = consolePanel.classList.toggle('console-collapsed');
            if (consoleIcon) consoleIcon.textContent = collapsed ? '▲' : '▼';
            if (!collapsed) {
                if (consoleBadge) { consoleBadge.textContent = '0'; consoleBadge.style.display = 'none'; }
                const entries = document.getElementById('console-entries');
                if (entries) entries.scrollTop = entries.scrollHeight;
            }
        });
    }
});