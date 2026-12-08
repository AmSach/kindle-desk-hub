-- Kindle Desk Hub - Non-blocking Touchscreen & Power-Button Exit Detector
-- Uses KOReader's libfbink_input.so.1 + POSIX poll() via LuaJIT FFI.
-- Exits cleanly on finger tap release (BTN_TOUCH == 0) or Power/Home press.

local ffi = require("ffi")
local bit = require("bit")

require("ffi/fbink_input_h")
require("ffi/linux_input_h")

local C = ffi.C
local M = {}

M.fds = {}
M.owned_fds = {}
M.pollfds = nil
M.nfds = 0
M.ignore_until = 0
M.ev_size = ffi.sizeof("struct input_event")
M.ev_buf = ffi.new("struct input_event[32]")

local function now_epoch()
    local tv = ffi.new("struct timeval[1]")
    if C.gettimeofday ~= nil then
        C.gettimeofday(tv, nil)
        return tonumber(tv[0].tv_sec) + tonumber(tv[0].tv_usec) / 1000000.0
    end
    return os.time()
end

local function drain_fd(fd)
    while true do
        local n = tonumber(C.read(fd, M.ev_buf, M.ev_size * 32))
        if n <= 0 then
            break
        end
    end
end

function M.init(startup_grace_sec)
    M.close()
    M.fds = {}
    M.owned_fds = {}

    local ok_scan, FBInkInput = pcall(ffi.loadlib, "fbink_input", 1)
    if ok_scan and FBInkInput and FBInkInput.fbink_input_scan ~= nil then
        local dev_count = ffi.new("size_t[1]")
        local match_mask = bit.bor(
            C.INPUT_TOUCHSCREEN,
            C.INPUT_POWER_BUTTON,
            C.INPUT_HOME_BUTTON,
            C.INPUT_KINDLE_FRAME_TAP
        )
        local devices = FBInkInput.fbink_input_scan(match_mask, 0, C.NO_RECAP, dev_count)
        if devices ~= nil then
            local count = tonumber(dev_count[0])
            for i = 0, count - 1 do
                local dev = devices[i]
                if dev.matched and dev.fd >= 0 then
                    local fd = tonumber(dev.fd)
                    -- Ensure non-blocking read even if library opened blocking
                    local flags = C.fcntl(fd, C.F_GETFL, 0)
                    if flags >= 0 then
                        C.fcntl(fd, C.F_SETFL, bit.bor(flags, C.O_NONBLOCK))
                    end
                    table.insert(M.fds, fd)
                    table.insert(M.owned_fds, fd)
                end
            end
            C.free(devices)
        end
    end

    -- Fallback directly to standard Kindle PW3 event nodes if scan yielded nothing
    if #M.fds == 0 then
        local nonblock_flags = bit.bor(C.O_RDONLY, C.O_NONBLOCK)
        for _, path in ipairs({ "/dev/input/event0", "/dev/input/event1", "/dev/input/event2" }) do
            local fd = tonumber(C.open(path, nonblock_flags))
            if fd >= 0 then
                table.insert(M.fds, fd)
                table.insert(M.owned_fds, fd)
            end
        end
    end

    M.nfds = #M.fds
    if M.nfds > 0 then
        M.pollfds = ffi.new("struct pollfd[?]", M.nfds)
        for i = 1, M.nfds do
            M.pollfds[i - 1].fd = M.fds[i]
            M.pollfds[i - 1].events = C.POLLIN
            M.pollfds[i - 1].revents = 0
            drain_fd(M.fds[i])
        end
    end

    local grace = startup_grace_sec or 0.45
    M.ignore_until = os.clock() + grace
    -- Also wall-time sleep grace briefly and drain finger lift from Library launcher tap
    if M.nfds > 0 then
        C.usleep(350000)
        for i = 1, M.nfds do
            drain_fd(M.fds[i])
        end
    end
end

function M.check_tap(timeout_ms)
    if M.nfds == 0 or M.pollfds == nil then
        if timeout_ms and timeout_ms > 0 then
            C.usleep(timeout_ms * 1000)
        end
        return false
    end

    local wait_ms = timeout_ms or 0
    local ready = C.poll(M.pollfds, M.nfds, wait_ms)
    if ready <= 0 then
        return false
    end

    local tap_detected = false
    for i = 0, M.nfds - 1 do
        local revents = M.pollfds[i].revents
        if bit.band(revents, C.POLLIN) ~= 0 then
            local fd = M.pollfds[i].fd
            while true do
                local bytes_read = tonumber(C.read(fd, M.ev_buf, M.ev_size * 32))
                if bytes_read <= 0 then
                    break
                end
                local n_events = math.floor(bytes_read / M.ev_size)
                for j = 0, n_events - 1 do
                    local ev = M.ev_buf[j]
                    -- Finger lift on PW3 capacitive touch controller (BTN_TOUCH value 0)
                    if ev.type == C.EV_KEY and ev.code == C.BTN_TOUCH and ev.value == 0 then
                        tap_detected = true
                    elseif ev.type == C.EV_ABS and ev.code == C.ABS_MT_TRACKING_ID and ev.value == -1 then
                        tap_detected = true
                    -- Power button press (KEY_POWER = 116) or Home button (KEY_HOME = 102)
                    elseif ev.type == C.EV_KEY and (ev.code == 116 or ev.code == 102) and ev.value == 1 then
                        tap_detected = true
                    end
                end
            end
        end
    end

    return tap_detected
end

function M.wait_ms(total_ms)
    local slice_ms = 60
    local elapsed = 0
    while elapsed < total_ms do
        local step = math.min(slice_ms, total_ms - elapsed)
        if M.check_tap(step) then
            return true
        end
        elapsed = elapsed + step
    end
    return false
end

function M.close()
    for _, fd in ipairs(M.owned_fds) do
        pcall(C.close, fd)
    end
    M.owned_fds = {}
    M.fds = {}
    M.pollfds = nil
    M.nfds = 0
end

return M
