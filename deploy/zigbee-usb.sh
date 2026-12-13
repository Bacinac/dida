#!/usr/bin/env bash
# Keeps COMPOSE_FILE in an .env in step with DIDA_ZIGBEE_DEVICE: a USB stick adds
# docker-compose.zigbee-usb.yml, a network coordinator (empty) leaves it out.
# Run by install.sh and deploy/upgrade.sh; idempotent.
set -euo pipefail
env_file=${1:?usage: zigbee-usb.sh <env file>}
usb=docker-compose.yml:docker-compose.zigbee-usb.yml
read_env() { grep -E "^$1=" "$env_file" | tail -1 | cut -d= -f2- | tr -d '"' || true; }
device=$(read_env DIDA_ZIGBEE_DEVICE)
current=$(read_env COMPOSE_FILE)
if [ -n "$device" ] && [ "$current" != "$usb" ]; then
  [ -z "$current" ] || { echo "FATAL: COMPOSE_FILE=$current in $env_file is not ours; add docker-compose.zigbee-usb.yml to it by hand" >&2; exit 1; }
  echo "COMPOSE_FILE=$usb" >> "$env_file"
  echo "seed: COMPOSE_FILE=$usb (USB Zigbee stick)"
elif [ -z "$device" ] && [ "$current" = "$usb" ]; then
  sed -i '/^COMPOSE_FILE=/d' "$env_file"
  echo "seed: COMPOSE_FILE dropped (network coordinator)"
fi
