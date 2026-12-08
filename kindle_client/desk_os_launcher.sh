#!/bin/sh
# Kindle Desk OS - Fast Native Shell Launcher for PW3 (5.16.2.1.1)
# Preserves user's system brightness, stops sluggish background indexers cleanly,
# pauses awesome + pillow to eliminate white-screen overwrites, and runs Desk OS.

set -u

TARGET_MODE="${1:-clock}"
CONFIG_FILE="/mnt/us/desk_hub/config.sh"
if [ -f "${CONFIG_FILE}" ]; then
    . "${CONFIG_FILE}"
fi

SERVER_URL="${SERVER_URL:-http://10.10.33.207:8787}"
KOREADER_DIR="/mnt/us/koreader"
LUAJIT_BIN="/var/tmp/luajit"
DESK_OS_LUA="/mnt/us/desk_hub/desk_os.lua"
FBINK_BIN="/var/tmp/fbink"
LOG_FILE="/var/tmp/desk_os.log"

if [ ! -f "${KOREADER_DIR}/luajit" ] || [ ! -f "${DESK_OS_LUA}" ]; then
    echo "KOReader luajit and desk_os.lua required."
    exit 1
fi

cp -pf "${KOREADER_DIR}/luajit" "${LUAJIT_BIN}"
chmod 777 "${LUAJIT_BIN}"
if [ -f "${KOREADER_DIR}/fbink" ]; then
    cp -pf "${KOREADER_DIR}/fbink" "${FBINK_BIN}"
    chmod 777 "${FBINK_BIN}"
fi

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
    rm -f "${LUAJIT_BIN}" "${FBINK_BIN}" /var/tmp/desk_os_pc_frame.png
    /usr/bin/xrefresh -d :0.0 >/dev/null 2>&1 || true
}
trap cleanup EXIT INT TERM HUP

# Pause sluggish Amazon UI / store / scanner services (safe RAM reclaim)
for job in scanner stored todo tmd webreader kfxreader otav3 otaupd; do
    stop "${job}" >/dev/null 2>&1 || true
done

# Wait 180ms for appmgrd launch transition, then freeze awesome & pillow
usleep 180000 2>/dev/null || sleep 1
if lipc-set-prop com.lab126.pillow disableEnablePillow disable >/dev/null 2>&1; then
    PILLOW_DISABLED=1
fi
if killall -STOP awesome >/dev/null 2>&1; then
    AWESOME_PAUSED=1
fi

lipc-set-prop com.lab126.powerd preventScreenSaver 1 >/dev/null 2>&1 || true

cd "${KOREADER_DIR}" || exit 1
export LD_LIBRARY_PATH="${KOREADER_DIR}/libs:${LD_LIBRARY_PATH:-}"
export DESK_HUB_SERVER_URL="${SERVER_URL}"

"${LUAJIT_BIN}" "${DESK_OS_LUA}" "${TARGET_MODE}" >"${LOG_FILE}" 2>&1
EXIT_CODE=$?
if [ "${EXIT_CODE}" -ne 0 ] && [ -x "${FBINK_BIN}" ]; then
    ERR_TAIL="$(tail -n 3 "${LOG_FILE}" 2>/dev/null | tr '\n' ' ')"
    "${FBINK_BIN}" -q -f -c -m -M "Desk OS Error (${EXIT_CODE}): ${ERR_TAIL}" >/dev/null 2>&1 || true
    sleep 4
fi
exit 0
