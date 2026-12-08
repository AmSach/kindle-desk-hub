-- Kindle Desk Hub - Direct Wireless Push Receiver (Port 8080)
-- Runs on Kindle PW3 using KOReader's bundled LuaJIT + LuaSocket + Tap-to-Exit.
-- Accepts POST /display (raw PNG bytes) and POST /brightness?level=N.

package.path = "/mnt/us/desk_hub/?.lua;common/?.lua;frontend/?.lua;ffi/?.lua;" .. package.path
package.cpath = "common/?.so;/usr/lib/lua/?.so;" .. package.cpath

require("setupkoenv")

local socket = require("socket")
local touch = require("desk_hub_touch")

local LISTEN_PORT = tonumber(os.getenv("DESK_HUB_PUSH_PORT") or "8080")
local FBINK_BIN = "/var/tmp/fbink"
local FRAME_PATH = "/var/tmp/pushed_frame.png"

local function send_http_response(client, status_line, content_type, body)
    local payload = table.concat({
        "HTTP/1.1 " .. status_line,
        "Content-Type: " .. content_type,
        "Content-Length: " .. tostring(#body),
        "Connection: close",
        "",
        body,
    }, "\r\n")
    client:send(payload)
end

local function read_exact_bytes(client, byte_count)
    local chunks = {}
    local remaining = byte_count
    while remaining > 0 do
        local chunk, err, partial = client:receive(math.min(16384, remaining))
        local data = chunk or partial
        if data and #data > 0 then
            chunks[#chunks + 1] = data
            remaining = remaining - #data
        end
        if err then
            break
        end
    end
    return table.concat(chunks)
end

local function handle_request(client)
    client:settimeout(5)
    local request_line, err = client:receive("*l")
    if not request_line or err then
        client:close()
        return
    end

    local method, raw_target = request_line:match("^(%S+)%s+(%S+)")
    local headers = {}
    while true do
        local header_line = client:receive("*l")
        if not header_line or header_line == "" then
            break
        end
        local key, value = header_line:match("^([^:]+):%s*(.*)$")
        if key then
            headers[key:lower()] = value
        end
    end

    local content_length = tonumber(headers["content-length"] or "0") or 0
    local body = ""
    if content_length > 0 then
        body = read_exact_bytes(client, content_length)
    end

    local path, query_string = (raw_target or "/"):match("^([^?]+)%??(.*)$")

    if method == "GET" and path == "/health" then
        send_http_response(client, "200 OK", "application/json", '{"status":"ok","port":' .. LISTEN_PORT .. '}')
    elseif method == "POST" and path == "/display" then
        if #body < 8 then
            send_http_response(client, "400 Bad Request", "text/plain", "Empty image payload")
        else
            local file_handle = io.open(FRAME_PATH, "wb")
            if file_handle then
                file_handle:write(body)
                file_handle:close()
                local use_full = (query_string or ""):match("full=1")
                if use_full then
                    os.execute(FBINK_BIN .. " -q -f -a -W GC16 -i " .. FRAME_PATH)
                else
                    os.execute(FBINK_BIN .. " -q -a -W AUTO -i " .. FRAME_PATH)
                end
                send_http_response(client, "200 OK", "application/json", '{"ok":true}')
            else
                send_http_response(client, "500 Internal Server Error", "text/plain", "Cannot write temp PNG")
            end
        end
    elseif method == "POST" and path == "/brightness" then
        local level_str = (query_string or ""):match("level=(%d+)")
        local level_num = tonumber(level_str or "")
        if not level_num then
            send_http_response(client, "400 Bad Request", "text/plain", "Missing level=0..24")
        else
            if level_num < 0 then level_num = 0 end
            if level_num > 24 then level_num = 24 end
            os.execute("lipc-set-prop com.lab126.powerd flIntensity " .. tostring(level_num))
            send_http_response(client, "200 OK", "application/json", '{"ok":true,"level":' .. level_num .. '}')
        end
    else
        send_http_response(client, "404 Not Found", "text/plain", "Unknown endpoint")
    end

    client:close()
end

touch.init(0.45)

local server = assert(socket.bind("0.0.0.0", LISTEN_PORT))
server:settimeout(0.08)

while true do
    local client = server:accept()
    if client then
        pcall(handle_request, client)
    end
    if touch.check_tap(20) then
        break
    end
end

server:close()
touch.close()
