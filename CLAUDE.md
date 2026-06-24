# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

A generative AI chatbot application built for Arduino UNO Q hardware using the Arduino App Lab platform. The app connects a web UI to any OpenAI-compatible LLM provider (currently Gemini `gemini-2.5-flash`) via streaming WebSockets. It also controls a **holographic LED fan** via TCP — both directly from the UI panel and through LLM tool calling.

## Running the App

This is an Arduino App Lab project — it has no traditional build step or package manager. Deployment is done through the Arduino App Lab interface, not the CLI.

- **Access the UI:** `http://<UNO-Q-IP-ADDRESS>:7000`
- **Configuration:** Credentials are set in `app.yaml` (`API_KEY`, `BASE_URL`, `MODEL_NAME`) and read at runtime via environment variables in `python/config.py`. Never hardcode keys in Python files.

There are no `npm`, `pip install`, or build commands to run locally. The Arduino framework (`arduino.app_bricks.web_ui`, `arduino.app_utils`) is pre-installed on the device.

## Architecture

```
assets/index.html + app.js   ←→ Socket.IO WebSocket ←→ python/main.py
                                                              ↕
                                                        python/llm.py  ←→ LLM API
                                                              ↕
                                                   python/fan_controller.py ←→ Fan (TCP 192.168.4.1:20320)
```

**Configuration** ([python/config.py](python/config.py)):
- Reads `API_KEY`, `BASE_URL`, `MODEL_NAME` from environment variables (injected by the `arduino:cloud_llm` brick from `app.yaml`)
- `MEMORY_LIMIT = 21` (system prompt + up to 20 messages)
- Default provider: Gemini (`https://generativelanguage.googleapis.com/v1beta/openai/`, `gemini-2.5-flash`)

**LLM layer** ([python/llm.py](python/llm.py)):
- Initializes the OpenAI SDK against `BASE_URL` with `API_KEY`
- Owns `chat_memory` — a rolling list capped at `MEMORY_LIMIT` entries
- `reset_memory()` — reloads system prompt and clears history
- `request_stop()` — sets a `threading.Event` that aborts the active stream mid-chunk
- `generate_response(prompt, send_fn, fan)` — two-phase LLM flow:
  1. First stream: accumulates text or tool calls
  2. If tool calls detected: executes them via `_execute_fan_tool()`, then runs a second stream for the confirmation
- Emits `response` chunks, `stream_end`, `fan_ok`/`fan_error`, and `llm_error` events via `send_fn`

**Backend** ([python/main.py](python/main.py)):
- Registers three Socket.IO handlers: `prompt` → `on_prompt`, `commands` → `on_commands`, `fan_command` → `on_fan_command`
- `on_commands` handles `clear_chat` (calls `reset_memory`) and `stop_stream` (calls `request_stop`)
- `on_fan_command` dispatches direct panel buttons to `FanController` without going through the LLM
- Probes fan connectivity at startup in a background thread; emits `fan_status` with `connected: true/false`

**Fan Controller** ([python/fan_controller.py](python/fan_controller.py)):
- `FanController` class — connects to the holographic LED fan at `192.168.4.1:20320` via TCP
- Custom binary protocol: handshake `C0EEB7C9BAA3C0EEBDF9E5B7`, framed packets with header/footer
- Auto-reconnects transparently on connection loss (one retry before raising)
- Background reader thread drains incoming bytes to keep the socket healthy
- Command byte map: `a`=power, `e`=play_pause, `c`=next_file, `d`=prev_file, `h`=loop_all, `g`=loop_one, `m`=bright_up, `l`=bright_down, `j`=format_storage, `k`=clean_storage, `0x43`+secs=duration

**Frontend** ([assets/app.js](assets/app.js)):
- Vanilla JS, no framework — uses the bundled Socket.IO client ([assets/libs/socket.io.min.js](assets/libs/socket.io.min.js))
- Renders markdown via `marked.js` loaded from CDN
- **Fan panel** in the sidebar: direct buttons emit `fan_command` events; visual feedback via `fan-btn-ok`/`fan-btn-err` flash classes and a `fan-status` badge
- Streaming state managed by toggling disabled states on inputs/buttons and showing a blinking-dot animation
- Send button doubles as a Stop button during active streaming (switches icon, emits `stop_stream`)
- Prompt cards on the empty state are hardcoded in [assets/index.html](assets/index.html)

**App configuration** ([app.yaml](app.yaml)):
- Declares two Arduino Bricks: `arduino:web_ui` (serves the `assets/` folder) and `arduino:cloud_llm`
- `API_KEY`, `BASE_URL`, `MODEL_NAME` variables are injected as environment variables into the Python process
- The encoded `API_KEY` value in `app.yaml` is platform-managed — **do not commit plaintext keys; rotate if the repo is ever made public**

**System prompt** ([python/system_prompt.txt](python/system_prompt.txt)):
- Injected as the first message in `chat_memory` on every boot and after `clear_chat`
- Instructs the LLM to use `fan_control` immediately when the user requests fan actions
- Bilingual: respond in the user's language (Spanish/English)

**Voice client** ([python/voice_client.py](python/voice_client.py)):
- Standalone script que captura audio con `arecord` + Vosk STT y se conecta al backend como cliente Socket.IO
- Emite `prompt` con el texto reconocido; escucha `response`/`stream_end` para construir la respuesta completa y reproducirla con `espeak`
- Maneja eventos `fan_ok`/`fan_error`/`llm_error` del backend
- Guarda `_esperando = True` mientras el LLM responde para no enviar nuevos prompts hasta que `stream_end` llegue
- Debounce de 2s para ignorar repeticiones de la misma frase reconocida
- Requiere: `python-socketio[client]`, `vosk`, modelo Vosk español en `python/model-es/`, `arecord` y `espeak` instalados en el sistema
- **No modifica `main.py`** — comparte la misma memoria de chat y los fan tools automáticamente

**Standalone test script** ([python/ventilador.py](python/ventilador.py)):
- CLI menu for testing fan communication directly from the terminal — not used by the main app
- Includes `switch_to_fan_wifi()` using `nmcli` to connect to the fan's hotspot (`3D_42CM_D4A710`)

## Key Behaviors to Know

- **Memory cap:** When `chat_memory` exceeds 21 messages, `chat_memory.pop(1)` removes the oldest non-system message (one message only). The system prompt at index 0 is never removed.
- **Stop streaming:** `request_stop()` sets a `threading.Event`; the active stream loop in `generate_response` checks it each chunk and breaks early. The frontend switches state immediately on `command_ok`; the backend stops within the next chunk boundary.
- **Tool calling flow:** LLM → detects `fan_control` tool call in first stream → `_execute_fan_tool()` runs → result appended to `chat_memory` as `role: tool` → second LLM stream generates confirmation text.
- **Direct fan commands vs LLM fan commands:** The UI panel emits `fan_command` (handled by `on_fan_command`) bypassing the LLM. The LLM path uses `fan_control` tool inside `generate_response`.
- **LLM provider swap:** Edit `BASE_URL` and `MODEL_NAME` in `app.yaml` (or `.env` for local testing). The `openai` SDK is used for all providers. Supported: Groq, Gemini, OpenAI, OpenRouter.
- **Fan connectivity (WiFi only, switched on the host):** The UNO Q reaches the fan **only over WiFi** by joining the fan's hotspot (SSID `3D_42CM_D4A710`, `192.168.4.1`). Ethernet is never used for the fan (it provides the internet for the cloud LLM instead). **The app cannot switch WiFi itself:** it runs inside a Docker container (`ghcr.io/arduino/app-bricks/python-apps-base`) that has no `nmcli` and no D-Bus/NetworkManager socket mounted, so the `No such file or directory: 'nmcli'` errors are a hard architectural limit, not a PATH bug. WiFi is host-managed and the NetworkManager profile persists across reboots. Switching to the fan's hotspot is done on the **host** via [ensure_fan_wifi.sh](ensure_fan_wifi.sh) (`./ensure_fan_wifi.sh` once, or `watch` to keep it connected). Inside the container, `_fan_connector` only **probes** TCP connectivity in a loop and logs an actionable message pointing to the host script; the probe sets the initial `fan-status` badge in the UI.
- **API key:** Set in `app.yaml` under `arduino:cloud_llm.variables.API_KEY`. Rotate if this repo is ever made public.
