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
MIC_DEVICE   = "plughw:CARD=UACDemoV10,DEV=0"   # ajusta con: arecord -l
SAMPLE_RATE  = 16000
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


def web(msg, level="info"):
    """Refleja un mensaje en el panel Console de la interfaz web.

    Lo envía al backend con el evento `voice_log`; main.py lo re-emite a
    todos los clientes web como un `log` normal. Silencioso si no hay conexión.
    """
    try:
        if sio.connected:
            sio.emit("voice_log", {"level": level.upper(), "msg": msg})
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
    _esperando = False
    print()
    hablar(texto)
    web("Respuesta reproducida — escuchando de nuevo...")
    print("\nEscuchando...\n")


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

    # Abrir micrófono con arecord
    cmd_audio = [
        "arecord",
        "-D", MIC_DEVICE,
        "-f", "S16_LE",
        "-r", str(SAMPLE_RATE),
        "-c", "1",
        "-t", "raw",
    ]
    print(f"\nAbriendo micrófono: {MIC_DEVICE}")
    audio = subprocess.Popen(cmd_audio, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    print("\nHabla normalmente...\n")
    web("Micrófono abierto — habla normalmente")

    ultimo_texto  = ""
    ultimo_tiempo = 0.0

    try:
        while True:
            data = audio.stdout.read(4000)
            if not data:
                print("Sin audio...")
                continue

            if rec.AcceptWaveform(data):
                resultado = json.loads(rec.Result())
                texto = resultado.get("text", "").strip()

                if not texto:
                    continue

                ahora = time.time()

                # Descarta repeticiones rápidas (debounce)
                if texto == ultimo_texto and ahora - ultimo_tiempo < DEBOUNCE:
                    continue

                ultimo_texto  = texto
                ultimo_tiempo = ahora

                # No interrumpir al LLM si aún está respondiendo
                if _esperando:
                    print(f"⏳ Aún respondiendo — ignorado: '{texto}'")
                    web(f"Ignorado (aún respondiendo): {texto}", "warning")
                    continue

                print(f"\n{'='*50}")
                print(f"🎙️  TÚ: {texto}")
                print(f"{'='*50}\n")
                web(f"TÚ: {texto}")

                _esperando = True
                with _chunks_lock:
                    _chunks.clear()

                sio.emit("prompt", {"prompt": texto})

            else:
                parcial = json.loads(rec.PartialResult())
                txt_parcial = parcial.get("partial", "").strip()
                if txt_parcial:
                    print(f"  ESCUCHANDO: {txt_parcial}      ", end="\r")

    except KeyboardInterrupt:
        print("\n\nCerrando...")
    finally:
        audio.terminate()
        sio.disconnect()
        print("App cerrada.")


if __name__ == "__main__":
    main()
