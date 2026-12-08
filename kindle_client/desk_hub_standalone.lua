-- Kindle Desk Hub - Standalone Wi-Fi + Instant Tap-to-Exit Runtime
-- Runs inside KOReader's LuaJIT runtime on PW3 (5.16.2.1.1).
-- Modes: spotify, clock, leaderboard, lamp, png, pdf, auto
-- Never locks the device: tapping the screen OR pressing Power exits immediately.

package.path = "/mnt/us/desk_hub/?.lua;common/?.lua;frontend/?.lua;ffi/?.lua;" .. package.path
package.cpath = "common/?.so;/usr/lib/lua/?.so;" .. package.cpath

require("setupkoenv")

local socket = require("socket")
local http = require("socket.http")
local https = require("ssl.https")
local ltn12 = require("ltn12")
local url_mod = require("socket.url")
local json = require("rapidjson")
local touch = require("desk_hub_touch")

https.TIMEOUT = 5
http.TIMEOUT = 2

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

local function fbink_print_ttf(text, variant, px_size, top_px, bottom_px, left_px, right_px, invert_pill)
    local spec = font_spec_prefix(variant, px_size)
    local flags = "-q -m"
    if invert_pill then
        flags = flags .. " -h"
    end
    if spec then
        local cmd = string.format(
            "%s %s -t %s,top=%d,bottom=%d,left=%d,right=%d,padding=BOTH %s >/dev/null 2>&1",
            FBINK_BIN,
            flags,
            spec,
            top_px or 0,
            bottom_px or 0,
            left_px or 56,
            right_px or 56,
            shell_quote(text)
        )
        os.execute(cmd)
    else
        local row = math.floor((top_px or 0) / 36)
        local fallback_cmd = string.format(
            "%s %s -y %d %s >/dev/null 2>&1",
            FBINK_BIN,
            flags,
            row,
            shell_quote(text)
        )
        os.execute(fallback_cmd)
    end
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
        https.TIMEOUT = timeout_sec or 6
        local ok, status, resp_headers = https.request(req_tbl)
        return ok and tonumber(status) or nil, table.concat(chunks), resp_headers
    else
        http.TIMEOUT = timeout_sec or 1.2
        local ok, status, resp_headers = http.request(req_tbl)
        return ok and tonumber(status) or nil, table.concat(chunks), resp_headers
    end
end

local function is_pc_reachable()
    local status, _ = http_fetch(SERVER_URL .. "/api/health", "GET", nil, nil, 0.8)
    return status == 200
end

local function tell_pc_mode(mode_name)
    if not mode_name or mode_name == "" or mode_name == "auto" then
        return
    end
    local body = '{"mode":"' .. mode_name .. '"}'
    http_fetch(SERVER_URL .. "/api/mode", "POST", { ["content-type"] = "application/json" }, body, 0.9)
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
        7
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

    local status, body = http_fetch(q_get, "GET", headers, nil, 6)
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
        local s_code, s_body = http_fetch(q_search, "GET", headers, nil, 6)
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

local function render_standalone_spotify_screen(track_title, artist_name, album_name, progress_ms, duration_ms, cues, active_idx, source_tag)
    fbink_clear(false)
    local time_now = os.date("%I:%M %p"):gsub("^0", "")
    local bat = read_battery_pct()
    local top_status = string.format("%s   |   %s   |   BAT %s", source_tag, time_now, bat ~= "" and bat or "--")

    -- Top banner
    fbink_print_ttf(top_status, "mono", 22, 34, 0, 56, 56, true)
    -- Track Header centered cleanly
    fbink_print_ttf(track_title, "bold", 42, 118, 0, 56, 56, false)
    local sub = artist_name
    if album_name and album_name ~= "" then
        sub = artist_name .. "  -  " .. album_name
    end
    fbink_print_ttf(sub, "italic", 27, 210, 0, 64, 64, false)

    local remaining_ms = math.max(0, (duration_ms or 0) - (progress_ms or 0))
    local page_size = 5
    local total_cues = math.max(1, #cues)
    local page_idx = math.floor((active_idx - 1) / page_size)
    local total_pages = math.max(1, math.ceil(#cues / page_size))
    local meta_strip = string.format(
        "%s  /  -%s  (%s)   |   PAGE %d/%d   |   CUE %d/%d",
        format_mm_ss(progress_ms),
        format_mm_ss(remaining_ms),
        format_mm_ss(duration_ms),
        page_idx + 1,
        total_pages,
        active_idx,
        total_cues
    )
    fbink_print_ttf(meta_strip, "mono", 20, 274, 0, 56, 56, false)

    -- Centered Vertical & Horizontal Lyrics Stage (y = 370 .. 1230)
    if #cues == 0 then
        fbink_print_ttf("No synced lyrics found for this track.", "italic", 32, 660, 0, 72, 72, false)
    else
        local block_start = (page_idx * page_size) + 1
        local block_end = math.min(#cues, block_start + page_size - 1)
        local count = (block_end - block_start) + 1
        local row_pitch = 134
        local total_block_h = count * row_pitch
        local stage_top = 370
        local stage_h = 840
        local y_cursor = stage_top + math.max(16, math.floor((stage_h - total_block_h) / 2))

        for idx = block_start, block_end do
            local cue = cues[idx]
            local is_active = (idx == active_idx)
            local px = is_active and 36 or 30
            local style = is_active and "bold" or ((idx < active_idx) and "italic" or "regular")
            fbink_print_ttf(cue.text, style, px, y_cursor, 0, 68, 68, is_active)
            y_cursor = y_cursor + row_pitch
        end
    end

    fbink_print_ttf("[ TAP SCREEN ANYWHERE TO EXIT TO LIBRARY ]", "mono", 20, 1345, 0, 56, 56, false)
end

-- =========================================================================
-- PC BRIDGE + FALLBACK HELPER
-- =========================================================================

local function render_waiting_or_setup_card(headline, details_line_1, details_line_2)
    fbink_clear(true)
    local clock_str = os.date("%I:%M %p"):gsub("^0", "")
    local date_str = os.date("%A, %b %d %Y")
    local bat = read_battery_pct()
    local ip = read_wifi_ip()

    fbink_print_ttf(clock_str, "bold", 120, 220, 0, 48, 48, false)
    fbink_print_ttf(date_str, "italic", 34, 420, 0, 60, 60, false)
    fbink_print_ttf(headline, "bold", 34, 580, 0, 64, 64, true)
    fbink_print_ttf(details_line_1, "regular", 26, 700, 0, 68, 68, false)
    fbink_print_ttf(details_line_2, "regular", 26, 840, 0, 68, 68, false)

    local telemetry = string.format(
        "Kindle Wi-Fi: %s   |   Battery: %s   |   PC URL: %s",
        ip ~= "" and ip or "Offline",
        bat ~= "" and bat or "--",
        SERVER_URL
    )
    fbink_print_ttf(telemetry, "mono", 19, 1230, 0, 48, 48, false)
    fbink_print_ttf("[ TAP ANYWHERE ON SCREEN TO EXIT TO LIBRARY ]", "mono", 22, 1340, 0, 48, 48, false)
end

local function run_pc_pull_iteration(last_hash, partial_updates)
    local status, meta_line = http_fetch(SERVER_URL .. "/api/kindle/meta.txt", "GET", nil, nil, 1.5)
    if status ~= 200 or not meta_line or meta_line == "" then
        return false, last_hash, partial_updates, 3000
    end

    local mode_str, frame_hash, poll_str, full_str = meta_line:match("^([^|]*)|([^|]*)|([^|]*)|([^\r\n]*)")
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
-- MODE RUNNERS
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
    fbink_print_ttf("[ DESK LAMP 24/24  -  TAP ANYWHERE TO EXIT ]", "mono", 20, 1365, 0, 48, 48, false)

    while true do
        if touch.wait_ms(2500) then
            break
        end
    end
    os.execute("lipc-set-prop com.lab126.powerd flIntensity " .. prev_brightness .. " >/dev/null 2>&1")
end

local function run_clock_mode()
    local last_minute = ""
    local last_hash = ""
    local partial_count = 0

    while true do
        if is_pc_reachable() then
            tell_pc_mode("clock")
            local ok_pull, new_hash, new_partial, poll_ms = run_pc_pull_iteration(last_hash, partial_count)
            if ok_pull then
                last_hash = new_hash
                partial_count = new_partial
                last_minute = ""
                if touch.wait_ms(poll_ms) then return end
            end
        else
            local now_hm = os.date("%I:%M"):gsub("^0", "")
            local now_ampm = os.date("%p")
            if now_hm ~= last_minute then
                fbink_clear(last_minute == "")
                local bat = read_battery_pct()
                local ip = read_wifi_ip()
                fbink_print_ttf("TABLE CLOCK  |  " .. now_ampm .. "  |  STANDALONE", "mono", 22, 42, 0, 56, 56, true)
                fbink_print_ttf(now_hm, "bold", 210, 410, 0, 32, 32, false)
                fbink_print_ttf(os.date("%A, %B %d, %Y"), "italic", 40, 740, 0, 48, 48, false)
                fbink_print_ttf(
                    string.format("Battery %s   |   Wi-Fi %s   |   [ TAP SCREEN TO EXIT ]", bat ~= "" and bat or "--", ip ~= "" and ip or "Offline"),
                    "mono",
                    20,
                    1340,
                    0,
                    48,
                    48,
                    false
                )
                last_minute = now_hm
                last_hash = ""
            end
            if touch.wait_ms(4000) then return end
        end
    end
end

local function run_leaderboard_mode()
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
                    7
                )
                if status == 200 then
                    local ok, data = pcall(json.decode, body)
                    if ok and data and type(data.items) == "table" and #data.items > 0 then
                        fbink_clear(true)
                        fbink_print_ttf("GITHUB TOP E-INK REPOS (STANDALONE WI-FI)", "mono", 22, 36, 0, 52, 52, true)
                        local y_pos = 140
                        for idx, repo in ipairs(data.items) do
                            if idx > 6 then break end
                            local line_str = string.format("#%d  %s   (%s stars)", idx, tostring(repo.full_name or ""), tostring(repo.stargazers_count or 0))
                            local desc_str = tostring(repo.description or ""):sub(1, 62)
                            fbink_print_ttf(line_str, "bold", 28, y_pos, 0, 56, 56, idx == 1)
                            fbink_print_ttf(desc_str, "italic", 21, y_pos + 68, 0, 64, 64, false)
                            y_pos = y_pos + 175
                        end
                        fbink_print_ttf("[ TAP ANYWHERE ON SCREEN TO EXIT TO LIBRARY ]", "mono", 20, 1345, 0, 52, 52, false)
                        standalone_drawn_at = now_sec
                    else
                        render_waiting_or_setup_card(
                            "Leaderboard Offline",
                            "Could not parse GitHub feed and PC Studio is unreachable.",
                            "Connect Kindle to Wi-Fi or open PC Firewall port 8787."
                        )
                        standalone_drawn_at = now_sec
                    end
                else
                    render_waiting_or_setup_card(
                        "Leaderboard Standalone Wi-Fi",
                        "Unable to reach GitHub API or PC Studio (" .. SERVER_URL .. ").",
                        "Verify Kindle Wi-Fi is active or allow PC Firewall port 8787."
                    )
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
        -- Refresh standalone auth from disk in case user just dropped spotify_auth.json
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
                6
            )
            if st == 401 and auth.refresh_token and auth.refresh_token ~= "" then
                local fresh = refresh_spotify_token_standalone(auth)
                if fresh then
                    st, body = http_fetch(
                        "https://api.spotify.com/v1/me/player/currently-playing",
                        "GET",
                        { ["Authorization"] = "Bearer " .. fresh },
                        nil,
                        6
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
                            is_playing and "SPOTIFY STANDALONE WI-FI" or "SPOTIFY PAUSED"
                        )
                        last_rendered_key = render_key
                        setup_shown = false
                    end
                    if touch.wait_ms(is_playing and 1100 or 3500) then return end
                else
                    if not setup_shown then
                        render_waiting_or_setup_card(
                            "Spotify Connected (Idle)",
                            "Play any song on your phone or PC to display live lyrics.",
                            "Checking Spotify Wi-Fi playback every 4 seconds."
                        )
                        setup_shown = true
                    end
                    if touch.wait_ms(4000) then return end
                end
            elseif st == 204 then
                if not setup_shown then
                    render_waiting_or_setup_card(
                        "Nothing Playing on Spotify",
                        "Your standalone Spotify OAuth token works over Kindle Wi-Fi.",
                        "Press play on any device; lyrics appear automatically."
                    )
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
                    render_waiting_or_setup_card(
                        "Spotify Wi-Fi Auth Error (" .. tostring(st or "No Net") .. ")",
                        "Check Kindle Wi-Fi connection or re-export spotify_auth.json.",
                        "Tapping anywhere returns immediately to Library."
                    )
                    setup_shown = true
                end
                if touch.wait_ms(4000) then return end
            end
        else
            -- Try PC Bridge automatically first (0.8s probe - never stalls)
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
                        "Spotify Needs PC Bridge OR OAuth Token",
                        "1) Zero-Login PC Bridge: Run Allow_Firewall_Port_8787.bat as Admin on PC.",
                        "2) PC-Free Wi-Fi: Save Spotify Client ID in Studio + copy spotify_auth.json here (sp_dc alone returns 403)."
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
                    "PC Studio Not Reachable on Wi-Fi",
                    "Start Kindle Desk Hub on your PC and run Allow_Firewall_Port_8787.bat as Admin.",
                    "Retrying automatically every 3 seconds without locking your Kindle."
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

touch.init(0.45)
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
    fbink_print_ttf("Desk Hub exited: " .. tostring(err_msg), "mono", 22, 600, 0, 48, 48, false)
    socket.sleep(2)
end
