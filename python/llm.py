import os
import json
import logging
import threading
from openai import OpenAI, AuthenticationError, RateLimitError, APIConnectionError, APIStatusError
from config import API_KEY, BASE_URL, MODEL_NAME, MEMORY_LIMIT

log = logging.getLogger(__name__)

client = OpenAI(base_url=BASE_URL, api_key=API_KEY)

chat_memory = []
_stop_event = threading.Event()


def request_stop():
    _stop_event.set()

FAN_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "fan_control",
            "description": (
                "Controla el ventilador LED holográfico. Úsala cuando el usuario pida "
                "encender, apagar, pausar, reproducir, navegar o listar archivos, "
                "reproducir un archivo concreto, o cambiar el brillo del ventilador."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "enum": [
                            "power", "play_pause",
                            "next_file", "prev_file",
                            "loop_all", "loop_one",
                            "bright_up", "bright_down",
                            "list_files", "play_index"
                        ],
                        "description": (
                            "power=encender/apagar, play_pause=reproducir/pausar, "
                            "next_file=siguiente, prev_file=anterior, "
                            "loop_all=bucle todos, loop_one=repetir uno, "
                            "bright_up=subir brillo, bright_down=bajar brillo, "
                            "list_files=consultar qué archivos hay en el ventilador, "
                            "play_index=reproducir un archivo por su número de índice "
                            "(requiere el parámetro 'index')"
                        )
                    },
                    "index": {
                        "type": "integer",
                        "description": (
                            "Índice 0-based del archivo a reproducir. Solo se usa con "
                            "command=play_index. Para reproducir por nombre, llama "
                            "primero a list_files, busca la posición del nombre en la "
                            "lista y pasa ese número aquí."
                        )
                    }
                },
                "required": ["command"]
            }
        }
    }
]


def load_system_prompt():
    try:
        path = os.path.join(os.path.dirname(__file__), "system_prompt.txt")
        with open(path, "r") as f:
            return f.read()
    except Exception:
        log.warning("No se encontró system_prompt.txt, usando prompt genérico")
        return "You are a generic AI Chatbot Assistant."


def reset_memory():
    global chat_memory
    chat_memory = [{"role": "system", "content": load_system_prompt()}]
    log.info("Memoria de chat reiniciada")


def _prune_memory():
    """Recorta el historial sin partir los bloques de tool calling.

    Gemini exige que un 'assistant' con tool_calls vaya inmediatamente después
    de un 'user' o de un 'tool', y que cada 'tool' tenga su tool_call previo.
    Por eso eliminamos rondas completas (desde un 'user' hasta el siguiente
    'user') en lugar de mensajes sueltos, como hacía el antiguo pop(1).
    """
    while len(chat_memory) > MEMORY_LIMIT:
        # Primer 'user' después del system (índice 0).
        start = next(
            (i for i in range(1, len(chat_memory))
             if chat_memory[i].get("role") == "user"),
            None,
        )
        if start is None:
            # No hay turnos de usuario: dejar solo el system.
            del chat_memory[1:]
            break
        if start > 1:
            # Mensajes colgados entre el system y el primer user: eliminarlos.
            del chat_memory[1:start]
            continue
        # Siguiente 'user' = fin de la ronda más antigua.
        end = next(
            (j for j in range(start + 1, len(chat_memory))
             if chat_memory[j].get("role") == "user"),
            len(chat_memory),
        )
        del chat_memory[start:end]


def _sanitize_tool_args(messages):
    """Normaliza argumentos de tool_calls inválidos dentro del historial.

    Gemini devuelve HTTP 400 INVALID_ARGUMENT si un assistant.tool_calls trae
    un campo 'arguments' que no es JSON válido (típicamente "" cuando el modelo
    emite la llamada sin transmitir argumentos). Como la memoria se reenvía
    completa en cada petición, un solo bloque corrupto bloquea TODA la sesión.
    Esta pasada repara el historial in situ coercionando esos casos a "{}".
    """
    fixed = 0
    for msg in messages:
        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function") or {}
            raw = fn.get("arguments")
            try:
                if raw is None:
                    raise ValueError("arguments es None")
                json.loads(raw)
            except (ValueError, TypeError):
                fn["arguments"] = "{}"
                fixed += 1
    if fixed:
        log.warning(f"Saneados {fixed} tool_call(s) con argumentos inválidos en la memoria")
    return fixed


def _execute_fan_tool(args, fan, send_fn):
    command = args.get("command", "")

    # --- list_files: consulta (lectura) — devuelve la lista al LLM ---
    if command == "list_files":
        try:
            state = fan.fetch_state()
            files = state.get("files", [])
            send_fn("fan_state", state)
            if not files:
                log.info("Fan tool list_files: sin archivos / sin conexión")
                return "El ventilador no tiene archivos o no está conectado."
            listado = "; ".join(f"{i}) {name}" for i, name in enumerate(files))
            current = state.get("current_index")
            actual = ""
            if isinstance(current, int) and 0 <= current < len(files):
                actual = f" El archivo actual es el índice {current} ({files[current]})."
            log.info(f"Fan tool list_files: {len(files)} archivo(s)")
            return f"El ventilador tiene {len(files)} archivo(s): {listado}.{actual}"
        except Exception as e:
            log.error(f"Error en list_files: {e}")
            send_fn("fan_error", {"cmd": command, "error": str(e)})
            return f"Error al consultar los archivos: {e}"

    # --- play_index: reproducir por número (requiere 'index') ---
    if command == "play_index":
        index = args.get("index")
        if not isinstance(index, int) or index < 0:
            return ("Para reproducir un archivo necesito un índice válido (número "
                    "0-based). Usa list_files primero si no lo conoces.")
        try:
            fan.play_index(index)
            send_fn("fan_ok", {"cmd": command, "index": index})
            log.info(f"Fan tool play_index: {index}")
            return f"Reproduciendo el archivo en el índice {index}."
        except Exception as e:
            log.error(f"Error en play_index({index}): {e}")
            send_fn("fan_error", {"cmd": command, "error": str(e)})
            return f"Error al reproducir el índice {index}: {e}"

    # --- comandos simples sin parámetros ---
    actions = {
        "power":        fan.power,
        "play_pause":   fan.play_pause,
        "next_file":    fan.next_file,
        "prev_file":    fan.prev_file,
        "loop_all":     fan.loop_all,
        "loop_one":     fan.loop_one,
        "bright_up":    fan.bright_up,
        "bright_down":  fan.bright_down,
    }
    action = actions.get(command)
    if action is None:
        log.warning(f"Comando de ventilador desconocido: {command}")
        return f"Comando desconocido: {command}"
    try:
        action()
        send_fn("fan_ok", {"cmd": command})
        log.info(f"Fan tool ejecutado: {command}")
        return f"Comando '{command}' ejecutado correctamente."
    except Exception as e:
        log.error(f"Error ejecutando fan tool '{command}': {e}")
        send_fn("fan_error", {"cmd": command, "error": str(e)})
        return f"Error al ejecutar '{command}': {e}"


def generate_response(prompt, send_fn, fan):
    try:
        _stop_event.clear()
        # Repara cualquier tool_call corrupto heredado de turnos anteriores
        # (un arguments inválido haría que Gemini rechace toda la sesión).
        _sanitize_tool_args(chat_memory)
        chat_memory.append({"role": "user", "content": prompt})

        _prune_memory()

        log.info(f"Generando respuesta | modelo={MODEL_NAME} | memoria={len(chat_memory)} msgs")

        # Primera llamada: texto directo o tool call
        stream = client.chat.completions.create(
            model=MODEL_NAME,
            messages=chat_memory,
            tools=FAN_TOOLS,
            tool_choice="auto",
            stream=True
        )

        full_response = ""
        pending_tool_calls = []

        for chunk in stream:
            if _stop_event.is_set():
                log.info("Stream detenido por request_stop()")
                break

            choice = chunk.choices[0]
            delta = choice.delta

            if delta.content:
                full_response += delta.content
                send_fn("response", delta.content)

            if delta.tool_calls:
                for tc_delta in delta.tool_calls:
                    idx = tc_delta.index if tc_delta.index is not None else 0
                    while len(pending_tool_calls) <= idx:
                        pending_tool_calls.append({"id": "", "name": "", "arguments": ""})
                    if tc_delta.id:
                        pending_tool_calls[idx]["id"] = tc_delta.id
                    if tc_delta.function and tc_delta.function.name:
                        pending_tool_calls[idx]["name"] = tc_delta.function.name
                    if tc_delta.function and tc_delta.function.arguments:
                        pending_tool_calls[idx]["arguments"] += tc_delta.function.arguments

        # Descartar tool calls incompletos (sin id o sin name). Un name vacío
        # provoca el error 400 "function_response.name: Name cannot be empty"
        # y suele ocurrir si el stream se detiene mientras se leía el tool call.
        pending_tool_calls = [tc for tc in pending_tool_calls if tc["id"] and tc["name"]]

        # Normaliza argumentos vacíos/no-JSON a "{}" para no envenenar la memoria
        # (Gemini rechaza con 400 cualquier tool_call con arguments inválido).
        for tc in pending_tool_calls:
            try:
                json.loads(tc["arguments"])
            except (ValueError, TypeError):
                log.warning(
                    f"Tool call '{tc['name']}' con arguments inválido "
                    f"({tc['arguments']!r}); normalizando a '{{}}'"
                )
                tc["arguments"] = "{}"

        if pending_tool_calls:
            log.info(f"Tool calls detectados: {[tc['name'] for tc in pending_tool_calls]}")

            chat_memory.append({
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": tc["id"],
                        "type": "function",
                        "function": {"name": tc["name"], "arguments": tc["arguments"]}
                    }
                    for tc in pending_tool_calls
                ]
            })

            for tc in pending_tool_calls:
                try:
                    args = json.loads(tc["arguments"])
                    result = _execute_fan_tool(args, fan, send_fn)
                except Exception as e:
                    result = f"Error al parsear argumentos: {e}"
                    log.error(f"Error parseando tool call: {e}")

                chat_memory.append({
                    "role": "tool",
                    "tool_call_id": tc["id"],
                    "content": result
                })

            # Segunda llamada: confirmación al usuario
            stream2 = client.chat.completions.create(
                model=MODEL_NAME,
                messages=chat_memory,
                stream=True
            )

            full_response = ""
            for chunk in stream2:
                if _stop_event.is_set():
                    log.info("Stream de confirmación detenido por request_stop()")
                    break
                if chunk.choices[0].delta.content is not None:
                    content = chunk.choices[0].delta.content
                    full_response += content
                    send_fn("response", content)

        chat_memory.append({"role": "assistant", "content": full_response})
        send_fn("stream_end", {})
        if full_response.strip():
            log.info(f"ArmonIA: '{full_response.strip()}'")
        log.info("Respuesta completada")

    except AuthenticationError:
        log.error("API key inválida o expirada")
        send_fn("llm_error", {"error": "API key inválida. Verifica tu clave en .env"})
    except RateLimitError:
        log.warning("Rate limit alcanzado")
        send_fn("llm_error", {"error": "Límite de solicitudes alcanzado. Espera un momento e intenta de nuevo."})
    except APIConnectionError as e:
        log.error(f"Sin conexión al proveedor LLM: {e}")
        send_fn("llm_error", {"error": "Sin conexión al servidor LLM. Verifica el internet."})
    except APIStatusError as e:
        log.error(f"Error HTTP {e.status_code} del proveedor: {e.message}")
        send_fn("llm_error", {"error": f"Error del proveedor ({e.status_code}): {e.message}"})
    except Exception as e:
        log.exception("Error inesperado en generate_response")
        send_fn("llm_error", {"error": str(e)})


# Inicializar memoria al importar el módulo
reset_memory()
