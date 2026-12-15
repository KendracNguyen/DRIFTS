#!/usr/bin/env bash
# Wi-Fi networks for DRIFTS on the Pi, so the phone and the Pi share a network
# on the road (the phone's hotspot). Uses NetworkManager (Raspberry Pi OS
# Bookworm and newer).
#
#   bash scripts/wifi.sh add "<network name>"   save a network; asks for the password
#                                               (not shown, not stored in the repo).
#                                               The phone doesn't need to be nearby.
#   bash scripts/wifi.sh list                   saved networks, highest priority first
#   bash scripts/wifi.sh remove "<network name>"
#   bash scripts/wifi.sh status                 the network the Pi is on and the
#                                               address to open on the phone
#
# A network added here gets priority 10, above the home Wi-Fi set in Raspberry Pi
# Imager (priority 0): when both are in range, the Pi joins the hotspot. It also
# keeps retrying, so the Pi joins the hotspot even if it was turned on after the
# Pi booted.
set -euo pipefail

PRIORITY=10
PORT=8080

need_nmcli() {
  if ! command -v nmcli >/dev/null 2>&1; then
    echo "nmcli not found. This needs NetworkManager (Raspberry Pi OS Bookworm or newer)." >&2
    exit 1
  fi
}

profile_name() { echo "drifts-$1"; }

case "${1:-status}" in
  add)
    need_nmcli
    ssid="${2:-}"
    if [ -z "$ssid" ]; then
      echo "Usage: bash scripts/wifi.sh add \"<network name>\"" >&2
      exit 1
    fi
    read -r -s -p "Password for \"$ssid\": " psk
    echo
    if [ "${#psk}" -lt 8 ]; then
      echo "A Wi-Fi password has at least 8 characters. Nothing was saved." >&2
      exit 1
    fi
    name="$(profile_name "$ssid")"
    sudo nmcli connection delete "$name" >/dev/null 2>&1 || true
    sudo nmcli connection add type wifi ifname wlan0 con-name "$name" ssid "$ssid" \
      wifi-sec.key-mgmt wpa-psk wifi-sec.psk "$psk" \
      connection.autoconnect yes \
      connection.autoconnect-priority "$PRIORITY" \
      connection.autoconnect-retries 0 >/dev/null
    unset psk
    echo "Saved \"$ssid\" (priority $PRIORITY). The Pi joins it whenever it is in range."
    echo "iPhone hotspot: turn on Maximize Compatibility (the Pi Zero 2 W only uses 2.4 GHz)."
    ;;
  list)
    need_nmcli
    nmcli -t -f NAME,TYPE,AUTOCONNECT-PRIORITY connection show |
      awk -F: '$2 == "802-11-wireless" { printf "%3s  %s\n", $3, $1 }' | sort -rn
    ;;
  remove)
    need_nmcli
    ssid="${2:-}"
    if [ -z "$ssid" ]; then
      echo "Usage: bash scripts/wifi.sh remove \"<network name>\"" >&2
      exit 1
    fi
    sudo nmcli connection delete "$(profile_name "$ssid")"
    ;;
  status)
    need_nmcli
    active="$(nmcli -t -f NAME,TYPE connection show --active | awk -F: '$2 == "802-11-wireless" { print $1 }')"
    if [ -z "$active" ]; then
      echo "Not on Wi-Fi."
      exit 0
    fi
    echo "Wi-Fi: $active"
    echo "Open on the phone:"
    echo "  http://$(hostname).local:$PORT/app/"
    for ip in $(hostname -I); do
      case "$ip" in *:*) ;; *) echo "  http://$ip:$PORT/app/" ;; esac
    done
    ;;
  *)
    echo "Usage: bash scripts/wifi.sh add|list|remove|status" >&2
    exit 1
    ;;
esac
