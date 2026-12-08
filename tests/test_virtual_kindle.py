"""Virtual Kindle Paperwhite 3 (PW3 5.16.2.1.1) hardware simulator & end-to-end test suite.

Executes the actual LuaJIT client scripts (desk_os.lua & desk_hub_touch.lua) inside
LuaJIT 2.1 (`lupa.luajit21`) wired to a full Python Pillow 1072x1448 / 1448x1072 virtual
framebuffer, virtual PW3 powerd backlight controller, virtual touch gesture queue, and
mocked Wi-Fi HTTP/HTTPS endpoints. Saves real framebuffer screenshots to scratch for inspection.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from lupa import luajit21
from PIL import Image, ImageDraw, ImageFont

PROJECT_ROOT = Path(__file__).resolve().parents[1]
KINDLE_CLIENT_DIR = PROJECT_ROOT / "kindle_client"


def _load_ttf(font_name: str, px_size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Resolve matching Georgia / CascadiaMono TTFs for accurate PW3 virtual pixel rendering."""
    font_map = {
        "georgia.ttf": "C:/Windows/Fonts/georgia.ttf",
        "georgiab.ttf": "C:/Windows/Fonts/georgiab.ttf",
        "georgiai.ttf": "C:/Windows/Fonts/georgiai.ttf",
        "CascadiaMono.ttf": "C:/Windows/Fonts/CascadiaMono.ttf",
        "NotoSerif-Regular.ttf": "C:/Windows/Fonts/georgia.ttf",
        "NotoSerif-Bold.ttf": "C:/Windows/Fonts/georgiab.ttf",
        "NotoSerif-Italic.ttf": "C:/Windows/Fonts/georgiai.ttf",
        "NotoSans-Bold.ttf": "C:/Windows/Fonts/DUBAI-BOLD.TTF",
        "DroidSansMono.ttf": "C:/Windows/Fonts/CascadiaMono.ttf",
        "cfont": "C:/Windows/Fonts/georgia.ttf",
        "tfont": "C:/Windows/Fonts/georgiab.ttf",
        "scfont": "C:/Windows/Fonts/CascadiaMono.ttf",
    }
    candidate = Path(font_map.get(font_name, "C:/Windows/Fonts/georgia.ttf"))
    if candidate.is_file():
        return ImageFont.truetype(str(candidate), size=max(10, int(px_size)))
    return ImageFont.load_default()


@dataclass
class VirtualPW3Hardware:
    """Mutable virtual PW3 hardware state (framebuffer, rotation, brightness, input queue)."""

    width: int = 1072
    height: int = 1448
    rotation: int = 0
    hw_nightmode: bool = False
    system_brightness: int = 0
    brightness_writes: list[int] = field(default_factory=list)
    files: dict[str, bytes] = field(default_factory=dict)
    captures: dict[str, bytes] = field(default_factory=dict)
    tap_queue: list[Callable[["VirtualPW3Hardware", dict[str, tuple[int, int, int, int]]], tuple[int, int] | str | None]] = field(
        default_factory=list
    )
    http_requests: list[tuple[str, str, str]] = field(default_factory=list)
    refresh_history: list[str] = field(default_factory=list)
    canvas: Image.Image = field(init=False)
    draw: ImageDraw.ImageDraw = field(init=False)

    def __post_init__(self) -> None:
        self.canvas = Image.new("L", (self.width, self.height), 255)
        self.draw = ImageDraw.Draw(self.canvas)

    def set_rotation(self, rot: int) -> None:
        self.rotation = int(rot)
        new_w, new_h = (1448, 1072) if self.rotation in (1, 3) else (1072, 1448)
        self.width, self.height = new_w, new_h
        self.canvas = Image.new("L", (new_w, new_h), 255)
        self.draw = ImageDraw.Draw(self.canvas)

    def set_hw_nightmode(self, enabled: bool) -> None:
        self.hw_nightmode = bool(enabled)

    def write_brightness(self, level: int) -> None:
        self.system_brightness = int(level)
        self.brightness_writes.append(int(level))

    def snapshot_png(self, label: str) -> bytes:
        import io

        img = self.canvas
        if self.hw_nightmode:
            from PIL import ImageOps

            img = ImageOps.invert(img)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        payload = buf.getvalue()
        self.captures[label] = payload
        return payload


def _build_virtual_kindle_runtime(hw: VirtualPW3Hardware, tmp_path: Path) -> luajit21.LuaRuntime:
    """Create a sandboxed LuaJIT 2.1 runtime executing Desk OS against VirtualPW3Hardware."""
    lua = luajit21.LuaRuntime(unpack_returned_tuples=True)
    vfs_dir = tmp_path / "vk_vfs"
    vfs_dir.mkdir(parents=True, exist_ok=True)
    hitboxes_ref: dict[str, tuple[int, int, int, int]] = {}
    font_objs: dict[int, ImageFont.FreeTypeFont | ImageFont.ImageFont] = {}
    next_font_id = [1]

    def py_bb_fill(val: int) -> None:
        hw.draw.rectangle([0, 0, hw.width, hw.height], fill=int(val))

    def py_bb_paint_rect(x: int, y: int, w: int, h: int, val: int) -> None:
        hw.draw.rectangle([int(x), int(y), int(x + w), int(y + h)], fill=int(val))

    def py_bb_paint_rounded(x: int, y: int, w: int, h: int, val: int, r: int) -> None:
        hw.draw.rounded_rectangle([int(x), int(y), int(x + w), int(y + h)], radius=int(r or 8), fill=int(val))

    def py_bb_paint_border(x: int, y: int, w: int, h: int, bw: int, val: int, r: int) -> None:
        hw.draw.rounded_rectangle(
            [int(x), int(y), int(x + w), int(y + h)],
            radius=int(r or 8),
            outline=int(val),
            width=max(1, int(bw)),
        )

    def py_get_face(font_name: str, size_pt: int) -> int:
        # Match KOReader Screen:scaleBySize(px) = ceil(px * min(W, H) / 600)
        scaled_px = max(12, int((int(size_pt) * min(hw.width, hw.height) + 599) // 600))
        fid = next_font_id[0]
        next_font_id[0] += 1
        font_objs[fid] = _load_ttf(str(font_name), scaled_px)
        return fid

    def py_measure_text(fid: int, text: str) -> tuple[int, int, int]:
        fobj = font_objs[int(fid)]
        box = hw.draw.textbbox((0, 0), str(text or ""), font=fobj)
        w = max(1, int(box[2] - box[0]))
        h = max(10, int(box[3] - box[1]))
        return w, h, 4

    def py_render_text(x: int, baseline: int, fid: int, text: str, color: int) -> None:
        fobj = font_objs[int(fid)]
        box = hw.draw.textbbox((0, 0), str(text or ""), font=fobj)
        text_h = max(10, int(box[3] - box[1]))
        top_y = int(baseline) - text_h - int(box[1])
        hw.draw.text((int(x), top_y), str(text or ""), font=fobj, fill=int(color))

    def py_truncate_text(text: str, fid: int, max_w: int) -> str:
        fobj = font_objs[int(fid)]
        s = str(text or "")
        while len(s) > 1 and (hw.draw.textbbox((0, 0), s, font=fobj)[2] - hw.draw.textbbox((0, 0), s, font=fobj)[0]) > max_w:
            s = s[:-4].rstrip() + "..."
        return s

    def py_http_fetch(url: str, method: str, body: str | None) -> tuple[int, str]:
        hw.http_requests.append((str(method or "GET"), str(url), str(body or "")))
        if url.endswith("/api/health"):
            return 200, '{"status":"ok"}'
        if url.endswith("/api/board/scroll"):
            if body:
                try:
                    parsed_scroll = json.loads(str(body))
                    hw.board_scroll_offset = int(parsed_scroll.get("offset", getattr(hw, "board_scroll_offset", 0)))  # type: ignore[attr-defined]
                except ValueError:
                    pass
            return 200, '{"ok":true}'
        if url.endswith("/api/mode") or url.endswith("/api/orientation") or "/api/pdfs/select" in url:
            return 200, '{"ok":true}'
        if url.endswith("/api/leaderboard"):
            from kindle_desk_hub.state_store import default_startup_todos
            return 200, json.dumps({
                "title": "BAIS Startup To-Do",
                "entries": default_startup_todos(),
                "scroll_offset": getattr(hw, "board_scroll_offset", 0),
            })
        if url.endswith("/api/kindle/meta.txt"):
            # Only act as PC image bridge when explicitly on pdf/png mode so standalone Spotify & Board also render & test!
            return (200, "pdf|hash123|1000|0\n") if getattr(hw, "serve_pc_pdf", False) else (404, "")
        if url.endswith("/api/spotify/kindle-auth"):
            return 200, json.dumps({"access_token": "vk-tok", "client_id": "vk-cid"})
        if url.endswith("/api/kindle/client/desk_os.lua"):
            return 200, (KINDLE_CLIENT_DIR / "desk_os.lua").read_text(encoding="utf-8")
        if url.endswith("/api/kindle/preview.png"):
            return 200, b"\x89PNG\r\n\x1a\n" + (b"\x00" * 120)
        if "open.spotify.com/api/server-time" in url:
            return 200, json.dumps({"serverTime": 1796766715})
        if "spot-secrets-go" in url:
            return 200, json.dumps({"61": [44, 55, 47, 42, 70, 40, 34, 114, 76, 74, 50, 111, 120, 97, 75, 76, 94, 102, 43, 69, 49, 120, 118, 80, 64, 78]})
        if "open.spotify.com/api/token" in url:
            return 200, json.dumps({
                "isAnonymous": False,
                "accessToken": "vk-spdc-bearer",
                "clientId": "vk-spdc-cid",
                "accessTokenExpirationTimestampMs": 9999999999000,
            })
        if "clienttoken.spotify.com" in url:
            return 200, json.dumps({"granted_token": {"token": "vk-client-tok"}})
        if "connect-state/v1/devices" in url:
            return 200, json.dumps({
                "player_state": {
                    "timestamp": 1796766715000,
                    "position_as_of_timestamp": 7000,
                    "duration": 180000,
                    "is_playing": True,
                    "is_paused": False,
                    "track": {"uri": "spotify:track:3xkHsmpQCBMytMJNiDf3Ii"},
                }
            })
        if "open.spotify.com/track/" in url:
            return 200, (
                '<meta property="og:title" content="Beautiful Things"/>'
                '<meta property="og:description" content="Benson Boone · Fireworks &amp; Rollerblades · Song · 2024"/>'
            )
        if "color-lyrics/v2/track" in url:
            return 200, json.dumps({
                "lyrics": {
                    "syncType": "LINE_SYNCED",
                    "lines": [
                        {"startTimeMs": "1000", "words": "For a while there, it was rough"},
                        {"startTimeMs": "6500", "words": "But lately, I've been doin' better"},
                        {"startTimeMs": "12000", "words": "Than the last four cold Decembers"},
                    ],
                }
            })
        if "api.spotify.com/v1/me/player/currently-playing" in url:
            return 200, json.dumps(
                {
                    "is_playing": True,
                    "progress_ms": 5000,
                    "item": {
                        "id": "vk-track-1",
                        "name": "Midnight Ink Test",
                        "duration_ms": 180000,
                        "artists": [{"name": "Paperwhite Quartet"}],
                        "album": {"name": "PW3 Desk Suite"},
                    },
                }
            )
        if "lrclib.net" in url:
            return 200, json.dumps(
                {
                    "syncedLyrics": "[00:00.00] Line one centered cleanly\n[00:04.00] Line two active highlight\n[00:08.00] Line three crisp e-ink\n[00:12.00] Line four zero invert\n[00:16.00] Line five instant touch"
                }
            )
        if "api.github.com" in url:
            return 200, json.dumps(
                {
                    "items": [
                        {"full_name": "AmSach/kindle-desk-hub", "stargazers_count": 420, "description": "PW3 Desk OS"},
                        {"full_name": "koreader/koreader", "stargazers_count": 19500, "description": "E-Ink reader"},
                    ]
                }
            )
        return 404, ""

    def py_next_tap_event(desk_os_table: object) -> object | None:
        # Record active hitboxes from DeskOS.hitboxes so taps can target real rendered buttons!
        hitboxes_ref.clear()
        hb_tbl = desk_os_table["hitboxes"]
        if hb_tbl is not None:
            for idx in range(1, len(hb_tbl) + 1):
                entry = hb_tbl[idx]
                hitboxes_ref[str(entry["id"])] = (int(entry["x1"]), int(entry["y1"]), int(entry["x2"]), int(entry["y2"]))

        if not hw.tap_queue:
            return _tap_button("exit")(hw, hitboxes_ref)
        action = hw.tap_queue.pop(0)
        res = action(hw, hitboxes_ref)
        if res is None:
            return None
        if isinstance(res, str):
            return res
        return res

    def py_capture_screen(label: str) -> None:
        hw.refresh_history.append(str(label))

    g = lua.globals()
    g.py_hw = hw
    g.py_bb_fill = py_bb_fill
    g.py_bb_paint_rect = py_bb_paint_rect
    g.py_bb_paint_rounded = py_bb_paint_rounded
    g.py_bb_paint_border = py_bb_paint_border
    g.py_get_face = py_get_face
    g.py_measure_text = py_measure_text
    g.py_render_text = py_render_text
    g.py_truncate_text = py_truncate_text
    g.py_http_fetch = py_http_fetch
    g.py_next_tap_event = py_next_tap_event
    g.py_capture_screen = py_capture_screen
    g.py_vfs_root = str(vfs_dir).replace("\\", "/")

    # Install clean preloaded virtual Kindle HAL inside LuaJIT 2.1
    lua.execute(
        """
        package.loaded["setupkoenv"] = true
        arg = { [0] = "virtual_kindle" }

        -- Redirect /mnt/us/desk_hub & /var/tmp writes to temp VFS directory cleanly
        local real_io_open = io.open
        local function map_vfs(p)
            local np = tostring(p or "")
            np = np:gsub("^/mnt/us/desk_hub/", py_vfs_root .. "/")
            np = np:gsub("^/var/tmp/", py_vfs_root .. "/")
            return np
        end
        io.open = function(p, m)
            return real_io_open(map_vfs(p), m)
        end
        io.popen = function(cmd, m)
            if tostring(cmd):find("gasgauge%-info") then
                return { read = function() return "88%" end, close = function() end }
            elseif tostring(cmd):find("lipc%-get%-prop.*flIntensity") then
                return { read = function() return tostring(py_hw.system_brightness) end, close = function() end }
            elseif tostring(cmd):find("ip %-4 addr") then
                return { read = function() return "10.10.33.144" end, close = function() end }
            end
            return { read = function() return "" end, close = function() end }
        end
        os.execute = function(cmd)
            local lvl = tostring(cmd or ""):match("flIntensity%s+(%d+)")
            if lvl then py_hw.write_brightness(tonumber(lvl)) end
            return 0
        end

        package.preload["luadefaults"] = function() return { open = function() return {} end } end
        package.preload["datastorage"] = function() return { getDataDir = function() return py_vfs_root end } end
        package.preload["luasettings"] = function() return { open = function() return {} end } end
        package.preload["gettext"] = function() return function(s) return s end end
        package.preload["ui/time"] = function()
            local M = {}
            M.now = function() return os.clock() end
            M.s = function(n) return tonumber(n) or 0 end
            return M
        end
        package.preload["ffi/blitbuffer"] = function()
            return {
                COLOR_WHITE = 255, COLOR_GRAY_E = 238, COLOR_GRAY_D = 221,
                COLOR_GRAY_6 = 102, COLOR_GRAY_3 = 51, COLOR_BLACK = 0,
                setUseCBB = function() end,
                enableCBB = function() return true end,
            }
        end
        package.preload["ui/geometry"] = function()
            local Geom = {}
            function Geom:new(o)
                o = o or {}
                setmetatable(o, self)
                self.__index = self
                return o
            end
            return Geom
        end
        package.preload["document/canvascontext"] = function()
            return { init = function() end }
        end
        package.preload["ui/widget/container/inputcontainer"] = function()
            local IC = {}
            function IC:extend(sub)
                sub = sub or {}
                setmetatable(sub, self)
                self.__index = self
                return sub
            end
            function IC:new(o)
                o = o or {}
                setmetatable(o, self)
                self.__index = self
                o._zones = {}
                if o.init then o:init() end
                return o
            end
            function IC:registerTouchZones(zones)
                self._zones = zones or {}
            end
            function IC:updateTouchZonesOnScreenResize(dim)
                self.dimen = dim
            end
            return IC
        end
        package.preload["device"] = function()
            local bb = {
                getWidth = function() return py_hw.width end,
                getHeight = function() return py_hw.height end,
                fill = function(_, c) py_bb_fill(c) end,
                paintRect = function(_, x, y, w, h, c) py_bb_paint_rect(x, y, w, h, c) end,
                paintRoundedRect = function(_, x, y, w, h, c, r) py_bb_paint_rounded(x, y, w, h, c, r) end,
                paintBorder = function(_, x, y, w, h, bw, c, r) py_bb_paint_border(x, y, w, h, bw, c, r) end,
                blitFrom = function() end,
            }
            return {
                screen = {
                    bb = bb,
                    getWidth = function() return py_hw.width end,
                    getHeight = function() return py_hw.height end,
                    getSize = function() return { x = 0, y = 0, w = py_hw.width, h = py_hw.height } end,
                    setHWNightmode = function(_, en) py_hw.set_hw_nightmode(en) end,
                    setRotationMode = function(_, r) py_hw.set_rotation(r) end,
                    refreshFull = function(_, x, y, w, h) py_capture_screen("full") end,
                    refreshUI = function(_, x, y, w, h) py_capture_screen("ui") end,
                },
                powerd = {
                    frontlightIntensity = function() return py_hw.system_brightness end,
                    setIntensity = function(_, lvl) py_hw.write_brightness(lvl) end,
                    getCapacity = function() return 88 end,
                },
                input = {
                    waitEvent = function() return nil end
                }
            }
        end
        package.preload["ui/uimanager"] = function()
            local Device = require("device")
            local UI = { _stack = {}, _dirty = {}, _tasks = {} }
            function UI:show(w, mode)
                table.insert(self._stack, w)
                self._dirty[w] = mode or "full"
            end
            function UI:close(w)
                for i = #self._stack, 1, -1 do
                    if self._stack[i] == w then
                        if w.onCloseWidget then w:onCloseWidget() end
                        table.remove(self._stack, i)
                    end
                end
            end
            function UI:setDirty(w, mode)
                if w then self._dirty[w] = mode or "ui" end
            end
            function UI:scheduleIn(sec, fn)
                table.insert(self._tasks, { sec = sec, fn = fn })
            end
            function UI:unschedule(fn)
                for i = #self._tasks, 1, -1 do
                    if self._tasks[i].fn == fn then table.remove(self._tasks, i) end
                end
            end
            function UI:_repaint()
                for _, w in ipairs(self._stack) do
                    local dmode = self._dirty[w]
                    if dmode then
                        self._dirty[w] = nil
                        w:paintTo(Device.screen.bb, 0, 0)
                        if dmode == "full" then
                            Device.screen:refreshFull(0, 0, py_hw.width, py_hw.height)
                        else
                            Device.screen:refreshUI(0, 0, py_hw.width, py_hw.height)
                        end
                    end
                end
            end
            function UI:run()
                while #self._stack > 0 do
                    self:_repaint()
                    local w = self._stack[#self._stack]
                    if not w then break end
                    local act, ay = py_next_tap_event(_G.__active_desk_os)
                    if act == "TICK" then
                        local task = self._tasks[1]
                        if task then
                            table.remove(self._tasks, 1)
                            task.fn()
                        end
                    elseif act == "SWIPE_DOWN" then
                        for _, z in ipairs(w._zones or {}) do
                            if z.ges == "swipe" then z.handler({ ges = "swipe", direction = "south" }) end
                        end
                    elseif act == "SWIPE_UP" then
                        for _, z in ipairs(w._zones or {}) do
                            if z.ges == "swipe" then z.handler({ ges = "swipe", direction = "north" }) end
                        end
                    elseif act == nil then
                        local task = self._tasks[1]
                        if task then
                            table.remove(self._tasks, 1)
                            task.fn()
                        end
                    else
                        for _, z in ipairs(w._zones or {}) do
                            if z.ges == "tap" then z.handler({ ges = "tap", pos = { x = act, y = ay } }) end
                        end
                    end
                end
                return 0
            end
            return UI
        end
        package.preload["ui/font"] = function()
            return { getFace = function(_, name, pt) return py_get_face(name, pt) end }
        end
        package.preload["ui/rendertext"] = function()
            return {
                sizeUtf8Text = function(_, x, mw, fid, txt)
                    local w, yt, yb = py_measure_text(fid, txt)
                    return { x = w, y_top = yt, y_bottom = yb }
                end,
                renderUtf8Text = function(_, bb, x, bl, fid, txt, k, b, c) py_render_text(x, bl, fid, txt, c) end,
                truncateTextByWidth = function(_, txt, fid, mw) return py_truncate_text(txt, fid, mw) end,
            }
        end
        package.preload["ui/renderimage"] = function()
            return {
                renderImageFile = function()
                    return {
                        getWidth = function() return 800 end,
                        getHeight = function() return 500 end,
                        free = function() end,
                    }
                end
            }
        end
        package.preload["socket"] = function()
            return {
                tcp = function()
                    return { settimeout = function() end, connect = function() return 1 end, close = function() end }
                end
            }
        end
        package.preload["socket.http"] = function()
            return {
                request = function(tbl)
                    local st, body = py_http_fetch(tbl.url, tbl.method or "GET", nil)
                    if tbl.sink then tbl.sink(body) end
                    return 1, st
                end
            }
        end
        package.preload["ssl.https"] = function()
            return {
                request = function(tbl)
                    local st, body = py_http_fetch(tbl.url, tbl.method or "GET", nil)
                    if tbl.sink then tbl.sink(body) end
                    return 1, st
                end
            }
        end
        package.preload["ltn12"] = function()
            return {
                sink = {
                    table = function(t)
                        return function(chunk)
                            if chunk then t[#t + 1] = chunk end
                            return 1
                        end
                    end
                },
                source = { string = function(s) return function() return s end end }
            }
        end
        package.preload["rapidjson"] = function()
            return {
                decode = function(s) return _G.__py_json_decode(s) end,
                encode = function(t) return _G.__py_json_encode(t) end,
            }
        end
        """
    )

    def _py_to_lua_table(val: object) -> object:
        if isinstance(val, list):
            return lua.table_from([_py_to_lua_table(item) for item in val])
        if isinstance(val, dict):
            return lua.table_from({k: _py_to_lua_table(v) for k, v in val.items()})
        return val

    def _lua_table_to_py(val: object) -> object:
        if hasattr(val, "keys"):
            keys = list(val.keys())
            if keys and all(isinstance(k, int) for k in keys) and sorted(keys) == list(range(1, len(keys) + 1)):
                return [_lua_table_to_py(val[k]) for k in sorted(keys)]
            return {str(k): _lua_table_to_py(val[k]) for k in keys}
        return val

    def _py_json_decode(raw: str) -> object:
        return _py_to_lua_table(json.loads(raw))

    def _py_json_encode(tbl: object) -> str:
        return json.dumps(_lua_table_to_py(tbl))

    g.__py_json_decode = _py_json_decode
    g.__py_json_encode = _py_json_encode
    return lua


def _tap_button(btn_id: str, capture_name: str | None = None):
    """Build a scripted virtual Kindle tap action hitting the center of btn_id."""

    def _action(hw: VirtualPW3Hardware, hitboxes: dict[str, tuple[int, int, int, int]]) -> tuple[int, int]:
        if capture_name:
            hw.snapshot_png(capture_name)
        assert btn_id in hitboxes, f"Button '{btn_id}' missing from rendered hitboxes: {list(hitboxes.keys())}"
        x1, y1, x2, y2 = hitboxes[btn_id]
        return ((x1 + x2) // 2, (y1 + y2) // 2)

    return _action


def test_virtual_kindle_desk_os_full_hardware_journey(tmp_path: Path) -> None:
    """Boot Desk OS inside Virtual PW3 LuaJIT and test every button, brightness, invert, rotate, and exit."""
    hw = VirtualPW3Hardware(system_brightness=0)
    lua = _build_virtual_kindle_runtime(hw, tmp_path)

    # Stage standalone Spotify auth inside virtual Kindle VFS so Spotify works offline from PC too
    auth_vfs = tmp_path / "vk_vfs" / "spotify_auth.json"
    auth_vfs.write_text(json.dumps({"access_token": "vk-tok", "client_id": "vk-cid"}), encoding="utf-8")

    # Seed DeskOS table into global namespace for Virtual Hardware tap coordinate introspection
    lua.execute(
        f"""
        local chunk, err = loadfile({json.dumps(str(KINDLE_CLIENT_DIR / "desk_os.lua"))})
        assert(chunk, err)
        _G.__active_desk_os = chunk()
        """
    )

    def fire_tick(h: VirtualPW3Hardware, hb: dict) -> str:
        return "TICK"

    def advance_clock_minute(h: VirtualPW3Hardware, hb: dict) -> str:
        # Simulate minute rollover by clearing cached minute key before scheduled tick runs
        lua.execute('_G.__active_desk_os.last_clock_min = "0000-00-00 00:00"')
        return "TICK"

    def enable_pdf_mode(h: VirtualPW3Hardware, hb: dict) -> str:
        h.serve_pc_pdf = True  # type: ignore[attr-defined]
        return "TICK"

    hw.tap_queue = [
        advance_clock_minute,
        _tap_button("rotate", "01_clock_portrait"),
        fire_tick,
        _tap_button("mode_spotify", "02_clock_landscape"),
        fire_tick,
        _tap_button("b_plus", "04_spotify_lyrics_landscape"),
        _tap_button("mode_lamp", "05_after_brightness_plus"),
        _tap_button("mode_clock", "06_lamp_white"),  # exits Lamp and restores brightness to 2!
        _tap_button("mode_leaderboard"),
        fire_tick,
        _tap_button("invert", "07_leaderboard_landscape"),
        _tap_button("mode_pdf"),
        enable_pdf_mode,
        _tap_button("invert", "08_night_inverted"),  # restore Day mode
        _tap_button("pdf_next"),
        _tap_button("sync"),
        _tap_button("exit", "09_final_before_exit"),
    ]

    want_koreader = lua.eval('_G.__active_desk_os:run("clock")')
    assert want_koreader is False
    # Verify Table Clock minute rollover triggered an extra UI refresh automatically!
    assert len(hw.refresh_history) >= 10, f"Expected UIManager refreshes including clock tick: {hw.refresh_history}"

    # 1. Verify startup preserved system brightness (0) without overwriting it!
    # Brightness writes only happened after user tapped b_plus (0->2), mode_lamp (24), and leaving lamp (restored to 2)!
    assert hw.brightness_writes == [2, 24, 2], f"Unexpected brightness writes: {hw.brightness_writes}"
    assert hw.system_brightness == 2

    # 2. Verify Day Paper white background is NOT inverted on startup
    from PIL import ImageOps
    import io

    with Image.open(io.BytesIO(hw.captures["01_clock_portrait"])) as img_portrait:
        assert img_portrait.size == (1072, 1448)
        assert img_portrait.getpixel((500, 140)) == 255, "Background must be white paper, not inverted!"

    with Image.open(io.BytesIO(hw.captures["02_clock_landscape"])) as img_land:
        assert img_land.size == (1448, 1072), "ROTATE button failed to switch Virtual Kindle to 1448x1072 landscape!"

    # 3. Verify Lamp cleared cleanly to white paper background (pixel at center = 255)
    with Image.open(io.BytesIO(hw.captures["06_lamp_white"])) as img_lamp:
        assert img_lamp.getpixel((700, 500)) == 255

    # 4. Verify Day->Night toggle genuinely inverted pixels when tapped
    with Image.open(io.BytesIO(hw.captures["08_night_inverted"])) as img_night:
        assert img_night.getpixel((700, 120)) == 0, "NIGHT toggle failed to invert framebuffer!"

    # 5. Verify PDF Next button and Wi-Fi Sync hit PC API endpoints
    posted_urls = [u for m, u, _ in hw.http_requests if m == "POST"]
    assert any("/api/pdfs/select" in u for u in posted_urls)
    assert any("/api/orientation" in u for u in posted_urls)
    fetched_urls = [u for m, u, _ in hw.http_requests if m == "GET"]
    assert any("/api/kindle/client/desk_os.lua" in u for u in fetched_urls)

    # Save virtual Kindle captures cleanly to scratch folder for visual inspection
    scratch_dir = Path("C:/Users/amans/.gemini/antigravity/brain/56a2b34e-2009-4d1f-904f-1f7439e88e73/scratch")
    if scratch_dir.is_dir():
        for name in ("01_clock_portrait", "02_clock_landscape", "04_spotify_lyrics_landscape", "07_leaderboard_landscape"):
            (scratch_dir / f"vk_{name}.png").write_bytes(hw.captures[name])


def test_virtual_kindle_touch_driver_zforce_and_btn_touch() -> None:
    """Verify desk_hub_touch.lua catches both BTN_TOUCH:0 lifts and PW3 EV_ABS touches without hang."""
    lua = luajit21.LuaRuntime()
    lua.execute(
        """
        package.preload["ffi"] = function()
            return {
                C = {
                    EV_KEY = 1, EV_ABS = 3, BTN_TOUCH = 330,
                    ABS_MT_TRACKING_ID = 57, ABS_PRESSURE = 24,
                    ABS_MT_POSITION_X = 53, ABS_MT_POSITION_Y = 54,
                    gettimeofday = nil,
                },
                sizeof = function() return 16 end,
                new = function() return {} end,
            }
        end
        package.preload["bit"] = function() return { bor = function(a, b) return a end, band = function(a, b) return 0 end } end
        package.preload["ffi/fbink_input_h"] = function() return true end
        package.preload["ffi/linux_input_h"] = function() return true end
        """
    )
    touch_code = (KINDLE_CLIENT_DIR / "desk_hub_touch.lua").read_text(encoding="utf-8")
    touch = lua.execute(touch_code)
    touch["ignore_until"] = 0

    # Test 1: Standard BTN_TOUCH release triggers immediate exit
    evt_btn = lua.eval("{ { type = 1, code = 330, value = 0 } }")
    assert touch.process_raw_events(evt_btn) is True

    # Test 2: Power key (code 116) triggers immediate exit
    evt_pwr = lua.eval("{ { type = 1, code = 116, value = 1 } }")
    assert touch.process_raw_events(evt_pwr) is True

    # Test 3: PW3 zForce touch sending only EV_ABS coordinates sets saw_touch_at for quiet-lift exit
    evt_abs = lua.eval("{ { type = 3, code = 53, value = 500 }, { type = 3, code = 54, value = 700 } }")
    res_abs = touch.process_raw_events(evt_abs)
    assert res_abs is False
    assert touch["saw_touch_at"] is not None


def test_virtual_kindle_standalone_sp_dc_totp_and_color_lyrics(tmp_path: Path) -> None:
    """Verify Desk OS runs Spotify Connect + official Color-Lyrics standalone with ONLY sp_dc (no PC, no OAuth)."""
    from urllib.parse import parse_qs, urlparse
    from kindle_desk_hub.spotify_lyrics import SPOTIFY_FALLBACK_TOTP_SECRET, generate_spotify_web_totp

    hw = VirtualPW3Hardware(system_brightness=8)
    lua = _build_virtual_kindle_runtime(hw, tmp_path)

    # Seed sp_dc ONLY (no access_token, no client_id, PC bridge disabled)
    auth_vfs = tmp_path / "vk_vfs" / "spotify_auth.json"
    auth_vfs.write_text(json.dumps({"sp_dc": "vk-spdc-cookie-211", "access_token": ""}), encoding="utf-8")

    lua.execute(
        f"""
        local chunk, err = loadfile({json.dumps(str(KINDLE_CLIENT_DIR / "desk_os.lua"))})
        assert(chunk, err)
        _G.__active_desk_os = chunk()
        """
    )

    hw.tap_queue = [
        lambda h, hb: "TICK",
        _tap_button("exit", "spdc_spotify_standalone"),
    ]
    lua.eval('_G.__active_desk_os:run("spotify")')

    # Verify LuaJIT HMAC-SHA1 TOTP computed the exact same 6-digit totpServer code as Python!
    token_reqs = [u for _, u, _ in hw.http_requests if "open.spotify.com/api/token" in u]
    assert token_reqs, f"Expected Spotify token exchange via sp_dc; saw: {hw.http_requests}"
    qs = parse_qs(urlparse(token_reqs[0]).query)
    expected_server_totp = generate_spotify_web_totp(SPOTIFY_FALLBACK_TOTP_SECRET, 1796766715)
    assert qs["totpServer"][0] == expected_server_totp, f"Lua TOTP {qs['totpServer'][0]} != Python {expected_server_totp}"
    assert qs["totpVer"][0] == "61"

    # Verify Connect State, track metadata, and Color-Lyrics all populated without touching OAuth v1 API
    requested_urls = [u for _, u, _ in hw.http_requests]
    assert any("connect-state/v1/devices" in u for u in requested_urls)
    assert any("color-lyrics/v2/track/3xkHsmpQCBMytMJNiDf3Ii" in u for u in requested_urls)
    assert not any("api.spotify.com/v1/me/player" in u for u in requested_urls)
    assert lua.eval("_G.__active_desk_os.spotify_track.title") == "Beautiful Things"
    assert lua.eval("_G.__active_desk_os.spotify_track.artist") == "Benson Boone"
    assert int(lua.eval("#_G.__active_desk_os.spotify_cues")) == 3
    assert float(lua.eval("_G.__active_desk_os:compute_refresh_interval()")) >= 4.0

    scratch_dir = Path("C:/Users/amans/.gemini/antigravity/brain/56a2b34e-2009-4d1f-904f-1f7439e88e73/scratch")
    if scratch_dir.is_dir():
        (scratch_dir / "vk_spdc_spotify_standalone.png").write_bytes(hw.captures["spdc_spotify_standalone"])


def test_virtual_kindle_todo_scroll_swipe_and_resume_responsiveness(tmp_path: Path) -> None:
    """Verify Startup To-Do tap/swipe scrolls without exiting Desk OS and onResume responds instantly."""
    hw = VirtualPW3Hardware(system_brightness=4)
    lua = _build_virtual_kindle_runtime(hw, tmp_path)
    lua.execute(
        f"""
        local chunk, err = loadfile({json.dumps(str(KINDLE_CLIENT_DIR / "desk_os.lua"))})
        assert(chunk, err)
        _G.__active_desk_os = chunk()
        """
    )

    def swipe_north(h: VirtualPW3Hardware, hb: dict) -> str:
        return "SWIPE_UP"

    def swipe_south(h: VirtualPW3Hardware, hb: dict) -> str:
        return "SWIPE_DOWN"

    def trigger_resume(h: VirtualPW3Hardware, hb: dict) -> str:
        lua.execute("_G.__active_desk_os.widget:onResume()")
        return "TICK"

    hw.tap_queue = [
        _tap_button("rotate", "todo_clock_portrait"),
        _tap_button("mode_leaderboard", "todo_clock_landscape"),
        lambda h, hb: "TICK",
        _tap_button("board_down", "todo_list_top"),
        swipe_north,
        _tap_button("board_up", "todo_list_scrolled"),
        swipe_south,
        _tap_button("board_down"),
        lambda h, hb: "TICK",
        trigger_resume,
        _tap_button("exit"),
    ]
    exited_to_books = lua.eval('_G.__active_desk_os:run("clock")')
    assert exited_to_books is False
    # Swipe north (+2 -> 4), tap board_up (-2 -> 2), swipe south (-2 -> 0), tap board_down (+2 -> 2) cleanly!
    assert int(lua.eval("_G.__active_desk_os.board_scroll_offset")) == 2
    assert any("/api/board/scroll" in u for _, u, _ in hw.http_requests)
    assert int(lua.eval("_G.__active_desk_os.net_resume_after")) >= int(lua.eval("os.time()"))

    scratch_dir = Path("C:/Users/amans/.gemini/antigravity/brain/56a2b34e-2009-4d1f-904f-1f7439e88e73/scratch")
    if scratch_dir.is_dir():
        (scratch_dir / "vk_todo_clock_landscape.png").write_bytes(hw.captures["todo_clock_landscape"])
        (scratch_dir / "vk_todo_list_scrolled.png").write_bytes(hw.captures["todo_list_scrolled"])


def test_virtual_kindle_editable_todo_txt_and_tap_toggle(tmp_path: Path) -> None:
    """Verify /mnt/us/desk_hub/todo.txt drives the Kindle checklist and row taps toggle [ ] / [x] in place."""
    hw = VirtualPW3Hardware(system_brightness=4)
    lua = _build_virtual_kindle_runtime(hw, tmp_path)

    todo_vfs = tmp_path / "vk_vfs" / "todo.txt"
    todo_vfs.write_text(
        "# Title: USB Tasks\r\n"
        "# Keep this comment line intact\r\n"
        "[ ] Fix USB flow | Today | Direct Notepad edit\r\n"
        "[x] Coffee | Done\r\n"
        "Buy fruit\r\n",
        encoding="utf-8",
    )

    lua.execute(
        f"""
        local chunk, err = loadfile({json.dumps(str(KINDLE_CLIENT_DIR / "desk_os.lua"))})
        assert(chunk, err)
        _G.__active_desk_os = chunk()
        """
    )

    hw.tap_queue = [
        _tap_button("todo_row_1", "custom_todo_initial"),
        _tap_button("todo_row_3", "custom_todo_after_taps"),
        _tap_button("exit"),
    ]
    exited_to_books = lua.eval('_G.__active_desk_os:run("leaderboard")')
    assert exited_to_books is False
    assert lua.eval("_G.__active_desk_os.leaderboard_title") == "USB Tasks"
    assert int(lua.eval("#_G.__active_desk_os.leaderboard_items")) == 3

    updated_raw = todo_vfs.read_text(encoding="utf-8")
    assert "# Keep this comment line intact" in updated_raw
    assert "[x] Fix USB flow | Today | Direct Notepad edit" in updated_raw
    assert "[x] Coffee | Done" in updated_raw
    assert "[x] Buy fruit" in updated_raw

    scratch_dir = Path("C:/Users/amans/.gemini/antigravity/brain/56a2b34e-2009-4d1f-904f-1f7439e88e73/scratch")
    if scratch_dir.is_dir():
        (scratch_dir / "vk_todo_custom_txt.png").write_bytes(hw.captures["custom_todo_after_taps"])


def test_virtual_kindle_sync_feedback_and_spotify_error_repaint(tmp_path: Path) -> None:
    """Verify SYNC shows visible status toast banner and pre-seeded sp_web_token + errors render cleanly."""
    hw = VirtualPW3Hardware(system_brightness=4)
    lua = _build_virtual_kindle_runtime(hw, tmp_path)

    auth_vfs = tmp_path / "vk_vfs" / "spotify_auth.json"
    auth_vfs.write_text(
        json.dumps(
            {
                "sp_dc": "vk-spdc-cookie-211",
                "sp_web_token": "preseeded-web-tok",
                "sp_client_token": "preseeded-cli-tok",
                "sp_web_exp": 9999999999,
            }
        ),
        encoding="utf-8",
    )

    lua.execute(
        f"""
        local chunk, err = loadfile({json.dumps(str(KINDLE_CLIENT_DIR / "desk_os.lua"))})
        assert(chunk, err)
        _G.__active_desk_os = chunk()
        """
    )

    hw.tap_queue = [
        lambda h, hb: "TICK",
        _tap_button("sync"),
        lambda h, hb: "TICK",
        _tap_button("exit", "after_wifi_sync"),
    ]
    lua.eval('_G.__active_desk_os:run("spotify")')

    # Verify pre-seeded token skipped extra server-time call and hit Connect State directly!
    urls = [u for _, u, _ in hw.http_requests]
    assert not any("open.spotify.com/api/server-time" in u for u in urls)
    assert any("connect-state/v1/devices" in u for u in urls)
    assert any("/api/kindle/client/desk_os.lua" in u for u in urls)
    assert "Synced" in str(lua.eval("_G.__active_desk_os.status_banner"))

    scratch_dir = Path("C:/Users/amans/.gemini/antigravity/brain/56a2b34e-2009-4d1f-904f-1f7439e88e73/scratch")
    if scratch_dir.is_dir():
        (scratch_dir / "vk_after_sync_toast.png").write_bytes(hw.captures["after_wifi_sync"])


def test_virtual_kindle_cue_sync_no_skipping_fast_lines(tmp_path: Path) -> None:
    """Verify server payload.timestamp drives progress and sub-4s cues wake cleanly without skipping lines."""
    hw = VirtualPW3Hardware(system_brightness=4)
    lua = _build_virtual_kindle_runtime(hw, tmp_path)
    (tmp_path / "vk_vfs" / "spotify_auth.json").write_text(
        json.dumps({"sp_dc": "vk-spdc-cookie-211", "sp_web_token": "tok", "sp_client_token": "ct", "sp_web_exp": 9999999999}),
        encoding="utf-8",
    )

    lua.execute(
        f"""
        local chunk, err = loadfile({json.dumps(str(KINDLE_CLIENT_DIR / "desk_os.lua"))})
        assert(chunk, err)
        _G.__active_desk_os = chunk()
        """
    )
    # Simulate Connect State where payload.timestamp (5000ms after player_state.timestamp) drives exact progress = 5200ms
    # and cues sit closely at 1000ms, 5000ms, 6800ms (1.8s away), 22000ms (long verse gap)
    lua.execute(
        """
        _G.__active_desk_os.state = { mode = "spotify", rotation = 0 }
        _G.__active_desk_os.spotify_track_id = "t1"
        _G.__active_desk_os.spotify_cues = {
            { start_ms = 1000, text = "Line 1" },
            { start_ms = 5000, text = "Line 2" },
            { start_ms = 6800, text = "Line 3 (1.8s later)" },
            { start_ms = 22000, text = "Line 4 (far later)" },
        }
        local t0 = os.time()
        _G.__active_desk_os.spotify_synced_epoch = t0
        _G.__active_desk_os.spotify_synced_pos_ms = 5200
        _G.__active_desk_os.last_spotify_net_poll_ts = t0
        _G.__active_desk_os.spotify_track = { duration_ms = 180000, is_playing = true, playback_speed = 1.0 }
        """
    )
    fast_wait = float(lua.eval("_G.__active_desk_os:compute_refresh_interval()"))
    assert 0.8 <= fast_wait <= 2.1, f"Expected ~1.4s wait before 6800ms cue (no 4s line skip!), got {fast_wait}"

    lua.execute("_G.__active_desk_os.spotify_synced_pos_ms = 7100")
    gap_wait = float(lua.eval("_G.__active_desk_os:compute_refresh_interval()"))
    assert 13.0 <= gap_wait <= 15.1, f"Expected full sleep across 15s cap before 22000ms cue, got {gap_wait}"
