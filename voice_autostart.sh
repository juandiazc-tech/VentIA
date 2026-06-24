#!/bin/bash
# ─────────────────────────────────────────────────────────────────────────────
# Espera a que el backend (main.py, Arduino App Lab) esté escuchando en :7000
# y ENTONCES lanza el voice client. Pensado para correr como servicio systemd
# --user en el HOST (el contenedor no tiene micrófono ni arecord/espeak).
#
# Uso:   bash voice_autostart.sh
# Lo dispara normalmente:  systemctl --user start voice-client
# ─────────────────────────────────────────────────────────────────────────────
set -e

cd "$(dirname "$0")"

HOST="localhost"
PORT="7000"

echo "→ Esperando a que el backend responda en ${HOST}:${PORT} ..."
until nc -z "$HOST" "$PORT" 2>/dev/null; do
    sleep 3
done

echo "→ Backend listo en ${HOST}:${PORT}. Lanzando voice client."
exec bash start_voice.sh
