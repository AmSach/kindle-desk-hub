#!/bin/sh
# Kindle Desk Hub - Opens port 8080 and runs the LuaJIT direct-push receiver.

set -u

CONFIG_FILE="/mnt/us/desk_hub/config.sh"
if [ -f "${CONFIG_FILE}" ]; then
    . "${CONFIG_FILE}"
fi

KOREADER_DIR="/mnt/us/koreader"
RECEIVER_LUA="/mnt/us/desk_hub/desk_hub_push_receiver.lua"
FBINK_BIN="/var/tmp/fbink"
LUAJIT_BIN="/var/tmp/luajit"
PUSH_PORT="8080"
SERVER_URL="${SERVER_URL:-http://10.10.33.207:8787}"

if [ ! -f "${KOREADER_DIR}/luajit" ] || [ ! -f "${KOREADER_DIR}/fbink" ]; then
    echo "KOReader directory with luajit and fbink is required at ${KOREADER_DIR}."
    exit 1
fi

cp -pf "${KOREADER_DIR}/fbink" "${FBINK_BIN}"
cp -pf "${KOREADER_DIR}/luajit" "${LUAJIT_BIN}"
chmod 777 "${FBINK_BIN}" "${LUAJIT_BIN}"

AWESOME_PAUSED=0
PILLOW_DISABLED=0

cleanup() {
    iptables -D INPUT -p tcp --dport "${PUSH_PORT}" -j ACCEPT >/dev/null 2>&1 || true
    iptables -D OUTPUT -p tcp --sport "${PUSH_PORT}" -j ACCEPT >/dev/null 2>&1 || true
    lipc-set-prop com.lab126.powerd preventScreenSaver 0 >/dev/null 2>&1 || true
    if [ "${PILLOW_DISABLED}" -eq 1 ]; then
        lipc-set-prop com.lab126.pillow disableEnablePillow enable >/dev/null 2>&1 || true
    fi
    if [ "${AWESOME_PAUSED}" -eq 1 ]; then
        killall -CONT awesome >/dev/null 2>&1 || true
    fi
    rm -f "${FBINK_BIN}" "${LUAJIT_BIN}" /var/tmp/pushed_frame.png
    /usr/bin/xrefresh -d :0.0 >/dev/null 2>&1 || true
}
trap cleanup EXIT INT TERM HUP

usleep 200000 2>/dev/null || sleep 1
if lipc-set-prop com.lab126.pillow disableEnablePillow disable >/dev/null 2>&1; then
    PILLOW_DISABLED=1
fi
if killall -STOP awesome >/dev/null 2>&1; then
    AWESOME_PAUSED=1
fi

iptables -I INPUT -p tcp --dport "${PUSH_PORT}" -j ACCEPT >/dev/null 2>&1 || true
iptables -I OUTPUT -p tcp --sport "${PUSH_PORT}" -j ACCEPT >/dev/null 2>&1 || true
lipc-set-prop com.lab126.powerd preventScreenSaver 1 >/dev/null 2>&1 || true

KINDLE_IP="$(ip -4 addr show wlan0 2>/dev/null | sed -n 's/.*inet \([0-9.]*\).*/\1/p' | head -n 1)"
if [ -z "${KINDLE_IP}" ]; then
    KINDLE_IP="Check Wi-Fi IP"
else
    /usr/bin/curl -fsS --connect-timeout 1 --max-time 2 -X POST "${SERVER_URL}/api/kindle/register?port=${PUSH_PORT}&ip=${KINDLE_IP}" >/dev/null 2>&1 || true
fi

"${FBINK_BIN}" -q -f -c -m -M "Push Receiver Ready: http://${KINDLE_IP}:${PUSH_PORT}/display  (Tap screen to exit)"

cd "${KOREADER_DIR}" || exit 1
export LD_LIBRARY_PATH="${KOREADER_DIR}/libs:${LD_LIBRARY_PATH:-}"
export DESK_HUB_PUSH_PORT="${PUSH_PORT}"
"${LUAJIT_BIN}" "${RECEIVER_LUA}" >/var/tmp/desk_hub_push.log 2>&1
