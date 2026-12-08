#!/bin/sh
# Starts Dropbear SSH server on port 2222 using KOReader's bundled SSH daemon

KOREADER_DIR="/mnt/us/koreader"
FBINK_BIN="/var/tmp/fbink"
DROPBEAR_BIN="/var/tmp/dropbear"
PID_FILE="/var/tmp/desk_dropbear.pid"

if [ ! -f "${KOREADER_DIR}/dropbear" ] || [ ! -f "${KOREADER_DIR}/fbink" ]; then
    exit 1
fi

cp -pf "${KOREADER_DIR}/fbink" "${FBINK_BIN}"
cp -pf "${KOREADER_DIR}/dropbear" "${DROPBEAR_BIN}"
chmod 777 "${FBINK_BIN}" "${DROPBEAR_BIN}"

if [ -f "${PID_FILE}" ] && kill -0 "$(cat "${PID_FILE}")" 2>/dev/null; then
    kill "$(cat "${PID_FILE}")" 2>/dev/null || true
    rm -f "${PID_FILE}"
    iptables -D INPUT -p tcp --dport 2222 -j ACCEPT >/dev/null 2>&1 || true
    "${FBINK_BIN}" -q -f -m -M "SSH Server Stopped (Port 2222)"
    sleep 2
    rm -f "${FBINK_BIN}" "${DROPBEAR_BIN}"
    exit 0
fi

iptables -I INPUT -p tcp --dport 2222 -j ACCEPT >/dev/null 2>&1 || true
"${DROPBEAR_BIN}" -E -R -p 2222 -P "${PID_FILE}" >/dev/null 2>&1 || true

KINDLE_IP="$(ip -4 addr show wlan0 2>/dev/null | sed -n 's/.*inet \([0-9.]*\).*/\1/p' | head -n 1)"
"${FBINK_BIN}" -q -f -m -M "SSH Active: ssh root@${KINDLE_IP:-kindle} -p 2222"
sleep 4
rm -f "${FBINK_BIN}"
