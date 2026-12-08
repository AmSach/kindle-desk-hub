#!/bin/sh
# Standalone Kindle Desk Lamp (pure white screen + max frontlight, zero PC needed)

set -u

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

PREV_BRIGHTNESS="$(lipc-get-prop com.lab126.powerd flIntensity 2>/dev/null || echo 10)"

cleanup() {
    lipc-set-prop com.lab126.powerd flIntensity "${PREV_BRIGHTNESS}" >/dev/null 2>&1 || true
    lipc-set-prop com.lab126.powerd preventScreenSaver 0 >/dev/null 2>&1 || true
    rm -f "${FBINK_BIN}"
    /usr/bin/xrefresh -d :0.0 >/dev/null 2>&1 || true
}
trap cleanup EXIT INT TERM

lipc-set-prop com.lab126.powerd preventScreenSaver 1 >/dev/null 2>&1 || true
lipc-set-prop com.lab126.powerd flIntensity 24 >/dev/null 2>&1 || true
"${FBINK_BIN}" -q -f -k >/dev/null 2>&1 || true

while true; do
    sleep 5
done
