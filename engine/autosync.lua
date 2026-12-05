-- FlowFrame auto A/V sync watchdog (loaded by FlowFrame's player)
--  * every 2 s: checks A/V offset and the clock corrections mpv is applying;
--    if they stay out of range for 3 checks in a row, re-anchors the video to the audio
--  * whenever you pause: silently re-anchors while paused, so nothing is visible on resume

local CHECK_EVERY = 2.0      -- seconds between checks
local MAX_AVSYNC = 0.080     -- 80 ms: lip-sync errors start being noticeable around here
local MAX_CORRECTION = 0.03  -- display-resample normally corrects < 1 %; 3 % means it is fighting a drift
local STRIKES = 3            -- consecutive bad checks before acting
local COOLDOWN = 20          -- minimum seconds between two automatic resyncs

local opts = { enabled = true }
require("mp.options").read_options(opts, "flowframe_autosync")

local strikes, cooldown_until, pause_timer = 0, 0, nil

local function interpolating()
    for _, f in ipairs(mp.get_property_native("vf") or {}) do
        if f.label == "ff" and f.enabled ~= false then
            return true
        end
    end
    return false
end

-- an exact seek to the current position restarts the filter, which takes its timestamps from the source again
local function reanchor(reason, show)
    local pos = mp.get_property_number("time-pos")
    if not pos then
        return
    end
    cooldown_until = mp.get_time() + COOLDOWN
    mp.commandv("seek", tostring(pos), "absolute+exact")
    mp.msg.info("A/V re-anchored: " .. reason)
    if show then
        mp.osd_message("FlowFrame: audio/video re-synced (" .. reason .. ")", 2)
    end
end

mp.add_periodic_timer(CHECK_EVERY, function()
    if not opts.enabled or mp.get_property_native("pause") or mp.get_property_native("paused-for-cache")
        or mp.get_property_native("seeking") or not interpolating() then
        strikes = 0
        return
    end
    local av = mp.get_property_number("avsync")
    local ac = mp.get_property_number("audio-speed-correction") or 1
    local vc = mp.get_property_number("video-speed-correction") or 1
    local off = (av and math.abs(av) > MAX_AVSYNC) or math.abs(ac - 1) > MAX_CORRECTION
        or math.abs(vc - 1) > MAX_CORRECTION
    if not off then
        strikes = 0
        return
    end
    strikes = strikes + 1
    if strikes >= STRIKES and mp.get_time() >= cooldown_until then
        strikes = 0
        reanchor(string.format("%+.0f ms", (av or 0) * 1000), true)
    end
end)

mp.observe_property("pause", "bool", function(_, paused)
    if pause_timer then
        pause_timer:kill()
        pause_timer = nil
    end
    if paused then
        pause_timer = mp.add_timeout(1.0, function()
            if opts.enabled and mp.get_property_native("pause") and interpolating() then
                reanchor("pause", false)
            end
        end)
    end
end)

-- switching speakers/headphones (e.g. Bluetooth) changes audio latency: re-anchor once the new device is up
local function watch_audio(prop)
    local last = nil
    mp.observe_property(prop, "string", function(_, dev)
        if dev == nil then
            return
        end
        if last ~= nil and dev ~= last and opts.enabled and interpolating() then
            mp.add_timeout(1.0, function() reanchor("audio device changed", true) end)
        end
        last = dev
    end)
end
watch_audio("audio-device")
watch_audio("current-ao")

-- FlowFrame's "Auto re-sync" switch
mp.register_script_message("flowframe-autosync", function(v)
    opts.enabled = (v == "yes")
    strikes = 0
end)

-- "A/V re-sync now" from FlowFrame's window or the Ctrl+Y key
mp.register_script_message("flowframe-resync", function()
    reanchor("manual", true)
end)
