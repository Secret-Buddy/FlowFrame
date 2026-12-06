-- FlowFrame stats overlay (loaded by FlowFrame's player). Tab shows/hides it.
-- Shows what matters for smooth motion: frame rates, dropped/late frames and audio/video sync.

local utils = require("mp.utils")
local opts = { enabled = false }
require("mp.options").read_options(opts, "flowframe_stats")

local ENGINE_FILE = utils.join_path(os.getenv("APPDATA") or "", "FlowFrame/live_engine.json")
local overlay = mp.create_osd_overlay("ass-events")
local shown = opts.enabled
local timer
local history = {}   -- {time, dropped} samples for "dropped in the last 10 s"
local engine, engine_read = nil, -10

-- ASS colours are BGR
local GREEN, YELLOW, RED, WHITE, DIM, ACC = "80DE4A", "24BFFB", "7185FB", "FFFFFF", "B4B4B4", "F65C8B"

local function c(col, text)
    return "{\\1c&H" .. col .. "&}" .. text .. "{\\1c&H" .. WHITE .. "&}"
end

local function num(p, d)
    local v = mp.get_property_number(p)
    if v == nil then return d end
    return v
end

local function interpolating()
    for _, f in ipairs(mp.get_property_native("vf") or {}) do
        if f.label == "ff" and f.enabled ~= false then return true end
    end
    return false
end

local function read_engine()
    if mp.get_time() - engine_read < 2 then return engine end
    engine_read = mp.get_time()
    local f = io.open(ENGINE_FILE, "r")
    if f then
        engine = utils.parse_json(f:read("*a") or "")
        f:close()
    end
    return engine
end

local function line(label, value)
    return c(DIM, label) .. "  " .. value .. "\\N"
end

-- rough text width for the backdrop panel (ASS can't measure): drop tags, count characters
local function plain_len(t)
    return #(t:gsub("{[^}]*}", ""):gsub("[\128-\191]", ""))
end

local function render()
    local w, h = mp.get_osd_size()
    if not w or w == 0 then return end
    local src = num("container-fps", 0)
    local out = num("estimated-vf-fps", 0)
    local disp = num("display-fps", 0)
    if disp == 0 then disp = num("estimated-display-fps", 0) end
    local on = interpolating()
    local now = mp.get_time()

    -- dropped frames: by the player (late frames thrown away) + by the decoder
    local dropped = num("frame-drop-count", 0) + num("decoder-frame-drop-count", 0)
    table.insert(history, { now, dropped })
    while #history > 1 and now - history[1][1] > 10 do table.remove(history, 1) end
    local recent = dropped - history[1][2]
    local late = num("vo-delayed-frame-count", 0)
    local mistimed = num("mistimed-frame-count", 0)

    local av = mp.get_property_number("avsync")
    local delay = num("audio-delay", 0) * 1000
    local vcorr = num("video-speed-correction", 0) * 100
    local acorr = num("audio-speed-correction", 0) * 100

    local fs = math.floor(h / 40)
    local s = "{\\b1}" .. c(ACC, "FlowFrame stats") .. "{\\b0}\\N"

    -- engine
    local e = read_engine()
    local eng = "—"
    if not on then
        eng = c(DIM, "interpolation OFF")
    elseif e and e.engine then
        eng = e.engine == "rife" and "RIFE AI (GPU)" or "MVTools (CPU)"
        if e.height and e.source_height and e.height < e.source_height then
            eng = eng .. " at " .. e.height .. "p"
        end
        if e.lighter then
            eng = eng .. c(DIM, " (lighter settings to keep up)")
        end
        local modes = { auto = "Auto", cpu = "CPU only", hybrid = "CPU + GPU", gpu = "GPU only" }
        eng = eng .. c(DIM, "  ·  " .. (modes[e.processing or "auto"] or "Auto"))
    end
    s = s .. line("Engine", eng)
    local hw = mp.get_property("hwdec-current") or "no"
    s = s .. line("Decoding", (hw == "no" or hw == "") and "CPU" or ("GPU " .. c(DIM, "(" .. hw .. ")")))
    local vw, vh = num("video-params/w", 0), num("video-params/h", 0)
    if vw > 0 then s = s .. line("Video", string.format("%d×%d", vw, vh)) end

    -- frame rates
    local fps = string.format("%.3f", src) .. "  →  "
    if on and out > 0 then
        local ratio = src > 0 and out / src or 0
        local col = (ratio > 1.05) and GREEN or YELLOW
        fps = fps .. c(col, string.format("%.2f fps", out)) .. c(DIM, string.format("  (x%.2f)", ratio))
    else
        fps = fps .. string.format("%.2f fps", out > 0 and out or src)
    end
    s = s .. line("Frames", fps)
    if disp > 0 then s = s .. line("Screen", string.format("%.2f Hz", disp)) end
    local dcol = recent > 5 and RED or (recent > 0 and YELLOW or GREEN)
    s = s .. line("Dropped", c(dcol, string.format("%d in last 10 s", recent)) .. c(DIM, string.format("  ·  %d total", dropped)))
    local lcol = (late + mistimed) > 0 and YELLOW or GREEN
    s = s .. line("Late / mistimed", c(lcol, string.format("%d / %d", late, mistimed)))

    -- audio / video
    if av then
        local ms = av * 1000
        local col = math.abs(ms) < 45 and GREEN or (math.abs(ms) < 80 and YELLOW or RED)
        s = s .. line("A-V sync", c(col, string.format("%+.0f ms", ms)) ..
            c(DIM, math.abs(ms) < 45 and "  in sync" or (ms > 0 and "  audio ahead" or "  video ahead")))
    else
        s = s .. line("A-V sync", c(DIM, "no audio"))
    end
    s = s .. line("Audio delay", string.format("%+.0f ms", delay) .. c(DIM, "  (your setting)"))
    if (mp.get_property("video-sync") or ""):find("resample") then
        s = s .. line("Speed correction", string.format("video %+.2f %%  ·  audio %+.2f %%", vcorr, acorr))
    end

    -- dark panel behind the text, so it reads on any picture
    local rows, widest = 0, 0
    for row in s:gmatch("(.-)\\N") do
        rows = rows + 1
        widest = math.max(widest, plain_len(row))
    end
    local m, pad = math.floor(fs * 0.9), math.floor(fs * 0.7)
    local bw = math.floor(widest * fs * 0.5 + 2 * pad)
    local bh = math.floor(rows * fs * 1.08 + 2 * pad)
    local box = string.format("{\\an7\\pos(%d,%d)\\bord0\\shad0\\1c&H101010&\\1a&H50&\\p1}m 0 0 l %d 0 l %d %d l 0 %d{\\p0}",
        m, m, bw, bw, bh, bh)
    local text = string.format("{\\an7\\pos(%d,%d)\\fs%d\\bord0\\shad0\\fnSegoe UI\\1c&H%s&}", m + pad, m + pad, fs, WHITE)
    overlay.res_x, overlay.res_y = w, h
    overlay.data = box .. "\n" .. text .. s
    overlay:update()
end

-- ---- on-video "Stats" button: appears when the mouse moves, top-right corner, click toggles the overlay ----
local button = mp.create_osd_overlay("ass-events")
local btn = { x0 = 0, y0 = 0, x1 = 0, y1 = 0, visible = false, hover = false, bound = false }
local hide_timer
local set_shown

local function draw_button()
    local w, h = mp.get_osd_size()
    if not btn.visible or not w or w == 0 then
        button:remove()
        return
    end
    local fs = math.floor(h / 38)
    local bw, bh = math.floor(fs * 5.4), math.floor(fs * 1.9)
    local m = math.floor(fs * 0.9)
    btn.x1, btn.y0 = math.floor(w - m), m
    btn.x0, btn.y1 = btn.x1 - bw, btn.y0 + bh
    local fill = shown and "F65C8B" or "202020"           -- accent when stats are on (BGR)
    local alpha = btn.hover and "00" or "30"
    local r = math.floor(bh / 2)
    -- a pill drawn with a rounded path, then the label centred on it
    local s = string.format("{\\an7\\pos(%d,%d)\\bord1\\3c&H606060&\\shad0\\1c&H%s&\\1a&H%s&\\p1}m 0 %d b 0 0 0 0 %d 0 l %d 0 b %d 0 %d 0 %d %d l %d %d b %d %d %d %d %d %d l %d %d b 0 %d 0 %d 0 %d{\\p0}",
        btn.x0, btn.y0, fill, alpha, r, r, bw - r, bw, bw, bw, r, bw, bh - r, bw, bh, bw, bh, bw - r, bh, r, bh, bh, bh, bh - r)
    s = s .. string.format("\n{\\an5\\pos(%d,%d)\\fs%d\\bord0\\shad0\\fnSegoe UI\\b1\\1c&HFFFFFF&}%s",
        math.floor((btn.x0 + btn.x1) / 2), math.floor((btn.y0 + btn.y1) / 2), fs, shown and "Stats  ✓" or "Stats")
    button.res_x, button.res_y = w, h
    button.data = s
    button:update()
end

local function click()
    set_shown(not shown)
end

local function update_hover(pos)
    local over = btn.visible and pos and pos.x >= btn.x0 and pos.x <= btn.x1 and pos.y >= btn.y0 and pos.y <= btn.y1
    if over and not btn.bound then
        -- only while the pointer is on the button, so every other click still reaches the player
        mp.add_forced_key_binding("MBTN_LEFT", "flowframe-stats-click", click)
        btn.bound = true
    elseif not over and btn.bound then
        mp.remove_key_binding("flowframe-stats-click")
        btn.bound = false
    end
    if over ~= btn.hover then
        btn.hover = over
        draw_button()
    end
end

mp.observe_property("mouse-pos", "native", function(_, pos)
    if not pos or pos.hover == false then
        btn.visible = false
        update_hover(nil)
        draw_button()
        return
    end
    btn.visible = true
    draw_button()
    update_hover(pos)
    if hide_timer then hide_timer:kill() end
    hide_timer = mp.add_timeout(3, function()
        if not btn.hover then
            btn.visible = false
            update_hover(nil)
            draw_button()
        end
    end)
end)
mp.observe_property("osd-dimensions", "native", function() draw_button() end)

set_shown = function(v)
    shown = v
    mp.set_property_native("user-data/flowframe-stats", shown)  -- the app reads this to label its own button
    if shown then
        render()
        if not timer then timer = mp.add_periodic_timer(0.5, render) end
        timer:resume()
    else
        if timer then timer:kill() end
        overlay:remove()
    end
    draw_button()
end

mp.add_forced_key_binding("TAB", "flowframe-stats-toggle", function() set_shown(not shown) end)
mp.register_script_message("flowframe-stats", function(v) set_shown(v == "yes") end)
mp.register_event("file-loaded", function()
    history = {}
    set_shown(shown)
end)
set_shown(shown)
