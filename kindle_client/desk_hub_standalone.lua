-- Kindle Desk Hub - Fast Standalone Wi-Fi + Tap-to-Exit Runtime
-- Runs inside KOReader's LuaJIT runtime on PW3 (5.16.2.1.1).
-- Draws immediately using batched FBInk calls, never stalls on unreachable PC ports,
-- and exits cleanly on any screen tap or Power key press.

package.path = "/mnt/us/desk_hub/?.lua;common/?.lua;frontend/?.lua;ffi/?.lua;" .. package.path
package.cpath = "common/?.so;/usr/lib/lua/?.so;" .. package.cpath

require("setupkoenv")

local socket = require("socket")
local http = require("socket.http")
local https = require("ssl.https")
local ltn12 = require("ltn12")
local json = require("rapidjson")
local touch = require("desk_hub_touch")

https.TIMEOUT = 5
http.TIMEOUT = 1.5

local TARGET_MODE = arg[1] or "auto"
local SERVER_URL = os.getenv("DESK_HUB_SERVER_URL") or "http://10.10.33.207:8787"
local BRIGHTNESS_LEVEL = tonumber(os.getenv("DESK_HUB_BRIGHTNESS") or "12") or 12
local FBINK_BIN = "/var/tmp/fbink"
local FRAME_TMP = "/var/tmp/desk_frame.png"
local SPOTIFY_AUTH_PATH = "/mnt/us/desk_hub/spotify_auth.json"
local LYRICS_CACHE_DIR = "/var/tmp/desk_lyrics_cache"

local FONT_REG = "/mnt/us/desk_hub/fonts/georgia.ttf"
local FONT_BOLD = "/mnt/us/desk_hub/fonts/georgiab.ttf"
local FONT_ITALIC = "/mnt/us/desk_hub/fonts/georgiai.ttf"
local FONT_MONO = "/mnt/us/desk_hub/fonts/CascadiaMono.ttf"

os.execute("mkdir -p " .. LYRICS_CACHE_DIR .. " >/dev/null 2>&1")

local SERVER_HOST, SERVER_PORT = SERVER_URL:match("^https?://([^:/]+):?(%d*)")
SERVER_PORT = tonumber(SERVER_PORT) or 8787

local function file_exists(path)
    local handle = io.open(path, "rb")
    if handle then
        handle:close()
        return true
    end
    return false
end

local function read_file(path)
    local handle = io.open(path, "rb")
    if not handle then
        return nil
    end
    local data = handle:read("*a")
    handle:close()
    return data
end

local function write_file(path, content)
    local handle = io.open(path, "wb")
    if not handle then
        return false
    end
    handle:write(content)
    handle:close()
    return true
end

local function shell_quote(raw_text)
    local s = tostring(raw_text or "")
    s = s:gsub("'", "'\"'\"'")
    return "'" .. s .. "'"
end

local function font_spec_prefix(variant, px_size)
    if variant == "mono" and file_exists(FONT_MONO) then
        return string.format("regular=%s,bold=%s,px=%d", FONT_MONO, FONT_MONO, px_size)
    end
    if file_exists(FONT_REG) then
        local bold_f = file_exists(FONT_BOLD) and FONT_BOLD or FONT_REG
        local italic_f = file_exists(FONT_ITALIC) and FONT_ITALIC or FONT_REG
        local primary = FONT_REG
        if variant == "bold" then primary = bold_f end
        if variant == "italic" then primary = italic_f end
        return string.format("regular=%s,bold=%s,italic=%s,px=%d", primary, bold_f, italic_f, px_size)
    end
    local caecilia = "/usr/java/lib/fonts/Caecilia_LT_65_Medium.ttf"
    if file_exists(caecilia) then
        return string.format("regular=%s,px=%d", caecilia, px_size)
    end
    return nil
end

local function fbink_clear(full_flash)
    if full_flash then
        os.execute(FBINK_BIN .. " -q -f -k >/dev/null 2>&1")
    else
        os.execute(FBINK_BIN .. " -q -k >/dev/null 2>&1")
    end
end

local function fbink_print_safe(text, variant, px_size, cli_flags, t_subopts, fallback_row)
    local spec = font_spec_prefix(variant, px_size)
    local flags = cli_flags or "-q -m"
    if spec then
        local full_t = spec
        if t_subopts and t_subopts ~= "" then
            full_t = spec .. "," .. t_subopts
        end
        local cmd = string.format("%s %s -t %s %s >/dev/null 2>&1", FBINK_BIN, flags, full_t, shell_quote(text))
        local rc = os.execute(cmd)
        if rc == 0 or rc == true then
            return
        end
    end
    local clean_plain = tostring(text or ""):gsub("[*_]", "")
    local row_arg = fallback_row and ("-y " .. tostring(fallback_row)) or "-M"
    os.execute(string.format("%s -q -m %s %s >/dev/null 2>&1", FBINK_BIN, row_arg, shell_quote(clean_plain)))
end

local function read_battery_pct()
    local handle = io.popen("gasgauge-info -s 2>/dev/null")
    if not handle then return "" end
    local val = handle:read("*l") or ""
    handle:close()
    return val:gsub("%s+", "")
end

local function read_wifi_ip()
    local handle = io.popen("ip -4 addr show wlan0 2>/dev/null | sed -n 's/.*inet \\([0-9.]*\\).*/\\1/p' | head -n 1")
    if not handle then return "" end
    local val = handle:read("*l") or ""
    handle:close()
    return val:gsub("%s+", "")
end

local function fast_tcp_ping(timeout_sec)
    if not SERVER_HOST or SERVER_HOST == "" then
        return false
    end
    local tcp = socket.tcp()
    if not tcp then return false end
    tcp:settimeout(timeout_sec or 0.35)
    local ok = tcp:connect(SERVER_HOST, SERVER_PORT)
    pcall(function() tcp:close() end)
    return ok == 1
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
        https.TIMEOUT = timeout_sec or 5
        local ok, status, resp_headers = https.request(req_tbl)
        return ok and tonumber(status) or nil, table.concat(chunks), resp_headers
    else
        http.TIMEOUT = timeout_sec or 1.2
        local ok, status, resp_headers = http.request(req_tbl)
        return ok and tonumber(status) or nil, table.concat(chunks), resp_headers
    end
end

local function is_pc_reachable()
    if not fast_tcp_ping(0.35) then
        return false
    end
    local status, _ = http_fetch(SERVER_URL .. "/api/health", "GET", nil, nil, 0.8)
    return status == 200
end

local function tell_pc_mode(mode_name)
    if not mode_name or mode_name == "" or mode_name == "auto" then
        return
    end
    local body = '{"mode":"' .. mode_name .. '"}'
    http_fetch(SERVER_URL .. "/api/mode", "POST", { ["content-type"] = "application/json" }, body, 0.8)
end

-- =========================================================================
-- SPOTIFY STANDALONE ENGINE (OAuth Access / Refresh Token + LRCLIB Wi-Fi)
-- =========================================================================

local function load_spotify_auth()
    local raw = read_file(SPOTIFY_AUTH_PATH)
    if not raw or #raw < 4 then return {} end
    local ok, parsed = pcall(json.decode, raw)
    if ok and type(parsed) == "table" then
        return parsed
    end
    return {}
end

local function save_spotify_auth(auth_tbl)
    local ok, encoded = pcall(json.encode, auth_tbl)
    if ok and encoded then
        write_file(SPOTIFY_AUTH_PATH, encoded)
    end
end

local function url_encode(str)
    return (tostring(str or ""):gsub("([^%w%-_%.~])", function(c)
        return string.format("%%%02X", string.byte(c))
    end))
end

local function refresh_spotify_token_standalone(auth)
    if not auth.refresh_token or auth.refresh_token == "" or not auth.client_id or auth.client_id == "" then
        return nil
    end
    local form_parts = {
        "grant_type=refresh_token",
        "refresh_token=" .. url_encode(auth.refresh_token),
        "client_id=" .. url_encode(auth.client_id),
    }
    if auth.client_secret and auth.client_secret ~= "" then
        table.insert(form_parts, "client_secret=" .. url_encode(auth.client_secret))
    end
    local status, body = http_fetch(
        "https://accounts.spotify.com/api/token",
        "POST",
        { ["content-type"] = "application/x-www-form-urlencoded" },
        table.concat(form_parts, "&"),
        6
    )
    if status == 200 then
        local ok, payload = pcall(json.decode, body)
        if ok and payload and payload.access_token then
            auth.access_token = payload.access_token
            if payload.refresh_token then auth.refresh_token = payload.refresh_token end
            auth.expires_at = os.time() + (tonumber(payload.expires_in) or 3600)
            save_spotify_auth(auth)
            return auth.access_token
        end
    end
    return nil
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
            if clean == "" then clean = "..." end
            table.insert(cues, { start_ms = ms, text = clean })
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
        if ok and type(parsed) == "table" and #parsed > 0 then
            return parsed
        end
    end

    local headers = { ["User-Agent"] = "KindleDeskHub-Standalone/1.0" }
    local duration_sec = math.max(1, math.floor((duration_ms or 0) / 1000))
    local q_get = string.format(
        "https://lrclib.net/api/get?track_name=%s&artist_name=%s&duration=%d",
        url_encode(track_title),
        url_encode(artist_name),
        duration_sec
    )
    if album_name and album_name ~= "" then
        q_get = q_get .. "&album_name=" .. url_encode(album_name)
    end

    local status, body = http_fetch(q_get, "GET", headers, nil, 5)
    local cues = {}
    if status == 200 then
        local ok, data = pcall(json.decode, body)
        if ok and type(data) == "table" and data.syncedLyrics then
            cues = parse_lrc(data.syncedLyrics)
        end
    end

    if #cues == 0 then
        local q_search = string.format(
            "https://lrclib.net/api/search?track_name=%s&artist_name=%s",
            url_encode(track_title),
            url_encode(artist_name)
        )
        local s_code, s_body = http_fetch(q_search, "GET", headers, nil, 5)
        if s_code == 200 then
            local ok, list = pcall(json.decode, s_body)
            if ok and type(list) == "table" and #list > 0 then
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
        local ok, encoded = pcall(json.encode, cues)
        if ok and encoded then
            write_file(cache_path, encoded)
        end
    end
    return cues
end

local function find_active_cue_index(cues, progress_ms)
    if not cues or #cues == 0 then return 1 end
    local best = 1
    for i, cue in ipairs(cues) do
        if cue.start_ms <= (progress_ms + 250) then
            best = i
        else
            break
        end
    end
    return best
end

local function format_mm_ss(ms)
    local sec = math.max(0, math.floor((ms or 0) / 1000))
    return string.format("%d:%02d", math.floor(sec / 60), sec % 60)
end

local function sanitize_md(text)
    return (tostring(text or ""):gsub("[*_]", ""))
end

local function render_standalone_spotify_screen(track_title, artist_name, album_name, progress_ms, duration_ms, cues, active_idx, source_tag, full_clear)
    fbink_clear(full_clear)
    local time_now = os.date("%I:%M %p"):gsub("^0", "")
    local remaining_ms = math.max(0, (duration_ms or 0) - (progress_ms or 0))
    local page_size = 5
    local total_cues = math.max(1, #cues)
    local page_idx = math.floor((active_idx - 1) / page_size)
    local total_pages = math.max(1, math.ceil(#cues / page_size))

    local top_status = string.format("%s  |  %s  |  %s / -%s  |  PAGE %d/%d", source_tag, time_now, format_mm_ss(progress_ms), format_mm_ss(remaining_ms), page_idx + 1, total_pages)
    fbink_print_safe(top_status, "mono", 25, "-q -m -h", "top=28,left=28,right=28,padding=BOTH", 1)

    local sub = artist_name
    if album_name and album_name ~= "" then
        sub = artist_name .. "  -  " .. album_name
    end
    local header_text = string.format("**%s**\n*%s*", sanitize_md(track_title), sanitize_md(sub))
    fbink_print_safe(header_text, "regular", 44, "-q -m", "top=105,left=36,right=36,format", 3)

    if #cues == 0 then
        fbink_print_safe("No synced lyrics found for this track.", "italic", 42, "-q -m -M", "left=48,right=48", 14)
    else
        local block_start = (page_idx * page_size) + 1
        local block_end = math.min(#cues, block_start + page_size - 1)
        local lines_fmt = {}
        for idx = block_start, block_end do
            local txt = sanitize_md(cues[idx].text)
            if idx == active_idx then
                table.insert(lines_fmt, "**>  " .. txt .. "  <**")
            elseif idx < active_idx then
                table.insert(lines_fmt, "*" .. txt .. "*")
            else
                table.insert(lines_fmt, txt)
            end
        end
        fbink_print_safe(
            table.concat(lines_fmt, "\n\n"),
            "regular",
            44,
            "-q -m -M",
            "top=280,bottom=120,left=44,right=44,padding=BOTH,format",
            12
        )
    end

    fbink_print_safe(
        string.format("CUE %d/%d  |  [ TAP SCREEN TO EXIT ]", active_idx, total_cues),
        "mono",
        25,
        "-q -m",
        "top=1355,left=32,right=32,padding=BOTH",
        38
    )
end

-- =========================================================================
-- FAST STANDALONE STATUS / WAITING CARD (MAX 3 FBINK CALLS = ~0.5s!)
-- =========================================================================

local function render_waiting_or_setup_card(headline, body_text)
    fbink_clear(true)
    local clock_str = os.date("%I:%M %p"):gsub("^0", "")
    local date_str = os.date("%A, %b %d %Y")
    local bat = read_battery_pct()
    local ip = read_wifi_ip()

    local hero = string.format("**%s**\n*%s*", clock_str, date_str)
    fbink_print_safe(hero, "regular", 72, "-q -m", "top=140,left=36,right=36,format", 4)

    local card = string.format("**%s**\n\n%s", sanitize_md(headline), sanitize_md(body_text))
    fbink_print_safe(card, "regular", 34, "-q -m -M", "top=480,bottom=180,left=48,right=48,padding=BOTH,format", 16)

    local footer = string.format(
        "Wi-Fi %s  |  Bat %s  |  [ TAP SCREEN TO EXIT ]",
        ip ~= "" and ip or "Offline",
        bat ~= "" and bat or "--"
    )
    fbink_print_safe(footer, "mono", 24, "-q -m", "top=1348,left=28,right=28,padding=BOTH", 38)
end

local function run_pc_pull_iteration(last_hash, partial_updates)
    local status, meta_line = http_fetch(SERVER_URL .. "/api/kindle/meta.txt", "GET", nil, nil, 1.4)
    if status ~= 200 or not meta_line or meta_line == "" then
        return false, last_hash, partial_updates, 3000
    end

    local _, frame_hash, poll_str, full_str = meta_line:match("^([^|]*)|([^|]*)|([^|]*)|([^\r\n]*)")
    local poll_ms = tonumber(poll_str) or 1500
    local full_flag = (full_str == "1")

    if frame_hash and frame_hash ~= "" and frame_hash ~= last_hash then
        local img_code, img_bytes = http_fetch(SERVER_URL .. "/api/kindle/frame.png", "GET", nil, nil, 4.0)
        if img_code == 200 and img_bytes and #img_bytes > 100 then
            write_file(FRAME_TMP .. ".new", img_bytes)
            os.execute("mv -f " .. FRAME_TMP .. ".new " .. FRAME_TMP)
            if full_flag or partial_updates >= 14 or last_hash == "" then
                os.execute(FBINK_BIN .. " -q -f -a -W GC16 -i " .. FRAME_TMP .. " >/dev/null 2>&1")
                partial_updates = 0
            else
                os.execute(FBINK_BIN .. " -q -a -W AUTO -i " .. FRAME_TMP .. " >/dev/null 2>&1")
                partial_updates = partial_updates + 1
            end
            last_hash = frame_hash
        end
    end
    return true, last_hash, partial_updates, math.max(300, poll_ms)
end

-- =========================================================================
-- MODE RUNNERS (ALWAYS PAINT IMMEDIATELY BEFORE NETWORK PROBES!)
-- =========================================================================

local function run_lamp_mode()
    local prev_handle = io.popen("lipc-get-prop com.lab126.powerd flIntensity 2>/dev/null")
    local prev_brightness = "10"
    if prev_handle then
        prev_brightness = (prev_handle:read("*l") or "10"):gsub("%s+", "")
        prev_handle:close()
    end

    os.execute("lipc-set-prop com.lab126.powerd flIntensity 24 >/dev/null 2>&1")
    fbink_clear(true)
    fbink_print_safe("[ DESK LAMP 24/24  -  TAP ANYWHERE TO EXIT ]", "mono", 25, "-q -m", "top=1355,left=28,right=28", 38)

    while true do
        if touch.wait_ms(2000) then
            break
        end
    end
    os.execute("lipc-set-prop com.lab126.powerd flIntensity " .. prev_brightness .. " >/dev/null 2>&1")
end

local function draw_standalone_clock_now(last_minute, bat, ip)
    local now_hm = os.date("%I:%M"):gsub("^0", "")
    local now_ampm = os.date("%p")
    fbink_clear(last_minute == "")
    fbink_print_safe("TABLE CLOCK  |  " .. now_ampm .. "  |  STANDALONE", "mono", 27, "-q -m -h", "top=28,left=28,right=28,padding=BOTH", 1)
    fbink_print_safe(now_hm, "bold", 250, "-q -m -M", "bottom=140,left=16,right=16", 14)
    fbink_print_safe(os.date("%A, %B %d, %Y"), "italic", 48, "-q -m", "top=850,left=32,right=32", 24)
    fbink_print_safe(
        string.format("Battery %s  |  Wi-Fi %s  |  [ TAP TO EXIT ]", bat ~= "" and bat or "--", ip ~= "" and ip or "Offline"),
        "mono",
        25,
        "-q -m",
        "top=1350,left=28,right=28",
        38
    )
    return now_hm
end

local function run_clock_mode()
    local bat = read_battery_pct()
    local ip = read_wifi_ip()
    local last_minute = draw_standalone_clock_now("", bat, ip)
    local last_hash = ""
    local partial_count = 0
    local pc_checked = false

    while true do
        if not pc_checked then
            pc_checked = true
            if is_pc_reachable() then
                tell_pc_mode("clock")
                local ok_pull, new_hash, new_partial, poll_ms = run_pc_pull_iteration(last_hash, partial_count)
                if ok_pull then
                    last_hash = new_hash
                    partial_count = new_partial
                    last_minute = ""
                    if touch.wait_ms(poll_ms) then return end
                end
            end
        elseif last_hash ~= "" then
            local ok_pull, new_hash, new_partial, poll_ms = run_pc_pull_iteration(last_hash, partial_count)
            if ok_pull then
                last_hash = new_hash
                partial_count = new_partial
                if touch.wait_ms(poll_ms) then return end
            else
                last_hash = ""
            end
        end

        local now_hm = os.date("%I:%M"):gsub("^0", "")
        if now_hm ~= last_minute then
            bat = read_battery_pct()
            ip = read_wifi_ip()
            last_minute = draw_standalone_clock_now(last_minute, bat, ip)
        end
        if touch.wait_ms(4000) then return end
        pc_checked = false
    end
end

local function run_leaderboard_mode()
    render_waiting_or_setup_card("Loading Leaderboard...", "Fetching live GitHub E-Ink Stars / PC Studio over Wi-Fi...")
    local last_hash = ""
    local partial_count = 0
    local standalone_drawn_at = 0

    while true do
        if is_pc_reachable() then
            tell_pc_mode("leaderboard")
            local ok_pull, new_hash, new_partial, poll_ms = run_pc_pull_iteration(last_hash, partial_count)
            if ok_pull then
                last_hash = new_hash
                partial_count = new_partial
                if touch.wait_ms(poll_ms) then return end
            end
        else
            local now_sec = os.time()
            if (now_sec - standalone_drawn_at) >= 60 or standalone_drawn_at == 0 then
                local status, body = http_fetch(
                    "https://api.github.com/search/repositories?q=topic:e-ink&sort=stars&order=desc&per_page=6",
                    "GET",
                    { ["User-Agent"] = "KindleDeskHub/1.0", ["Accept"] = "application/vnd.github+json" },
                    nil,
                    6
                )
                if status == 200 then
                    local ok, data = pcall(json.decode, body)
                    if ok and data and type(data.items) == "table" and #data.items > 0 then
                        fbink_clear(true)
                        fbink_print_safe("GITHUB TOP E-INK (STANDALONE WI-FI)", "mono", 26, "-q -m -h", "top=28,left=28,right=28,padding=BOTH", 1)
                        local rows = {}
                        for idx, repo in ipairs(data.items) do
                            if idx > 6 then break end
                            local nm = sanitize_md(repo.full_name or "")
                            local st_cnt = tostring(repo.stargazers_count or 0)
                            local dsc = sanitize_md(tostring(repo.description or ""):sub(1, 52))
                            table.insert(rows, string.format("**#%d  %s  (%s stars)**\n*%s*", idx, nm, st_cnt, dsc))
                        end
                        fbink_print_safe(
                            table.concat(rows, "\n\n"),
                            "regular",
                            30,
                            "-q -m -M",
                            "top=120,bottom=110,left=36,right=36,padding=BOTH,format",
                            5
                        )
                        fbink_print_safe("[ TAP SCREEN ANYWHERE TO EXIT ]", "mono", 25, "-q -m", "top=1350,left=28,right=28", 38)
                        standalone_drawn_at = now_sec
                    else
                        render_waiting_or_setup_card("Leaderboard Offline", "Could not parse GitHub feed and PC Studio is unreachable.")
                        standalone_drawn_at = now_sec
                    end
                else
                    render_waiting_or_setup_card("Leaderboard Offline", "Check Kindle Wi-Fi or run Allow_Firewall_Port_8787.bat on PC.")
                    standalone_drawn_at = now_sec
                end
            end
            if touch.wait_ms(4000) then return end
        end
    end
end

local function run_spotify_mode()
    local auth = load_spotify_auth()
    local has_standalone_oauth = (auth.access_token and auth.access_token ~= "") or (auth.refresh_token and auth.refresh_token ~= "")
    local cached_track_id = ""
    local cached_cues = {}
    local last_rendered_key = ""
    local last_hash = ""
    local partial_count = 0
    local setup_shown = false

    while true do
        auth = load_spotify_auth()
        has_standalone_oauth = (auth.access_token and auth.access_token ~= "") or (auth.refresh_token and auth.refresh_token ~= "")

        if has_standalone_oauth then
            if (not auth.access_token or auth.access_token == "" or (tonumber(auth.expires_at or 0) > 0 and os.time() >= tonumber(auth.expires_at) - 45)) then
                refresh_spotify_token_standalone(auth)
            end
            local st, body = http_fetch(
                "https://api.spotify.com/v1/me/player/currently-playing",
                "GET",
                { ["Authorization"] = "Bearer " .. tostring(auth.access_token or "") },
                nil,
                5
            )
            if st == 401 and auth.refresh_token and auth.refresh_token ~= "" then
                local fresh = refresh_spotify_token_standalone(auth)
                if fresh then
                    st, body = http_fetch(
                        "https://api.spotify.com/v1/me/player/currently-playing",
                        "GET",
                        { ["Authorization"] = "Bearer " .. fresh },
                        nil,
                        5
                    )
                end
            end

            if st == 200 and body and #body > 10 then
                local ok, payload = pcall(json.decode, body)
                if ok and payload and payload.item then
                    local item = payload.item
                    local tid = tostring(item.id or "")
                    local title = tostring(item.name or "Unknown Track")
                    local artist = (item.artists and item.artists[1] and item.artists[1].name) or "Spotify"
                    local album = (item.album and item.album.name) or ""
                    local duration_ms = tonumber(item.duration_ms) or 1
                    local progress_ms = tonumber(payload.progress_ms) or 0
                    local is_playing = payload.is_playing == true

                    if tid ~= cached_track_id then
                        cached_cues = fetch_lrclib_cues(title, artist, album, duration_ms)
                        cached_track_id = tid
                    end
                    local active_idx = find_active_cue_index(cached_cues, progress_ms)
                    local render_key = string.format("%s|%d|%s|%s", tid, active_idx, os.date("%M"), tostring(is_playing))
                    if render_key ~= last_rendered_key then
                        render_standalone_spotify_screen(
                            title, artist, album, progress_ms, duration_ms, cached_cues, active_idx,
                            is_playing and "SPOTIFY WI-FI" or "PAUSED",
                            last_rendered_key == ""
                        )
                        last_rendered_key = render_key
                        setup_shown = false
                    end
                    if touch.wait_ms(is_playing and 1100 or 3500) then return end
                else
                    if not setup_shown then
                        render_waiting_or_setup_card("Spotify Connected (Idle)", "Press Play on any Spotify device; lyrics appear automatically.")
                        setup_shown = true
                    end
                    if touch.wait_ms(4000) then return end
                end
            elseif st == 204 then
                if not setup_shown then
                    render_waiting_or_setup_card("Nothing Playing on Spotify", "Press Play on your phone or PC to display live synced lyrics.")
                    setup_shown = true
                end
                if touch.wait_ms(4000) then return end
            elseif is_pc_reachable() then
                tell_pc_mode("spotify")
                local ok_pull, new_hash, new_partial, poll_ms = run_pc_pull_iteration(last_hash, partial_count)
                if ok_pull then
                    last_hash = new_hash
                    partial_count = new_partial
                    setup_shown = false
                    if touch.wait_ms(poll_ms) then return end
                end
            else
                if not setup_shown then
                    render_waiting_or_setup_card("Spotify Wi-Fi Error (" .. tostring(st or "No Net") .. ")", "Check Kindle Wi-Fi or export spotify_auth.json again.")
                    setup_shown = true
                end
                if touch.wait_ms(4000) then return end
            end
        else
            if is_pc_reachable() then
                tell_pc_mode("spotify")
                local ok_pull, new_hash, new_partial, poll_ms = run_pc_pull_iteration(last_hash, partial_count)
                if ok_pull then
                    last_hash = new_hash
                    partial_count = new_partial
                    setup_shown = false
                    if touch.wait_ms(poll_ms) then return end
                end
            else
                if not setup_shown then
                    render_waiting_or_setup_card(
                        "Connect PC Bridge OR Spotify OAuth",
                        "1) Zero-Login PC Bridge: Run Allow_Firewall_Port_8787.bat as Admin on PC.\n2) Standalone Wi-Fi: Save Spotify Client ID in Studio and copy spotify_auth.json to /mnt/us/desk_hub/."
                    )
                    setup_shown = true
                end
                if touch.wait_ms(3000) then return end
            end
        end
    end
end

local function run_pc_stream_mode(mode_name)
    local last_hash = ""
    local partial_count = 0
    local setup_shown = false
    local told_pc = false

    while true do
        if is_pc_reachable() then
            if not told_pc and mode_name ~= "auto" then
                tell_pc_mode(mode_name)
                told_pc = true
            end
            local ok_pull, new_hash, new_partial, poll_ms = run_pc_pull_iteration(last_hash, partial_count)
            if ok_pull then
                last_hash = new_hash
                partial_count = new_partial
                setup_shown = false
                if touch.wait_ms(poll_ms) then return end
            end
        else
            told_pc = false
            if not setup_shown then
                render_waiting_or_setup_card(
                    "PC Studio Not Reachable (" .. SERVER_URL .. ")",
                    "Start Kindle Desk Hub on your PC and run Allow_Firewall_Port_8787.bat as Admin."
                )
                setup_shown = true
            end
            if touch.wait_ms(3000) then return end
        end
    end
end

-- =========================================================================
-- MAIN ENTRYPOINT
-- =========================================================================

touch.init(0.55)
os.execute("lipc-set-prop com.lab126.powerd preventScreenSaver 1 >/dev/null 2>&1")
os.execute("lipc-set-prop com.lab126.powerd flIntensity " .. BRIGHTNESS_LEVEL .. " >/dev/null 2>&1")

local ok_run, err_msg = pcall(function()
    if TARGET_MODE == "lamp" then
        run_lamp_mode()
    elseif TARGET_MODE == "clock" then
        run_clock_mode()
    elseif TARGET_MODE == "leaderboard" then
        run_leaderboard_mode()
    elseif TARGET_MODE == "spotify" then
        run_spotify_mode()
    else
        run_pc_stream_mode(TARGET_MODE)
    end
end)

touch.close()
os.execute("lipc-set-prop com.lab126.powerd preventScreenSaver 0 >/dev/null 2>&1")
if not ok_run then
    fbink_clear(true)
    os.execute(FBINK_BIN .. " -q -f -c -m -M " .. shell_quote("Desk Hub error: " .. tostring(err_msg)))
    socket.sleep(3)
end
