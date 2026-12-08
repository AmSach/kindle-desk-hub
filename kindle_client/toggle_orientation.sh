#!/bin/sh
# 1-Tap Orientation Toggle (Portrait <-> Landscape) directly from Kindle Library

set -u

CONFIG_FILE="/mnt/us/desk_hub/config.sh"
if [ -f "${CONFIG_FILE}" ]; then
    . "${CONFIG_FILE}"
fi

SERVER_URL="${SERVER_URL:-http://10.10.33.207:8787}"
FBINK_BIN="/var/tmp/fbink"
FBINK_SOURCE=""
for candidate in /mnt/us/koreader/fbink /mnt/us/libkh/bin/fbink /var/local/kmc/bin/fbink; do
    if [ -f "${candidate}" ]; then
        FBINK_SOURCE="${candidate}"
        break
    fi
done

if [ -n "${FBINK_SOURCE}" ]; then
    cp -pf "${FBINK_SOURCE}" "${FBINK_BIN}"
    chmod 777 "${FBINK_BIN}"
fi

RESP="$(/usr/bin/curl -fsS --connect-timeout 3 --max-time 5 -X POST "${SERVER_URL}/api/orientation/toggle" 2>/dev/null || true)"
if [ -n "${FBINK_SOURCE}" ]; then
    if echo "${RESP}" | grep -q "landscape_right"; then
        "${FBINK_BIN}" -q -f -m -M "Switched to LANDSCAPE (USB Right)"
    elif echo "${RESP}" | grep -q "portrait"; then
        "${FBINK_BIN}" -q -f -m -M "Switched to PORTRAIT"
    else
        "${FBINK_BIN}" -q -f -m -M "Could not reach PC at ${SERVER_URL}"
    fi
    sleep 2
    rm -f "${FBINK_BIN}"
fi
