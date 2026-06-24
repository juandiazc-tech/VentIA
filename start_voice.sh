#!/bin/bash
# ─────────────────────────────────────────────────────────────────────────────
# Arranca el voice client (micrófono → chat del proyecto → voz).
# Crea el entorno virtual e instala dependencias la primera vez.
#
# Uso:  bash start_voice.sh
# Requisitos del sistema: espeak, arecord  (ya instalados)
# El backend (main.py) debe estar corriendo en http://localhost:7000
# ─────────────────────────────────────────────────────────────────────────────
set -e

# Ubicarse en la carpeta del proyecto (donde está este script)
cd "$(dirname "$0")"

VENV=".venv"

# Crear el venv + instalar dependencias si aún no existe
if [ ! -d "$VENV" ]; then
    echo "→ Creando entorno virtual en $VENV ..."
    python3 -m venv "$VENV"
    "$VENV/bin/pip" install --upgrade pip
    echo "→ Instalando dependencias desde requirements.txt ..."
    "$VENV/bin/pip" install vosk==0.3.45 "python-socketio[client]==5.16.3"
fi

# Lanzar el voice client
echo "→ Iniciando voice client (Ctrl+C para salir) ..."
exec "$VENV/bin/python3" python/voice_client.py
