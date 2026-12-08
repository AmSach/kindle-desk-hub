#!/bin/sh
# Kindle Desk Hub - Standalone + Smart Bridge Runtime Launcher for PW3 (5.16.2.1.1)
# Launches KOReader's LuaJIT standalone engine with instant tap-to-exit.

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

cleanup() {
    lipc-set-prop com.lab126.powerd preventScreenSaver 0 >/dev/null 2>&1 || true
    rm -f /var/tmp/desk_frame.png "${FBINK_BIN}" "${LUAJIT_BIN}"
    /usr/bin/xrefresh -d :0.0 >/dev/null 2>&1 || true
}
trap cleanup EXIT INT TERM

if [ -f "${KOREADER_DIR}/luajit" ] && [ -f "${STANDALONE_LUA}" ]; then
    cp -pf "${KOREADER_DIR}/luajit" "${LUAJIT_BIN}"
    chmod 777 "${LUAJIT_BIN}"
    cd "${KOREADER_DIR}" || exit 1
    export LD_LIBRARY_PATH="${KOREADER_DIR}/libs:${LD_LIBRARY_PATH:-}"
    export DESK_HUB_SERVER_URL="${SERVER_URL}"
    export DESK_HUB_BRIGHTNESS="${BRIGHTNESS_LEVEL}"
    "${LUAJIT_BIN}" "${STANDALONE_LUA}" "${TARGET_MODE}"
    exit 0
fi

"${FBINK_BIN}" -q -f -c -m -M "KOReader luajit runtime required at ${KOREADER_DIR}."
sleep 3
exit 1
