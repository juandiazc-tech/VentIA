import socket
import threading
import logging

log = logging.getLogger(__name__)

FAN_HOST = "192.168.4.1"
FAN_PORT = 20320

_HANDSHAKE = b"C0EEB7C9BAA3C0EEBDF9E5B7"
_HEADER    = "C0EEB7C9BAA3"
_FOOTER    = "C0EEBDF9E5B7"

_HEADER_BYTES = _HEADER.encode("ascii")  # 12 bytes
_FOOTER_BYTES = _FOOTER.encode("ascii")  # 12 bytes
_STATUS_LEN   = 16

# Mapas de bytes de estado del dispositivo (ver protocolo ZY-A5W).
_POWER_MAP      = {0: "on", 1: "standby"}
_BRIGHTNESS_MAP = {0: "alta", 1: "media", 2: "baja"}


def _make_packet(cmd: str) -> bytes:
    n = len(cmd)
    # Three length-encoding bytes derived from n using the fan's proprietary formula.
    # For single-byte commands (n=1): bytes are chr(0), chr(99), chr(98).
    framed = (
        _HEADER
        + chr(n // 323)
        + chr(((n // 17) % 19) + 99)
        + chr(((n % 323) % 17) + 98)
        + cmd
        + _FOOTER
    )
    return framed.encode("ascii")


def _packet_len(data: bytes, h: int) -> int:
    """Decodifica el campo de longitud n (3 bytes en h+12..h+14)."""
    return (data[h + 12] * 323) + ((data[h + 13] - 99) * 17) + (data[h + 14] - 98)


def _parse_response(data: bytes) -> dict:
    """Parsea el paquete que el ventilador envía tras el handshake.

    Estructura: [12 header][3 len][1 cmd 'i'][entradas archivos][16 estado][12 footer]
    Devuelve {"files": [...], "status": {...}}. Lanza ValueError si no encaja.
    """
    h = data.find(_HEADER_BYTES)
    if h < 0 or len(data) < h + 16:
        raise ValueError("header no encontrado en la respuesta del ventilador")

    n = _packet_len(data, h)
    files_start = h + 16
    files_end = h + n - 1          # los archivos ocupan n-17 bytes desde h+16
    status_start = files_end       # 16 bytes de estado en h+n-1

    if n < 17 or len(data) < status_start + _STATUS_LEN:
        raise ValueError(f"paquete incompleto (n={n}, len={len(data)})")

    # --- Lista de archivos ---
    files = []
    i = files_start
    while i < files_end:
        name_len = data[i]
        i += 1
        if name_len == 0 or i + name_len > files_end:
            break
        raw = data[i:i + name_len]
        i += name_len
        try:
            files.append(raw.decode("gb2312"))
        except UnicodeDecodeError:
            files.append(raw.decode("gb2312", errors="replace"))

    # --- Estado del dispositivo ---
    s = data[status_start:status_start + _STATUS_LEN]
    log.info(f"STATUS bytes crudos: {list(s)}")   # TEMP: para mapear loop/play/etc.
    status = {
        "current_index": s[0],
        "power":      _POWER_MAP.get(s[3], "unknown"),
        "brightness": _BRIGHTNESS_MAP.get(s[4], "unknown"),
        "loop":       s[5] == 0,          # 0 = loop activo, 1 = lista normal
        "playing":    s[6] == 0,          # 0 = reproduciendo, 1 = pausado
        "clock":      s[7] > 0,
    }

    return {"files": files, "status": status}


def _read_full_packet(sock: socket.socket, timeout: float) -> bytes:
    """Lee del socket hasta tener el paquete de respuesta completo (header..footer)."""
    sock.settimeout(timeout)
    buf = b""
    while True:
        try:
            chunk = sock.recv(1460)
        except socket.timeout:
            break
        if not chunk:
            break
        buf += chunk
        h = buf.find(_HEADER_BYTES)
        # Una vez tenemos header + campo de longitud, sabemos el tamaño total.
        if h >= 0 and len(buf) >= h + 15:
            n = _packet_len(buf, h)
            total = h + n + 27   # header(12)+len(3)+cmd(1)+files(n-17)+status(16)+footer(12)
            if len(buf) >= total:
                break
    return buf


class FanController:
    def __init__(self, host=FAN_HOST, port=FAN_PORT, timeout=5.0):
        self.host = host
        self.port = port
        self.timeout = timeout
        self._sock = None
        self._lock = threading.Lock()
        self._alive = False
        self._files = []       # último listado de archivos conocido
        self._status = {}      # último estado conocido del dispositivo

    def _open_socket(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        s.connect((self.host, self.port))
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        s.send(_HANDSHAKE)
        # El ventilador responde con la lista de archivos + estado: lo leemos y parseamos
        # (antes se descartaba con un recv a ciegas).
        resp = _read_full_packet(s, self.timeout)
        try:
            parsed = _parse_response(resp)
            self._files = parsed["files"]
            self._status = parsed["status"]
            log.info(f"Estado del ventilador actualizado: {len(self._files)} archivo(s)")
        except ValueError as e:
            log.warning(f"No se pudo parsear la respuesta del ventilador: {e}")
        return s

    def _reader(self):
        buf = b""
        while self._alive:
            try:
                chunk = self._sock.recv(1460)
                if chunk == b"":
                    self._alive = False
                    break
                buf += chunk
                # Parse any complete packets that arrived as command responses
                while True:
                    h = buf.find(_HEADER_BYTES)
                    if h < 0 or len(buf) < h + 15:
                        buf = b""
                        break
                    n = _packet_len(buf, h)
                    total = h + n + 27
                    if len(buf) < total:
                        break
                    packet = buf[h:h + total]
                    buf = buf[h + total:]
                    try:
                        parsed = _parse_response(packet)
                        with self._lock:
                            self._files = parsed["files"]
                            self._status = parsed["status"]
                        log.debug("Reader: estado actualizado desde respuesta del fan")
                    except Exception as e:
                        log.debug(f"Reader: paquete no parseable: {e}")
            except socket.timeout:
                continue
            except Exception:
                self._alive = False
                break

    def _connect(self):
        self._sock = self._open_socket()
        self._alive = True
        threading.Thread(target=self._reader, daemon=True).start()
        local_ip, local_port = self._sock.getsockname()
        log.info(f"Connected  →  fan={self.host}:{self.port}  local={local_ip}:{local_port}")

    def _close(self):
        self._alive = False
        if self._sock:
            try:
                self._sock.close()
            except Exception:
                pass
            self._sock = None
            log.info("Socket closed")

    def send(self, cmd: str):
        with self._lock:
            try:
                if self._sock is None or not self._alive:
                    self._connect()
                self._sock.sendall(_make_packet(cmd))
                log.info(f"OK  cmd={repr(cmd)}")
            except Exception:
                self._close()
                log.warning(f"Connection lost — reconnecting to {self.host}:{self.port} ...")
                try:
                    self._connect()
                    self._sock.sendall(_make_packet(cmd))
                    log.info(f"OK (after reconnect)  cmd={repr(cmd)}")
                except Exception as e:
                    self._close()
                    log.error(f"ERROR — unreachable at {self.host}:{self.port}: {e}")
                    raise RuntimeError(
                        f"Fan unreachable at {self.host}:{self.port} — {e}"
                    ) from e

    def close(self):
        with self._lock:
            self._close()

    def probe(self):
        """Try to reach the fan at startup. Does not keep the socket open."""
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        log.info(f"Probing {self.host}:{self.port} ...")
        try:
            sock.connect((self.host, self.port))
            local_ip, local_port = sock.getsockname()
            log.info(
                f"Fan reachable ✓  fan={self.host}:{self.port}  local={local_ip}:{local_port}"
            )
            sock.close()
            return True
        except Exception as e:
            log.warning(
                f"Fan NOT reachable ✗  fan={self.host}:{self.port}  reason={e}"
                f" — check that UNO Q WiFi is connected to the fan hotspot"
            )
            return False

    def fetch_state(self):
        """Devuelve el último estado conocido sin reconectar si la conexión está viva.

        Reconectar envía el handshake al ventilador, que lo interpreta como reset
        y vuelve a standby. Por eso solo conectamos cuando el socket está caído.
        Para datos frescos forzados (lista de archivos actualizada) usa force_refresh().
        """
        with self._lock:
            try:
                if self._sock is None or not self._alive:
                    self._close()
                    self._connect()
                return {
                    "connected": True,
                    "files": list(self._files),
                    **self._status,
                }
            except Exception as e:
                self._close()
                log.warning(f"fetch_state falló: {e}")
                return {"connected": False, "files": list(self._files), **self._status}

    def force_refresh(self):
        """Reconecta para obtener lista de archivos y estado frescos del ventilador.

        Usar solo cuando se necesite refrescar datos explícitamente (botón manual),
        ya que el handshake puede resetear el estado de reproducción y encendido.
        """
        with self._lock:
            try:
                self._close()
                self._connect()
                return {
                    "connected": True,
                    "files": list(self._files),
                    **self._status,
                }
            except Exception as e:
                self._close()
                log.warning(f"force_refresh falló: {e}")
                return {"connected": False, "files": list(self._files), **self._status}

    # --- Commands ---

    def play_index(self, index: int):
        """Reproduce el archivo en la posición `index` de la lista.

        El byte que sigue a 'B' es directamente la posición 0-based en la lista
        de archivos; el ventilador lo refleja tal cual en status[0] (current_index).
        """
        self.send("B" + chr(index & 0xFF))

    def power(self):
        self.send("a")

    def play_pause(self):
        self.send("e")

    def next_file(self):
        self.send("c")

    def prev_file(self):
        self.send("d")

    def loop_all(self):
        self.send("h")

    def loop_one(self):
        self.send("g")

    def bright_up(self):
        self.send("m")

    def bright_down(self):
        self.send("l")

    def format_storage(self):
        self.send("j")

    def clean_storage(self):
        self.send("k")

    def duration(self, secs: int):
        self.send(chr(0x43) + chr(max(5, min(30, secs))))
