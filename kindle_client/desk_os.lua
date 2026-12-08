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

local function now_sec()
    if socket and socket.gettime then
        local ok, t = pcall(socket.gettime)
        if ok and tonumber(t) then
            return tonumber(t)
        end
    end
    return os.time()
end

https.TIMEOUT = 2.0
http.TIMEOUT = 0.8

local DeskOS = {}

local SERVER_URL = os.getenv("DESK_HUB_SERVER_URL") or "http://10.10.33.207:8787"
local SERVER_HOST, SERVER_PORT = SERVER_URL:match("^https?://([^:/]+):?(%d*)")
SERVER_PORT = tonumber(SERVER_PORT) or 8787

local STATE_PATH = "/mnt/us/desk_hub/desk_os_state.json"
local SPOTIFY_AUTH_PATH = "/mnt/us/desk_hub/spotify_auth.json"
local TODO_CACHE_PATH = "/mnt/us/desk_hub/startup_todos.json"
local TODO_TXT_PATH = "/mnt/us/desk_hub/todo.txt"
local QUOTES_BANK_PATH = "/mnt/us/desk_hub/quotes_bank.json"
local LYRICS_CACHE_DIR = "/var/tmp/desk_lyrics_cache"
local FRAME_CACHE_TMP = "/var/tmp/desk_os_pc_frame.png"

local CLOCK_QUOTES = {
    { text = "Waste no more time arguing what a good man should be. Be one.", author = "Marcus Aurelius" },
    { text = "We suffer more often in imagination than in reality.", author = "Seneca" },
    { text = "Nothing outside yourself can make you stronger. Build from within.", author = "Miyamoto Musashi" },
    { text = "How long are you going to wait before you demand the best for yourself?", author = "Epictetus" },
    { text = "He who has a why to live can bear almost any how.", author = "Friedrich Nietzsche" },
    { text = "The obstacle in the path becomes the path. Within it lies clarity.", author = "Marcus Aurelius" },
    { text = "Make something people genuinely want.", author = "Paul Graham" },
    { text = "Play iterated games. All big returns in life come from compound interest.", author = "Naval Ravikant" },
    { text = "Spend each day trying to be a little wiser than you were when you woke up.", author = "Charlie Munger" },
    { text = "Real artists ship.", author = "Steve Jobs" },
    { text = "Character is destiny.", author = "Heraclitus" },
    { text = "Begin at once to live, and count each separate day as a separate life.", author = "Seneca" },
    { text = "Knowing is not enough, we must apply. Willing is not enough, we must do.", author = "Johann Wolfgang von Goethe" },
    { text = "The best way to predict the future is to invent it.", author = "Alan Kay" },
}

local ACTIVE_QUOTES = nil
local function get_quotes_bank()
    if ACTIVE_QUOTES and #ACTIVE_QUOTES > 0 then
        return ACTIVE_QUOTES
    end
    local f_q = io.open(QUOTES_BANK_PATH, "rb")
    if f_q then
        local raw = f_q:read("*a")
        f_q:close()
        if raw and #raw > 20 then
            local ok, parsed = pcall(json.decode, raw)
            if ok and type(parsed) == "table" and #parsed > 14 then
                ACTIVE_QUOTES = parsed
                return ACTIVE_QUOTES
            end
        end
    end
    ACTIVE_QUOTES = CLOCK_QUOTES
    return ACTIVE_QUOTES
end

local STARTUP_TODOS_DEFAULT = {
    { rank = 1, name = "Clean up Sandbox repo & tag v2.10", score = "Today · P0", delta = "OPEN", subtitle = "Sort handwritten analytics notes & training logs, then freeze archive tag", done = false },
    { rank = 2, name = "Push CI workflows on Engine", score = "Today · P0", delta = "OPEN", subtitle = "Land rebased workflow checks with clean YAML configuration", done = false },
    { rank = 3, name = "Refresh Engine README & package metadata", score = "Today · P0", delta = "OPEN", subtitle = "Document linked v6.1.0 architecture, 17 corpora & test coverage", done = false },
    { rank = 4, name = "Run full model training & preflight checks", score = "This Week · P0", delta = "OPEN", subtitle = "Verify all 8 preflight checks cleanly before next release cut", done = false },
    { rank = 5, name = "Draft open D2 Offer Protocol spec", score = "This Week · P0", delta = "OPEN", subtitle = "Publish clean signed JSON-LD offer schema for public feedback", done = false },
    { rank = 6, name = "Port XBRL cost-floor helpers to Engine", score = "Next · P1", delta = "OPEN", subtitle = "Move remaining public filing normalizers over from Sandbox", done = false },
    { rank = 7, name = "Sprint 1: Event backbone & tenant isolation", score = "Wk 1-2 · S1", delta = "INFRA", subtitle = "Unified event contracts, Kafka stream & row-level tenant firewall", done = false },
    { rank = 8, name = "Sprint 2: Entity resolution & feature store", score = "Wk 3-4 · S2", delta = "DATA", subtitle = "Account matching, graph sync & point-in-time feature pipelines", done = false },
    { rank = 9, name = "Sprint 3: Buying-committee model (A1)", score = "Wk 5-6 · S3", delta = "CORE", subtitle = "Heterogeneous GNN & champion shift predictor", done = false },
    { rank = 10, name = "Sprint 4: Intent curves & closing ETA (A2)", score = "Wk 7-8 · S4", delta = "CORE", subtitle = "Track continuous buyer momentum with calibrated close windows", done = false },
    { rank = 11, name = "Sprint 5: Outreach fatigue & silence guard", score = "Wk 9-10 · S5", delta = "GUARD", subtitle = "Protect buyer attention with safe touch cadence limits", done = false },
    { rank = 12, name = "Sprint 6: Early deal slippage radar (G3)", score = "Wk 11-12 · S6", delta = "RISK", subtitle = "Flag stalling deals 14+ days before quarter-end slips", done = false },
    { rank = 13, name = "Sprint 7: Bayesian revenue forecast (G2)", score = "Wk 13-14 · S7", delta = "FORECAST", subtitle = "Defensible rep & team quota probability bands", done = false },
    { rank = 14, name = "Sprint 8: Reason codes & drift watch", score = "Wk 15-16 · S8", delta = "XAI", subtitle = "Clear human explanations on every score plus live drift alerts", done = false },
    { rank = 15, name = "Sprints 9-11: Uplift, bandits & briefing", score = "Wk 17-22 · MVP", delta = "ACTION", subtitle = "Discount lift policy & fast 15-second morning founder digest", done = false },
    { rank = 16, name = "Sprint 12: Harden infra & launch 3 pilots", score = "Wk 23-24 · ALPHA", delta = "LAUNCH", subtitle = "Load test pipeline, red-team isolation & onboard first 3 B2B teams", done = false },
}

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

local CACHED_BAT_PCT = "--"
local CACHED_BAT_TS = 0
local function read_battery_pct()
    local now_s = os.time()
    if (now_s - CACHED_BAT_TS) < 45 and CACHED_BAT_PCT ~= "--" then
        return CACHED_BAT_PCT
    end
    CACHED_BAT_TS = now_s
    if Device.powerd and Device.powerd.getCapacity then
        local ok, val = pcall(function() return Device.powerd:getCapacity() end)
        if ok and val then
            CACHED_BAT_PCT = tostring(val) .. "%"
            return CACHED_BAT_PCT
        end
    end
    local h = io.popen("gasgauge-info -s 2>/dev/null")
    if not h then return CACHED_BAT_PCT end
    local v = (h:read("*l") or ""):gsub("%s+", "")
    h:close()
    if v ~= "" then CACHED_BAT_PCT = v end
    return CACHED_BAT_PCT
end

local CACHED_WIFI_IP = ""
local CACHED_WIFI_TS = 0
local CACHED_GW_IP = ""
local CACHED_GW_TS = 0
local PC_FAIL_STREAK = 0
local PC_COOLDOWN_UNTIL = 0
local LAST_GW_PROBE_TS = 0
local HTTPS_COOLDOWN_UNTIL = 0

local function read_wifi_ip(max_age_sec)
    local now_s = os.time()
    local age_limit = max_age_sec or 15
    if (now_s - CACHED_WIFI_TS) < age_limit then
        return CACHED_WIFI_IP
    end
    CACHED_WIFI_TS = now_s
    -- Instant 0ms sysfs carrier check before spawning any subprocess
    local op = io.open("/sys/class/net/wlan0/operstate", "rb")
    if op then
        local st = (op:read("*l") or ""):gsub("%s+", "")
        op:close()
        if st == "down" then
            CACHED_WIFI_IP = ""
            return ""
        end
    end
    local h = io.popen("ip -4 addr show wlan0 2>/dev/null | sed -n 's/.*inet \\([0-9.]*\\).*/\\1/p' | head -n 1")
    if not h then return CACHED_WIFI_IP end
    local v = (h:read("*l") or ""):gsub("%s+", "")
    h:close()
    CACHED_WIFI_IP = v
    return v
end

local function read_default_gateway()
    local now_s = os.time()
    if (now_s - CACHED_GW_TS) < 25 and CACHED_GW_IP ~= "" then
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
-- NETWORK HELPERS (NON-BLOCKING COOLDOWN TCP PROBE + WAKE GUARD)
-- =========================================================================

local function try_tcp_connect(host, port, timeout_sec)
    if not host or host == "" then return false end
    local tcp = socket.tcp()
    if not tcp then return false end
    tcp:settimeout(timeout_sec or 0.08)
    local ok = tcp:connect(host, port)
    pcall(function() tcp:close() end)
    return ok == 1
end

local function fast_tcp_ping(timeout_sec, force_probe)
    local now_s = os.time()
    if force_probe then
        CACHED_WIFI_TS = 0
        PC_COOLDOWN_UNTIL = 0
    elseif PC_COOLDOWN_UNTIL > now_s then
        return false
    end
    local wifi_ip = read_wifi_ip(6)
    if (not force_probe) and wifi_ip == "" then
        PC_COOLDOWN_UNTIL = now_s + 5
        return false
    end
    local t = timeout_sec or (force_probe and 0.8 or 0.25)
    if try_tcp_connect(SERVER_HOST, SERVER_PORT, t) then
        PC_FAIL_STREAK = 0
        PC_COOLDOWN_UNTIL = 0
        return true
    end
    if force_probe or (now_s - LAST_GW_PROBE_TS) >= 25 then
        LAST_GW_PROBE_TS = now_s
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
    end
    PC_FAIL_STREAK = PC_FAIL_STREAK + 1
    if PC_FAIL_STREAK >= 2 then
        PC_COOLDOWN_UNTIL = now_s + 12
    end
    return false
end

local function http_fetch(req_url, method, headers, body, timeout_sec)
    local chunks = {}
    local is_https = req_url:sub(1, 5) == "https"
    local req_hdrs = {}
    local has_ct = false
    for k, v in pairs(headers or {}) do
        req_hdrs[k] = v
        if tostring(k):lower() == "content-type" then
            has_ct = true
        end
    end
    local req_tbl = {
        url = req_url,
        method = method or "GET",
        headers = req_hdrs,
        sink = ltn12.sink.table(chunks),
    }
    if body then
        req_tbl.source = ltn12.source.string(body)
        req_hdrs["content-length"] = #body
        if not has_ct then
            req_hdrs["content-type"] = "application/x-www-form-urlencoded"
        end
    end
    if is_https then
        https.TIMEOUT = timeout_sec or 6.0
        local ok, code = https.request(req_tbl)
        if not ok then
            local err_s = tostring(code or "tls_err")
            print("[DeskOS] HTTPS FAIL " .. tostring(method or "GET") .. " " .. tostring(req_url) .. " -> " .. err_s)
            return nil, "", err_s
        end
        return tonumber(code), table.concat(chunks), nil
    else
        http.TIMEOUT = timeout_sec or 2.0
        local ok, code = http.request(req_tbl)
        if not ok then
            local err_s = tostring(code or "http_err")
            print("[DeskOS] HTTP FAIL " .. tostring(method or "GET") .. " " .. tostring(req_url) .. " -> " .. err_s)
            return nil, "", err_s
        end
        return tonumber(code), table.concat(chunks), nil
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
    local on_swipe = function(ges)
        if not desk_ref.running or not desk_ref.widget then return true end
        local dir = ges and tostring(ges.direction or "") or ""
        if desk_ref.state.mode == "leaderboard" then
            if dir == "north" then
                local changed, full = desk_ref:scroll_board(2)
                if changed then UIManager:setDirty(desk_ref.widget, full and "full" or "ui") end
            elseif dir == "south" then
                local changed, full = desk_ref:scroll_board(-2)
                if changed then UIManager:setDirty(desk_ref.widget, full and "full" or "ui") end
            end
        end
        return true
    end
    return {
        { id = "desk_os_tap", ges = "tap", rate = 5, screen_zone = { ratio_x = 0, ratio_y = 0, ratio_w = 1, ratio_h = 1 }, handler = on_press },
        { id = "desk_os_dtap", ges = "double_tap", rate = 5, screen_zone = { ratio_x = 0, ratio_y = 0, ratio_w = 1, ratio_h = 1 }, handler = on_press },
        { id = "desk_os_hold", ges = "hold", rate = 3, screen_zone = { ratio_x = 0, ratio_y = 0, ratio_w = 1, ratio_h = 1 }, handler = on_press },
        { id = "desk_os_swipe", ges = "swipe", rate = 5, screen_zone = { ratio_x = 0, ratio_y = 0, ratio_w = 1, ratio_h = 1 }, handler = on_swipe },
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
    self.leaderboard_from_file = false
    self._last_todo_txt_raw = nil
    self.board_scroll_offset = tonumber(self.state.board_scroll_offset) or 0
    self.leaderboard_title = "Startup To-Do"
    self.pc_frame_hash = ""
    self.status_banner = ""
    self.last_clock_min = os.date("%Y-%m-%d %H:%M")
    self.last_clock_slot = math.floor(os.time() / 720)
    self.last_clock_net = nil
    self.last_clock_net_probe_ts = 0
    self.clock_flips = 0
    self.last_tick_epoch = os.time()
    self.net_resume_after = 0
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

    function DeskWidget:onSuspend()
        if desk_ref._tick_cb then
            UIManager:unschedule(desk_ref._tick_cb)
        end
    end

    function DeskWidget:onResume()
        if not desk_ref.running then return end
        local now_s = os.time()
        CACHED_WIFI_TS = 0
        PC_COOLDOWN_UNTIL = 0
        -- Defer slow Wi-Fi / TLS polls for 2.5s after wake so touches stay instantaneous!
        desk_ref.net_resume_after = now_s + 2
        desk_ref.last_clock_min = ""
        desk_ref.last_tick_epoch = now_s
        UIManager:setDirty(self, "ui")
        desk_ref:schedule_next_tick(0.08)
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

function DeskOS:compute_active_cue_index(prog_ms)
    local cues = self.spotify_cues or {}
    if #cues == 0 then return 0 end
    local active_idx = 1
    for i, c in ipairs(cues) do
        if (tonumber(c.start_ms) or 0) <= (prog_ms + 250) then
            active_idx = i
        else
            break
        end
    end
    return active_idx
end

function DeskOS:compute_refresh_interval()
    local m = self.state.mode
    if m == "clock" then return 4 end
    if m == "lamp" then return 30 end
    if m == "spotify" then
        -- No live seek bar: wake right at the next lyric line boundary (0.45s..15s) or track end instead of skipping lines.
        local tr = self.spotify_track
        if tr and tr.is_playing then
            local cur_t = now_sec()
            local dur_ms = math.max(1, tonumber(tr.duration_ms) or 1)
            local speed = tonumber(tr.playback_speed) or 1
            local elapsed_s = math.max(0, cur_t - (self.spotify_synced_epoch or cur_t))
            local est_ms = math.min(dur_ms, (self.spotify_synced_pos_ms or 0) + (elapsed_s * 1000 * speed))
            local rem_track_s = math.max(0.5, (dur_ms - est_ms) / 1000)
            local next_poll_in = math.max(0.5, math.min(15 - (cur_t - (self.last_spotify_net_poll_ts or cur_t)), rem_track_s + 0.35))
            local cues = self.spotify_cues or {}
            if #cues > 0 then
                local cur_idx = self:compute_active_cue_index(est_ms)
                local next_cue = cues[cur_idx + 1]
                if next_cue and next_cue.start_ms then
                    local trigger_ms = (tonumber(next_cue.start_ms) or est_ms) - 250
                    local wait_s = ((trigger_ms - est_ms) / (1000 * math.max(0.25, speed))) + 0.05
                    return math.max(0.45, math.min(wait_s, next_poll_in))
                end
            end
            return next_poll_in
        end
        if not tr then
            return 5
        end
        return self.pc_online and 12 or 20
    end
    if m == "png" or m == "pdf" then
        return self.pc_online and 6 or 15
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
    if next_mode == "spotify" then
        HTTPS_COOLDOWN_UNTIL = 0
        self.last_spotify_net_poll_ts = 0
    end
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
    CACHED_WIFI_TS = 0
    PC_COOLDOWN_UNTIL = 0
    HTTPS_COOLDOWN_UNTIL = 0
    PC_FAIL_STREAK = 0
    local wifi_ip = read_wifi_ip(0)
    if not fast_tcp_ping(0.9, true) then
        self.pc_online = false
        if wifi_ip == "" then
            self.status_banner = "SYNC ERR: Kindle Wi-Fi is disconnected"
        else
            self.status_banner = "SYNC ERR: PC unreachable at " .. SERVER_URL .. " (Use USB or Hotspot)"
        end
        print("[DeskOS] " .. self.status_banner)
        return true, false
    end
    self.pc_online = true
    local synced_parts = {}
    local st, lua_code = http_fetch(SERVER_URL .. "/api/kindle/client/desk_os.lua", "GET", nil, nil, 4.0)
    if st == 200 and lua_code and #lua_code > 500 then
        write_file("/mnt/us/desk_hub/desk_os.lua", lua_code)
        table.insert(synced_parts, "Lua")
    end
    local auth_st, auth_json = http_fetch(SERVER_URL .. "/api/spotify/kindle-auth", "GET", nil, nil, 3.0)
    if auth_st == 200 and auth_json and #auth_json > 10 then
        write_file(SPOTIFY_AUTH_PATH, auth_json)
        self.sp_web_token = nil
        self.sp_client_token = nil
        table.insert(synced_parts, "Auth")
    end
    local qb_st, qb_json = http_fetch(SERVER_URL .. "/api/kindle/client/quotes_bank.json", "GET", nil, nil, 5.0)
    if qb_st == 200 and qb_json and #qb_json > 500 then
        write_file(QUOTES_BANK_PATH, qb_json)
        ACTIVE_QUOTES = nil
        table.insert(synced_parts, "Quotes")
    end
    if #synced_parts > 0 then
        self.status_banner = "Synced " .. table.concat(synced_parts, "+") .. " OK! Exit & reopen Desk OS to reload code"
        if self.state.mode == "spotify" then
            self.last_spotify_net_poll_ts = 0
            self:poll_spotify_standalone()
        end
    else
        self.status_banner = "SYNC ERR: Connected but server returned HTTP " .. tostring(st or "nil")
    end
    print("[DeskOS] " .. self.status_banner)
    return true, false
end

function DeskOS:scroll_board(delta)
    local items = (self.leaderboard_items and #self.leaderboard_items > 0) and self.leaderboard_items or STARTUP_TODOS_DEFAULT
    local visible_cap = ((tonumber(self.state.rotation) or 0) == 1) and 8 or 10
    local max_off = math.max(0, #items - visible_cap)
    local next_off = math.max(0, math.min(max_off, (self.board_scroll_offset or 0) + (delta or 0)))
    self.board_scroll_offset = next_off
    self.state.board_scroll_offset = next_off
    save_state(self.state)
    self.pc_frame_hash = ""
    self.pending_board_scroll = next_off
    self.pending_mode_sync = true
    return true, false
end

function DeskOS:handle_tap(x, y)
    -- Pure lamp exit: tapping anywhere outside toolbar leaves lamp mode or exits cleanly
    for i = #self.hitboxes, 1, -1 do
        local hb = self.hitboxes[i]
        if x >= hb.x1 and x <= hb.x2 and y >= hb.y1 and y <= hb.y2 then
            local id = hb.id
            if id ~= "sync" and id ~= "exit" and id ~= "books" and not id:match("^todo_row_") then
                self.status_banner = ""
            end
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
            elseif id == "board_up" then
                return self:scroll_board(-2)
            elseif id == "board_down" then
                return self:scroll_board(2)
            elseif id:match("^todo_row_(%d+)$") then
                local row_idx = tonumber(id:match("^todo_row_(%d+)$"))
                return self:toggle_todo_row(row_idx)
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
    local now_s = os.time()
    local wake_gap = now_s - (self.last_tick_epoch or now_s)
    self.last_tick_epoch = now_s

    -- Detect hardware sleep/wake jump and defer slow network sockets so touches never lag 5s!
    if wake_gap > 20 then
        CACHED_WIFI_TS = 0
        PC_COOLDOWN_UNTIL = 0
        self.net_resume_after = now_s + 2
        self.last_clock_min = ""
        return true, false
    end

    local m = self.state.mode
    local force_probe = self.pending_mode_sync == true
    local net_allowed = now_s >= (self.net_resume_after or 0)

    if not net_allowed then
        if m == "clock" then
            local cur_min = os.date("%Y-%m-%d %H:%M")
            if cur_min ~= self.last_clock_min then
                self.last_clock_min = cur_min
                return true, false
            end
        end
        return false, false
    end

    self.pending_mode_sync = false

    if self.pending_orient_sync then
        local orient_val = self.pending_orient_sync
        self.pending_orient_sync = nil
        if fast_tcp_ping(0.12, true) then
            http_fetch(SERVER_URL .. "/api/orientation", "POST", { ["content-type"] = "application/json" }, '{"orientation":"' .. orient_val .. '"}', 0.5)
        end
    end

    if self.pending_board_scroll ~= nil then
        local scroll_val = tonumber(self.pending_board_scroll) or 0
        self.pending_board_scroll = nil
        if fast_tcp_ping(0.12, true) then
            http_fetch(SERVER_URL .. "/api/board/scroll", "POST", { ["content-type"] = "application/json" }, '{"offset":' .. tostring(scroll_val) .. "}", 0.5)
        end
    end

    if force_probe and (m == "spotify" or m == "clock" or m == "leaderboard" or m == "png" or m == "pdf") then
        if fast_tcp_ping(0.12, true) then
            self.pc_online = true
            http_fetch(SERVER_URL .. "/api/mode", "POST", { ["content-type"] = "application/json" }, '{"mode":"' .. m .. '"}', 0.5)
        end
    end

    if m == "clock" then
        local cur_min = os.date("%Y-%m-%d %H:%M")
        local cur_slot = math.floor(now_s / 60)
        if force_probe or (now_s - (self.last_clock_net_probe_ts or 0)) >= 45 then
            self.last_clock_net_probe_ts = now_s
            self.pc_online = fast_tcp_ping(force_probe and 0.6 or 0.2, force_probe)
        end
        if cur_min ~= self.last_clock_min or cur_slot ~= self.last_clock_slot or self.pc_online ~= self.last_clock_net then
            self.last_clock_min = cur_min
            self.last_clock_slot = cur_slot
            self.last_clock_net = self.pc_online
            self.clock_flips = (self.clock_flips or 0) + 1
            return true, (self.clock_flips % 15 == 0)
        end
        return false, false
    end
    if m == "lamp" then return false, false end

    self.pc_online = fast_tcp_ping(force_probe and 0.6 or 0.25, force_probe)
    if self.pc_online then
        -- Silently sync latest spotify_auth.json and quotes_bank.json once if missing on Kindle
        if not self._checked_remote_auth then
            self._checked_remote_auth = true
            local cur_auth = load_spotify_auth()
            if (not cur_auth.sp_dc or cur_auth.sp_dc == "") and (not cur_auth.access_token or cur_auth.access_token == "") then
                local auth_st, auth_json = http_fetch(SERVER_URL .. "/api/spotify/kindle-auth", "GET", nil, nil, 2.0)
                if auth_st == 200 and auth_json and #auth_json > 10 then
                    write_file(SPOTIFY_AUTH_PATH, auth_json)
                end
            end
            if not read_file(QUOTES_BANK_PATH) then
                local qb_st, qb_json = http_fetch(SERVER_URL .. "/api/kindle/client/quotes_bank.json", "GET", nil, nil, 3.5)
                if qb_st == 200 and qb_json and #qb_json > 500 then
                    write_file(QUOTES_BANK_PATH, qb_json)
                    ACTIVE_QUOTES = nil
                end
            end
        end
        local st, meta = http_fetch(SERVER_URL .. "/api/kindle/meta.txt", "GET", nil, nil, 1.2)
        if st == 200 and meta then
            local _, fhash, _, full_f = meta:match("^([^|]*)|([^|]*)|([^|]*)|([^\r\n]*)")
            if fhash and fhash ~= "" and fhash ~= self.pc_frame_hash then
                local ic, ibytes = http_fetch(SERVER_URL .. "/api/kindle/preview.png", "GET", nil, nil, 2.5)
                if ic == 200 and ibytes and #ibytes > 100 then
                    write_file(FRAME_CACHE_TMP, ibytes)
                    self.pc_frame_hash = fhash
                    return true, (full_f == "1")
                end
            end
        end
    end

    if now_s < HTTPS_COOLDOWN_UNTIL then
        return false, false
    end

    if m == "spotify" then
        -- Sleep between 15s remote polls (or until track ends); repaint only on cue, track, play state, or status changes.
        local cur_t = now_sec()
        local poll_gap = cur_t - (self.last_spotify_net_poll_ts or 0)
        local poll_budget = (self.spotify_track and not self.spotify_track.is_playing) and 30 or 15
        local tr = self.spotify_track
        local track_ended = false
        if tr and tr.is_playing then
            local elapsed_s = math.max(0, cur_t - (self.spotify_synced_epoch or cur_t))
            local speed = tonumber(tr.playback_speed) or 1
            local est_ms = math.min(tr.duration_ms, (self.spotify_synced_pos_ms or 0) + (elapsed_s * 1000 * speed))
            tr.progress_ms = est_ms
            if est_ms >= (tonumber(tr.duration_ms) or 1) - 300 and poll_gap >= 1.5 then
                track_ended = true
            end
            if (not force_probe) and (not track_ended) and poll_gap < poll_budget then
                local next_cue_idx = self:compute_active_cue_index(est_ms)
                if next_cue_idx ~= self.spotify_rendered_cue_idx then
                    return true, false
                end
                return false, false
            end
        elseif (not force_probe) and tr and poll_gap < poll_budget then
            return false, false
        end
        self.last_spotify_net_poll_ts = cur_t
        local prev_note = self.spotify_status_note
        local changed = self:poll_spotify_standalone()
        if changed and self.spotify_track then
            local new_cue_idx = self:compute_active_cue_index(tonumber(self.spotify_track.progress_ms) or 0)
            local vis_changed = (self.spotify_rendered_tid == nil)
                or (self.spotify_track_id ~= self.spotify_rendered_tid)
                or (self.spotify_track.is_playing ~= self.spotify_rendered_playing)
                or (new_cue_idx ~= self.spotify_rendered_cue_idx)
            return vis_changed, false
        end
        if self.spotify_status_note ~= prev_note then
            return true, false
        end
        return false, false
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

    -- Check disk cache in /var/tmp or pre-seeded tokens in spotify_auth.json so startup skips 3 extra TLS handshakes
    local tok_cache_raw = read_file("/var/tmp/desk_sp_tokens.json")
    if tok_cache_raw and #tok_cache_raw > 20 then
        local ok_tc, tc = pcall(json.decode, tok_cache_raw)
        if ok_tc and type(tc) == "table" and tc.sp_dc == sp_dc_cookie and tc.web_tok and tc.web_tok ~= "" and (tonumber(tc.exp) or 0) > (now_s + 60) then
            self.sp_web_token = tc.web_tok
            self.sp_client_token = tostring(tc.client_tok or "")
            self.sp_web_exp = tonumber(tc.exp)
            return self.sp_web_token, self.sp_client_token
        end
    end
    local auth_file = load_spotify_auth()
    if auth_file.sp_web_token and auth_file.sp_web_token ~= "" and (tonumber(auth_file.sp_web_exp) or 0) > (now_s + 60) then
        self.sp_web_token = tostring(auth_file.sp_web_token)
        self.sp_client_token = tostring(auth_file.sp_client_token or "")
        self.sp_web_exp = tonumber(auth_file.sp_web_exp)
        return self.sp_web_token, self.sp_client_token
    end

    local cookie_hdrs = {
        ["Cookie"] = "sp_dc=" .. tostring(sp_dc_cookie),
        ["User-Agent"] = WEB_PLAYER_UA,
        ["Referer"] = "https://open.spotify.com/",
        ["Origin"] = "https://open.spotify.com",
    }
    local st_t, body_t, err_t = http_fetch("https://open.spotify.com/api/server-time", "GET", cookie_hdrs, nil, 6.0)
    local st_tok, body_tok, err_tok

    if st_t == 200 then
        local ok_t, tj = pcall(json.decode, body_t)
        local server_time = (ok_t and tj and tonumber(tj.serverTime)) or now_s
        self.sp_clock_offset_ms = (server_time - now_s) * 1000

        -- Try fast baked v61 first (zero GitHub fetch!); only download mirror secretDict if v61 fails.
        local totp_ver, sec_bytes = FALLBACK_TOTP_VER, FALLBACK_TOTP_SECRET
        local code_loc = generate_spotify_totp(sec_bytes, now_s)
        local code_srv = generate_spotify_totp(sec_bytes, server_time)
        local tok_url = string.format(
            "https://open.spotify.com/api/token?reason=init&productType=web-player&totp=%s&totpServer=%s&totpVer=%s",
            code_loc, code_srv, totp_ver
        )
        st_tok, body_tok, err_tok = http_fetch(tok_url, "GET", cookie_hdrs, nil, 6.0)
        if st_tok and st_tok >= 400 then
            local sec_cache = read_file("/var/tmp/desk_sp_secrets.json")
            if not sec_cache then
                local st_m, body_m = http_fetch("https://raw.githubusercontent.com/xyloflake/spot-secrets-go/refs/heads/main/secrets/secretDict.json", "GET", nil, nil, 5.0)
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
                    if totp_ver ~= FALLBACK_TOTP_VER then
                        code_loc = generate_spotify_totp(sec_bytes, now_s)
                        code_srv = generate_spotify_totp(sec_bytes, server_time)
                        tok_url = string.format(
                            "https://open.spotify.com/api/token?reason=init&productType=web-player&totp=%s&totpServer=%s&totpVer=%s",
                            code_loc, code_srv, totp_ver
                        )
                        st_tok, body_tok, err_tok = http_fetch(tok_url, "GET", cookie_hdrs, nil, 6.0)
                    end
                end
            end
        end
    else
        -- Legacy direct fallback if server-time unreachable
        st_tok, body_tok, err_tok = http_fetch(
            "https://open.spotify.com/get_access_token?reason=transport&productType=web_player",
            "GET", cookie_hdrs, nil, 6.0
        )
    end

    if st_tok ~= 200 then
        HTTPS_COOLDOWN_UNTIL = now_s + 5
        self.spotify_status_note = "Spotify token err (" .. tostring(st_tok or err_tok or err_t or "timeout") .. ")"
        return nil, nil
    end
    local ok_tk, tkj = pcall(json.decode, body_tok)
    if not ok_tk or not tkj or not tkj.accessToken or tkj.accessToken == "" then
        self.spotify_status_note = "Invalid sp_dc cookie - refresh sp_dc in Studio"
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
            { ["Accept"] = "application/json", ["content-type"] = "application/json" },
            ct_body,
            5.0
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
    local ok_enc, enc_tok = pcall(json.encode, {
        sp_dc = sp_dc_cookie,
        web_tok = self.sp_web_token,
        client_tok = self.sp_client_token,
        exp = self.sp_web_exp,
    })
    if ok_enc and enc_tok then
        write_file("/var/tmp/desk_sp_tokens.json", enc_tok)
    end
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
        "GET", hdrs, nil, 5.5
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

local function format_mmss(ms_val)
    local total_sec = math.max(0, math.floor((tonumber(ms_val) or 0) / 1000))
    local mins = math.floor(total_sec / 60)
    local secs = total_sec % 60
    return string.format("%d:%02d", mins, secs)
end

function DeskOS:ensure_track_cover(tid, cover_url)
    if not cover_url or cover_url == "" then return nil end
    local cover_path = LYRICS_CACHE_DIR .. "/cover_" .. tostring(tid) .. ".jpg"
    local existing = io.open(cover_path, "rb")
    if existing then
        local sz = existing:seek("end") or 0
        existing:close()
        if sz > 500 then return cover_path end
    end
    local st, bytes = http_fetch(cover_url, "GET", { ["User-Agent"] = WEB_PLAYER_UA }, nil, 5.0)
    if st == 200 and bytes and #bytes > 500 then
        write_file(cover_path, bytes)
        return cover_path
    end
    return nil
end

function DeskOS:resolve_sp_dc_track_meta(tid)
    self._track_meta_cache = self._track_meta_cache or {}
    if self._track_meta_cache[tid] then
        return self._track_meta_cache[tid]
    end
    local meta = { title = "Spotify Track", artist = "Spotify", album = "", year = "", cover_url = "", cover_path = nil }
    local resolved = false

    -- Step 1: Primary lightweight /embed/track/ JSON (__NEXT_DATA__) which contains title, artists, year, and cover URL.
    local st_emb, body_emb = http_fetch("https://open.spotify.com/embed/track/" .. url_encode(tid), "GET", { ["User-Agent"] = WEB_PLAYER_UA }, nil, 5.5)
    if st_emb == 200 and body_emb then
        local json_raw = body_emb:match('<script[^>]+id="__NEXT_DATA__"[^>]*>(.-)</script>')
        if json_raw and #json_raw > 10 then
            local ok_e, parsed_e = pcall(json.decode, json_raw)
            local ent = ok_e and parsed_e and parsed_e.props and parsed_e.props.pageProps
                and parsed_e.props.pageProps.state and parsed_e.props.pageProps.state.data
                and parsed_e.props.pageProps.state.data.entity
            if ent and (ent.name or ent.title) then
                meta.title = tostring(ent.name or ent.title)
                if type(ent.artists) == "table" and #ent.artists > 0 then
                    local names = {}
                    for _, a in ipairs(ent.artists) do
                        if type(a) == "table" and a.name then table.insert(names, tostring(a.name)) end
                    end
                    if #names > 0 then meta.artist = table.concat(names, ", ") end
                end
                local rel_iso = ent.releaseDate and tostring(ent.releaseDate.isoString or "") or ""
                if #rel_iso >= 4 then meta.year = rel_iso:sub(1, 4) end
                local imgs = ent.visualIdentity and ent.visualIdentity.image
                if type(imgs) == "table" and #imgs > 0 then
                    local picked = imgs[2] or imgs[1]
                    if picked and picked.url then meta.cover_url = tostring(picked.url) end
                end
                resolved = true
            end
        end
    end

    -- Step 2: Open Graph fallback (/track/<tid>) for legacy / test fixtures.
    if not resolved then
        local st, body = http_fetch("https://open.spotify.com/track/" .. url_encode(tid), "GET", { ["User-Agent"] = WEB_PLAYER_UA }, nil, 2.2)
        if st == 200 and body then
            local raw_t = body:match('<meta[^>]+property="og:title"[^>]+content="([^"]+)"')
                or body:match('<meta[^>]+content="([^"]+)"[^>]+property="og:title"')
            local raw_d = body:match('<meta[^>]+property="og:description"[^>]+content="([^"]+)"')
                or body:match('<meta[^>]+content="([^"]+)"[^>]+property="og:description"')
            local raw_img = body:match('<meta[^>]+property="og:image"[^>]+content="([^"]+)"')
            if raw_t and raw_t ~= "" then
                meta.title = html_unescape(raw_t)
                resolved = true
            end
            if raw_img and raw_img ~= "" then meta.cover_url = raw_img end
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
    end

    -- Step 3: Lightweight oEmbed JSON fallback if HTML endpoints omitted title.
    if not resolved then
        local st_o, body_o = http_fetch("https://open.spotify.com/oembed?url=" .. url_encode("https://open.spotify.com/track/" .. tid), "GET", { ["User-Agent"] = WEB_PLAYER_UA }, nil, 2.0)
        if st_o == 200 and body_o then
            local ok_o, obj_o = pcall(json.decode, body_o)
            if ok_o and obj_o and obj_o.title and obj_o.title ~= "" then
                meta.title = tostring(obj_o.title)
                if obj_o.thumbnail_url then meta.cover_url = tostring(obj_o.thumbnail_url) end
                resolved = true
            end
        end
    end

    if meta.cover_url ~= "" then
        meta.cover_path = self:ensure_track_cover(tid, meta.cover_url)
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
    local st, body, err_cs = http_fetch(
        "https://spclient.wg.spotify.com/connect-state/v1/devices/hobs_kindle_desk_hub_01",
        "PUT", hdrs, cs_body, 6.0
    )
    if st ~= 200 and st ~= 401 then
        st, body, err_cs = http_fetch(
            "https://gue1-spclient.spotify.com/connect-state/v1/devices/hobs_kindle_desk_hub_01",
            "PUT", hdrs, cs_body, 6.0
        )
    end
    if st == 401 then
        self.sp_web_token = nil
        os.remove("/var/tmp/desk_sp_tokens.json")
        self.spotify_status_note = "Spotify token expired - retrying..."
        return false
    end
    if st ~= 200 or not body or #body < 10 then
        HTTPS_COOLDOWN_UNTIL = os.time() + 5
        self.spotify_status_note = "Spotify Connect waiting (" .. tostring(st or err_cs or "offline") .. ")"
        return false
    end

    local cs_done_t = now_sec()
    local ok, payload = pcall(json.decode, body)
    local ps = (ok and payload and payload.player_state) or nil
    local track_uri = ps and ps.track and tostring(ps.track.uri or "") or ""
    local tid = track_uri:match("spotify:track:([%w]+)")
    if not tid then
        self.spotify_status_note = "Spotify connected (sp_dc active) - Play any track!"
        return false
    end

    local dur_ms = math.max(1, tonumber(ps.duration) or 1)
    local base_pos = tonumber(ps.position_as_of_timestamp) or 0
    local cs_ts = tonumber(ps.timestamp) or 0
    local is_play = (ps.is_playing == true) and not (ps.is_paused == true)
    local speed = tonumber(ps.playback_speed) or (is_play and 1 or 0)
    -- Use Connect State's own server timestamp so Kindle clock drift never offsets lyric sync!
    local srv_now_ms = tonumber(payload and payload.timestamp) or 0
    local elapsed_ms = 0
    if is_play and cs_ts > 0 then
        if srv_now_ms > 0 then
            elapsed_ms = math.max(0, srv_now_ms - cs_ts) * speed
        else
            elapsed_ms = math.max(0, ((cs_done_t * 1000) + (self.sp_clock_offset_ms or 0)) - cs_ts) * speed
        end
    end
    local base_prog_ms = math.min(dur_ms, base_pos + elapsed_ms)

    local meta = self:resolve_sp_dc_track_meta(tid)
    if tid ~= self.spotify_track_id then
        local cues = self:fetch_sp_dc_color_lyrics(tid, web_tok, client_tok)
        if #cues == 0 then
            cues = fetch_lrclib_cues(meta.title, meta.artist, meta.album, dur_ms)
        end
        self.spotify_cues = cues
        self.spotify_track_id = tid
    end
    -- Anchor progress to cs_done_t and advance by actual metadata/lyrics fetch duration before painting
    local render_prog_ms = is_play and math.min(dur_ms, base_prog_ms + math.max(0, (now_sec() - cs_done_t) * 1000 * speed)) or base_prog_ms
    self.spotify_synced_epoch = cs_done_t
    self.spotify_synced_pos_ms = base_prog_ms
    self.spotify_track = {
        title = meta.title,
        artist = meta.artist,
        album = meta.album,
        year = meta.year or "",
        cover_path = meta.cover_path,
        progress_ms = render_prog_ms,
        duration_ms = dur_ms,
        playback_speed = speed,
        is_playing = is_play,
        source_tag = (#self.spotify_cues > 0) and "SPOTIFY CONNECT" or "LRCLIB",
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
            self.spotify_synced_epoch = os.time()
            self.spotify_synced_pos_ms = progress_ms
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

local function trim_str(s)
    return (tostring(s or ""):gsub("^%s*(.-)%s*$", "%1"))
end

local function parse_todo_txt(raw)
    local clean = tostring(raw or ""):gsub("^\239\187\191", ""):gsub("\r\n", "\n"):gsub("\r", "\n")
    local items = {}
    local parsed_title = nil
    local line_num = 0
    for line in (clean .. "\n"):gmatch("(.-)\n") do
        line_num = line_num + 1
        local trimmed = trim_str(line)
        if trimmed ~= "" then
            if trimmed:sub(1, 1) == "#" then
                local custom_t = trimmed:match("^#%s*[Tt]itle:%s*(.+)$")
                if custom_t and trim_str(custom_t) ~= "" then
                    parsed_title = trim_str(custom_t)
                end
            else
                local rest = trimmed
                local done = false
                if rest:match("^[%-%*]%s+") then
                    rest = trim_str(rest:gsub("^[%-%*]%s+", "", 1))
                end
                if rest:match("^%[[xX]%]%s*") then
                    done = true
                    rest = trim_str(rest:gsub("^%[[xX]%]%s*", "", 1))
                elseif rest:match("^%[%s*%]%s*") then
                    done = false
                    rest = trim_str(rest:gsub("^%[%s*%]%s*", "", 1))
                elseif rest:match("^[Dd][Oo][Nn][Ee]:%s*") then
                    done = true
                    rest = trim_str(rest:gsub("^[Dd][Oo][Nn][Ee]:%s*", "", 1))
                end

                local parts = {}
                for seg in (rest .. "|"):gmatch("([^|]*)|") do
                    table.insert(parts, trim_str(seg))
                end
                local name = parts[1] or ""
                if name ~= "" then
                    table.insert(items, {
                        rank = #items + 1,
                        name = name,
                        score = parts[2] or "",
                        subtitle = parts[3] or "",
                        delta = done and "DONE" or "OPEN",
                        done = done,
                        line_index = line_num,
                    })
                end
            end
        end
    end
    return items, parsed_title
end

local function format_todo_txt_seed(items)
    local out = {
        "# Startup To-Do  (edit freely on USB, save, and unplug)",
        "# Format: [ ] Task title | Schedule or Tag | Short note",
        "# Tap any task row on the Kindle to toggle [ ] / [x].",
        "",
    }
    for _, t in ipairs(items or {}) do
        local mark = (t.done == true or tostring(t.delta or ""):upper() == "DONE") and "[x]" or "[ ]"
        local line = mark .. " " .. trim_str(t.name)
        local tag = trim_str(t.score)
        local note = trim_str(t.subtitle)
        if tag ~= "" or note ~= "" then
            line = line .. " | " .. tag
        end
        if note ~= "" then
            line = line .. " | " .. note
        end
        table.insert(out, line)
    end
    return table.concat(out, "\n") .. "\n"
end

local function toggle_todo_line_text(line, next_done)
    local lead, body = line:match("^(%s*)(.*)$")
    lead = lead or ""
    body = body or ""
    if next_done then
        if body:match("%[%s*%]") then
            return lead .. body:gsub("%[%s*%]", "[x]", 1)
        elseif body:match("^[%-%*]%s+") then
            return lead .. body:gsub("^([%-%*]%s+)", "%1[x] ", 1)
        else
            return lead .. "[x] " .. trim_str(body)
        end
    else
        if body:match("%[[xX]%]") then
            return lead .. body:gsub("%[[xX]%]", "[ ]", 1)
        elseif body:match("^[Dd][Oo][Nn][Ee]:%s*") then
            return lead .. "[ ] " .. trim_str(body:gsub("^[Dd][Oo][Nn][Ee]:%s*", "", 1))
        elseif body:match("^[%-%*]%s+") then
            return lead .. body:gsub("^([%-%*]%s+)", "%1[ ] ", 1)
        else
            return lead .. "[ ] " .. trim_str(body)
        end
    end
end

function DeskOS:toggle_todo_row(row_idx)
    local items = self.leaderboard_items
    if not items or not items[row_idx] then
        return false, false
    end
    local task = items[row_idx]
    local next_done = not (task.done == true or tostring(task.delta or ""):upper() == "DONE")
    task.done = next_done
    task.delta = next_done and "DONE" or "OPEN"

    local raw = read_file(TODO_TXT_PATH)
    if raw and task.line_index then
        local eol = raw:find("\r\n", 1, true) and "\r\n" or "\n"
        local clean = raw:gsub("\r\n", "\n"):gsub("\r", "\n")
        local lines = {}
        for ln in (clean .. "\n"):gmatch("(.-)\n") do
            table.insert(lines, ln)
        end
        -- Remove trailing empty element added by sentinel concatenation if file ended in newline
        if #lines > 0 and clean:sub(-1) == "\n" and lines[#lines] == "" then
            table.remove(lines)
        end
        if lines[task.line_index] then
            lines[task.line_index] = toggle_todo_line_text(lines[task.line_index], next_done)
            local updated_txt = table.concat(lines, eol) .. eol
            write_file(TODO_TXT_PATH, updated_txt)
            self._last_todo_txt_raw = updated_txt
        end
    else
        local seeded = format_todo_txt_seed(items)
        write_file(TODO_TXT_PATH, seeded)
        self._last_todo_txt_raw = seeded
    end
    self.status_banner = (next_done and "Checked: " or "Unchecked: ") .. tostring(task.name or "")
    return true, false
end

function DeskOS:poll_leaderboard_standalone(skip_net)
    local txt_raw = read_file(TODO_TXT_PATH)
    if txt_raw ~= nil then
        if txt_raw == self._last_todo_txt_raw and self.leaderboard_items then
            return false
        end
        local parsed_items, parsed_title = parse_todo_txt(txt_raw)
        self._last_todo_txt_raw = txt_raw
        self.leaderboard_items = parsed_items
        self.leaderboard_from_file = true
        self.leaderboard_title = parsed_title or "Startup To-Do"
        return true
    end

    if (not skip_net) and self.pc_online then
        local st, body = http_fetch(SERVER_URL .. "/api/leaderboard", "GET", nil, nil, 1.2)
        if st == 200 and body and #body > 10 then
            local ok, data = pcall(json.decode, body)
            if ok and data and type(data.entries) == "table" then
                self.leaderboard_items = data.entries
                self.leaderboard_title = tostring(data.title or "Startup To-Do")
                local remote_off = tonumber(data.scroll_offset)
                if remote_off ~= nil and remote_off ~= self._last_remote_scroll then
                    self._last_remote_scroll = remote_off
                    self.board_scroll_offset = remote_off
                end
                write_file(TODO_CACHE_PATH, body)
                local seed = format_todo_txt_seed(data.entries)
                write_file(TODO_TXT_PATH, seed)
                self._last_todo_txt_raw = seed
                self.leaderboard_from_file = true
                return true
            end
        end
    end
    if not self.leaderboard_items then
        local cached = read_file(TODO_CACHE_PATH)
        if cached and #cached > 10 then
            local ok_c, parsed_c = pcall(json.decode, cached)
            if ok_c and parsed_c and type(parsed_c.entries) == "table" then
                self.leaderboard_items = parsed_c.entries
                self.leaderboard_title = tostring(parsed_c.title or "Startup To-Do")
                local seed = format_todo_txt_seed(parsed_c.entries)
                write_file(TODO_TXT_PATH, seed)
                self._last_todo_txt_raw = seed
                self.leaderboard_from_file = true
                return true
            end
        end
        self.leaderboard_items = STARTUP_TODOS_DEFAULT
        local seed = format_todo_txt_seed(STARTUP_TODOS_DEFAULT)
        write_file(TODO_TXT_PATH, seed)
        self._last_todo_txt_raw = seed
        self.leaderboard_from_file = true
        return true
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
        { id = "mode_leaderboard", key = "leaderboard", lbl = "TO-DO" },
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

    -- Visible status toast banner when SYNC or user actions produce feedback
    if self.status_banner and self.status_banner ~= "" then
        local tw = W - 32
        local tx = 16
        local ty = dock_y - 52
        target_bb:paintRoundedRect(tx, ty, tw, 42, BLACK, 10)
        draw_centered_text(target_bb, W / 2, ty + 12, font_small, self.status_banner, WHITE, tw - 20)
    end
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

    -- If PC Studio PNG is available for Spotify / PNG / PDF, blit cleanly inside workspace.
    -- To-Do renders natively from editable /mnt/us/desk_hub/todo.txt with direct tap-to-toggle.
    local has_footer_ctrl = (m == "pdf")
    if self.pc_online and self.pc_frame_hash ~= "" and ((m == "png" or m == "pdf") or (m == "spotify" and not self.spotify_track)) then
        local ok, img_bb = pcall(function()
            return RenderImage:renderImageFile(FRAME_CACHE_TMP, false, W - 24, work_h - (has_footer_ctrl and 78 or 10))
        end)
        if ok and img_bb then
            local bx = math.floor((W - img_bb:getWidth()) / 2)
            local by = math.floor(top_y + ((work_h - (has_footer_ctrl and 78 or 0) - img_bb:getHeight()) / 2))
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
        local clk_pt = is_land and 180 or 160
        local f_clk = get_font("serif_bold", clk_pt)
        local clk_w, yt_c, yb_c = measure_text(f_clk, hm)
        while clk_w > (W - 72) and clk_pt > 110 do
            clk_pt = clk_pt - 14
            f_clk = get_font("serif_bold", clk_pt)
            clk_w, yt_c, yb_c = measure_text(f_clk, hm)
        end
        local f_sub = get_font("serif_italic", is_land and 27 or 25)
        local f_quote = get_font("serif_italic", is_land and 22 or 23)
        local f_author = get_font("mono", is_land and 15 or 14)
        local f_meta = get_font("mono", is_land and 16 or 15)

        local quotes = get_quotes_bank()
        local quote_idx = (math.floor(os.time() / 60) % #quotes) + 1
        local quote_item = quotes[quote_idx]
        local quote_lines = wrap_lines('"' .. tostring(quote_item.text or "") .. '"', f_quote, W - 110, 3)

        local date_str = os.date("%A, %B %d, %Y") .. "  (" .. ampm .. ")"
        local _, yt_d, yb_d = measure_text(f_sub, date_str)
        local quote_h = (#quote_lines * 46) + 52
        local total_h = (yt_c + yb_c) + 28 + (yt_d + yb_d) + 34 + quote_h + 44
        local cy = top_y + math.max(10, math.floor((work_h - total_h) / 2))

        draw_centered_text(bb, W / 2, cy, f_clk, hm, BLACK)
        local date_y = cy + yt_c + yb_c + 28
        draw_centered_text(bb, W / 2, date_y, f_sub, date_str, GRAY_DARK, W - 64)

        local rule_y = date_y + yt_d + yb_d + 22
        bb:paintRect(math.floor((W / 2) - 96), rule_y, 192, 2, GRAY_MID)

        local qy = rule_y + 18
        for _, qline in ipairs(quote_lines) do
            draw_centered_text(bb, W / 2, qy, f_quote, qline, BLACK, W - 80)
            qy = qy + 46
        end
        draw_centered_text(bb, W / 2, qy + 6, f_author, "-- " .. tostring(quote_item.author or "Unknown"):upper() .. " --", GRAY_DARK, W - 80)

        local ip = read_wifi_ip(15)
        local net_txt = (ip ~= "" and ("Wi-Fi " .. ip) or "Offline Standalone") .. (self.pc_online and "  |  PC Connected" or "")
        draw_centered_text(bb, W / 2, top_y + work_h - 42, f_meta, net_txt, GRAY_MID, W - 64)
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
        local notice = self.spotify_status_note or "Play a track on Spotify or tap [SYNC] to fetch sp_dc auth"
        draw_centered_text(bb, W / 2, cy, f_h, "Spotify Ready", BLACK, W - 80)
        draw_centered_text(bb, W / 2, cy + 82, f_b, notice, GRAY_DARK, W - 80)
        draw_centered_text(bb, W / 2, cy + 148, get_font("mono", 15), "PC Target: " .. SERVER_URL, GRAY_MID, W - 80)
        return
    end

    local tr = self.spotify_track
    local cues = self.spotify_cues or {}
    local f_title = get_font("serif_bold", is_land and 24 or 26)
    local f_sub = get_font("serif_italic", is_land and 17 or 18)
    local f_meta = get_font("mono", 12)
    local f_time = get_font("mono", 12)
    local f_lyric = get_font("serif", is_land and 30 or 32)
    local f_past = get_font("serif_italic", is_land and 27 or 29)
    local f_active = get_font("serif_bold", is_land and 34 or 36)

    -- 1. HERO TRACK CARD WITH ALBUM COVER ART + STATIC METADATA (No energy-wasting live seek bar)
    local card_x = 18
    local card_w = W - 36
    local card_h = is_land and 146 or 158
    bb:paintRoundedRect(card_x, top_y, card_w, card_h, WHITE, 14)
    bb:paintBorder(card_x, top_y, card_w, card_h, 2, BLACK, 14)

    local art_sz = card_h - 24
    local art_x = card_x + 12
    local art_y = top_y + 12
    bb:paintRoundedRect(art_x - 2, art_y - 2, art_sz + 4, art_sz + 4, WHITE, 10)
    bb:paintBorder(art_x - 2, art_y - 2, art_sz + 4, art_sz + 4, 2, BLACK, 10)

    local drew_cover = false
    if tr.cover_path then
        local ok_img, art_bb = pcall(function()
            return RenderImage:renderImageFile(tr.cover_path, false, art_sz, art_sz)
        end)
        if ok_img and art_bb then
            local bx = art_x + math.max(0, math.floor((art_sz - art_bb:getWidth()) / 2))
            local by = art_y + math.max(0, math.floor((art_sz - art_bb:getHeight()) / 2))
            bb:blitFrom(art_bb, bx, by)
            art_bb:free()
            drew_cover = true
        end
    end
    if not drew_cover then
        bb:paintRoundedRect(art_x, art_y, art_sz, art_sz, BLACK, 8)
        local cx, cy = art_x + math.floor(art_sz / 2), art_y + math.floor(art_sz / 2)
        local hole_sz = math.floor(art_sz * 0.28)
        bb:paintRoundedRect(cx - math.floor(hole_sz / 2), cy - math.floor(hole_sz / 2), hole_sz, hole_sz, GRAY_LIGHT, math.floor(hole_sz / 2))
    end

    local tx = art_x + art_sz + 18
    local text_w = (card_x + card_w - 16) - tx
    draw_left_text(bb, tx, top_y + 18, f_title, tr.title, BLACK, text_w)
    local artist_line = tostring(tr.artist or "Spotify") .. (tostring(tr.album or "") ~= "" and ("  |  " .. tostring(tr.album)) or "")
    draw_left_text(bb, tx, top_y + 62, f_sub, artist_line, GRAY_DARK, text_w)

    local prog_ms = tonumber(tr.progress_ms) or 0
    local dur_ms = math.max(1, tonumber(tr.duration_ms) or 1)
    local meta_parts = {}
    if tostring(tr.year or "") ~= "" then table.insert(meta_parts, tostring(tr.year)) end
    table.insert(meta_parts, "LENGTH " .. format_mmss(dur_ms))
    table.insert(meta_parts, tr.is_playing and "PLAYING" or "PAUSED")
    table.insert(meta_parts, tostring(tr.source_tag or "SPOTIFY"))
    draw_left_text(bb, tx, top_y + card_h - 38, f_meta, table.concat(meta_parts, "  |  "), GRAY_DARK, text_w)

    -- 2. FRAMED STANZA STAGE + BOTTOM FOOTER
    local footer_h = 42
    local stage_y = top_y + card_h + 10
    local stage_h = (work_h - card_h - footer_h) - 18
    bb:paintRoundedRect(card_x, stage_y, card_w, stage_h, WHITE, 14)
    bb:paintBorder(card_x, stage_y, card_w, stage_h, 1, GRAY_CARD, 14)

    local active_idx = self:compute_active_cue_index(prog_ms)
    self.spotify_rendered_cue_idx = active_idx
    self.spotify_rendered_tid = self.spotify_track_id
    self.spotify_rendered_playing = tr.is_playing

    local page_sz = is_land and 5 or 6
    local page_start = (math.floor((math.max(1, active_idx) - 1) / page_sz) * page_sz) + 1
    local page_end = math.min(#cues, page_start + page_sz - 1)

    local line_step = is_land and 56 or 62
    local active_step = is_land and 62 or 68
    local item_gap = is_land and 6 or 8
    local max_text_w = W - 54

    local measured = {}
    local total_h = 0
    for idx = page_start, page_end do
        local cue = cues[idx]
        local is_act = (idx == active_idx)
        local face = is_act and f_active or ((idx < active_idx) and f_past or f_lyric)
        local wrapped = wrap_lines(cue.text, face, max_text_w - 24, 2)
        local step = is_act and active_step or line_step
        local max_w = 0
        for _, ln in ipairs(wrapped) do
            local lw = measure_text(face, ln)
            if lw > max_w then max_w = lw end
        end
        local item_h = (#wrapped * step) + (is_act and 16 or 2)
        table.insert(measured, {
            idx = idx,
            is_act = is_act,
            face = face,
            wrapped = wrapped,
            step = step,
            max_w = max_w,
            item_h = item_h,
        })
        total_h = total_h + item_h + item_gap
    end
    if #measured > 0 then total_h = total_h - item_gap end

    local start_y = stage_y + math.max(8, math.floor((stage_h - total_h) / 2))
    if #cues == 0 then
        draw_centered_text(bb, W / 2, stage_y + math.floor(stage_h / 2) - 24, get_font("serif_italic", is_land and 24 or 26), "No synced lyrics for this track", GRAY_DARK, max_text_w)
    end
    for _, item in ipairs(measured) do
        if start_y + item.item_h > stage_y + stage_h - 4 then break end
        if item.is_act then
            local pill_w = math.min(W - 44, item.max_w + 44)
            local pill_x = math.floor((W - pill_w) / 2)
            bb:paintRoundedRect(pill_x, start_y - 3, pill_w, item.item_h + 4, GRAY_CARD, 12)
            bb:paintBorder(pill_x, start_y - 3, pill_w, item.item_h + 4, 2, GRAY_MID, 12)
            for li, ln in ipairs(item.wrapped) do
                draw_centered_text(bb, W / 2, start_y + 4 + ((li - 1) * item.step), item.face, ln, BLACK, pill_w - 20)
            end
        else
            local col = (item.idx < active_idx) and GRAY_MID or GRAY_DARK
            for li, ln in ipairs(item.wrapped) do
                draw_centered_text(bb, W / 2, start_y + ((li - 1) * item.step), item.face, ln, col, max_text_w)
            end
        end
        start_y = start_y + item.item_h + item_gap
    end

    -- 3. STANZA FOOTER TELEMETRY (Zero live seek percentage)
    local foot_y = top_y + work_h - footer_h + 8
    local total_stanzas = math.max(1, math.ceil(math.max(1, #cues) / page_sz))
    local cur_stanza = math.floor((math.max(1, active_idx) - 1) / page_sz) + 1
    draw_left_text(bb, 24, foot_y, f_meta, (#cues > 0) and string.format("STANZA %d/%d", cur_stanza, total_stanzas) or "INSTRUMENTAL", GRAY_DARK, 180)
    local next_txt = (cues[active_idx + 1] and cues[active_idx + 1].text) or "Listening via Spotify"
    draw_centered_text(bb, W / 2, foot_y - 2, f_sub, (#cues > 0) and ("Next: " .. next_txt) or "Playing via Spotify Connect", GRAY_DARK, W - 430)
    local right_stat = (#cues > 0) and string.format("LINE %d/%d", active_idx, #cues) or "NO LYRICS"
    local rs_w = measure_text(f_meta, right_stat)
    draw_left_text(bb, W - 24 - rs_w, foot_y, f_meta, right_stat, GRAY_DARK, rs_w + 10)
end

function DeskOS:render_leaderboard_standalone(bb, W, top_y, work_h, is_land)
    if not self.leaderboard_from_file then
        self:poll_leaderboard_standalone(true)
    end
    local items = self.leaderboard_from_file and (self.leaderboard_items or {}) or ((self.leaderboard_items and #self.leaderboard_items > 0) and self.leaderboard_items or STARTUP_TODOS_DEFAULT)
    local total = #items
    local visible_cap = is_land and 8 or 10
    local max_off = math.max(0, total - visible_cap)
    local safe_off = math.max(0, math.min(max_off, tonumber(self.board_scroll_offset) or 0))
    self.board_scroll_offset = safe_off

    local raw_title = tostring(self.leaderboard_title or "")
    local title_txt = (raw_title ~= "" and raw_title ~= "BAIS Startup To-Do" and raw_title ~= "Today & Sprint Focus") and raw_title or "Startup To-Do"
    draw_left_text(bb, 36, top_y + 2, get_font("serif_bold", is_land and 21 or 23), title_txt, BLACK, W - 270)
    local start_num = total > 0 and (safe_off + 1) or 0
    local end_num = math.min(total, safe_off + visible_cap)
    draw_left_text(bb, W - 224, top_y + 8, get_font("mono", 12), string.format("%d-%d OF %d", start_num, end_num, total), GRAY_DARK, 190)
    bb:paintRect(36, top_y + 44, W - 72, 2, BLACK)

    local f_name = get_font("serif_bold", is_land and 15 or 16)
    local f_desc = get_font("serif_italic", is_land and 12 or 13)
    local f_tag = get_font("mono", 12)
    local footer_h = 66
    local list_bottom = top_y + work_h - footer_h - 6
    local ry = top_y + 52
    local rh = is_land and 76 or 84

    if total == 0 then
        draw_left_text(bb, 36, ry + 20, get_font("serif_italic", 18), "Empty list. Edit desk_hub/todo.txt over USB.", GRAY_DARK, W - 72)
    end

    for idx = safe_off + 1, math.min(total, safe_off + visible_cap) do
        if ry + rh > list_bottom then break end
        local task = items[idx]
        local is_done = (task.done == true) or (tostring(task.delta or ""):upper() == "DONE")
        local is_top = (idx == 1) and (not is_done)
        local fg = is_done and GRAY_MID or BLACK
        local sub_col = is_done and GRAY_MID or GRAY_DARK

        table.insert(self.hitboxes, { id = "todo_row_" .. tostring(idx), x1 = 28, y1 = ry, x2 = W - 28, y2 = ry + rh - 4 })

        if is_top then
            bb:paintRoundedRect(28, ry, W - 56, rh - 4, GRAY_LIGHT, 10)
            bb:paintBorder(28, ry, W - 56, rh - 4, 1, GRAY_CARD, 10)
        end

        -- Clean circular checkbox (tap row to toggle [ ] <-> [x])
        local cbx, cby, cbs = 42, ry + 16, 18
        if is_done then
            bb:paintRoundedRect(cbx, cby, cbs, cbs, GRAY_MID, 9)
        else
            bb:paintBorder(cbx, cby, cbs, cbs, 2, is_top and BLACK or GRAY_DARK, 9)
        end

        local tag_txt = trim_str(task.score):upper()
        local tag_x = W - 36
        if tag_txt ~= "" then
            local tag_w = math.min(185, measure_text(f_tag, tag_txt) + 8)
            tag_x = W - 36 - tag_w
            draw_left_text(bb, tag_x, ry + 13, f_tag, tag_txt, is_top and BLACK or GRAY_DARK, tag_w)
        end

        local text_x = cbx + cbs + 16
        local max_title_w = math.max(180, (tag_x - 24) - text_x)
        draw_left_text(bb, text_x, ry + 10, f_name, tostring(task.name or ""), fg, max_title_w)
        if tostring(task.subtitle or "") ~= "" then
            draw_left_text(bb, text_x, ry + 42, f_desc, tostring(task.subtitle or ""), sub_col, W - 56 - text_x)
        end
        if not is_top then
            bb:paintRect(text_x, ry + rh - 1, W - 36 - text_x, 1, GRAY_CARD)
        end
        ry = ry + rh
    end

    local font_p = get_font("mono", 14)
    local btn_y = top_y + work_h - footer_h + 6
    draw_pill_button(self.hitboxes, bb, 28, btn_y, 240, 56, "^ SCROLL UP", safe_off > 0, font_p, "board_up", 12)
    draw_centered_text(bb, W / 2, btn_y + 18, font_p, "Tap row · todo.txt", GRAY_DARK, W - 540)
    draw_pill_button(self.hitboxes, bb, W - 268, btn_y, 240, 56, "SCROLL DOWN v", safe_off < max_off, font_p, "board_down", 12)
end

-- Execute directly when launched via CLI (`./luajit desk_os.lua [mode]`)
if arg and arg[0] and (arg[0]:match("desk_os") ~= nil) then
    DeskOS:run(arg[1])
end

return DeskOS
