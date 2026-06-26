import json
import os
import subprocess
import threading
import time

import socketio
from vosk import Model, KaldiRecognizer

# =========================
# CONFIGURACION
# =========================

MODEL_PATH   = os.path.join(os.path.dirname(__file__), "model-es")  # modelo Vosk en español (dentro del proyecto)
# Candidatos de micrófono en orden de preferencia. Se prueba cada uno al arrancar
# y se usa el primero que responda. Ver dispositivos disponibles con: arecord -l
MIC_CANDIDATES = [
    "hw:0,0",                            # card 0 por número — estable aunque cambie el nombre
    "hw:CARD=UACDemoV10,DEV=0",          # USB Audio mic (UACDemoV1.0)
    "hw:CARD=CAMERA,DEV=0",              # USB2.0 PC CAMERA (nombre alternativo)
    "plughw:0,0",                        # card 0 con resampling ALSA (fallback)
    "plughw:CARD=ArduinoImolaHPH,DEV=0", # Arduino built-in mic (card 1)
]
# El mic USB captura a 48kHz nativamente; Vosk necesita 16kHz.
# Capturamos a la tasa nativa del device y convertimos en Python para mayor calidad.
MIC_NATIVE_RATE = 48000   # tasa de captura real del hw:CAMERA
SAMPLE_RATE     = 16000   # tasa que Vosk espera
BACKEND_URL  = "http://localhost:7000"           # donde corre main.py
VOICE        = "es-la"                           # voz de espeak
DEBOUNCE     = 2.0                               # segundos mínimos entre frases iguales

# =========================
# SOCKET.IO
# =========================

sio = socketio.Client(reconnection=True, reconnection_attempts=0, logger=False, engineio_logger=False)

_chunks        = []
_chunks_lock   = threading.Lock()
_esperando     = False  # True mientras el LLM está respondiendo


HEARTBEAT_SECS = 3  # cada cuánto avisamos al backend que la voz sigue viva


def _heartbeat_loop():
    """Manda 'voice_alive' al backend mientras haya conexión.

    El backend lo usa para mostrar el icono de micrófono en la matriz LED
    (se turna con la cara) solo mientras este cliente esté corriendo.
    """
    while True:
        try:
            if sio.connected:
                sio.emit("voice_alive", {})
        except Exception:
            pass
        time.sleep(HEARTBEAT_SECS)


def web(msg, level="info", avatar=""):
    """Refleja un mensaje en el panel Console de la interfaz web.

    Lo envía al backend con el evento `voice_log`; main.py lo re-emite a
    todos los clientes web con el mismo formato. Si se pasa `avatar`, el
    backend cambia la animación del ventilador al estado indicado.
    """
    try:
        if sio.connected:
            text = msg
            if avatar:
                # Incrustamos el estado del avatar como prefijo del propio texto.
                # El framework puede descartar campos extra del payload, pero el
                # texto de 'msg' siempre sobrevive (se ve verbatim en los logs),
                # así que este marcador llega seguro al backend.
                text = f"[avatar:{avatar}] {msg}"
            payload = {"level": level.upper(), "msg": text}
            if avatar:
                payload["avatar"] = avatar   # vía rápida si el campo sí sobrevive
            sio.emit("voice_log", payload)
    except Exception:
        pass


def set_avatar(estado):
    """Pide al backend cambiar la animación del ventilador (saludar/escuchar/hablar).

    Usa el evento dedicado 'avatar_state', que main.py maneja en on_avatar →
    _set_avatar(). Es la vía explícita y robusta (no depende de un mensaje de
    log). Se llama, p. ej., justo después de que espeak termina de hablar para
    volver al avatar ESCUCHAR.
    """
    try:
        if sio.connected:
            sio.emit("avatar_state", {"state": estado})
    except Exception:
        pass


# --- Eventos del backend ---

@sio.on("connect")
def _on_connect():
    print("✅ Conectado al backend\n")
    web("Cliente de voz conectado")


@sio.on("disconnect")
def _on_disconnect():
    print("⚠️  Desconectado del backend — reconectando...")


@sio.on("response")
def _on_response(data):
    with _chunks_lock:
        _chunks.append(data)
    print(data, end="", flush=True)


@sio.on("stream_end")
def _on_stream_end(_data):
    global _esperando
    with _chunks_lock:
        texto = "".join(_chunks)
        _chunks.clear()
    print()

    # Refleja en la Console de la web lo mismo que va a reproducir el parlante,
    # por la vía 'voice_log' (la única que confirmamos que llega siempre).
    if texto.strip():
        web(f"ArmonIA: {texto.strip()}")
    else:
        # Si llega aquí vacío, no se acumularon chunks 'response' → el problema
        # está en la recepción del stream, no en la Console.
        web("ArmonIA: (respuesta vacía — no llegaron chunks 'response')", "warning")

    def _reproducir():
        global _esperando
        hablar(texto)
        _esperando = False
        # El parlante terminó de hablar: pedimos al ventilador el avatar ESCUCHAR.
        # Lo mandamos por DOS vías para asegurar que llegue:
        #  1) evento dedicado 'avatar_state' (main.py → on_avatar)
        #  2) marcador 'avatar' dentro de 'voice_log' (vía confirmada que sí llega)
        set_avatar("escuchar")
        web("Respuesta reproducida — escuchando de nuevo...", avatar="escuchar")
        print("\nEscuchando...\n")

    # Hilo separado para no bloquear el loop de socket.io:
    # el emit("avatar") debe enviarse DESPUÉS de que espeak termine,
    # y con el hilo del evento libre para procesar envíos.
    threading.Thread(target=_reproducir, daemon=True).start()


@sio.on("llm_error")
def _on_llm_error(data):
    global _esperando
    _esperando = False
    print(f"\n❌ Error LLM: {data.get('error')}\n")
    web(f"Error LLM: {data.get('error')}", "error")
    hablar("Ocurrió un error al procesar tu mensaje.")
    print("\nEscuchando...\n")


@sio.on("fan_ok")
def _on_fan_ok(data):
    print(f"\n✅ Ventilador — {data.get('cmd')} ejecutado")


@sio.on("fan_error")
def _on_fan_error(data):
    print(f"\n❌ Ventilador — error en {data.get('cmd')}: {data.get('error')}")


# =========================
# TTS
# =========================

def _probe_mic(device):
    """Devuelve (ok, native_rate) — prueba a 48kHz primero, luego a 16kHz."""
    for rate in (48000, 16000):
        try:
            r = subprocess.run(
                ["arecord", "-D", device, "-d", "1", "-f", "S16_LE",
                 "-r", str(rate), "-c", "1", "/dev/null"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=4,
            )
            if r.returncode == 0:
                return True, rate
        except Exception:
            pass
    return False, None


def _find_mic():
    """Prueba MIC_CANDIDATES en orden; devuelve (device, native_rate) o (None, None)."""
    for device in MIC_CANDIDATES:
        print(f"  Probando micrófono: {device} ...", end=" ", flush=True)
        ok, rate = _probe_mic(device)
        if ok:
            print(f"OK ({rate}Hz)")
            return device, rate
        print("no disponible")
    return None, None


def hablar(texto):
    if not texto.strip():
        return
    print(f"\n🔊 Respondiendo...")
    subprocess.run(["espeak", "-v", VOICE, texto], stderr=subprocess.DEVNULL)


# =========================
# MAIN
# =========================

def main():
    global _esperando

    print("=" * 50)
    print("  VOICE CLIENT — Ventilador AI")
    print("=" * 50)

    # Latido para que la matriz LED muestre el icono de voz mientras corremos
    threading.Thread(target=_heartbeat_loop, daemon=True).start()

    # Conectar al backend (reintenta indefinidamente)
    print(f"\nConectando a {BACKEND_URL}...")
    conectado = False
    while not conectado:
        try:
            sio.connect(BACKEND_URL)
            conectado = True
        except Exception as e:
            print(f"  Reintentando en 3s... ({e})")
            time.sleep(3)

    # Cargar modelo Vosk
    print("\nCargando modelo Vosk...")
    model = Model(MODEL_PATH)
    rec   = KaldiRecognizer(model, SAMPLE_RATE)
    rec.SetWords(True)
    print("Modelo OK")
    web("Modelo Vosk cargado")

    ultimo_texto  = ""
    ultimo_tiempo = 0.0

    # Bucle externo: detecta mic, graba, y si se desconecta busca otro (hot-swap).
    audio = None
    try:
        while True:
            # --- Detectar micrófono (espera hasta que haya uno) ---
            mic_device, native_rate = None, None
            while mic_device is None:
                print("\nDetectando micrófono...")
                mic_device, native_rate = _find_mic()
                if mic_device is None:
                    msg = "⚠️ Sin micrófono — conecta uno y espera 5s..."
                    print(msg)
                    web(msg, "warning")
                    time.sleep(5)

            print(f"\nUsando micrófono: {mic_device} @ {native_rate}Hz → {SAMPLE_RATE}Hz")

            # Saludar ANTES de abrir arecord: si espeak y arecord corren simultáneamente
            # el pipe se llena en <1s, ALSA dispara un XRUN y arecord termina solo.
            set_avatar("hablar")
            hablar("¡Hola! Soy ArmonIA. Ya estoy escuchando, dime lo que necesites.")
            set_avatar("escuchar")

            cmd_audio = [
                "arecord", "-D", mic_device,
                "-f", "S16_LE", "-r", str(native_rate), "-c", "1", "-t", "raw",
            ]
            audio = subprocess.Popen(cmd_audio, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

            time.sleep(1)
            if audio.poll() is not None:
                err = audio.stderr.read().decode(errors="replace").strip()
                web(f"❌ Falló al abrir {mic_device}: {err}", "error")
                audio = None
                time.sleep(3)
                continue  # reintenta detectar otro mic

            rec.Reset()  # limpia el estado de Vosk al cambiar de mic
            chunk_bytes = int(native_rate * 0.25) * 2
            sin_audio_cnt = 0
            print("\nHabla normalmente...\n")
            web(f"🎙️ Micrófono conectado ({mic_device})", avatar="escuchar")

            # --- Bucle de captura ---
            mic_ok = True
            while mic_ok:
                data = audio.stdout.read(chunk_bytes)
                if not data:
                    sin_audio_cnt += 1
                    if sin_audio_cnt % 20 == 0 and audio.poll() is not None:
                        web(f"🔌 Micrófono desconectado ({mic_device}) — buscando otro...", "warning")
                        mic_ok = False
                    continue
                sin_audio_cnt = 0

                # Downsample 48kHz→16kHz (ratio 3:1 exacto) sin dependencias externas
                if native_rate != SAMPLE_RATE:
                    import struct
                    ratio = native_rate // SAMPLE_RATE
                    n = len(data) // 2
                    samples = struct.unpack_from(f'<{n}h', data)
                    data = struct.pack(f'<{len(samples[::ratio])}h', *samples[::ratio])

                if rec.AcceptWaveform(data):
                    texto = json.loads(rec.Result()).get("text", "").strip()
                    if not texto:
                        continue
                    ahora = time.time()
                    if texto == ultimo_texto and ahora - ultimo_tiempo < DEBOUNCE:
                        continue
                    ultimo_texto  = texto
                    ultimo_tiempo = ahora
                    if _esperando:
                        print(f"⏳ Ignorado (respondiendo): '{texto}'")
                        web(f"Ignorado (aún respondiendo): {texto}", "warning")
                        continue
                    print(f"\n{'='*50}\n🎙️  TÚ: {texto}\n{'='*50}\n")
                    web(f"TÚ: {texto}")
                    _esperando = True
                    with _chunks_lock:
                        _chunks.clear()
                    sio.emit("voice_prompt", {"prompt": texto})
                else:
                    txt_parcial = json.loads(rec.PartialResult()).get("partial", "").strip()
                    if txt_parcial:
                        print(f"  ESCUCHANDO: {txt_parcial}")

            audio.terminate()
            audio = None
            time.sleep(3)  # pausa antes de buscar nuevo mic

    except KeyboardInterrupt:
        print("\n\nCerrando...")
    finally:
        if audio:
            audio.terminate()
        sio.disconnect()
        print("App cerrada.")


if __name__ == "__main__":
    main()
