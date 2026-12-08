#!/bin/sh
# Kindle Desk Hub - Smart Table Clock (PC synced or standalone offline clock)

set -u

CONFIG_FILE="/mnt/us/desk_hub/config.sh"
if [ -f "${CONFIG_FILE}" ]; then
    . "${CONFIG_FILE}"
fi

SERVER_URL="${SERVER_URL:-http://10.10.33.207:8787}"
BRIGHTNESS_LEVEL="${BRIGHTNESS_LEVEL:-10}"
CURL_BIN="/usr/bin/curl"

# Check if PC Desk Hub is reachable; if so, delegate cleanly to rich PC clock mode
if "${CURL_BIN}" -fsS --connect-timeout 2 --max-time 4 "${SERVER_URL}/api/health" >/dev/null 2>&1; then
    exec sh /mnt/us/desk_hub/desk_hub_pull.sh clock
fi

# Standalone offline fallback directly on Kindle PW3 using FBInk
FBINK_BIN="/var/tmp/fbink"
FBINK_SOURCE=""
for candidate in /mnt/us/koreader/fbink /mnt/us/libkh/bin/fbink /var/local/kmc/bin/fbink; do
    if [ -f "${candidate}" ]; then
        FBINK_SOURCE="${candidate}"
        break
    fi
done
[ -z "${FBINK_SOURCE}" ] && exit 1

cp -pf "${FBINK_SOURCE}" "${FBINK_BIN}"
chmod 777 "${FBINK_BIN}"

cleanup() {
    lipc-set-prop com.lab126.powerd preventScreenSaver 0 >/dev/null 2>&1 || true
    rm -f "${FBINK_BIN}"
    /usr/bin/xrefresh -d :0.0 >/dev/null 2>&1 || true
}
trap cleanup EXIT INT TERM

lipc-set-prop com.lab126.powerd preventScreenSaver 1 >/dev/null 2>&1 || true
lipc-set-prop com.lab126.powerd flIntensity "${BRIGHTNESS_LEVEL}" >/dev/null 2>&1 || true

LAST_MINUTE=""
while true; do
    NOW_HM="$(date '+%H:%M')"
    if [ "${NOW_HM}" != "${LAST_MINUTE}" ]; then
        NOW_DATE="$(date '+%A, %b %d %Y')"
        BAT_PCT="$(gasgauge-info -s 2>/dev/null || true)"
        "${FBINK_BIN}" -q -f -k >/dev/null 2>&1 || true
        "${FBINK_BIN}" -q -m -M -y -2 -S 6 "${NOW_HM}" >/dev/null 2>&1 || true
        "${FBINK_BIN}" -q -m -M -y 2 -S 2 "${NOW_DATE}" >/dev/null 2>&1 || true
        if [ -n "${BAT_PCT}" ]; then
            "${FBINK_BIN}" -q -m -y -2 "Standalone Clock  |  Battery ${BAT_PCT}" >/dev/null 2>&1 || true
        else
            "${FBINK_BIN}" -q -m -y -2 "Standalone Clock (Offline)" >/dev/null 2>&1 || true
        fi
        LAST_MINUTE="${NOW_HM}"
    fi
    sleep 15
done
