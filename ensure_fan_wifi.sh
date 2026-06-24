#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# ensure_fan_wifi.sh — Conecta la WiFi del HOST del UNO Q al hotspot del
# ventilador holográfico, solo si no está ya conectado.
#
# IMPORTANTE: ejecutar en el HOST del UNO Q, NO dentro del contenedor de la
# app. La app Python corre en un contenedor Docker que no tiene nmcli ni
# acceso a NetworkManager, así que el cambio de WiFi debe hacerse aquí.
#
# El UNO Q alcanza el ventilador SOLO por WiFi (su hotspot). El internet para
# el LLM va por otra vía (p. ej. Ethernet), así que cambiar la WiFi al
# ventilador no corta el acceso al LLM.
#
# Uso:
#   ./ensure_fan_wifi.sh           # verifica una vez y conecta si hace falta
#   ./ensure_fan_wifi.sh watch     # repite la verificación cada $INTERVAL s
#
# Variables de entorno (opcionales):
#   FAN_SSID            SSID del hotspot del ventilador (def: 3D_42CM_D4A710)
#   FAN_WIFI_PASSWORD   contraseña, solo si el perfil no está guardado
#   INTERVAL            segundos entre verificaciones en modo watch (def: 15)
# ---------------------------------------------------------------------------
set -u

FAN_SSID="${FAN_SSID:-3D_42CM_D4A710}"
FAN_WIFI_PASSWORD="${FAN_WIFI_PASSWORD:-}"
INTERVAL="${INTERVAL:-15}"

log() { echo "[ensure_fan_wifi] $*"; }

if ! command -v nmcli >/dev/null 2>&1; then
  log "ERROR: nmcli no está disponible. Este script debe ejecutarse en el HOST del UNO Q."
  exit 1
fi

current_ssid() {
  # SSID de la red WiFi activa, o vacío si no hay ninguna.
  nmcli -t -f ACTIVE,SSID device wifi 2>/dev/null | sed -n 's/^yes://p' | head -n1
}

ensure_once() {
  local current
  current="$(current_ssid)"

  if [ "$current" = "$FAN_SSID" ]; then
    log "Ya conectado a '$FAN_SSID' — verificando perfil."
    harden_fan_profile
    return 0
  fi

  if [ -n "$current" ]; then
    log "WiFi actual '$current' no es el ventilador — cambiando a '$FAN_SSID'..."
  else
    log "Sin WiFi activa — conectando a '$FAN_SSID'..."
  fi

  # 'nmcli device wifi connect' desconecta de la red actual y conecta a la nueva.
  if [ -n "$FAN_WIFI_PASSWORD" ]; then
    nmcli device wifi connect "$FAN_SSID" password "$FAN_WIFI_PASSWORD"
  else
    nmcli device wifi connect "$FAN_SSID"
  fi

  local rc=$?
  if [ "$rc" -eq 0 ]; then
    log "Conectado a '$FAN_SSID'."
    harden_fan_profile
  else
    log "ERROR: no se pudo conectar a '$FAN_SSID' (código $rc)."
  fi
  return "$rc"
}

# El hotspot del ventilador NO tiene internet. Si dejamos que su DHCP inyecte
# DNS (192.168.4.1) y una ruta default, esos valores se filtran al resolver de
# Docker y la app pierde el DNS de internet -> el LLM falla con
# "Sin conexión al servidor LLM". Forzamos que la WiFi del ventilador sea SOLO
# una ruta a 192.168.4.0/24: sin DNS y sin default. Internet/DNS quedan en
# Ethernet. Idempotente: solo reactiva si algo cambió.
harden_fan_profile() {
  local changed=0
  for kv in ipv4.ignore-auto-dns:yes ipv4.never-default:yes \
            ipv6.ignore-auto-dns:yes ipv6.never-default:yes; do
    local key="${kv%%:*}" want="${kv##*:}"
    local cur
    cur="$(nmcli -g "$key" connection show "$FAN_SSID" 2>/dev/null)"
    if [ "$cur" != "$want" ]; then
      nmcli connection modify "$FAN_SSID" "$key" "$want" && changed=1
    fi
  done
  if [ "$changed" -eq 1 ]; then
    log "Perfil '$FAN_SSID' ajustado (sin DNS/sin default) — reactivando."
    nmcli connection down "$FAN_SSID" >/dev/null 2>&1 || true
    nmcli connection up "$FAN_SSID" >/dev/null 2>&1 || true
    log "NOTA: reinicia el contenedor de la app para refrescar su DNS:"
    log "      docker restart \$(docker ps -q --filter name=ventilador)"
  fi
}

if [ "${1:-}" = "watch" ]; then
  log "Modo watch: verificando cada ${INTERVAL}s (Ctrl+C para salir)."
  while true; do
    ensure_once
    sleep "$INTERVAL"
  done
else
  ensure_once
fi
