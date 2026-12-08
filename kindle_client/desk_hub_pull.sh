#!/bin/sh
# Kindle Desk Hub - Fast Standalone + Smart Bridge Runtime Launcher for PW3 (5.16.2.1.1)
# Stops Kindle WM (awesome) & pillow while running so Amazon's white window never overwrites FB0.

set -u

TARGET_MODE="${1:-auto}"
CONFIG_FILE="/mnt/us/desk_hub/config.sh"
if [ -f "${CONFIG_FILE}" ]; then
    . "${CONFIG_FILE}"
fi

SERVER_URL="${SERVER_URL:-http://10.10.33.207:8787}"
BRIGHTNESS_LEVEL="${BRIGHTNESS_LEVEL:-12}"
KOREADER_DIR="/mnt/us/koreader"
FBINK_BIN="/var/tmp/fbink"
LUAJIT_BIN="/var/tmp/luajit"
STANDALONE_LUA="/mnt/us/desk_hub/desk_hub_standalone.lua"
LOG_FILE="/var/tmp/desk_hub.log"

FBINK_SOURCE=""
for candidate in "${KOREADER_DIR}/fbink" /mnt/us/libkh/bin/fbink /var/local/kmc/bin/fbink; do
    if [ -f "${candidate}" ]; then
        FBINK_SOURCE="${candidate}"
        break
    fi
done

if [ -z "${FBINK_SOURCE}" ]; then
    echo "FBInk binary not found."
    exit 1
fi

cp -pf "${FBINK_SOURCE}" "${FBINK_BIN}"
chmod 777 "${FBINK_BIN}"

AWESOME_PAUSED=0
PILLOW_DISABLED=0

cleanup() {
    lipc-set-prop com.lab126.powerd preventScreenSaver 0 >/dev/null 2>&1 || true
    if [ "${PILLOW_DISABLED}" -eq 1 ]; then
        lipc-set-prop com.lab126.pillow disableEnablePillow enable >/dev/null 2>&1 || true
    fi
    if [ "${AWESOME_PAUSED}" -eq 1 ]; then
        killall -CONT awesome >/dev/null 2>&1 || true
    fi
    rm -f /var/tmp/desk_frame.png "${FBINK_BIN}" "${LUAJIT_BIN}"
    /usr/bin/xrefresh -d :0.0 >/dev/null 2>&1 || true
}
trap cleanup EXIT INT TERM HUP

# Let appmgrd finish its initial blank transition (200ms), then freeze WM so white screen never repaints over FB0
usleep 200000 2>/dev/null || sleep 1
if lipc-set-prop com.lab126.pillow disableEnablePillow disable >/dev/null 2>&1; then
    PILLOW_DISABLED=1
fi
if killall -STOP awesome >/dev/null 2>&1; then
    AWESOME_PAUSED=1
fi

"${FBINK_BIN}" -q -f -c -m -M "Desk Hub (${TARGET_MODE})  -  Tap screen anytime to exit" >/dev/null 2>&1 || true

if [ -f "${KOREADER_DIR}/luajit" ] && [ -f "${STANDALONE_LUA}" ]; then
    cp -pf "${KOREADER_DIR}/luajit" "${LUAJIT_BIN}"
    chmod 777 "${LUAJIT_BIN}"
    cd "${KOREADER_DIR}" || exit 1
    export LD_LIBRARY_PATH="${KOREADER_DIR}/libs:${LD_LIBRARY_PATH:-}"
    export DESK_HUB_SERVER_URL="${SERVER_URL}"
    export DESK_HUB_BRIGHTNESS="${BRIGHTNESS_LEVEL}"
    "${LUAJIT_BIN}" "${STANDALONE_LUA}" "${TARGET_MODE}" >"${LOG_FILE}" 2>&1
    EXIT_CODE=$?
    if [ "${EXIT_CODE}" -ne 0 ]; then
        ERR_TAIL="$(tail -n 3 "${LOG_FILE}" 2>/dev/null | tr '\n' ' ')"
        "${FBINK_BIN}" -q -f -c -m -M "Error (${EXIT_CODE}): ${ERR_TAIL}" >/dev/null 2>&1 || true
        sleep 4
    fi
    exit 0
fi

"${FBINK_BIN}" -q -f -c -m -M "KOReader luajit runtime required at ${KOREADER_DIR}."
sleep 3
exit 1
