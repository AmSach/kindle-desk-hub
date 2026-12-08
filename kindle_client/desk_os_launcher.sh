#!/bin/sh
# Kindle Desk OS - Fast Native Launcher for PW3 (5.16.2.1.1)
# Follows KOReader's proven FUSE/vfat safety sequence:
# self-relocates to /var/tmp, disables pillow + pauses awesome/volumd cleanly,
# runs Desk OS via KOReader UIManager, and restores Kindle Home + USB cleanly.

if [ "$(dirname "${0}")" != "/var/tmp" ]; then
    cp -pf "${0}" /var/tmp/desk_os_launcher.sh
    chmod 777 /var/tmp/desk_os_launcher.sh
    exec /var/tmp/desk_os_launcher.sh "$@"
fi

TARGET_MODE="${1:-clock}"
CONFIG_FILE="/mnt/us/desk_hub/config.sh"
if [ -f "${CONFIG_FILE}" ]; then
    . "${CONFIG_FILE}"
fi

SERVER_URL="${SERVER_URL:-http://10.10.33.207:8787}"
KOREADER_DIR="/mnt/us/koreader"
DESK_OS_SRC="/mnt/us/desk_hub/desk_os.lua"
DESK_OS_RUN="/var/tmp/desk_os_run.lua"
FBINK_BIN="/var/tmp/fbink"
FB_DUMP="/var/tmp/desk_os-fb.dump"
LOG_FILE="/mnt/us/desk_hub/desk_os_run.log"
KOREADER_FLAG="/var/tmp/desk_os_launch_koreader"

if [ ! -f "${KOREADER_DIR}/luajit" ] || [ ! -f "${DESK_OS_SRC}" ]; then
    echo "KOReader luajit and desk_os.lua required." >"${LOG_FILE}" 2>&1
    exit 1
fi

rm -f "${KOREADER_FLAG}"
cp -pf "${DESK_OS_SRC}" "${DESK_OS_RUN}"
if [ -f "${KOREADER_DIR}/fbink" ]; then
    cp -pf "${KOREADER_DIR}/fbink" "${FBINK_BIN}"
    chmod 777 "${FBINK_BIN}"
fi

AWESOME_STOPPED=0
VOLUMD_STOPPED=0
PILLOW_DISABLED=0

cleanup() {
    lipc-set-prop com.lab126.powerd preventScreenSaver 0 >/dev/null 2>&1 || true
    if [ "${VOLUMD_STOPPED}" -eq 1 ]; then
        killall -CONT volumd >/dev/null 2>&1 || true
    fi
    if [ "${AWESOME_STOPPED}" -eq 1 ]; then
        killall -CONT awesome >/dev/null 2>&1 || true
    fi
    if [ "${PILLOW_DISABLED}" -eq 1 ]; then
        rm -f "${FB_DUMP}"
        if [ -x "${FBINK_BIN}" ]; then
            "${FBINK_BIN}" -q -f -c -m -M "Exiting Desk OS..." >/dev/null 2>&1 || true
        fi
        lipc-set-prop com.lab126.pillow disableEnablePillow enable >/dev/null 2>&1 || true
        lipc-set-prop com.lab126.appmgrd start app://com.lab126.booklet.home >/dev/null 2>&1 || true
    fi
    rm -f "${DESK_OS_RUN}" "${FBINK_BIN}" /var/tmp/desk_os_pc_frame.png
    /usr/bin/xrefresh -d :0.0 >/dev/null 2>&1 || true
}
trap cleanup EXIT INT TERM HUP

# Allow Kindle Scriptlet window transition to settle briefly before freezing WM
usleep 250000 2>/dev/null || sleep 1
cat /dev/fb0 >"${FB_DUMP}" 2>/dev/null || true

if lipc-set-prop com.lab126.pillow disableEnablePillow disable >/dev/null 2>&1; then
    PILLOW_DISABLED=1
fi
if killall -STOP awesome >/dev/null 2>&1; then
    AWESOME_STOPPED=1
fi
if killall -STOP volumd >/dev/null 2>&1; then
    VOLUMD_STOPPED=1
fi

lipc-set-prop com.lab126.powerd preventScreenSaver 1 >/dev/null 2>&1 || true
iwconfig wlan0 power off >/dev/null 2>&1 || true

cd "${KOREADER_DIR}" || exit 1
export LD_LIBRARY_PATH="${KOREADER_DIR}/libs:${LD_LIBRARY_PATH:-}"
export DESK_HUB_SERVER_URL="${SERVER_URL}"

./luajit "${DESK_OS_RUN}" "${TARGET_MODE}" >"${LOG_FILE}" 2>&1
EXIT_CODE=$?

if [ "${EXIT_CODE}" -ne 0 ] && [ -x "${FBINK_BIN}" ]; then
    ERR_TAIL="$(tail -n 3 "${LOG_FILE}" 2>/dev/null | tr '\n' ' ')"
    "${FBINK_BIN}" -q -f -c -m -M "Desk OS Error (${EXIT_CODE}): ${ERR_TAIL}" >/dev/null 2>&1 || true
    sleep 5
fi

if [ -f "${KOREADER_FLAG}" ]; then
    rm -f "${KOREADER_FLAG}"
    cleanup
    trap - EXIT INT TERM HUP
    exec sh "${KOREADER_DIR}/koreader.sh" --asap
fi

exit 0
