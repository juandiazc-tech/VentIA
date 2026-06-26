import os

API_KEY      = os.getenv("API_KEY", "")
BASE_URL     = os.getenv("BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai/")
MODEL_NAME   = os.getenv("MODEL_NAME", "gemini-2.5-flash")
MEMORY_LIMIT = 21  # system prompt + hasta 20 mensajes

# --- Red del ventilador (gate de arranque) ---
FAN_SSID          = os.getenv("FAN_SSID", "3D_42CM_D4A710")  # hotspot del ventilador
FAN_WIFI_PASSWORD = os.getenv("FAN_WIFI_PASSWORD", "")        # solo si el perfil no está guardado
FAN_GATE_RETRY_SECS = 5  # espera entre reintentos mientras no haya ventilador

# Animaciones del avatar de ArmonIA en el ventilador (nombre base del archivo, sin extensión)
FAN_FILE_SALUDAR  = os.getenv("FAN_FILE_SALUDAR",  "saludar")
FAN_FILE_ESCUCHAR = os.getenv("FAN_FILE_ESCUCHAR", "escuchar")
FAN_FILE_HABLAR   = os.getenv("FAN_FILE_HABLAR",   "hablar")
