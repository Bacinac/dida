#!/bin/sh
# z2m starts only when nobody else is on the coordinator's socket.
#
# An SLZB-OS network coordinator lets five clients connect, but only one may talk to
# the Zigbee chip; two that send break the network of the whole house (SMLIGHT,
# "Zigbee2MQTT / ZHA settings"). z2m sends from its first second, so a house coming
# back while its emergency install still holds the coordinator, or the other way
# round, must wait here until the other z2m has let go.
#
# A coordinator that is not SLZB-OS (a USB stick, another make) has no such report,
# and z2m starts as before.
set -eu
ip=$(sed -n 's/^ *port: *tcp:\/\/\([^:]*\):.*/\1/p' /app/data/configuration.yaml 2>/dev/null | head -1)
if [ -n "$ip" ] && wget -q -T 3 -O /dev/null "http://$ip/ha_info" 2>/dev/null; then
  said=""
  while :; do
    up=$(wget -q -T 3 -O- "http://$ip/ha_sensors" 2>/dev/null | sed -n 's/.*"socket_uptime":\([0-9]*\).*/\1/p')
    [ "$up" = 0 ] && break
    if [ -z "$up" ]; then
      echo "FATAL: the coordinator at $ip no longer reports socket_uptime; cannot tell whether another z2m holds it" >&2
      exit 1
    fi
    [ -n "$said" ] || { echo "the coordinator at $ip has another client (socket up ${up} s); waiting for it to let go"; said=1; }
    sleep 5
  done
fi
exec docker-entrypoint.sh "$@"
