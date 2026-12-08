#!/bin/sh
# Kindle Desk Hub - Wireless Pull Display Client for PW3 (5.16.2.1.1)
# Optional argument $1 sets active PC mode on startup (spotify, clock, leaderboard, png, pdf).

set -u

TARGET_MODE="${1:-}"
CONFIG_FILE="/mnt/us/desk_hub/config.sh"
if [ -f "${CONFIG_FILE}" ]; then
    . "${CONFIG_FILE}"
fi

SERVER_URL="${SERVER_URL:-http://10.10.33.207:8787}"
BRIGHTNESS_LEVEL="${BRIGHTNESS_LEVEL:-12}"
FRAME_TMP="/var/tmp/desk_frame.png"
FBINK_BIN="/var/tmp/fbink"
CURL_BIN="/usr/bin/curl"

FBINK_SOURCE=""
for candidate in /mnt/us/koreader/fbink /mnt/us/libkh/bin/fbink /var/local/kmc/bin/fbink; do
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
    rm -f "${FRAME_TMP}" "${FBINK_BIN}"
    /usr/bin/xrefresh -d :0.0 >/dev/null 2>&1 || true
}
trap cleanup EXIT INT TERM

lipc-set-prop com.lab126.powerd preventScreenSaver 1 >/dev/null 2>&1 || true
lipc-set-prop com.lab126.powerd flIntensity "${BRIGHTNESS_LEVEL}" >/dev/null 2>&1 || true

if [ -n "${TARGET_MODE}" ]; then
    "${CURL_BIN}" -fsS --connect-timeout 3 --max-time 5 -X POST \
        -H "Content-Type: application/json" \
        -d "{\"mode\":\"${TARGET_MODE}\"}" \
        "${SERVER_URL}/api/mode" >/dev/null 2>&1 || true
fi

"${FBINK_BIN}" -q -f -c -m -M "Connecting to Kindle Desk Hub (${TARGET_MODE:-auto})..."

LAST_HASH=""
PARTIAL_UPDATES=0
OFFLINE_NOTIFIED=0

while true; do
    META_LINE="$("${CURL_BIN}" -fsS --connect-timeout 3 --max-time 5 "${SERVER_URL}/api/kindle/meta.txt" 2>/dev/null || true)"

    if [ -z "${META_LINE}" ]; then
        if [ "${OFFLINE_NOTIFIED}" -eq 0 ]; then
            "${FBINK_BIN}" -q -f -c -m -M "Waiting for PC server at ${SERVER_URL}"
            OFFLINE_NOTIFIED=1
        fi
        sleep 3
        continue
    fi

    OFFLINE_NOTIFIED=0
    IFS='|' read -r ACTIVE_MODE FRAME_HASH POLL_MS FULL_FLAG <<EOF
${META_LINE}
EOF

    POLL_MS="${POLL_MS:-2000}"
    FULL_FLAG="${FULL_FLAG:-0}"

    if [ -n "${FRAME_HASH}" ] && [ "${FRAME_HASH}" != "${LAST_HASH}" ]; then
        if "${CURL_BIN}" -fsS --connect-timeout 3 --max-time 10 -o "${FRAME_TMP}.new" "${SERVER_URL}/api/kindle/frame.png" 2>/dev/null; then
            mv -f "${FRAME_TMP}.new" "${FRAME_TMP}"
            if [ "${FULL_FLAG}" = "1" ] || [ "${PARTIAL_UPDATES}" -ge 15 ] || [ -z "${LAST_HASH}" ]; then
                "${FBINK_BIN}" -q -f -a -W GC16 -i "${FRAME_TMP}" >/dev/null 2>&1 || true
                PARTIAL_UPDATES=0
            else
                "${FBINK_BIN}" -q -a -W AUTO -i "${FRAME_TMP}" >/dev/null 2>&1 || true
                PARTIAL_UPDATES=$((PARTIAL_UPDATES + 1))
            fi
            LAST_HASH="${FRAME_HASH}"
        else
            rm -f "${FRAME_TMP}.new"
        fi
    fi

    SLEEP_US=$((POLL_MS * 1000))
    if [ "${SLEEP_US}" -lt 250000 ]; then
        SLEEP_US=250000
    fi
    usleep "${SLEEP_US}" 2>/dev/null || sleep 1
done
