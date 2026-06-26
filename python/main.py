# SPDX-FileCopyrightText: Copyright (C) Arduino s.r.l. and/or its affiliated companies
#
# SPDX-License-Identifier: MPL-2.0

import time
import logging
import threading
from arduino.app_bricks.web_ui import WebUI
from arduino.app_utils import App
from fan_controller import FanController
from llm import generate_response, reset_memory, request_stop
import config

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S"
)
log = logging.getLogger(__name__)


class _UILogHandler(logging.Handler):
    """Reenvía cada registro de log a la UI via Socket.IO."""
    def __init__(self):
        super().__init__()
        self._ui = None
        self.setFormatter(logging.Formatter(
            "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
            datefmt="%H:%M:%S"
        ))

    def attach(self, ui_instance):
        self._ui = ui_instance

    def emit(self, record):
        if self._ui is None:
            return
        try:
            self._ui.send_message("log", {
                "level": record.levelname,
                "msg":   self.format(record),
            })
        except Exception:
            pass


_ui_log_handler = _UILogHandler()
logging.getLogger().addHandler(_ui_log_handler)

fan = FanController()
ui  = WebUI()
_ui_log_handler.attach(ui)

# Comandos directos del panel de la UI (sin pasar por el LLM)
FAN_COMMANDS = {
    "power":       lambda f, _: f.power(),
    "play":        lambda f, _: f.play_pause(),
    "next":        lambda f, _: f.next_file(),
    "prev":        lambda f, _: f.prev_file(),
    "loop_all":    lambda f, _: f.loop_all(),
    "loop_one":    lambda f, _: f.loop_one(),
    "bright_up":   lambda f, _: f.bright_up(),
    "bright_down": lambda f, _: f.bright_down(),
    "duration":    lambda f, d: f.duration(int(d.get("secs", 10))),
    "format":      lambda f, _: f.format_storage(),
    "clean":       lambda f, _: f.clean_storage(),
    "play_index":  lambda f, d: f.play_index(int(d.get("index", 0))),
}

FAN_POLL_INTERVAL = 3  # segundos entre refrescos automáticos de estado


def _run_prompt(prompt, from_voice=False):
    """Procesa un prompt con el LLM y transmite la respuesta a la web.

    from_voice=True: el prompt llegó del cliente de voz (micrófono físico), no
    del navegador. En ese caso avisamos a la web con 'remote_prompt' para que
    cree las burbujas del chat (tu texto + "pensando…"); los 'response'/
    'stream_end' que ya se transmiten luego rellenan la respuesta solos. El
    navegador que escribe NO pasa por aquí con from_voice, porque ya creó sus
    burbujas localmente en sendMessage().
    """
    if from_voice:
        ui.send_message("remote_prompt", {"prompt": prompt})

    def _send(event, payload):
        if event == "stream_end" and _voice_active():
            # Cambia el ventilador a "hablar" de forma sincrónica ANTES de enviar
            # stream_end al voice_client: así el fan ya está listo cuando espeak arranca.
            _set_avatar("hablar")
        ui.send_message(event, payload)
        if event == "stream_end" and not _voice_active():
            threading.Thread(target=lambda: _set_avatar("escuchar"), daemon=True).start()

    if not _voice_active():
        threading.Thread(target=lambda: _set_avatar("hablar"), daemon=True).start()
    generate_response(prompt, _send, fan)


def on_prompt(_, data):
    prompt = data.get("prompt", "")
    log.info(f"Usuario: '{prompt}'")
    _run_prompt(prompt, from_voice=False)


def on_voice_prompt(_, data):
    """Prompt enviado por el cliente de voz (voice_client.py).

    Usa un evento dedicado en vez de un campo extra en el payload de 'prompt',
    porque el framework puede descartar campos extra pero nunca el nombre del
    evento (igual que 'voice_log'/'voice_alive'). Así la web siempre se entera.
    """
    prompt = data.get("prompt", "")
    log.info(f"Usuario (voz): '{prompt}'")
    _run_prompt(prompt, from_voice=True)


def on_commands(_, data):
    command = data.get("command", "")
    log.info(f"Comando UI: {command}")
    try:
        if command == "clear_chat":
            reset_memory()
            ui.send_message("command_ok", {"command": command})
        elif command == "stop_stream":
            request_stop()
            ui.send_message("command_ok", {"command": command})
        else:
            log.warning(f"Comando desconocido: {command}")
            ui.send_message("command_error", {"command": command, "error": "Unknown command"})
    except Exception as e:
        log.error(f"Error en comando '{command}': {e}")
        ui.send_message("command_error", {"command": command, "error": str(e)})


def on_voice_log(_, data):
    """Re-emite a la UI los mensajes del cliente de voz (voice_client.py).

    Pasa por el logger para que el _UILogHandler los reenvíe a todos los
    clientes web con el mismo formato; el prefijo 🎙️ los distingue.
    Si trae el campo 'avatar', cambia la animación del ventilador.
    """
    raw_msg = str(data.get("msg", ""))
    avatar = data.get("avatar", "")

    # El estado del avatar puede venir como campo 'avatar' (vía rápida) o
    # incrustado como prefijo '[avatar:estado] ...' en el propio texto, que
    # es la vía robusta porque el texto de 'msg' siempre sobrevive aunque el
    # framework descarte campos extra del payload. Lo extraemos y lo quitamos
    # del texto para que la consola se vea limpia.
    if raw_msg.startswith("[avatar:") and "]" in raw_msg:
        end = raw_msg.index("]")
        marker = raw_msg[len("[avatar:"):end]
        if not avatar:
            avatar = marker
        raw_msg = raw_msg[end + 1:].lstrip()

    msg = "🎙️ VOZ: " + raw_msg
    level = str(data.get("level", "INFO")).upper()
    log.log(getattr(logging, level, logging.INFO), msg)

    if avatar in ("saludar", "escuchar", "hablar"):
        log.info(f"Avatar solicitado vía voice_log: {avatar}")
        threading.Thread(target=lambda: _set_avatar(avatar), daemon=True).start()


def on_avatar(_, data):
    """Cambia la animación del ventilador al estado solicitado por cualquier cliente.

    Emitido por voice_client.py alrededor del espeak (hablar) y después de él
    (escuchar), y puede usarse desde cualquier cliente futuro.
    """
    estado = data.get("state", "")
    if estado in ("saludar", "escuchar", "hablar"):
        log.info(f"Avatar solicitado: {estado}")
        threading.Thread(target=lambda: _set_avatar(estado), daemon=True).start()


def on_fan_command(_, data):
    cmd = data.get("cmd", "")
    log.info(f"Comando directo ventilador: {cmd}")
    try:
        action = FAN_COMMANDS.get(cmd)
        if action is None:
            log.warning(f"Comando de ventilador desconocido: {cmd}")
            ui.send_message("fan_error", {"cmd": cmd, "error": "Unknown command"})
            return
        action(fan, data)
        ui.send_message("fan_ok", {"cmd": cmd})
    except Exception as e:
        log.error(f"Error en fan_command '{cmd}': {e}")
        ui.send_message("fan_error", {"cmd": cmd, "error": str(e)})


def _emit_state():
    """Reconecta al ventilador para obtener estado fresco y lo emite a la UI."""
    state = fan.force_refresh()
    ui.send_message("fan_state", state)
    return state


def on_fan_refresh(_, data):
    """Refresco manual de lista de archivos y estado solicitado desde la UI."""
    log.info("Refresco de estado del ventilador solicitado")
    _emit_state()


def _state_poller():
    """Emite el estado del ventilador cada FAN_POLL_INTERVAL segundos.

    En la primera conexión exitosa: enciende el ventilador si está en standby
    y manda el clip de bienvenida una sola vez. No vuelve a interferir después.
    """
    welcome_sent = False
    while True:
        try:
            state = fan.fetch_state()
            ui.send_message("fan_state", state)
            if not welcome_sent and state.get("connected"):
                welcome_sent = True  # Marcar ya para no re-entrar y evitar spam de power
                power_state = state.get("power")
                log.info(f"Estado de energía detectado al conectar: '{power_state}'")
                if power_state in ("standby", "unknown", None):
                    log.info("Ventilador apagado/inactivo — encendiendo automáticamente")
                    try:
                        fan.power()
                        time.sleep(4)  # Esperar que el ventilador arranque
                        # Reconectar para obtener lista de archivos real post-encendido
                        fresh = fan.force_refresh()
                        files = fresh.get("files", [])
                        log.info(f"Archivos post-encendido ({len(files)}): {files}")
                    except Exception as e:
                        log.warning(f"Error en secuencia de encendido: {e}")
                        files = state.get("files", [])
                else:
                    files = state.get("files", [])
                log.info(f"Archivos disponibles para avatar: {files}")
                _set_avatar("saludar", files=files)
        except Exception as e:
            log.error(f"Error en el poller de estado: {e}")
            ui.send_message("fan_state", {"connected": False})
        time.sleep(FAN_POLL_INTERVAL)


def _norm_filename(name: str) -> str:
    base = name.replace("\x00", "").strip().upper()
    if "." in base:
        base = base.rsplit(".", 1)[0]
    return base


def _set_avatar(estado: str, files: list = None):
    """Cambia la animación del ventilador al estado de ArmonIA dado.

    estado: 'saludar' | 'escuchar' | 'hablar'
    files:  lista de archivos ya obtenida; si es None se obtiene vía fetch_state().
            Pasarla evita reconectar al ventilador innecesariamente.
    """
    file_map = {
        "saludar":  config.FAN_FILE_SALUDAR,
        "escuchar": config.FAN_FILE_ESCUCHAR,
        "hablar":   config.FAN_FILE_HABLAR,
    }
    target = file_map.get(estado, "").strip()
    if not target:
        return False
    try:
        if files is None:
            state = fan.fetch_state()
            if not state.get("connected"):
                return False
            files = state.get("files", [])
        if not files:
            return False
        target_n = _norm_filename(target)
        idx = next((i for i, n in enumerate(files) if _norm_filename(n) == target_n), None)
        if idx is None:
            idx = next(
                (i for i, n in enumerate(files)
                 if target_n in _norm_filename(n) or _norm_filename(n) in target_n),
                None,
            )
        if idx is None:
            log.warning(f"Avatar '{target}' ({estado}) no encontrado en ventilador: {files}")
            return False
        fan.play_index(idx)
        time.sleep(0.3)
        fan.loop_one()
        log.info(f"Avatar {estado}: '{files[idx]}' (índice {idx})")
        return True
    except Exception as e:
        log.warning(f"Error al cambiar avatar a '{estado}': {e}")
        return False


# ---------------------------------------------------------------------------
# Matriz LED — mostrar imagen de bienvenida al inicio
# ---------------------------------------------------------------------------

_MATRIX_ROWS = 8
_MATRIX_COLS = 13

# Carita sonriente 8×13, brillo 0-7, orden fila-mayor (104 bytes)
_WELCOME_FRAME = bytes([
    0, 0, 0, 7, 7, 7, 7, 7, 7, 7, 0, 0, 0,  # fila 0: borde superior
    0, 0, 7, 0, 0, 0, 0, 0, 0, 0, 7, 0, 0,  # fila 1
    0, 7, 0, 0, 7, 0, 0, 0, 7, 0, 0, 7, 0,  # fila 2: ojos
    0, 7, 0, 0, 0, 0, 0, 0, 0, 0, 0, 7, 0,  # fila 3
    0, 7, 0, 7, 0, 0, 0, 0, 0, 7, 0, 7, 0,  # fila 4: comisuras sonrisa
    0, 7, 0, 0, 7, 0, 0, 0, 7, 0, 0, 7, 0,  # fila 5: sonrisa
    0, 0, 7, 0, 0, 7, 7, 7, 0, 0, 7, 0, 0,  # fila 6: base sonrisa
    0, 0, 0, 7, 7, 7, 7, 7, 7, 7, 0, 0, 0,  # fila 7: borde inferior
])


# Micrófono 8×13, brillo 0-7 — se muestra alternando con la cara cuando la voz está activa
_MIC_FRAME = bytes([
    0, 0, 0, 0, 0, 7, 7, 7, 0, 0, 0, 0, 0,  # fila 0: cápsula (arriba)
    0, 0, 0, 0, 7, 7, 7, 7, 7, 0, 0, 0, 0,  # fila 1
    0, 0, 0, 0, 7, 7, 7, 7, 7, 0, 0, 0, 0,  # fila 2: cuerpo cápsula
    0, 0, 0, 0, 7, 7, 7, 7, 7, 0, 0, 0, 0,  # fila 3
    0, 0, 0, 0, 0, 7, 7, 7, 0, 0, 0, 0, 0,  # fila 4
    0, 0, 0, 0, 0, 0, 7, 0, 0, 0, 0, 0, 0,  # fila 5: vástago
    0, 0, 0, 0, 7, 7, 7, 7, 7, 0, 0, 0, 0,  # fila 6: base
    0, 0, 0, 7, 7, 7, 7, 7, 7, 7, 0, 0, 0,  # fila 7: pie
])

# Estado de la voz: el voice client manda 'voice_alive' periódicamente.
# Si el último latido es reciente, consideramos la voz activa.
VOICE_TIMEOUT = 8          # segundos sin latido tras los que la voz se da por inactiva
_last_voice_beat = 0.0     # time.time() del último latido recibido
_mic_was_active  = False   # estado anterior del mic para detectar cambios


def on_voice_alive(_, data):
    """Latido del cliente de voz: marca la voz como activa y notifica cambios de estado."""
    global _last_voice_beat, _mic_was_active
    _last_voice_beat = time.time()
    if not _mic_was_active:
        _mic_was_active = True
        log.info("🎙️ Micrófono conectado y escuchando")


def _voice_active():
    now_active = (time.time() - _last_voice_beat) < VOICE_TIMEOUT
    global _mic_was_active
    if _mic_was_active and not now_active:
        _mic_was_active = False
        log.warning("🎙️ Micrófono desconectado")
    return now_active


def _show_default_image_on_matrix():
    try:
        from arduino.app_utils import Bridge
    except ImportError:
        log.warning("arduino.app_utils no disponible — no se muestra imagen en matriz LED")
        return

    # App.run() inicializa el Bridge; reintentamos hasta que responda
    _BLANK = bytes(_MATRIX_ROWS * _MATRIX_COLS)
    for attempt in range(40):
        try:
            Bridge.call("draw", _BLANK)
            log.info(f"Bridge listo (intento {attempt + 1}) — iniciando parpadeo en matriz LED")
            break
        except Exception:
            time.sleep(1)
    else:
        log.warning("Bridge no disponible tras 40 intentos — no se muestra imagen en matriz LED")
        return

    log.info("Parpadeo de matriz LED iniciado")
    while True:
        try:
            # Cara (siempre): un parpadeo
            Bridge.call("draw", _WELCOME_FRAME)
            time.sleep(0.8)
            Bridge.call("draw", _BLANK)
            time.sleep(0.4)
            # Micrófono: solo si la voz está activa → se turnan cara ↔ micro
            if _voice_active():
                Bridge.call("draw", _MIC_FRAME)
                time.sleep(0.8)
                Bridge.call("draw", _BLANK)
                time.sleep(0.4)
        except Exception as e:
            log.warning(f"Error en parpadeo de matriz LED: {e}")
            time.sleep(2)


def _fan_connector():
    """Sondea la conectividad TCP con el ventilador en segundo plano.

    El UNO Q alcanza el ventilador SOLO por WiFi, y esa WiFi la gestiona el
    HOST (NetworkManager). Esta app corre en un contenedor que NO tiene nmcli
    ni acceso a NetworkManager, así que el cambio de red al hotspot del
    ventilador debe hacerse en el host (ver ensure_fan_wifi.sh en la raíz del
    proyecto). Este hilo solo sondea y deja la UI disponible siempre.

    No bloquea el arranque. El clip de bienvenida lo manda el _state_poller
    en su primera vuelta exitosa, evitando fetch_state dobles que resetean
    el archivo actual en el ventilador.
    """
    time.sleep(12)
    intento = 0
    while True:
        intento += 1
        if fan.probe():
            log.info(f"Ventilador alcanzable (intento {intento})")
            return
        log.warning(
            f"Ventilador no alcanzable (intento {intento}); reintentando en "
            f"{config.FAN_GATE_RETRY_SECS}s. Conecta el host por WiFi al hotspot "
            f"'{config.FAN_SSID}' (ejecuta ensure_fan_wifi.sh en el host). "
            f"La UI ya está disponible."
        )
        time.sleep(config.FAN_GATE_RETRY_SECS)


# La conexión al ventilador corre en segundo plano: la UI arranca siempre.
threading.Thread(target=_show_default_image_on_matrix, daemon=True).start()
threading.Thread(target=_fan_connector, daemon=True).start()
threading.Thread(target=_state_poller, daemon=True).start()

ui.on_message("prompt",      on_prompt)
ui.on_message("voice_prompt", on_voice_prompt)
ui.on_message("commands",    on_commands)
ui.on_message("fan_command", on_fan_command)
ui.on_message("fan_refresh", on_fan_refresh)
ui.on_message("voice_log",   on_voice_log)
ui.on_message("voice_alive", on_voice_alive)
ui.on_message("avatar_state", on_avatar)

log.info("App iniciada — esperando conexiones")
App.run()
