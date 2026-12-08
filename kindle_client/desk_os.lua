-- Kindle Desk OS - Fast Unified Persistent E-Ink Shell for PW3 (5.16.2.1.1)
-- Renders directly via KOReader Device.screen / Blitbuffer / RenderText (no slow subprocess forks).
-- Fixes all hardware issues:
--   1. Never forces brightness on boot (keeps user's system flIntensity; adds [B-]/[B+]/[0] controls)
--   2. Never inverts colors by default (explicitly resets hardware nightmode to Day Paper; adds [DAY/NIGHT])
--   3. Built-in [PORTRAIT / LANDSCAPE] rotation button right in top toolbar
--   4. Bottom mode dock: SPOTIFY | CLOCK | BOARD | LAMP | PNG | PDF | SYNC | BOOKS
--   5. Instant [X EXIT] + Power-button exit back to Kindle Home

if not package.loaded["setupkoenv"] then
    package.path = "/mnt/us/desk_hub/?.lua;common/?.lua;frontend/?.lua;ffi/?.lua;" .. package.path
    package.cpath = "common/?.so;/usr/lib/lua/?.so;" .. package.cpath
    require("setupkoenv")
end

pcall(os.setlocale, "C", "numeric")
if io.stdout and io.stdout.setvbuf then pcall(function() io.stdout:setvbuf("line") end) end

-- Exact KOReader reader.lua bootstrap before requiring Device / UIManager
if G_defaults == nil then
    G_defaults = require("luadefaults"):open()
end
local DataStorage = require("datastorage")
if G_reader_settings == nil then
    G_reader_settings = require("luasettings"):open(DataStorage:getDataDir() .. "/settings.desk_os.lua")
end
require("gettext")

local Blitbuffer = require("ffi/blitbuffer")
pcall(function()
    if Blitbuffer.setUseCBB then
        Blitbuffer:setUseCBB(true)
        Blitbuffer:enableCBB(true)
    end
end)

local Device = require("device")
pcall(function()
    local CanvasContext = require("document/canvascontext")
    if CanvasContext and CanvasContext.init then
        CanvasContext:init(Device)
    end
end)

local UIManager = require("ui/uimanager")
local InputContainer = require("ui/widget/container/inputcontainer")
local Geom = require("ui/geometry")
local Font = require("ui/font")
local RenderText = require("ui/rendertext")
local RenderImage = require("ui/renderimage")
local time = require("ui/time")
local socket = require("socket")
local http = require("socket.http")
local https = require("ssl.https")
local ltn12 = require("ltn12")
local json = require("rapidjson")

https.TIMEOUT = 4
http.TIMEOUT = 1.2

local DeskOS = {}

local SERVER_URL = os.getenv("DESK_HUB_SERVER_URL") or "http://10.10.33.207:8787"
local SERVER_HOST, SERVER_PORT = SERVER_URL:match("^https?://([^:/]+):?(%d*)")
SERVER_PORT = tonumber(SERVER_PORT) or 8787

local STATE_PATH = "/mnt/us/desk_hub/desk_os_state.json"
local SPOTIFY_AUTH_PATH = "/mnt/us/desk_hub/spotify_auth.json"
local LYRICS_CACHE_DIR = "/var/tmp/desk_lyrics_cache"
local FRAME_CACHE_TMP = "/var/tmp/desk_os_pc_frame.png"

os.execute("mkdir -p " .. LYRICS_CACHE_DIR .. " >/dev/null 2>&1")

-- Screen / Color Constants
local WHITE = Blitbuffer.COLOR_WHITE
local BLACK = Blitbuffer.COLOR_BLACK
local GRAY_DARK = Blitbuffer.COLOR_GRAY_3
local GRAY_MID = Blitbuffer.COLOR_GRAY_6
local GRAY_LIGHT = Blitbuffer.COLOR_GRAY_E
local GRAY_CARD = Blitbuffer.COLOR_GRAY_D

-- Ensure hardware polarity starts cleanly in Day Paper mode (zero accidental color inversion)
pcall(function()
    if Device.screen.setHWNightmode then
        Device.screen:setHWNightmode(false)
    end
end)

local function read_file(path)
    local fh = io.open(path, "rb")
    if not fh then return nil end
    local data = fh:read("*a")
    fh:close()
    return data
end

local function write_file(path, content)
    local fh = io.open(path, "wb")
    if not fh then return false end
    fh:write(content)
    fh:close()
    return true
end

local function load_state()
    local raw = read_file(STATE_PATH)
    if raw then
        local ok, tbl = pcall(json.decode, raw)
        if ok and type(tbl) == "table" then
            return tbl
        end
    end
    return {
        mode = "clock",
        rotation = 0,
        night_mode = false,
    }
end

local function save_state(st)
    local ok, encoded = pcall(json.encode, st)
    if ok and encoded then
        write_file(STATE_PATH, encoded)
    end
end

local function get_system_brightness()
    if Device.powerd and Device.powerd.frontlightIntensity then
        local ok, val = pcall(function() return Device.powerd:frontlightIntensity() end)
        if ok and tonumber(val) then
            return tonumber(val)
        end
    end
    local h = io.popen("lipc-get-prop com.lab126.powerd flIntensity 2>/dev/null")
    if h then
        local v = tonumber((h:read("*l") or ""):gsub("%s+", ""))
        h:close()
        if v then return v end
    end
    return 0
end

local function set_system_brightness(level)
    local clamped = math.max(0, math.min(24, math.floor(tonumber(level) or 0)))
    if Device.powerd and Device.powerd.setIntensity then
        pcall(function() Device.powerd:setIntensity(clamped) end)
    else
        os.execute("lipc-set-prop com.lab126.powerd flIntensity " .. tostring(clamped) .. " >/dev/null 2>&1")
    end
    return clamped
end

local function read_battery_pct()
    if Device.powerd and Device.powerd.getCapacity then
        local ok, val = pcall(function() return Device.powerd:getCapacity() end)
        if ok and val then return tostring(val) .. "%" end
    end
    local h = io.popen("gasgauge-info -s 2>/dev/null")
    if not h then return "--" end
    local v = (h:read("*l") or ""):gsub("%s+", "")
    h:close()
    return v ~= "" and v or "--"
end

local CACHED_WIFI_IP = ""
local CACHED_WIFI_TS = 0
local CACHED_GW_IP = ""
local CACHED_GW_TS = 0
local PC_FAIL_STREAK = 0
local PC_COOLDOWN_UNTIL = 0
local HTTPS_COOLDOWN_UNTIL = 0

local function read_wifi_ip()
    local now_s = os.time()
    if (now_s - CACHED_WIFI_TS) < 20 and CACHED_WIFI_IP ~= "" then
        return CACHED_WIFI_IP
    end
    CACHED_WIFI_TS = now_s
    local h = io.popen("ip -4 addr show wlan0 2>/dev/null | sed -n 's/.*inet \\([0-9.]*\\).*/\\1/p' | head -n 1")
    if not h then return CACHED_WIFI_IP end
    local v = (h:read("*l") or ""):gsub("%s+", "")
    h:close()
    CACHED_WIFI_IP = v
    return v
end

local function read_default_gateway()
    local now_s = os.time()
    if (now_s - CACHED_GW_TS) < 20 and CACHED_GW_IP ~= "" then
        return CACHED_GW_IP
    end
    CACHED_GW_TS = now_s
    local h = io.popen("ip route 2>/dev/null | sed -n 's/^default via \\([0-9.]*\\).*/\\1/p' | head -n 1")
    if not h then return CACHED_GW_IP end
    local v = (h:read("*l") or ""):gsub("%s+", "")
    h:close()
    CACHED_GW_IP = v
    return v
end

-- =========================================================================
-- NETWORK HELPERS (NON-BLOCKING COOLDOWN TCP PROBE + HTTPS GUARD)
-- =========================================================================

local function try_tcp_connect(host, port, timeout_sec)
    if not host or host == "" then return false end
    local tcp = socket.tcp()
    if not tcp then return false end
    tcp:settimeout(timeout_sec or 0.12)
    local ok = tcp:connect(host, port)
    pcall(function() tcp:close() end)
    return ok == 1
end

local function fast_tcp_ping(timeout_sec, force_probe)
    local now_s = os.time()
    if not force_probe and PC_COOLDOWN_UNTIL > now_s then
        return false
    end
    local t = timeout_sec or 0.12
    if try_tcp_connect(SERVER_HOST, SERVER_PORT, t) then
        PC_FAIL_STREAK = 0
        PC_COOLDOWN_UNTIL = 0
        return true
    end
    local gw = read_default_gateway()
    for _, cand in ipairs({ "192.168.137.1", gw }) do
        if cand ~= "" and cand ~= SERVER_HOST and try_tcp_connect(cand, SERVER_PORT, t) then
            SERVER_HOST = cand
            SERVER_URL = string.format("http://%s:%d", SERVER_HOST, SERVER_PORT)
            PC_FAIL_STREAK = 0
            PC_COOLDOWN_UNTIL = 0
            return true
        end
    end
    PC_FAIL_STREAK = PC_FAIL_STREAK + 1
    if PC_FAIL_STREAK >= 2 then
        PC_COOLDOWN_UNTIL = now_s + 10
    end
    return false
end

local function http_fetch(req_url, method, headers, body, timeout_sec)
    local chunks = {}
    local is_https = req_url:sub(1, 5) == "https"
    local req_tbl = {
        url = req_url,
        method = method or "GET",
        headers = headers or {},
        sink = ltn12.sink.table(chunks),
    }
    if body then
        req_tbl.source = ltn12.source.string(body)
        req_tbl.headers["content-length"] = #body
        if not req_tbl.headers["content-type"] then
            req_tbl.headers["content-type"] = "application/x-www-form-urlencoded"
        end
    end
    if is_https then
        https.TIMEOUT = timeout_sec or 4
        local ok, code = https.request(req_tbl)
        return ok and tonumber(code) or nil, table.concat(chunks)
    else
        http.TIMEOUT = timeout_sec or 1.2
        local ok, code = http.request(req_tbl)
        return ok and tonumber(code) or nil, table.concat(chunks)
    end
end

local function url_encode(str)
    return (tostring(str or ""):gsub("([^%w%-_%.~])", function(c)
        return string.format("%%%02X", string.byte(c))
    end))
end

local function load_spotify_auth()
    local raw = read_file(SPOTIFY_AUTH_PATH)
    if not raw or #raw < 4 then return {} end
    local ok, parsed = pcall(json.decode, raw)
    return (ok and type(parsed) == "table") and parsed or {}
end

local function save_spotify_auth(auth_tbl)
    local ok, encoded = pcall(json.encode, auth_tbl)
    if ok and encoded then write_file(SPOTIFY_AUTH_PATH, encoded) end
end

local bit = require("bit")
local WEB_PLAYER_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
local FALLBACK_TOTP_VER = "61"
local FALLBACK_TOTP_SECRET = { 44, 55, 47, 42, 70, 40, 34, 114, 76, 74, 50, 111, 120, 97, 75, 76, 94, 102, 43, 69, 49, 120, 118, 80, 64, 78 }

local function sha1_raw(msg)
    local band, bor, bxor, bnot = bit.band, bit.bor, bit.bxor, bit.bnot
    local lshift, rshift, rol = bit.lshift, bit.rshift, bit.rol
    local msg_len = #msg
    local bit_len = msg_len * 8
    local pad_len = (56 - ((msg_len + 1) % 64)) % 64
    local hi_len = math.floor(bit_len / 4294967296)
    local lo_len = bit_len % 4294967296
    local padded = msg .. "\128" .. string.rep("\0", pad_len)
        .. string.char(
            band(rshift(hi_len, 24), 255), band(rshift(hi_len, 16), 255),
            band(rshift(hi_len, 8), 255), band(hi_len, 255),
            band(rshift(lo_len, 24), 255), band(rshift(lo_len, 16), 255),
            band(rshift(lo_len, 8), 255), band(lo_len, 255)
        )
    local h0, h1, h2, h3, h4 = 0x67452301, 0xEFCDAB89, 0x98BADCFE, 0x10325476, 0xC3D2E1F0
    local w = {}
    for chunk = 1, #padded, 64 do
        for i = 0, 15 do
            local idx = chunk + (i * 4)
            local b1, b2, b3, b4 = padded:byte(idx, idx + 3)
            w[i] = bor(lshift(b1, 24), lshift(b2, 16), lshift(b3, 8), b4)
        end
        for i = 16, 79 do
            w[i] = rol(bxor(w[i - 3], w[i - 8], w[i - 14], w[i - 16]), 1)
        end
        local a, b, c, d, e = h0, h1, h2, h3, h4
        for i = 0, 79 do
            local f, k
            if i <= 19 then
                f = bor(band(b, c), band(bnot(b), d))
                k = 0x5A827999
            elseif i <= 39 then
                f = bxor(b, c, d)
                k = 0x6ED9EBA1
            elseif i <= 59 then
                f = bor(band(b, c), band(b, d), band(c, d))
                k = 0x8F1BBCDC
            else
                f = bxor(b, c, d)
                k = 0xCA62C1D6
            end
            local tmp = band(rol(a, 5) + f + e + k + w[i], 0xFFFFFFFF)
            e, d, c, b, a = d, c, rol(b, 30), a, tmp
        end
        h0 = band(h0 + a, 0xFFFFFFFF)
        h1 = band(h1 + b, 0xFFFFFFFF)
        h2 = band(h2 + c, 0xFFFFFFFF)
        h3 = band(h3 + d, 0xFFFFFFFF)
        h4 = band(h4 + e, 0xFFFFFFFF)
    end
    local out = {}
    for _, h in ipairs({ h0, h1, h2, h3, h4 }) do
        out[#out + 1] = string.char(
            band(rshift(h, 24), 255), band(rshift(h, 16), 255),
            band(rshift(h, 8), 255), band(h, 255)
        )
    end
    return table.concat(out)
end

local function hmac_sha1_raw(key, msg)
    local bxor = bit.bxor
    if #key > 64 then key = sha1_raw(key) end
    if #key < 64 then key = key .. string.rep("\0", 64 - #key) end
    local opad, ipad = {}, {}
    for i = 1, 64 do
        local kb = key:byte(i)
        opad[i] = string.char(bxor(kb, 0x5C))
        ipad[i] = string.char(bxor(kb, 0x36))
    end
    return sha1_raw(table.concat(opad) .. sha1_raw(table.concat(ipad) .. msg))
end

local function generate_spotify_totp(secret_bytes, ts_sec)
    local bxor, band, lshift, bor = bit.bxor, bit.band, bit.lshift, bit.bor
    local digits = {}
    for i, val in ipairs(secret_bytes) do
        digits[i] = tostring(bxor(val, ((i - 1) % 33) + 9))
    end
    local key_str = table.concat(digits)
    local counter = math.floor((tonumber(ts_sec) or os.time()) / 30)
    local lo = counter % 4294967296
    local msg = string.char(
        0, 0, 0, 0,
        math.floor(lo / 16777216) % 256,
        math.floor(lo / 65536) % 256,
        math.floor(lo / 256) % 256,
        lo % 256
    )
    local dig = hmac_sha1_raw(key_str, msg)
    local off = band(dig:byte(20), 0x0F) + 1
    local b1, b2, b3, b4 = dig:byte(off, off + 3)
    local code_int = band(bor(lshift(b1, 24), lshift(b2, 16), lshift(b3, 8), b4), 0x7FFFFFFF)
    return string.format("%06d", code_int % 1000000)
end

local function html_unescape(s)
    return tostring(s or ""):gsub("&amp;", "&"):gsub("&#x27;", "'"):gsub("&#39;", "'"):gsub("&quot;", '"')
end

local function parse_lrc(lrc_text)
    local cues = {}
    if not lrc_text then return cues end
    for line in tostring(lrc_text):gmatch("[^\r\n]+") do
        local min_s, sec_s, frac_s, lyric = line:match("^%s*%[(%d+):(%d+)[%.%:](%d+)%]%s*(.*)$")
        if not min_s then
            min_s, sec_s, lyric = line:match("^%s*%[(%d+):(%d+)%]%s*(.*)$")
            frac_s = "0"
        end
        if min_s and sec_s then
            local frac_str = (frac_s .. "000"):sub(1, 3)
            local ms = (tonumber(min_s) * 60000) + (tonumber(sec_s) * 1000) + tonumber(frac_str)
            local clean = (lyric or ""):gsub("^%s+", ""):gsub("%s+$", "")
            table.insert(cues, { start_ms = ms, text = clean ~= "" and clean or "..." })
        end
    end
    table.sort(cues, function(a, b) return a.start_ms < b.start_ms end)
    return cues
end

local function fetch_lrclib_cues(track_title, artist_name, album_name, duration_ms)
    local slug = (artist_name .. "__" .. track_title):gsub("[^%w_-]+", "_")
    local cache_path = LYRICS_CACHE_DIR .. "/" .. slug .. ".json"
    local cached_raw = read_file(cache_path)
    if cached_raw then
        local ok, parsed = pcall(json.decode, cached_raw)
        if ok and type(parsed) == "table" and #parsed > 0 then return parsed end
    end

    local headers = { ["User-Agent"] = "KindleDeskOS/1.0" }
    local duration_sec = math.max(1, math.floor((duration_ms or 0) / 1000))
    local q_get = string.format(
        "https://lrclib.net/api/get?track_name=%s&artist_name=%s&duration=%d",
        url_encode(track_title), url_encode(artist_name), duration_sec
    )
    if album_name and album_name ~= "" then
        q_get = q_get .. "&album_name=" .. url_encode(album_name)
    end
    local st, body = http_fetch(q_get, "GET", headers, nil, 4)
    local cues = {}
    if st == 200 then
        local ok, data = pcall(json.decode, body)
        if ok and type(data) == "table" and data.syncedLyrics then
            cues = parse_lrc(data.syncedLyrics)
        end
    end
    if #cues == 0 then
        local q_s = string.format("https://lrclib.net/api/search?track_name=%s&artist_name=%s", url_encode(track_title), url_encode(artist_name))
        local s_code, s_body = http_fetch(q_s, "GET", headers, nil, 4)
        if s_code == 200 then
            local ok, list = pcall(json.decode, s_body)
            if ok and type(list) == "table" then
                for _, item in ipairs(list) do
                    if item.syncedLyrics and item.syncedLyrics ~= "" then
                        cues = parse_lrc(item.syncedLyrics)
                        break
                    end
                end
            end
        end
    end
    if #cues > 0 then
        local ok, enc = pcall(json.encode, cues)
        if ok and enc then write_file(cache_path, enc) end
    end
    return cues
end

-- =========================================================================
-- FAST IN-MEMORY DRAWING ENGINE (FONT CACHE + CENTERED TEXT + HITBOXES)
-- =========================================================================

local function get_font(font_choice, size_pt)
    local candidates = {
        serif = { "georgia.ttf", "NotoSerif-Regular.ttf", "cfont" },
        serif_bold = { "georgiab.ttf", "NotoSerif-Bold.ttf", "tfont" },
        serif_italic = { "georgiai.ttf", "NotoSerif-Italic.ttf", "cfont" },
        mono = { "CascadiaMono.ttf", "DroidSansMono.ttf", "scfont" },
        sans_bold = { "NotoSans-Bold.ttf", "tfont" },
    }
    for _, name in ipairs(candidates[font_choice] or { "cfont" }) do
        local ok, face = pcall(function() return Font:getFace(name, size_pt) end)
        if ok and face then return face end
    end
    return Font:getFace("cfont", size_pt)
end

local function measure_text(face, text)
    local metrics = RenderText:sizeUtf8Text(0, 2000, face, tostring(text or ""), true, false)
    return metrics.x, metrics.y_top, metrics.y_bottom
end

local function draw_centered_text(bb, center_x, y_top, face, text, color, max_width)
    local s = tostring(text or "")
    local w = measure_text(face, s)
    if max_width and w > max_width then
        s = RenderText:truncateTextByWidth(s, face, max_width, true, false)
        w = measure_text(face, s)
    end
    local _, yt, _ = measure_text(face, s)
    local x = math.floor(center_x - (w / 2))
    local baseline = math.floor(y_top + yt)
    RenderText:renderUtf8Text(bb, x, baseline, face, s, true, false, color)
    return w
end

local function draw_left_text(bb, x, y_top, face, text, color, max_width)
    local s = tostring(text or "")
    local w = measure_text(face, s)
    if max_width and w > max_width then
        s = RenderText:truncateTextByWidth(s, face, max_width, true, false)
    end
    local _, yt, _ = measure_text(face, s)
    RenderText:renderUtf8Text(bb, x, math.floor(y_top + yt), face, s, true, false, color)
end

local function draw_pill_button(hitboxes, bb, x, y, w, h, label, active, face, id, radius)
    local bg = active and BLACK or WHITE
    local fg = active and WHITE or BLACK
    bb:paintRoundedRect(x, y, w, h, bg, radius or 12)
    if not active then
        bb:paintBorder(x, y, w, h, 2, BLACK, radius or 12)
    end
    local _, yt, yb = measure_text(face, label)
    local text_h = yt + yb
    draw_centered_text(bb, x + (w / 2), y + ((h - text_h) / 2), face, label, fg, w - 12)
    table.insert(hitboxes, { id = id, x1 = x, y1 = y, x2 = x + w, y2 = y + h })
end

local function wrap_lines(text, face, max_w, max_lines)
    local words = {}
    for w in tostring(text or ""):gmatch("%S+") do table.insert(words, w) end
    if #words == 0 then return { "..." } end
    local lines = {}
    local cur = ""
    for _, w in ipairs(words) do
        local cand = cur == "" and w or (cur .. " " .. w)
        if measure_text(face, cand) <= max_w or cur == "" then
            cur = cand
        else
            table.insert(lines, cur)
            cur = w
            if max_lines and #lines >= max_lines then
                return lines
            end
        end
    end
    if cur ~= "" and (not max_lines or #lines < max_lines) then
        table.insert(lines, cur)
    end
    return lines
end

-- =========================================================================
-- APP DATA STATE & CONTROLLER
-- =========================================================================

function DeskOS:schedule_next_tick(delay_override_sec)
    if not self.running or not self.widget then return end
    if self._tick_cb then
        UIManager:unschedule(self._tick_cb)
    else
        self._tick_cb = function()
            if not self.running or not self.widget then return end
            local updated, full = self:background_tick()
            if updated and self.running and self.widget then
                UIManager:setDirty(self.widget, full and "full" or "ui")
            end
            if self.running then
                self:schedule_next_tick()
            end
        end
    end
    UIManager:scheduleIn(delay_override_sec or self:compute_refresh_interval(), self._tick_cb)
end

function DeskOS:request_exit(launch_books)
    if not self.running then return end
    self.running = false
    self.launch_koreader = launch_books == true
    if self._tick_cb then
        UIManager:unschedule(self._tick_cb)
    end
    if self.state.mode == "lamp" then
        set_system_brightness(self.pre_lamp_brightness)
    end
    pcall(function()
        if Device.screen.setHWNightmode then Device.screen:setHWNightmode(false) end
        if Device.screen.setRotationMode then Device.screen:setRotationMode(0) end
    end)
    save_state(self.state)
    if self.launch_koreader then
        write_file("/var/tmp/desk_os_launch_koreader", "1\n")
    end
    if self.widget then
        UIManager:close(self.widget)
    end
end

function DeskOS:build_touch_zones()
    local desk_ref = self
    local on_press = function(ges)
        if ges and ges.pos and desk_ref.widget then
            local changed, full = desk_ref:handle_tap(ges.pos.x, ges.pos.y)
            if not desk_ref.running then return true end
            if changed then
                UIManager:setDirty(desk_ref.widget, full and "full" or "ui")
                -- Defer any slow network polling 60ms AFTER screen paint so touches feel instant!
                local quick = desk_ref.pending_mode_sync and 0.06 or nil
                desk_ref:schedule_next_tick(quick)
            end
        end
        return true
    end
    return {
        { id = "desk_os_tap", ges = "tap", rate = 5, screen_zone = { ratio_x = 0, ratio_y = 0, ratio_w = 1, ratio_h = 1 }, handler = on_press },
        { id = "desk_os_dtap", ges = "double_tap", rate = 5, screen_zone = { ratio_x = 0, ratio_y = 0, ratio_w = 1, ratio_h = 1 }, handler = on_press },
        { id = "desk_os_hold", ges = "hold", rate = 3, screen_zone = { ratio_x = 0, ratio_y = 0, ratio_w = 1, ratio_h = 1 }, handler = on_press },
    }
end

function DeskOS:run(initial_mode)
    self.state = load_state()
    if initial_mode and initial_mode ~= "" then
        self.state.mode = initial_mode
    end
    pcall(function()
        if Device.screen.setHWNightmode then
            Device.screen:setHWNightmode(self.state.night_mode == true)
        end
        if Device.screen.setRotationMode then
            Device.screen:setRotationMode(tonumber(self.state.rotation) or 0)
        end
    end)

    -- Respect existing system brightness cleanly! Never hijack on boot.
    self.user_brightness = get_system_brightness()
    self.pre_lamp_brightness = self.user_brightness
    self.pc_online = false
    self.spotify_track = nil
    self.spotify_cues = {}
    self.spotify_track_id = ""
    self.leaderboard_items = nil
    self.pc_frame_hash = ""
    self.status_banner = ""
    self.last_clock_min = os.date("%Y-%m-%d %H:%M")
    self.last_clock_net = nil
    self.clock_flips = 0
    self.pending_mode_sync = true
    self.running = true
    self.launch_koreader = false
    self.hitboxes = {}

    if self.state.mode == "lamp" then
        self.pre_lamp_brightness = self.user_brightness
        self.user_brightness = set_system_brightness(24)
    end

    local desk_ref = self
    local DeskWidget = InputContainer:extend{
        name = "desk_os",
        covers_fullscreen = true,
        is_always_active = true,
    }

    function DeskWidget:init()
        local W = Device.screen.getWidth and Device.screen:getWidth() or Device.screen.bb:getWidth()
        local H = Device.screen.getHeight and Device.screen:getHeight() or Device.screen.bb:getHeight()
        self.dimen = Geom:new{ x = 0, y = 0, w = W, h = H }
        self:registerTouchZones(desk_ref:build_touch_zones())
    end

    function DeskWidget:getSize()
        local W = Device.screen.getWidth and Device.screen:getWidth() or Device.screen.bb:getWidth()
        local H = Device.screen.getHeight and Device.screen:getHeight() or Device.screen.bb:getHeight()
        return Geom:new{ x = 0, y = 0, w = W, h = H }
    end

    function DeskWidget:paintTo(bb, x, y)
        desk_ref:paint_framebuffer(bb)
    end

    function DeskWidget:onCloseWidget()
        if desk_ref._tick_cb then
            UIManager:unschedule(desk_ref._tick_cb)
        end
    end

    self.widget = DeskWidget:new{}
    UIManager:show(self.widget, "full")
    -- Paint initial clock/mode screen immediately, probe network 60ms later!
    self:schedule_next_tick(0.06)
    UIManager:run()

    if self.running then
        self:request_exit(false)
    end
    return self.launch_koreader
end

function DeskOS:compute_refresh_interval()
    local m = self.state.mode
    if m == "clock" then return 4 end
    if m == "lamp" then return 30 end
    if m == "spotify" then
        if self.pc_online or self.spotify_track then return 1.5 end
        return 8
    end
    if m == "png" or m == "pdf" then
        return self.pc_online and 2.5 or 8
    end
    return 18
end

function DeskOS:switch_mode(next_mode)
    if next_mode == self.state.mode then return false, false end
    if self.state.mode == "lamp" and next_mode ~= "lamp" then
        self.user_brightness = set_system_brightness(self.pre_lamp_brightness)
    elseif next_mode == "lamp" and self.state.mode ~= "lamp" then
        self.pre_lamp_brightness = self.user_brightness
        self.user_brightness = set_system_brightness(24)
    end
    self.state.mode = next_mode
    save_state(self.state)
    self.pc_frame_hash = ""
    self.status_banner = ""
    self.last_clock_min = ""
    self.pending_mode_sync = true
    -- Paint immediately (<5ms); defer TCP/HTTPS poll to background tick!
    return true, true
end

function DeskOS:toggle_orientation()
    local cur = tonumber(self.state.rotation) or 0
    -- Toggle smoothly Portrait (0) <-> Landscape CW (1)
    local nxt = (cur == 0) and 1 or 0
    self.state.rotation = nxt
    save_state(self.state)
    pcall(function()
        if Device.screen.setRotationMode then
            Device.screen:setRotationMode(nxt)
        end
        if self.widget then
            local W = Device.screen.getWidth and Device.screen:getWidth() or Device.screen.bb:getWidth()
            local H = Device.screen.getHeight and Device.screen:getHeight() or Device.screen.bb:getHeight()
            self.widget.dimen = Geom:new{ x = 0, y = 0, w = W, h = H }
            if self.widget.registerTouchZones then
                self.widget:registerTouchZones(self:build_touch_zones())
            end
        end
    end)
    self.pc_frame_hash = ""
    self.pending_orient_sync = (nxt == 0) and "portrait" or "landscape_right"
    self.pending_mode_sync = true
    return true, true
end

function DeskOS:toggle_night_mode()
    self.state.night_mode = not self.state.night_mode
    save_state(self.state)
    pcall(function()
        if Device.screen.setHWNightmode then
            Device.screen:setHWNightmode(self.state.night_mode)
        end
    end)
    return true, true
end

function DeskOS:sync_wifi_update()
    PC_COOLDOWN_UNTIL = 0
    HTTPS_COOLDOWN_UNTIL = 0
    PC_FAIL_STREAK = 0
    if not fast_tcp_ping(0.3, true) then
        self.pc_online = false
        self.status_banner = "PC Studio offline at " .. SERVER_URL
        return true, false
    end
    self.pc_online = true
    local st, lua_code = http_fetch(SERVER_URL .. "/api/kindle/client/desk_os.lua", "GET", nil, nil, 3)
    if st == 200 and lua_code and #lua_code > 500 then
        write_file("/mnt/us/desk_hub/desk_os.lua", lua_code)
        local auth_st, auth_json = http_fetch(SERVER_URL .. "/api/spotify/kindle-auth", "GET", nil, nil, 2)
        if auth_st == 200 and auth_json and #auth_json > 10 then
            write_file(SPOTIFY_AUTH_PATH, auth_json)
        end
        self.status_banner = "Synced Desk OS + Auth over Wi-Fi!"
    else
        self.status_banner = "Wi-Fi Sync OK (no changes)."
    end
    return true, false
end

function DeskOS:handle_tap(x, y)
    -- Pure lamp exit: tapping anywhere outside toolbar leaves lamp mode or exits cleanly
    for i = #self.hitboxes, 1, -1 do
        local hb = self.hitboxes[i]
        if x >= hb.x1 and x <= hb.x2 and y >= hb.y1 and y <= hb.y2 then
            local id = hb.id
            if id == "exit" then
                self:request_exit(false)
                return false, false
            elseif id == "books" then
                self:request_exit(true)
                return false, false
            elseif id == "rotate" then
                return self:toggle_orientation()
            elseif id == "invert" then
                return self:toggle_night_mode()
            elseif id == "b_minus" then
                self.user_brightness = set_system_brightness(self.user_brightness - 2)
                return true, false
            elseif id == "b_plus" then
                self.user_brightness = set_system_brightness(self.user_brightness + 2)
                return true, false
            elseif id == "b_off" then
                self.user_brightness = set_system_brightness(0)
                return true, false
            elseif id == "sync" then
                return self:sync_wifi_update()
            elseif id == "pdf_prev" then
                http_fetch(SERVER_URL .. "/api/pdfs/select", "POST", { ["content-type"] = "application/json" }, '{"delta":-1}', 0.8)
                self.pc_frame_hash = ""
                return true, false
            elseif id == "pdf_next" then
                http_fetch(SERVER_URL .. "/api/pdfs/select", "POST", { ["content-type"] = "application/json" }, '{"delta":1}', 0.8)
                self.pc_frame_hash = ""
                return true, false
            elseif id == "mode_spotify" then return self:switch_mode("spotify")
            elseif id == "mode_clock" then return self:switch_mode("clock")
            elseif id == "mode_leaderboard" then return self:switch_mode("leaderboard")
            elseif id == "mode_lamp" then return self:switch_mode("lamp")
            elseif id == "mode_png" then return self:switch_mode("png")
            elseif id == "mode_pdf" then return self:switch_mode("pdf")
            end
        end
    end

    if self.state.mode == "lamp" then
        return self:switch_mode("clock")
    end
    return false, false
end

function DeskOS:background_tick()
    local m = self.state.mode
    local force_probe = self.pending_mode_sync == true
    self.pending_mode_sync = false

    if self.pending_orient_sync then
        local orient_val = self.pending_orient_sync
        self.pending_orient_sync = nil
        if fast_tcp_ping(0.15, true) then
            http_fetch(SERVER_URL .. "/api/orientation", "POST", { ["content-type"] = "application/json" }, '{"orientation":"' .. orient_val .. '"}', 0.5)
        end
    end

    if force_probe and (m == "spotify" or m == "clock" or m == "leaderboard" or m == "png" or m == "pdf") then
        if fast_tcp_ping(0.15, true) then
            self.pc_online = true
            http_fetch(SERVER_URL .. "/api/mode", "POST", { ["content-type"] = "application/json" }, '{"mode":"' .. m .. '"}', 0.5)
        end
    end

    if m == "clock" then
        local cur_min = os.date("%Y-%m-%d %H:%M")
        local net_now = fast_tcp_ping(0.12, force_probe)
        self.pc_online = net_now
        if cur_min ~= self.last_clock_min or net_now ~= self.last_clock_net then
            self.last_clock_min = cur_min
            self.last_clock_net = net_now
            self.clock_flips = (self.clock_flips or 0) + 1
            return true, (self.clock_flips % 15 == 0)
        end
        return false, false
    end
    if m == "lamp" then return false, false end

    self.pc_online = fast_tcp_ping(0.12, force_probe)
    if self.pc_online then
        local st, meta = http_fetch(SERVER_URL .. "/api/kindle/meta.txt", "GET", nil, nil, 0.9)
        if st == 200 and meta then
            local _, fhash, _, full_f = meta:match("^([^|]*)|([^|]*)|([^|]*)|([^\r\n]*)")
            if fhash and fhash ~= "" and fhash ~= self.pc_frame_hash then
                local ic, ibytes = http_fetch(SERVER_URL .. "/api/kindle/preview.png", "GET", nil, nil, 2.0)
                if ic == 200 and ibytes and #ibytes > 100 then
                    write_file(FRAME_CACHE_TMP, ibytes)
                    self.pc_frame_hash = fhash
                    return true, (full_f == "1")
                end
            end
        end
    end

    if os.time() < HTTPS_COOLDOWN_UNTIL then
        return false, false
    end

    if m == "spotify" then
        return self:poll_spotify_standalone(), false
    elseif m == "leaderboard" then
        return self:poll_leaderboard_standalone(), false
    end
    return false, false
end

function DeskOS:ensure_sp_dc_tokens(sp_dc_cookie)
    local now_s = os.time()
    if self.sp_web_token and self.sp_client_token and (self.sp_web_exp or 0) > (now_s + 60) then
        return self.sp_web_token, self.sp_client_token
    end

    local cookie_hdrs = {
        ["Cookie"] = "sp_dc=" .. tostring(sp_dc_cookie),
        ["User-Agent"] = WEB_PLAYER_UA,
        ["Referer"] = "https://open.spotify.com/",
        ["Origin"] = "https://open.spotify.com",
    }
    local st_t, body_t = http_fetch("https://open.spotify.com/api/server-time", "GET", cookie_hdrs, nil, 2.5)
    if st_t ~= 200 then
        HTTPS_COOLDOWN_UNTIL = now_s + 12
        return nil, nil
    end
    local ok_t, tj = pcall(json.decode, body_t)
    local server_time = (ok_t and tj and tonumber(tj.serverTime)) or now_s
    self.sp_clock_offset_ms = (server_time - now_s) * 1000

    local totp_ver, sec_bytes = FALLBACK_TOTP_VER, FALLBACK_TOTP_SECRET
    local sec_cache = read_file("/var/tmp/desk_sp_secrets.json")
    if not sec_cache then
        local st_m, body_m = http_fetch("https://raw.githubusercontent.com/xyloflake/spot-secrets-go/refs/heads/main/secrets/secretDict.json", "GET", nil, nil, 2.0)
        if st_m == 200 and body_m and #body_m > 10 then
            write_file("/var/tmp/desk_sp_secrets.json", body_m)
            sec_cache = body_m
        end
    end
    if sec_cache then
        local ok_s, sd = pcall(json.decode, sec_cache)
        if ok_s and type(sd) == "table" then
            local best_v = 0
            for k, v in pairs(sd) do
                local kn = tonumber(k) or 0
                if kn > best_v and type(v) == "table" and #v > 0 then
                    best_v = kn
                    totp_ver = tostring(k)
                    sec_bytes = v
                end
            end
        end
    end

    local code_loc = generate_spotify_totp(sec_bytes, now_s)
    local code_srv = generate_spotify_totp(sec_bytes, server_time)
    local tok_url = string.format(
        "https://open.spotify.com/api/token?reason=init&productType=web-player&totp=%s&totpServer=%s&totpVer=%s",
        code_loc, code_srv, totp_ver
    )
    local st_tok, body_tok = http_fetch(tok_url, "GET", cookie_hdrs, nil, 2.5)
    if st_tok ~= 200 then
        HTTPS_COOLDOWN_UNTIL = now_s + 12
        return nil, nil
    end
    local ok_tk, tkj = pcall(json.decode, body_tok)
    if not ok_tk or not tkj or not tkj.accessToken or tkj.accessToken == "" then
        return nil, nil
    end

    local access_tok = tostring(tkj.accessToken)
    local cid = tostring(tkj.clientId or "")
    local exp_ms = tonumber(tkj.accessTokenExpirationTimestampMs) or 0
    local client_tok = ""
    if cid ~= "" then
        local ct_body = json.encode({
            client_data = {
                client_version = "1.2.52.442",
                client_id = cid,
                js_sdk_data = { device_brand = "unknown", device_model = "unknown", os = "windows", os_version = "NT 10.0" },
            },
        })
        local st_ct, body_ct = http_fetch(
            "https://clienttoken.spotify.com/v1/clienttoken",
            "POST",
            { ["Accept"] = "application/json", ["Content-Type"] = "application/json" },
            ct_body,
            2.5
        )
        if st_ct == 200 and body_ct then
            local ok_c, ctj = pcall(json.decode, body_ct)
            if ok_c and ctj and ctj.granted_token and ctj.granted_token.token then
                client_tok = tostring(ctj.granted_token.token)
            end
        end
    end

    self.sp_web_token = access_tok
    self.sp_client_token = client_tok
    self.sp_web_exp = (exp_ms > 0) and math.floor(exp_ms / 1000) or (now_s + 1800)
    return access_tok, client_tok
end

function DeskOS:fetch_sp_dc_color_lyrics(tid, web_tok, client_tok)
    local cache_path = LYRICS_CACHE_DIR .. "/sp_" .. tostring(tid) .. ".json"
    local cached_raw = read_file(cache_path)
    if cached_raw then
        local ok_c, parsed_c = pcall(json.decode, cached_raw)
        if ok_c and type(parsed_c) == "table" and #parsed_c > 0 then return parsed_c end
    end

    local hdrs = {
        ["Authorization"] = "Bearer " .. web_tok,
        ["app-platform"] = "WebPlayer",
        ["User-Agent"] = WEB_PLAYER_UA,
    }
    if client_tok and client_tok ~= "" then hdrs["client-token"] = client_tok end
    local st, body = http_fetch(
        "https://spclient.wg.spotify.com/color-lyrics/v2/track/" .. url_encode(tid) .. "?format=json&market=from_token",
        "GET", hdrs, nil, 2.5
    )
    local cues = {}
    if st == 200 and body and #body > 10 then
        local ok, lyr = pcall(json.decode, body)
        local lines = (ok and lyr and lyr.lyrics and lyr.lyrics.lines) or {}
        for _, line_obj in ipairs(lines) do
            local txt = tostring(line_obj.words or ""):gsub("^%s+", ""):gsub("%s+$", "")
            if txt ~= "" then
                table.insert(cues, { start_ms = tonumber(line_obj.startTimeMs) or 0, text = txt })
            end
        end
    end
    if #cues > 0 then
        local ok_enc, enc = pcall(json.encode, cues)
        if ok_enc and enc then write_file(cache_path, enc) end
    end
    return cues
end

function DeskOS:resolve_sp_dc_track_meta(tid)
    self._track_meta_cache = self._track_meta_cache or {}
    if self._track_meta_cache[tid] then
        return self._track_meta_cache[tid]
    end
    local meta = { title = "Spotify Connect", artist = "Spotify", album = "" }
    local st, body = http_fetch("https://open.spotify.com/track/" .. url_encode(tid), "GET", { ["User-Agent"] = WEB_PLAYER_UA }, nil, 2.5)
    if st == 200 and body then
        local raw_t = body:match('<meta[^>]+property="og:title"[^>]+content="([^"]+)"')
            or body:match('<meta[^>]+content="([^"]+)"[^>]+property="og:title"')
        local raw_d = body:match('<meta[^>]+property="og:description"[^>]+content="([^"]+)"')
            or body:match('<meta[^>]+content="([^"]+)"[^>]+property="og:description"')
        if raw_t and raw_t ~= "" then meta.title = html_unescape(raw_t) end
        if raw_d and raw_d ~= "" then
            local parts = {}
            local full_d = html_unescape(raw_d)
            local search_pos = 1
            while true do
                local s_idx, e_idx = full_d:find(" · ", search_pos, true)
                local chunk = s_idx and full_d:sub(search_pos, s_idx - 1) or full_d:sub(search_pos)
                local cleaned = chunk:gsub("^%s+", ""):gsub("%s+$", "")
                if cleaned ~= "" then table.insert(parts, cleaned) end
                if not s_idx then break end
                search_pos = e_idx + 1
            end
            if parts[1] then meta.artist = parts[1] end
            if parts[2] and parts[2]:lower() ~= "song" and parts[2]:lower() ~= "single" then
                meta.album = parts[2]
            end
        end
    end
    self._track_meta_cache[tid] = meta
    return meta
end

function DeskOS:poll_spotify_sp_dc(sp_dc_cookie)
    local web_tok, client_tok = self:ensure_sp_dc_tokens(sp_dc_cookie)
    if not web_tok then return false end

    local hdrs = {
        ["Authorization"] = "Bearer " .. web_tok,
        ["app-platform"] = "WebPlayer",
        ["Accept"] = "application/json",
        ["Content-Type"] = "application/json",
        ["User-Agent"] = WEB_PLAYER_UA,
        ["x-spotify-connection-id"] = "kindle_desk_os_conn_1",
    }
    if client_tok and client_tok ~= "" then hdrs["client-token"] = client_tok end

    local cs_body = '{"member_type":"CONNECT_STATE","device":{"device_info":{"capabilities":{"can_be_player":false,"hidden":true}}}}'
    local st, body = http_fetch(
        "https://gue1-spclient.spotify.com/connect-state/v1/devices/hobs_kindle_desk_hub_01",
        "PUT", hdrs, cs_body, 2.5
    )
    if st == 401 then
        self.sp_web_token = nil
        return false
    end
    if st ~= 200 or not body or #body < 10 then
        HTTPS_COOLDOWN_UNTIL = os.time() + 10
        return false
    end

    local ok, payload = pcall(json.decode, body)
    local ps = (ok and payload and payload.player_state) or nil
    local track_uri = ps and ps.track and tostring(ps.track.uri or "") or ""
    local tid = track_uri:match("spotify:track:([%w]+)")
    if not tid then return false end

    local meta = self:resolve_sp_dc_track_meta(tid)
    local dur_ms = math.max(1, tonumber(ps.duration) or 1)
    local base_pos = tonumber(ps.position_as_of_timestamp) or 0
    local cs_ts = tonumber(ps.timestamp) or 0
    local is_play = (ps.is_playing == true) and not (ps.is_paused == true)
    local now_ms = (os.time() * 1000) + (self.sp_clock_offset_ms or 0)
    local elapsed_ms = (is_play and cs_ts > 0) and math.max(0, now_ms - cs_ts) or 0
    local prog_ms = math.min(dur_ms, base_pos + elapsed_ms)

    if tid ~= self.spotify_track_id then
        local cues = self:fetch_sp_dc_color_lyrics(tid, web_tok, client_tok)
        if #cues == 0 then
            cues = fetch_lrclib_cues(meta.title, meta.artist, meta.album, dur_ms)
        end
        self.spotify_cues = cues
        self.spotify_track_id = tid
    end
    self.spotify_track = {
        title = meta.title,
        artist = meta.artist,
        album = meta.album,
        progress_ms = prog_ms,
        duration_ms = dur_ms,
        is_playing = is_play,
    }
    return true
end

function DeskOS:poll_spotify_standalone()
    local auth = load_spotify_auth()
    if auth.sp_dc and auth.sp_dc ~= "" then
        if self:poll_spotify_sp_dc(auth.sp_dc) then
            return true
        end
    end
    if not auth.access_token or auth.access_token == "" then
        return false
    end
    local st, body = http_fetch(
        "https://api.spotify.com/v1/me/player/currently-playing",
        "GET",
        { ["Authorization"] = "Bearer " .. tostring(auth.access_token) },
        nil,
        2
    )
    if not st then
        HTTPS_COOLDOWN_UNTIL = os.time() + 12
        return false
    end
    if st == 204 then
        return false
    end
    if st == 200 and body and #body > 10 then
        local ok, payload = pcall(json.decode, body)
        if ok and payload and payload.item then
            local item = payload.item
            local tid = tostring(item.id or "")
            local title = tostring(item.name or "Unknown")
            local artist = (item.artists and item.artists[1] and item.artists[1].name) or "Spotify"
            local album = (item.album and item.album.name) or ""
            local duration_ms = tonumber(item.duration_ms) or 1
            local progress_ms = tonumber(payload.progress_ms) or 0
            if tid ~= self.spotify_track_id then
                self.spotify_cues = fetch_lrclib_cues(title, artist, album, duration_ms)
                self.spotify_track_id = tid
            end
            self.spotify_track = {
                title = title, artist = artist, album = album,
                progress_ms = progress_ms, duration_ms = duration_ms,
                is_playing = payload.is_playing == true,
            }
            return true
        end
    else
        HTTPS_COOLDOWN_UNTIL = os.time() + 12
    end
    return false
end

function DeskOS:poll_leaderboard_standalone()
    local st, body = http_fetch(
        "https://api.github.com/search/repositories?q=topic:e-ink&sort=stars&order=desc&per_page=6",
        "GET",
        { ["User-Agent"] = "KindleDeskOS/1.0", ["Accept"] = "application/vnd.github+json" },
        nil,
        2.5
    )
    if st == 200 then
        local ok, data = pcall(json.decode, body)
        if ok and data and type(data.items) == "table" then
            self.leaderboard_items = data.items
            return true
        end
    else
        HTTPS_COOLDOWN_UNTIL = os.time() + 12
    end
    return false
end

-- =========================================================================
-- MAIN RENDERER (PORTRAIT 1072x1448 & LANDSCAPE 1448x1072 RESPONSIVE)
-- =========================================================================

function DeskOS:paint_framebuffer(bb)
    self.hitboxes = {}
    local target_bb = bb or Device.screen.bb
    local W, H = target_bb:getWidth(), target_bb:getHeight()
    local is_land = W > H

    target_bb:fill(WHITE)

    -- Special pure Lamp mode (still keeps Exit & Lamp-Off accessible smoothly)
    if self.state.mode == "lamp" then
        local font_m = get_font("mono", 14)
        draw_pill_button(self.hitboxes, target_bb, 24, H - 90, 320, 64, "EXIT LAMP (24/24)", false, font_m, "mode_clock", 12)
        draw_pill_button(self.hitboxes, target_bb, W - 210, H - 90, 184, 64, "EXIT OS", false, font_m, "exit", 12)
        return
    end

    local font_pill = get_font("mono", 14)
    local font_small = get_font("mono", 13)

    -- 1. TOP CONTROL RIBBON (98px height - crisp touch targets at 300 PPI)
    local top_h = 98
    target_bb:paintRect(0, 0, W, top_h, GRAY_LIGHT)
    target_bb:paintRect(0, top_h - 2, W, 2, BLACK)

    local orient_lbl = is_land and "LANDSCAPE" or "PORTRAIT"
    local day_lbl = self.state.night_mode and "NIGHT" or "DAY"
    local clock_now = os.date("%I:%M"):gsub("^0", "") .. " " .. os.date("%p")
    local b_lbl = string.format("B:%d", self.user_brightness)

    draw_left_text(target_bb, 20, 12, get_font("serif_bold", 20), "DESK OS", BLACK, 210)
    draw_left_text(target_bb, 20, 56, font_small, clock_now .. " | " .. read_battery_pct(), GRAY_DARK, 340)

    local rx = W - 14
    local btn_y = 16
    local btn_h = 66
    rx = rx - 134
    draw_pill_button(self.hitboxes, target_bb, rx, btn_y, 134, btn_h, "X EXIT", true, font_pill, "exit", 10)

    rx = rx - 178
    draw_pill_button(self.hitboxes, target_bb, rx, btn_y, 168, btn_h, orient_lbl, false, font_pill, "rotate", 10)

    rx = rx - 114
    draw_pill_button(self.hitboxes, target_bb, rx, btn_y, 104, btn_h, day_lbl, self.state.night_mode, font_pill, "invert", 10)

    rx = rx - 64
    draw_pill_button(self.hitboxes, target_bb, rx, btn_y, 56, btn_h, "+", false, font_pill, "b_plus", 10)
    rx = rx - 94
    draw_pill_button(self.hitboxes, target_bb, rx, btn_y, 88, btn_h, b_lbl, false, font_small, "b_off", 10)
    rx = rx - 64
    draw_pill_button(self.hitboxes, target_bb, rx, btn_y, 56, btn_h, "-", false, font_pill, "b_minus", 10)

    -- 2. BOTTOM DOCK BAR (100px height)
    local dock_h = 100
    local dock_y = H - dock_h
    target_bb:paintRect(0, dock_y, W, dock_h, GRAY_LIGHT)
    target_bb:paintRect(0, dock_y, W, 2, BLACK)

    local tabs = {
        { id = "mode_spotify", key = "spotify", lbl = "SPOTIFY" },
        { id = "mode_clock", key = "clock", lbl = "CLOCK" },
        { id = "mode_leaderboard", key = "leaderboard", lbl = "BOARD" },
        { id = "mode_lamp", key = "lamp", lbl = "LAMP" },
        { id = "mode_png", key = "png", lbl = "PNG" },
        { id = "mode_pdf", key = "pdf", lbl = "PDF" },
        { id = "sync", key = "_sync", lbl = "SYNC" },
        { id = "books", key = "_books", lbl = "BOOKS" },
    }
    local pad_x = 14
    local gap_x = 8
    local avail_w = W - (pad_x * 2) - (gap_x * (#tabs - 1))
    local tab_w = math.floor(avail_w / #tabs)
    for i, t in ipairs(tabs) do
        local tx = pad_x + ((i - 1) * (tab_w + gap_x))
        draw_pill_button(self.hitboxes, target_bb, tx, dock_y + 16, tab_w, 68, t.lbl, self.state.mode == t.key, font_pill, t.id, 12)
    end

    -- 3. CENTER WORKSPACE (y = top_h .. dock_y)
    local work_top = top_h + 12
    local work_bottom = dock_y - 12
    local work_h = work_bottom - work_top
    self:render_workspace(target_bb, W, work_top, work_h, is_land)
end

function DeskOS:render(full_flash)
    if Device.screen.beforePaint then Device.screen:beforePaint() end
    self:paint_framebuffer(Device.screen.bb)
    local W, H = Device.screen.bb:getWidth(), Device.screen.bb:getHeight()
    if full_flash then
        Device.screen:refreshFull(0, 0, W, H)
    else
        Device.screen:refreshUI(0, 0, W, H)
    end
    if Device.screen.afterPaint then Device.screen:afterPaint() end
end

function DeskOS:render_workspace(bb, W, top_y, work_h, is_land)
    local m = self.state.mode

    -- If PC Studio PNG is available for Spotify / PNG / PDF, blit cleanly inside workspace!
    if self.pc_online and self.pc_frame_hash ~= "" and (m == "spotify" or m == "png" or m == "pdf" or m == "leaderboard") then
        local ok, img_bb = pcall(function()
            return RenderImage:renderImageFile(FRAME_CACHE_TMP, false, W - 24, work_h - (m == "pdf" and 78 or 10))
        end)
        if ok and img_bb then
            local bx = math.floor((W - img_bb:getWidth()) / 2)
            local by = math.floor(top_y + ((work_h - (m == "pdf" and 78 or 0) - img_bb:getHeight()) / 2))
            bb:blitFrom(img_bb, bx, math.max(top_y, by))
            img_bb:free()
            if m == "pdf" then
                local font_p = get_font("mono", 14)
                draw_pill_button(self.hitboxes, bb, 36, top_y + work_h - 70, 240, 60, "< PREV PAGE", false, font_p, "pdf_prev", 12)
                draw_pill_button(self.hitboxes, bb, W - 276, top_y + work_h - 70, 240, 60, "NEXT PAGE >", false, font_p, "pdf_next", 12)
            end
            return
        end
    end

    if m == "clock" then
        local hm = os.date("%I:%M"):gsub("^0", "")
        local ampm = os.date("%p")
        local clk_pt = is_land and 216 or 190
        local f_clk = get_font("serif_bold", clk_pt)
        local clk_w, yt_c, yb_c = measure_text(f_clk, hm)
        while clk_w > (W - 72) and clk_pt > 120 do
            clk_pt = clk_pt - 14
            f_clk = get_font("serif_bold", clk_pt)
            clk_w, yt_c, yb_c = measure_text(f_clk, hm)
        end
        local f_sub = get_font("serif_italic", is_land and 32 or 29)
        local f_meta = get_font("mono", is_land and 19 or 17)
        local date_str = os.date("%A, %B %d, %Y") .. "  (" .. ampm .. ")"
        local _, yt_d, yb_d = measure_text(f_sub, date_str)
        local total_h = (yt_c + yb_c) + 42 + (yt_d + yb_d) + 38 + 44
        local cy = top_y + math.max(12, math.floor((work_h - total_h) / 2))
        draw_centered_text(bb, W / 2, cy, f_clk, hm, BLACK)
        local date_y = cy + yt_c + yb_c + 42
        draw_centered_text(bb, W / 2, date_y, f_sub, date_str, GRAY_DARK, W - 64)
        local ip = read_wifi_ip()
        local net_txt = (ip ~= "" and ("Wi-Fi " .. ip) or "Offline Standalone") .. (self.pc_online and "  |  PC Connected" or "")
        draw_centered_text(bb, W / 2, date_y + yt_d + yb_d + 36, f_meta, net_txt, GRAY_MID, W - 64)
        return
    end

    if m == "spotify" then
        self:render_spotify_standalone(bb, W, top_y, work_h, is_land)
        return
    end

    if m == "leaderboard" then
        self:render_leaderboard_standalone(bb, W, top_y, work_h, is_land)
        return
    end

    -- Placeholder card for PDF/PNG when PC offline
    local f_h = get_font("serif_bold", 30)
    local f_b = get_font("serif", 19)
    local cy = top_y + math.floor(work_h / 2) - 96
    draw_centered_text(bb, W / 2, cy, f_h, "PC Studio Bridge Not Connected", BLACK, W - 80)
    draw_centered_text(bb, W / 2, cy + 78, f_b, "Ensure PC server is running on " .. SERVER_URL, GRAY_DARK, W - 80)
    draw_centered_text(bb, W / 2, cy + 140, get_font("mono", 15), self.status_banner ~= "" and self.status_banner or "Run Allow_Firewall_Port_8787.bat as Admin on Windows", GRAY_MID, W - 80)
end

function DeskOS:render_spotify_standalone(bb, W, top_y, work_h, is_land)
    if not self.spotify_track then
        local f_h = get_font("serif_bold", 32)
        local f_b = get_font("serif", 20)
        local cy = top_y + math.floor(work_h / 2) - 104
        draw_centered_text(bb, W / 2, cy, f_h, "Spotify Ready", BLACK, W - 80)
        draw_centered_text(bb, W / 2, cy + 82, f_b, "Tap [SYNC] for PC Auth or open firewall port 8787 on Windows", GRAY_DARK, W - 80)
        draw_centered_text(bb, W / 2, cy + 148, get_font("mono", 15), "PC Target: " .. SERVER_URL, GRAY_MID, W - 80)
        return
    end

    local tr = self.spotify_track
    local cues = self.spotify_cues or {}
    local f_title = get_font("serif_bold", is_land and 27 or 29)
    local f_sub = get_font("serif_italic", is_land and 18 or 19)
    local f_lyric = get_font("serif", is_land and 21 or 23)
    local f_active = get_font("serif_bold", is_land and 24 or 26)

    local card_h = 148
    bb:paintRoundedRect(24, top_y, W - 48, card_h, GRAY_CARD, 14)
    bb:paintBorder(24, top_y, W - 48, card_h, 2, BLACK, 14)
    draw_centered_text(bb, W / 2, top_y + 22, f_title, tr.title, BLACK, W - 96)
    draw_centered_text(bb, W / 2, top_y + 86, f_sub, tr.artist .. (tr.album ~= "" and ("  |  " .. tr.album) or ""), GRAY_DARK, W - 96)

    -- Centered Stanza Box
    local stage_y = top_y + card_h + 16
    local stage_h = work_h - card_h - 24
    local active_idx = 1
    for i, c in ipairs(cues) do
        if c.start_ms <= (tr.progress_ms + 250) then active_idx = i else break end
    end

    local page_sz = is_land and 5 or 6
    local page_start = (math.floor((active_idx - 1) / page_sz) * page_sz) + 1
    local page_end = math.min(#cues, page_start + page_sz - 1)
    local count = (page_end - page_start) + 1
    local row_pitch = is_land and 104 or 136
    local start_y = stage_y + math.max(12, math.floor((stage_h - (count * row_pitch)) / 2))

    for idx = page_start, page_end do
        local cue = cues[idx]
        local is_act = (idx == active_idx)
        local wrapped = wrap_lines(cue.text, is_act and f_active or f_lyric, W - 120, 2)
        if is_act then
            local box_h = math.max(72, (#wrapped * 52) + 22)
            bb:paintRoundedRect(36, start_y - 11, W - 72, box_h, BLACK, 14)
            for li, ln in ipairs(wrapped) do
                draw_centered_text(bb, W / 2, start_y + ((li - 1) * 52), f_active, ln, WHITE, W - 104)
            end
        else
            local col = (idx < active_idx) and GRAY_MID or GRAY_DARK
            for li, ln in ipairs(wrapped) do
                draw_centered_text(bb, W / 2, start_y + ((li - 1) * 48), f_lyric, ln, col, W - 104)
            end
        end
        start_y = start_y + row_pitch
    end
end

function DeskOS:render_leaderboard_standalone(bb, W, top_y, work_h, is_land)
    draw_centered_text(bb, W / 2, top_y + 8, get_font("serif_bold", is_land and 28 or 30), "GitHub Top E-Ink Repositories (Wi-Fi)", BLACK, W - 56)
    local items = self.leaderboard_items
    if not items or #items == 0 then
        draw_centered_text(bb, W / 2, top_y + math.floor(work_h / 2) - 24, get_font("serif_italic", 24), "Fetching live leaderboard...", GRAY_DARK, W - 64)
        return
    end
    local f_name = get_font("serif_bold", is_land and 20 or 22)
    local f_desc = get_font("serif_italic", is_land and 15 or 16)
    local ry = top_y + 74
    local rh = is_land and 122 or 146
    for i, repo in ipairs(items) do
        if ry + rh > top_y + work_h then break end
        local bg = (i == 1) and BLACK or GRAY_LIGHT
        local fg = (i == 1) and WHITE or BLACK
        bb:paintRoundedRect(24, ry, W - 48, rh - 12, bg, 12)
        if i ~= 1 then bb:paintBorder(24, ry, W - 48, rh - 12, 2, BLACK, 12) end
        local line = string.format("#%d  %s   (%s stars)", i, tostring(repo.full_name or ""), tostring(repo.stargazers_count or 0))
        draw_left_text(bb, 44, ry + 16, f_name, line, fg, W - 100)
        draw_left_text(bb, 44, ry + 66, f_desc, tostring(repo.description or ""), i == 1 and GRAY_CARD or GRAY_DARK, W - 100)
        ry = ry + rh
    end
end

-- Execute directly when launched via CLI (`./luajit desk_os.lua [mode]`)
if arg and arg[0] and (arg[0]:match("desk_os") ~= nil) then
    DeskOS:run(arg[1])
end

return DeskOS
