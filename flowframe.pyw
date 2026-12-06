"""FlowFrame - free real-time frame interpolation (MVTools / RIFE engine, mpv player).

Control centre with live playback stats, profiles, player settings, default-player setup,
tray icon, single-instance file hand-off and file conversion.
"""
import json
import queue
import math
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from tkinter import filedialog, messagebox

try:
    from PIL import Image, ImageDraw, ImageTk
except ImportError:  # pictures are optional (plain cards without them)
    Image = ImageDraw = ImageTk = None
try:
    import pystray
except ImportError:  # tray icon is optional
    pystray = None

FROZEN = getattr(sys, "frozen", False)  # running as FlowFrame.exe (installed) instead of the .pyw script
APP_DIR = os.path.dirname(sys.executable if FROZEN else os.path.abspath(__file__))
RUNTIME = os.path.join(APP_DIR, "runtime")
ENGINE = os.path.join(APP_DIR, "engine", "flowframe.vpy")
INPUT_CONF = os.path.join(APP_DIR, "engine", "input.conf")
AUTOSYNC = os.path.join(APP_DIR, "engine", "autosync.lua")
STATS_LUA = os.path.join(APP_DIR, "engine", "stats.lua")
MPV = os.path.join(RUNTIME, "mpv.exe")
VSDIR = os.path.join(RUNTIME, "Lib", "site-packages", "vapoursynth")
VSPIPE = os.path.join(VSDIR, "vspipe.exe")
FFMPEG = os.path.join(RUNTIME, "ffmpeg.exe")
CFG_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "FlowFrame")
CFG_PATH = os.path.join(CFG_DIR, "settings.json")
PIPE = r"\\.\pipe\flowframe-mpv"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
ICON_PATH = os.path.join(APP_DIR, "flowframe.ico")
SINGLE_PORT = 47813  # localhost port used so a second launch hands its file to the running app
VIDEO_EXTS = (".mkv", ".mp4", ".avi", ".mov", ".webm", ".m4v", ".ts", ".m2ts", ".mts", ".wmv", ".flv",
              ".mpg", ".mpeg", ".vob", ".3gp", ".ogv", ".m3u", ".m3u8")
PROGID = "FlowFrame.Video"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"

try:  # crisp text on scaled (125%/150%) Windows displays
    import ctypes
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
except (AttributeError, OSError):
    pass

DEFAULTS = {
    "enabled": True, "engine": "mvtools", "target": "x2", "custom_fps": 60.0, "max_source_fps": 31.0,
    "pel": 2, "blksize": 16, "overlap": 8, "search": 3, "searchparam": 2, "refine": True,
    "truemotion": True, "mode": "flow", "masking": "average", "scene_change": "normal",
    "downscale": 0, "threads": 0, "rife_model": "rife-v4.6_ensembleFalse", "rife_gpu": 0, "rife_gpu_threads": 2,
    "profile": "Balanced", "auto_4k": True, "audio_delay": 0, "video_sync": "display-resample", "tray": True,
    # player
    "fullscreen": False, "ontop": False, "resume": True, "hwdec": "auto-copy", "processing": "auto", "stats": False, "alang": "", "slang": "",
    "sub_on": True, "autostart": False, "autosync": True,
    # convert
    "conv_format": "mkv", "conv_quality": 17,
    "theme": "Aurora",
    # appearance
    "accent": "", "corners": "round", "ui_scale": 1.0,
}

PROFILES = {
    "Fast": dict(pel=1, blksize=32, search=4, searchparam=2, refine=False, mode="block_mask",
                 masking="weak", downscale=720),
    "Balanced": dict(pel=2, blksize=16, search=3, searchparam=2, refine=True, mode="flow",
                     masking="average", downscale=0),
    "Quality": dict(pel=2, blksize=16, search=3, searchparam=4, refine=True, mode="flow",
                    masking="strong", downscale=0),
    "Maximum": dict(pel=4, blksize=8, search=3, searchparam=4, refine=True, mode="flow",
                    masking="strong", downscale=0),
}
PROFILE_INFO = {  # icon, one-liner
    "Fast": ("\uE945", "Light on CPU · weak PCs"),
    "Balanced": ("\uE9E9", "Smooth motion · default"),
    "Quality": ("\uE734", "Fewer artifacts"),
    "Maximum": ("\uE7C1", "Best vectors · 1080p x2"),
}
PROFILE_KEYS = set().union(*PROFILES.values())

ON_OFF = [(False, "Off"), (True, "On")]
# page -> [(card title, [(key, label, hint, kind)])]
PAGES = {
    "Interpolation": [
        ("Frame rate", [
            ("target", "Target frame rate", "x2 turns 24 fps into 48 fps; 60 fps = 2.5x for movies",
             [("x2", "x2"), ("x2.5", "x2.5"), ("x3", "x3"), ("x4", "x4"), ("60", "60 fps"), ("120", "120 fps"),
              ("144", "144 fps"), ("screen", "Screen refresh"), ("custom", "Custom")]),
            ("custom_fps", "Custom frame rate", "Used when target is Custom", "entry"),
            ("max_source_fps", "Skip videos faster than", "Videos above this fps are already smooth", "entry"),
        ]),
        ("Motion vectors", [
            ("pel", "Precision", "Finer = smoother edges, more CPU", [(1, "1 px"), (2, "½ px"), (4, "¼ px")]),
            ("blksize", "Grid", "Smaller blocks follow small objects", [(32, "Large"), (16, "Average"), (8, "Small")]),
            ("search", "Search", "How hard to look for motion",
             [(4, "Hexagon"), (2, "Log"), (3, "Exhaustive"), (5, "UMH")]),
            ("searchparam", "Search radius", "Bigger finds fast motion",
             [(1, "Small"), (2, "Average"), (4, "Large"), (8, "Huge")]),
            ("refine", "Decrease grid step", "Second, finer pass over the vectors", ON_OFF),
            ("truemotion", "True motion", "Keeps vectors coherent", ON_OFF),
        ]),
        ("Rendering", [
            ("mode", "Interpolation", "Flow is the most fluid",
             [("flow", "Flow"), ("block_mask", "Blocks · masked"), ("block_blend", "Blocks · blend"),
              ("block_static", "Blocks · static")]),
            ("masking", "Artifacts masking", "Stronger hides warping, slightly less smooth",
             [(k, k.capitalize()) for k in ("off", "weakest", "weak", "average", "strong", "strongest")]),
            ("scene_change", "Scene change sensitivity", "Avoids morphing across cuts",
             [("low", "Low"), ("normal", "Normal"), ("high", "High")]),
        ]),
    ],
    "Performance": [
        ("CPU / GPU", [
            ("processing", "Processing on", "Which chip decodes the video and makes the new frames",
             [("auto", "Auto"), ("cpu", "CPU only"), ("hybrid", "CPU + GPU"), ("gpu", "GPU only")]),
        ]),
        ("Processing", [
            ("downscale", "Decrease frame size", "Process at lower resolution for speed",
             [(0, "Off"), (1440, "1440p (2K)"), (1080, "1080p"), (720, "720p"), (576, "576p")]),
            ("auto_4k", "Keep playback smooth", "When the CPU can't keep up (4K, Maximum), lower the size or settings a little",
             [(True, "Auto"), (False, "Use profile as-is")]),
            ("threads", "Processing threads", "Auto uses every core",
             [(0, "Auto"), (4, "4"), (8, "8"), (12, "12"), (16, "16")]),
        ]),
    ],
    "Player": [
        ("Playback", [
            ("fullscreen", "Start in fullscreen", "Videos open fullscreen", ON_OFF),
            ("ontop", "Always on top", "Player stays above other windows", ON_OFF),
            ("resume", "Resume where I stopped", "Remembers the position of each video", ON_OFF),
            ("stats", "Stats on video", "Frame rate, dropped frames and audio/video delay over the video. "
                      "The Stats button on the video and on Home also switch it", ON_OFF),
        ]),
        ("Languages & subtitles", [
            ("alang", "Preferred audio language", "e.g. hin,eng  (blank = file default)", "text"),
            ("sub_on", "Subtitles", "Show subtitles when available", ON_OFF),
            ("slang", "Preferred subtitle language", "e.g. eng,hin", "text"),
        ]),
        ("App", [
            ("autostart", "Start with Windows", "Runs quietly in the tray", ON_OFF),
            ("tray", "Close button", "Where the window goes when closed",
             [(True, "Minimize to tray"), (False, "Exit")]),
        ]),
    ],
    "Audio & Sync": [
        ("Sync", [
            ("video_sync", "Sync mode", "Smooth adapts audio speed by <1% for judder-free motion",
             [("display-resample", "Smooth"), ("audio", "Classic")]),
            ("autosync", "Auto re-sync", "Checks every 2 s and fixes drift automatically", ON_OFF),
            ("audio_delay", "Audio delay", "Shift audio if your speakers/headphones lag (ms)", "slider"),
        ]),
    ],
    "Convert": [
        ("Output", [
            ("engine", "Engine", "Used when CPU / GPU is Auto (Performance page); GPU only always uses RIFE",
             [("mvtools", "MVTools (fast)"), ("rife", "RIFE AI (best)")]),
            ("rife_model", "RIFE model", "Newer = better, slower",
             [("rife-v4.6_ensembleFalse", "4.6 fast"), ("rife-v4.18_ensembleFalse", "4.18"),
              ("rife-v4.22_lite_ensembleFalse", "4.22 lite"), ("rife-v4.26_ensembleFalse", "4.26 best")]),
            ("conv_format", "Format", "MKV keeps every audio track type", [("mkv", "MKV"), ("mp4", "MP4")]),
            ("conv_quality", "Quality", "Lower CRF = bigger, sharper file",
             [(20, "Normal"), (17, "High"), (14, "Very high")]),
        ]),
    ],
}
ENGINE_KEYS = PROFILE_KEYS | {"enabled", "target", "custom_fps", "max_source_fps", "truemotion", "scene_change",
                              "auto_4k", "threads", "overlap", "processing", "rife_model"}
PROCESSING_HELP = {
    "auto": "GPU decodes. Playback uses RIFE AI on the GPU when it can do the full picture in real time, "
            "otherwise MVTools on the CPU. Convert uses the engine picked on the Convert page.",
    "cpu": "The CPU decodes and interpolates (MVTools). For PCs with a weak or busy GPU.",
    "hybrid": "The GPU decodes, the CPU interpolates (MVTools). Light and smooth on most PCs.",
    "gpu": "The GPU decodes and interpolates with RIFE AI. Playback uses the biggest picture your GPU "
           "keeps real-time (full size on a strong GPU); Convert always uses full size.",
}
GPU_PATH = os.path.join(CFG_DIR, "gpu.json")
GPU_BENCH = os.path.join(APP_DIR, "engine", "gpubench.vpy")
BENCH_W, BENCH_H = 960, 540


def load_gpu():
    try:
        with open(GPU_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def run_gpu_test(model, status=lambda text: None):
    """Time RIFE x2 on every Vulkan GPU, keep the fastest GPU and thread count, and store output pixels/second
    for this model in gpu.json (the engine sizes GPU playback from it). Returns the saved data or None."""
    def one(gpu, threads, frames=48):
        try:
            r = subprocess.run([VSPIPE, "-p", "-a", f"gpu={gpu}", "-a", f"threads={threads}", "-a", f"model={model}",
                                "-a", f"width={BENCH_W}", "-a", f"height={BENCH_H}", "-a", f"frames={frames}",
                                GPU_BENCH, "."], env=engine_env(), capture_output=True, creationflags=NO_WINDOW,
                               timeout=180)
        except (OSError, subprocess.TimeoutExpired):
            return None, {}
        err = r.stderr.decode("utf-8", "replace")
        names = {int(i): n.strip() for i, n in re.findall(r"^\[(\d+) (.+?)\]\s+queueC", err, re.M)}
        m = re.search(r"Output \d+ frames in ([\d.]+) seconds \(([\d.]+) fps\)", err)
        if not m:
            return None, names
        fps, secs = float(m.group(2)), float(m.group(1))
        if secs < 1.5 and frames < 400:  # a fast GPU: time a longer run so start-up cost doesn't count
            return one(gpu, threads, frames * 6)
        return fps, names

    status("Testing GPU 1…")
    fps, names = one(0, 2)
    if fps is None:
        return None
    results = {0: fps}
    for gid in sorted(i for i in names if i):
        status(f"Testing GPU {gid + 1} of {len(names)}…")
        f, _ = one(gid, 2)
        if f:
            results[gid] = f
    best = max(results, key=results.get)
    threads, top = 2, results[best]
    for t in (3, 4):
        status(f"Tuning {names.get(best, 'GPU')}…")
        f, _ = one(best, t)
        if f and f > top * 1.05:
            threads, top = t, f
    data = load_gpu() or {}
    name = re.sub(r"\((R|TM)\)", "", names.get(best, "GPU")).replace("  ", " ").strip()
    if data.get("name") != name:
        data["pps"] = {}
    data.update(name=name, gpu_id=best, threads=threads, gpus=[names.get(i, f"GPU {i}") for i in sorted(names)])
    data.setdefault("pps", {})[model] = top * BENCH_W * BENCH_H
    os.makedirs(CFG_DIR, exist_ok=True)
    with open(GPU_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    return data


def gpu_summary(cfg, data):
    """One line about what the GPU can do in real time with the current RIFE model."""
    if not data:
        return "GPU not tested yet"
    pps = (data.get("pps") or {}).get(cfg.get("rife_model"))
    if not pps:
        return f"{data.get('name', 'GPU')} · this RIFE model not tested yet"
    out_fps = 48.0  # a 24 fps film doubled
    h = int(math.sqrt(pps / (out_fps * 1.25) * 9 / 16))
    if h >= 2160:
        size = "4K"
    elif h >= 1080:
        size = f"{h // 10 * 10}p (full HD and above)"
    else:
        size = f"about {h // 10 * 10}p"
    return f"{data.get('name', 'GPU')} · RIFE AI real-time up to {size} at 48 fps"
NAV = [("Home", "\uE80F"), ("Interpolation", "\uE714"), ("Performance", "\uE9D9"), ("Player", "\uE768"),
       ("Audio & Sync", "\uE767"), ("Convert", "\uE8AB"), ("Appearance", "\uE790")]
PAGE_SUB = {
    "Home": "Your smooth-motion control centre",
    "Interpolation": "How new in-between frames are made",
    "Performance": "Keep playback real-time on any video",
    "Player": "Default player, playback and languages",
    "Audio & Sync": "Lip-sync stays locked automatically",
    "Convert": "Save a smooth high-fps copy of a video",
    "Appearance": "Themes, colours and size",
}

# colour themes
THEMES = {
    "Aurora": dict(BG="#0e0f1d", NAVBG="#14152a", CARD="#1b1c36", CHIP="#2a2b4e", LINE="#292a4a", TXT="#f2f0ff",
                   DIM="#a6a4c8", FAINT="#6c6a92", ACC="#8b5cf6", ACC2="#ec4899", ACC_FG="#ffffff",
                   NAVSEL="#262750", NAVHOV="#1c1d3a", SWCARD="#1f2045", OFF="#45466e",
                   OK="#34d399", WARN="#fbbf24", BAD="#fb7185"),
    "Teal": dict(BG="#101217", NAVBG="#161920", CARD="#1d2129", CHIP="#2a2f3a", LINE="#2a2f3a", TXT="#eef0f5",
                 DIM="#9aa1b2", FAINT="#646b7d", ACC="#19c2a9", ACC2="#7c6cf2", ACC_FG="#04201c",
                 NAVSEL="#232835", NAVHOV="#1c2029", SWCARD="#1d2230", OFF="#4a5060",
                 OK="#3ddc84", WARN="#f5b942", BAD="#ff6b6b"),
    "Sunset": dict(BG="#140e0e", NAVBG="#1b1413", CARD="#241a19", CHIP="#3a2926", LINE="#352523", TXT="#fff2ec",
                   DIM="#c9a69c", FAINT="#86665d", ACC="#ff7a45", ACC2="#ff3d77", ACC_FG="#ffffff",
                   NAVSEL="#33231f", NAVHOV="#241a18", SWCARD="#2a1d1b", OFF="#5a4440",
                   OK="#4ade80", WARN="#fcd34d", BAD="#f87171"),
    "Ocean": dict(BG="#0a111f", NAVBG="#0e182b", CARD="#132038", CHIP="#1f3253", LINE="#1d2e4c", TXT="#eef5ff",
                  DIM="#94a9c9", FAINT="#5d7192", ACC="#3b82f6", ACC2="#06b6d4", ACC_FG="#ffffff",
                  NAVSEL="#1a2b4a", NAVHOV="#13213a", SWCARD="#16264a", OFF="#3b4d6e",
                  OK="#34d399", WARN="#fbbf24", BAD="#f87171"),
    "Light": dict(BG="#f2f3f8", NAVBG="#ffffff", CARD="#ffffff", CHIP="#e9ebf2", LINE="#e4e7ef", TXT="#151821",
                  DIM="#5c6374", FAINT="#8c93a4", ACC="#6d4aff", ACC2="#00b3a4", ACC_FG="#ffffff",
                  NAVSEL="#efebff", NAVHOV="#f4f5f9", SWCARD="#f1eeff", OFF="#c5c9d6",
                  OK="#16a34a", WARN="#d97706", BAD="#dc2626"),
}
# Glass themes: Windows 11 blurs the desktop behind the window (Acrylic) or tints it with the wallpaper (Mica).
# Pure black pixels show the glass; every other colour is ADDED on top of it, so these palettes are dark on
# purpose (#12102a on glass looks like a frosted violet card). EDGE draws the thin light rim of glass cards.
THEMES.update({
    # These three were Windows 11 Acrylic/Mica glass themes. The system backdrop made the options unreadable on
    # some PCs (it depends on the GPU driver, battery saver and transparency settings), so they are now solid
    # palettes in the colours the glass used to show.
    "Glass Aurora": dict(BG="#26223a", NAVBG="#201c31", CARD="#352f52", CHIP="#463f6c", LINE="#433c66", TXT="#ffffff",
                         DIM="#ded8f5", FAINT="#aaa2cc", ACC="#a77bff", ACC2="#f0589a", ACC_FG="#ffffff",
                         NAVSEL="#463e70", NAVHOV="#2c2744", SWCARD="#342d58", OFF="#5c5586",
                         OK="#34d399", WARN="#fbbf24", BAD="#fb7185", EDGE="#544b82"),
    "Glass Ocean": dict(BG="#1c2836", NAVBG="#18222e", CARD="#2a3c52", CHIP="#38506e", LINE="#364c6a", TXT="#ffffff",
                        DIM="#d6e7f8", FAINT="#9fb5cd", ACC="#4aa3ff", ACC2="#22c8de", ACC_FG="#ffffff",
                        NAVSEL="#375173", NAVHOV="#223042", SWCARD="#2a405e", OFF="#4e6788",
                        OK="#34d399", WARN="#fbbf24", BAD="#f87171", EDGE="#46618a"),
    "Mica": dict(BG="#1e1e25", NAVBG="#19191f", CARD="#2a2a33", CHIP="#3a3a46", LINE="#35353f", TXT="#ffffff",
                 DIM="#cfcfda", FAINT="#9a9aab", ACC="#2dd4bf", ACC2="#818cf8", ACC_FG="#04201c",
                 NAVSEL="#383843", NAVHOV="#24242b", SWCARD="#2c2c36", OFF="#4d4d5c",
                 OK="#34d399", WARN="#fbbf24", BAD="#fb7185", EDGE="#3c3c48"),
    "Midnight": dict(BG="#000000", NAVBG="#07070a", CARD="#0f0f14", CHIP="#1c1c24", LINE="#1c1c24", TXT="#f5f5f7",
                     DIM="#a1a1aa", FAINT="#63636e", ACC="#f59e0b", ACC2="#ef4444", ACC_FG="#1a1000",
                     NAVSEL="#17171e", NAVHOV="#101015", SWCARD="#121218", OFF="#3f3f46",
                     OK="#22c55e", WARN="#facc15", BAD="#f87171", EDGE="#1f1f27"),
    # iOS-style dark: solid (no Acrylic, which froze the app on some PCs), true-black base with graphite
    # grouped cards, system blue, green switches, extra-round corners and a light top sheen on cards
    "iOS Dark": dict(BG="#000000", NAVBG="#0b0b0d", CARD="#1c1c1e", CHIP="#2c2c2e", LINE="#2c2c2e",
                     TXT="#ffffff", DIM="#c7c7cc", FAINT="#8e8e93", ACC="#0a84ff", ACC2="#bf5af2",
                     ACC_FG="#ffffff", NAVSEL="#2c2c2e", NAVHOV="#161618", SWCARD="#1c1c1e", OFF="#3a3a3c",
                     OK="#30d158", WARN="#ff9f0a", BAD="#ff453a", EDGE="#3a3a3c",
                     SWON="#30d158", ROUND=1.35, SHEEN="#48484a"),
})
THEME_ORDER = ["Aurora", "iOS Dark", "Glass Aurora", "Glass Ocean", "Mica", "Teal", "Sunset", "Ocean", "Midnight", "Light"]
# accent presets: (name, colour)
ACCENTS = [("Violet", "#8b5cf6"), ("Pink", "#ec4899"), ("Red", "#ef4444"), ("Orange", "#f97316"),
           ("Gold", "#f59e0b"), ("Lime", "#84cc16"), ("Green", "#22c55e"), ("Teal", "#14b8a6"),
           ("Cyan", "#06b6d4"), ("Blue", "#3b82f6"), ("Indigo", "#6366f1")]
CORNERS = {"round": 1.0, "soft": 0.5, "square": 0.15}

BG = NAVBG = CARD = CHIP = LINE = TXT = DIM = FAINT = ACC = ACC2 = ACC_FG = NAVSEL = NAVHOV = SWCARD = OFF = ""
OK = WARN = BAD = EDGE = SWON = SHEEN = ""
GLASS = None
CORNER = 1.0


def _rgb(c):
    return [int(c[i:i + 2], 16) for i in (1, 3, 5)]


def _hue_shift(c, deg):
    import colorsys
    r, g, b = (x / 255 for x in _rgb(c))
    h, l, s = colorsys.rgb_to_hls(r, g, b)
    r, g, b = colorsys.hls_to_rgb((h + deg / 360) % 1, l, s)
    return "#%02x%02x%02x" % (int(r * 255), int(g * 255), int(b * 255))


def apply_theme(name, accent="", corners="round"):
    """Set the module colour globals from a theme, an optional custom accent and the corner style."""
    t = dict(GLASS=None, EDGE="", SWON="", SHEEN="", ROUND=1.0)
    t.update(THEMES.get(name, THEMES["Aurora"]))
    if accent:
        acc = accent
        if t["GLASS"]:  # glass adds the backdrop's light, so a darker accent ends up the chosen colour
            acc = mix(acc, "#000000", 0.30)
        r, g, b = _rgb(acc)
        t.update(ACC=acc, ACC2=_hue_shift(acc, 42), SWON="",
                 ACC_FG="#ffffff" if t["GLASS"] or 0.299 * r + 0.587 * g + 0.114 * b < 170 else "#111111")
    if t["GLASS"] and not GLASS_OK:  # Windows 10 / old Windows 11: no backdrop, use a solid dark window
        t.update(GLASS=None, BG=mix(t["CARD"], "#000000", 0.45), NAVBG=mix(t["CARD"], "#000000", 0.25))
    t["CORNER"] = CORNERS.get(corners, 1.0) * t.pop("ROUND")
    globals().update(t)


try:  # system backdrops (Mica / Acrylic) need Windows 11 22H2 (build 22621)
    GLASS_OK = sys.getwindowsversion().build >= 22621
except AttributeError:
    GLASS_OK = False


def on_glass(c):
    """Colour to draw so it LOOKS like c on the current glass (glass adds the backdrop's light)."""
    back = {"acrylic": (0x4b, 0x4b, 0x5a), "mica": (0x20, 0x20, 0x27)}.get(GLASS)
    if not back or not c or not c.startswith("#"):
        return c
    return "#%02x%02x%02x" % tuple(max(0, a - b) for a, b in zip(_rgb(c), back))


RENAMED_THEMES = {"iOS Glass": "iOS Dark"}  # removed themes -> their replacement


def apply_cfg_theme(cfg):
    if cfg.get("theme") in RENAMED_THEMES:
        cfg["theme"] = RENAMED_THEMES[cfg["theme"]]
    apply_theme(cfg.get("theme", "Aurora"), cfg.get("accent", ""), cfg.get("corners", "round"))
UI, UIB, ICON = "Segoe UI Variable Text", "Segoe UI Variable Display", "Segoe Fluent Icons"
K = 1.0  # display scale, set by App


def px(n):
    return int(round(n * K))


def load_cfg():
    cfg = dict(DEFAULTS)
    try:
        with open(CFG_PATH, encoding="utf-8") as f:
            cfg.update(json.load(f))
    except (OSError, ValueError):
        pass
    return cfg


def engine_env():
    env = dict(os.environ)
    env["VSSCRIPT_PATH"] = os.path.join(VSDIR, "vsscript.dll")
    env["PATH"] = VSDIR + os.pathsep + RUNTIME + os.pathsep + env.get("PATH", "")
    return env


def vf_string():
    return f'@ff:vapoursynth="{ENGINE}":buffered-frames=6:concurrent-frames=auto'


def source_info(path):
    """What Convert needs to know about a file: bit depth, colour tags, audio channels/language, subtitles."""
    info = {"deep": False, "color": {}, "channels": 2, "audio_lang": "", "subs": False}
    try:
        r = subprocess.run([FFMPEG, "-hide_banner", "-i", path], capture_output=True, creationflags=NO_WINDOW,
                           timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return info
    text = r.stderr.decode("utf-8", "replace")
    video = re.search(r"Stream #\d+:\d+.*?: Video: [^,]+(?:\([^)]*\))?[^,]*, (\w+)(?:\(([^)]*)\))?", text)
    if video:
        pix, extra = video.group(1), [x.strip() for x in (video.group(2) or "").split(",")]
        tags = [x for x in extra if x and x not in ("progressive", "tv", "pc") and not x.startswith(("top", "bottom"))]
        hdr = any(t in text for t in ("smpte2084", "arib-std-b67"))
        info["deep"] = bool(re.search(r"p1[0246]", pix)) or hdr
        if "tv" in extra or "pc" in extra:
            info["color"]["color_range"] = "tv" if "tv" in extra else "pc"
        if tags:
            parts = tags[0].split("/")
            if len(parts) == 1:
                parts = parts * 3  # "bt709" means all three are bt709
            if len(parts) == 3 and all(re.fullmatch(r"[\w-]+", p) for p in parts):
                space, prim, trc = parts
                space = "bt2020nc" if space == "bt2020" else space
                info["color"].update(colorspace=space, color_primaries=prim, color_trc=trc)
    audio = re.search(r"Stream #\d+:\d+(?:\[\w+\])?(?:\((\w+)\))?: Audio: [^\n]*?, \d+ Hz, ([^,]+)", text)
    if audio:
        info["audio_lang"] = audio.group(1) if audio.group(1) not in (None, "und") else ""
        layout = audio.group(2).strip()
        named = {"mono": 1, "stereo": 2, "2.1": 3, "quad": 4, "5.0": 5, "5.1": 6, "6.1": 7, "7.1": 8}
        m = re.match(r"(\d+) channels", layout)
        info["channels"] = int(m.group(1)) if m else named.get(layout.split("(")[0], 2)
    info["subs"] = bool(re.search(r"Stream #\d+:\d+.*: Subtitle:", text))
    return info


def mpv_query(*cmd, timeout=1.5):
    """Send one IPC command to the running player, return its data (or None)."""
    box = []

    def run():
        try:
            with open(PIPE, "r+b", buffering=0) as p:
                p.write((json.dumps({"command": list(cmd), "request_id": 7}) + "\n").encode())
                while True:
                    line = p.readline()
                    if not line:
                        return
                    d = json.loads(line)
                    if d.get("request_id") == 7:
                        box.append(d.get("data") if d.get("error") == "success" else None)
                        return
        except (OSError, ValueError):
            return

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(timeout)
    return box[0] if box else None


# ---------------- Windows integration ----------------
def make_icon_image():
    if pystray is None:
        return None
    s = 256
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    for i in range(s):  # diagonal teal -> violet gradient disc
        t = i / s
        col = tuple(int(a + (b - a) * t) for a, b in ((0x19, 0x7c), (0xc2, 0x6c), (0xa9, 0xf2)))
        d.line([(i, 0), (0, i)], fill=col + (255,), width=2)
        d.line([(s - 1, i), (i, s - 1)], fill=tuple(int(a + (b - a) * min(1, t + .5)) for a, b in
                                                     ((0x19, 0x7c), (0xc2, 0x6c), (0xa9, 0xf2))) + (255,), width=2)
    mask = Image.new("L", (s, s), 0)
    ImageDraw.Draw(mask).rounded_rectangle((8, 8, s - 8, s - 8), radius=64, fill=255)
    out = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    out.paste(img, (0, 0), mask)
    d = ImageDraw.Draw(out)
    for x, a in ((64, 120), (104, 180), (144, 255)):
        d.polygon([(x, 72), (x + 56, 128), (x, 184)], fill=(255, 255, 255, a))
    return out


def make_icon_file():
    if os.path.exists(ICON_PATH) or pystray is None:
        return
    make_icon_image().save(ICON_PATH, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (256, 256)])


def _pythonw():
    return os.path.join(os.path.dirname(sys.executable), "pythonw.exe")


def launch_command(*args):
    """Command line that starts FlowFrame (the installed exe, or pythonw + this script)."""
    base = f'"{sys.executable}"' if FROZEN else f'"{_pythonw()}" "{os.path.abspath(__file__)}"'
    return " ".join([base, *args])


def register_file_types():
    """Register FlowFrame as a video player for the current user (HKCU only, fully reversible)."""
    import winreg
    make_icon_file()
    cmd = launch_command('"%1"')
    C = winreg.HKEY_CURRENT_USER

    def setv(path, name, value):
        with winreg.CreateKey(C, path) as k:
            winreg.SetValueEx(k, name, 0, winreg.REG_SZ, value)

    base = rf"Software\Classes\{PROGID}"
    setv(base, "", "Video (FlowFrame)")
    setv(base + r"\DefaultIcon", "", ICON_PATH)
    setv(base + r"\shell\open\command", "", cmd)
    cap = r"Software\FlowFrame\Capabilities"
    setv(cap, "ApplicationName", "FlowFrame")
    setv(cap, "ApplicationDescription", "Smooth video player with frame interpolation")
    setv(cap, "ApplicationIcon", ICON_PATH)
    for ext in VIDEO_EXTS:
        setv(rf"Software\Classes\{ext}\OpenWithProgids", PROGID, "")
        setv(cap + r"\FileAssociations", ext, PROGID)
    setv(r"Software\RegisteredApplications", "FlowFrame", cap)
    ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)  # refresh Explorer associations


def unregister_file_types():
    import winreg
    C = winreg.HKEY_CURRENT_USER

    def delete_tree(path):
        try:
            with winreg.OpenKey(C, path, 0, winreg.KEY_ALL_ACCESS) as k:
                while True:
                    try:
                        delete_tree(path + "\\" + winreg.EnumKey(k, 0))
                    except OSError:
                        break
            winreg.DeleteKey(C, path)
        except OSError:
            pass

    for ext in VIDEO_EXTS:
        try:
            with winreg.OpenKey(C, rf"Software\Classes\{ext}\OpenWithProgids", 0, winreg.KEY_SET_VALUE) as k:
                winreg.DeleteValue(k, PROGID)
        except OSError:
            pass
    try:
        with winreg.OpenKey(C, r"Software\RegisteredApplications", 0, winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, "FlowFrame")
    except OSError:
        pass
    delete_tree(rf"Software\Classes\{PROGID}")
    delete_tree(r"Software\FlowFrame")
    ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)


def default_handler(ext):
    """Friendly name of the app Windows currently uses for a file type."""
    import winreg
    base = rf"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\{ext}"
    prog = ""
    for sub, name in ((r"\UserChoiceLatest\ProgId", "ProgId"), (r"\UserChoice", "ProgId")):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, base + sub) as k:
                prog = winreg.QueryValueEx(k, name)[0]
                break
        except OSError:
            continue
    p = prog.lower()
    if "flowframe" in p:
        # a choice can outlive the app it names (e.g. an old FlowFrame copy that was removed): then Windows
        # quietly opens some other player, so only count it when that handler still has an open command
        try:
            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, prog + r"\shell\open\command") as k:
                cmd = winreg.QueryValueEx(k, "")[0]
            exe = re.match(r'\s*"([^"]+)"|\s*(\S+)', cmd)
            exe = exe and (exe.group(1) or exe.group(2))
            if exe and os.path.exists(os.path.expandvars(exe)):
                return "FlowFrame", True
        except OSError:
            pass
        return "Old FlowFrame (removed) - pick again", False
    if not prog:
        return "Not set", False
    if "vlc" in p:
        return "VLC", False
    if p.startswith("appx") or "wmp" in p or "zune" in p:
        return "Windows Media Player", False
    return prog.split("\\")[-1].split(".")[0], False


def open_default_apps_page():
    os.startfile("ms-settings:defaultapps?registeredAppUser=FlowFrame")


def set_autostart(on):
    import winreg
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
        if on:
            winreg.SetValueEx(k, "FlowFrame", 0, winreg.REG_SZ,
                              launch_command("--tray"))
        else:
            try:
                winreg.DeleteValue(k, "FlowFrame")
            except OSError:
                pass


def hand_to_running_app(path):
    """If FlowFrame is already running, give it the file and return True."""
    try:
        with socket.create_connection(("127.0.0.1", SINGLE_PORT), timeout=1.5) as c:
            c.sendall((path or "").encode("utf-8") + b"\n")
        return True
    except OSError:
        return False


# ---------------- continue watching ----------------
HIST_PATH = os.path.join(CFG_DIR, "history.json")
THUMB_DIR = os.path.join(CFG_DIR, "thumbs")


def load_hist():
    try:
        with open(HIST_PATH, encoding="utf-8") as f:
            h = json.load(f)
        return [e for e in h if isinstance(e, dict) and e.get("path")]
    except (OSError, ValueError):
        return []


def save_hist(h):
    try:
        os.makedirs(CFG_DIR, exist_ok=True)
        with open(HIST_PATH, "w", encoding="utf-8") as f:
            json.dump(h[:12], f, indent=1)
    except OSError:
        pass


def remember(h, path, title, pos, dur):
    """Move a video to the front of the list; finished or barely-started videos leave it."""
    old = next((e for e in h if e["path"] == path), None)
    h[:] = [e for e in h if e["path"] != path]
    if pos >= 15 and not (dur and pos > dur - 30):
        title = best_title(title, (old or {}).get("title"), name_in_url(path)) or "Stremio video"
        h.insert(0, dict(path=path, title=title, pos=pos, dur=dur or 0, at=time.time()))


VIDEO_EXT = r"\.(mkv|mp4|avi|mov|webm|m4v|ts|m2ts|wmv|flv|mpg|mpeg)$"
# words that start the release part of a file name: the title is what comes before them
RELEASE_TAG = (r"\b(2160p|1080p|720p|576p|480p|360p|4k|uhd|imax|web[ .-]?dl|webrip|web|blu[ .-]?ray|bdrip|brrip|remux|"
               r"hdr10\+?|hdr|dv|dovi|sdr|10[ .-]?bit|x26[45]|h[ .]?26[45]|hevc|avc|hindi|english|dual[ .-]?audio|"
               r"multi|org|ddp?\d?|aac|dts|atmos|esubs?|msubs?|proper|repack|extended|unrated|remastered|hdrip|hdtv|"
               r"amzn|nf|dsnp|hmax|cam|hdcam|complete|season)\b")
JUNK_TITLE = re.compile(r"downloaded from|visit|support|encoded by|www\.|\.(com|to|tv|net|org|in|me)\b|t\.me|telegram|"
                        r"^[0-9a-f_-]{12,}$|^(index|playlist|master|video|stream|download|file|slate|chapter \d+)$", re.I)


def _tidy(t):
    """Trim spaces, separators and brackets left open at either end: 'The Office (US) (' -> 'The Office (US)'."""
    pairs = {"(": ")", "[": "]", "{": "}"}
    t = re.sub(r"\s+", " ", t.replace("_", " ")).strip(" -.~|:")
    while t:
        if t[-1] in pairs or t[0] in pairs.values():
            t = t[:-1] if t[-1] in pairs else t[1:]
        elif t[-1] in pairs.values() and t.count(t[-1]) > t.count({v: k for k, v in pairs.items()}[t[-1]]):
            t = t[:-1]
        elif t[0] in pairs and t.count(t[0]) > t.count(pairs[t[0]]):
            t = t[1:]
        else:
            break
        t = t.strip(" -.~|:")
    return t


def parse_title(t):
    """Name of the movie, or 'Show S02 E05' for an episode, from a file name or title. None if it has none."""
    t = re.sub(VIDEO_EXT, "", (t or "").strip(), flags=re.I)
    t = re.sub(r"^\s*(\[[^\]]*\]|\([^)]*\.(com|to|tv|net|org|in)[^)]*\)|(www\.)?[\w-]+\.(com|to|tv|net|org|in)\s*-)\s*", "", t, flags=re.I)
    t = re.sub(r"^@\S+\s*", "", t)
    if " " not in t.strip() or t.count(".") > 2:  # dots between words, but keep "5.1" etc.
        t = re.sub(r"(\b\d)\.(\d\b)", r"\1<dot>\2", t).replace(".", " ").replace("<dot>", ".")
    t = _tidy(t)
    if not t or JUNK_TITLE.search(t) and not re.search(r"\bS\d{1,2}\s*E\d{1,3}\b|(19|20)\d{2}", t, re.I):
        return None
    ep = (re.search(r"\bS(\d{1,2})[\s.-]*E[Pp]?(\d{1,3})\b", t, re.I) or re.search(r"\b(\d{1,2})x(\d{2,3})\b", t)
          or re.search(r"\bSeason\s*(\d{1,2})\W*Episode\s*(\d{1,3})\b", t, re.I))
    if ep:
        show = re.sub(r"[\s(\[]*\b(19|20)\d{2}\b[)\]]?\s*$", "", t[:ep.start()])  # "Show (2008) S01E01" -> "Show"
        show = _tidy(re.split(RELEASE_TAG, show, flags=re.I)[0])
        if show:
            return f"{show} S{int(ep.group(1)):02d} E{int(ep.group(2)):02d}"
        return None
    tag = re.search(RELEASE_TAG, t, re.I)
    head = t[:tag.start()] if tag else t
    years = [m for m in re.finditer(r"[\s(\[]((?:19|20)\d{2})\b", head) if m.start() > 0]
    name = _tidy(head[:years[-1].start()] if years else head)
    return name if name and not JUNK_TITLE.search(name) else None


def pretty_title(t):
    """Title shown in Continue watching: 'Interstellar', or 'Breaking Bad S02 E05'."""
    return parse_title(t) or _tidy(re.sub(VIDEO_EXT, "", t or "", flags=re.I)) or "Video"


def name_in_url(path):
    """A file name carried by the link itself: ?response-content-disposition=...filename="..." or the last path part."""
    if not re.match(r"^https?://", path or ""):
        return os.path.basename(path or "")
    from urllib.parse import urlsplit, parse_qs, unquote
    u = urlsplit(path)
    for k, v in parse_qs(u.query).items():
        if "disposition" in k.lower():
            m = re.search(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)", v[0], re.I)
            if m:
                return unquote(m.group(1))
    last = unquote(u.path.rstrip("/").rsplit("/", 1)[-1])
    return last if re.search(VIDEO_EXT, last, re.I) else ""


def name_from_server(url):
    """Ask the server for the file name (Content-Disposition), reading only one byte. '' if it has none."""
    import urllib.request
    from urllib.parse import unquote, urlsplit
    try:
        req = urllib.request.Request(url, headers={"Range": "bytes=0-0", "User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=8) as r:
            cd = r.headers.get("Content-Disposition") or ""
            final = r.url
        m = re.search(r"filename\*=(?:UTF-8|utf-8)''([^;]+)", cd) or re.search(r"filename=\"?([^\";]+)", cd)
        if m:
            return unquote(m.group(1)).strip()
        last = unquote(urlsplit(final).path.rsplit("/", 1)[-1])
        return last if re.search(VIDEO_EXT, last, re.I) else ""
    except Exception:
        return ""


def best_title(*candidates):
    """First candidate that names a movie or an episode, cleaned; None if none of them does."""
    for c in candidates:
        t = parse_title(c) if c else None
        if t:
            return t
    return None


def source_kind(path):
    if re.match(r"^https?://", path or ""):
        return "STREMIO" if re.match(r"^https?://[^/]*:(11470|12470)/", path) else "STREAM"
    return "ON THIS PC"


def screen_hz():
    try:
        hdc = ctypes.windll.user32.GetDC(0)
        hz = ctypes.windll.gdi32.GetDeviceCaps(hdc, 116)  # VREFRESH
        ctypes.windll.user32.ReleaseDC(0, hdc)
        return hz if 24 <= hz <= 500 else 60
    except (AttributeError, OSError):
        return 60


class _DwmTiming(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("cbSize", ctypes.c_uint32), ("rateRefresh", ctypes.c_uint32 * 2), ("qpcRefreshPeriod", ctypes.c_uint64),
                ("rateCompose", ctypes.c_uint32 * 2), ("qpcVBlank", ctypes.c_uint64), ("_rest", ctypes.c_uint8 * 256)]


_QPC_FREQ = None


def vblank_timing():
    """(last vblank, refresh period) in time.perf_counter() seconds from the compositor, or None."""
    global _QPC_FREQ
    try:
        if _QPC_FREQ is None:
            f = ctypes.c_int64()
            ctypes.windll.kernel32.QueryPerformanceFrequency(ctypes.byref(f))
            _QPC_FREQ = f.value
        ti = _DwmTiming()
        ti.cbSize = ctypes.sizeof(_DwmTiming)  # 292
        if ctypes.windll.dwmapi.DwmGetCompositionTimingInfo(None, ctypes.byref(ti)) != 0:
            return None
        period = ti.qpcRefreshPeriod / _QPC_FREQ
        if not ti.qpcVBlank or not 1 / 500 <= period <= 1 / 23:
            return None
        return ti.qpcVBlank / _QPC_FREQ, period
    except (AttributeError, OSError):
        return None


TRAIL_N, TRAIL_STEP = 8, 0.004  # hero motion streak: 8 dots, 4 ms apart


def thumbnail(path, pos):
    """A JPEG frame of a local video near where it was left (cached), or None."""
    if not os.path.isfile(path) or not os.path.exists(FFMPEG):
        return None
    import hashlib
    os.makedirs(THUMB_DIR, exist_ok=True)
    out = os.path.join(THUMB_DIR, hashlib.md5(f"{path}|{int(pos // 60)}".encode("utf-8")).hexdigest() + ".jpg")
    if not os.path.exists(out):
        subprocess.run([FFMPEG, "-v", "error", "-y", "-ss", str(max(0, pos - 2)), "-i", path, "-frames:v", "1",
                        "-vf", "scale=480:-2", out], creationflags=NO_WINDOW, timeout=20)
    return out if os.path.exists(out) else None


def pil_rounded(img, radius, outer):
    """img (RGB) with antialiased rounded corners over a plain `outer` colour."""
    ss = 3
    w, h = img.size
    mask = Image.new("L", (w * ss, h * ss), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w * ss - 1, h * ss - 1), radius * ss, fill=255)
    mask = mask.resize((w, h), Image.LANCZOS)
    base = Image.new("RGB", (w, h), outer)
    base.paste(img, (0, 0), mask)
    return base


def pil_gradient(w, h, c1, c2):
    """Diagonal (top-left -> bottom-right) gradient."""
    n = 64
    g = Image.new("L", (n, n))
    g.putdata([int((x + y) * 255 / (2 * n - 2)) for y in range(n) for x in range(n)])
    g = g.resize((w, h), Image.BILINEAR)
    return Image.composite(Image.new("RGB", (w, h), c2), Image.new("RGB", (w, h), c1), g)


def pil_dot(r, color, alpha=255):
    ss = 4
    im = Image.new("RGBA", (r * 2 * ss, r * 2 * ss), (0, 0, 0, 0))
    ImageDraw.Draw(im).ellipse((0, 0, r * 2 * ss - 1, r * 2 * ss - 1), fill=tuple(_rgb(color)) + (alpha,))
    return im.resize((r * 2, r * 2), Image.LANCZOS)


def pil_pill(w, h, rgba):
    ss = 4
    im = Image.new("RGBA", (w * ss, h * ss), (0, 0, 0, 0))
    ImageDraw.Draw(im).rounded_rectangle((0, 0, w * ss - 1, h * ss - 1), h * ss // 2, fill=rgba)
    return im.resize((w, h), Image.LANCZOS)


# ---------------- drawing helpers & widgets ----------------
def rrect(c, x1, y1, x2, y2, r, **kw):
    """Rounded rectangle with true circular corners."""
    import math
    r = max(0, min(r, (x2 - x1) / 2, (y2 - y1) / 2))
    pts = []
    for cx, cy, a0 in ((x2 - r, y1 + r, -90), (x2 - r, y2 - r, 0), (x1 + r, y2 - r, 90), (x1 + r, y1 + r, 180)):
        for i in range(9):
            a = math.radians(a0 + i * 90 / 8)
            pts += [cx + r * math.cos(a), cy + r * math.sin(a)]
    return c.create_polygon(pts, **kw)


def mix(c1, c2, t):
    a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
    return "#%02x%02x%02x" % tuple(int(x + (y - x) * t) for x, y in zip(a, b))


apply_theme("Aurora")


class Card(tk.Canvas):
    """Rounded card; put widgets in .body"""

    def __init__(self, master, fill=None, pad=20, radius=16, outer=None, outline=None):
        fill, outer = fill or CARD, outer or BG
        super().__init__(master, bg=outer, highlightthickness=0, height=10)
        self.fill, self.pad, self.radius = fill, px(pad), max(px(3), int(px(radius) * CORNER))
        self.outline = outline or EDGE or None
        self.body = tk.Frame(self, bg=fill)
        self.win = self.create_window(self.pad, self.pad, window=self.body, anchor="nw")
        self.body.bind("<Configure>", self._sync)
        self.bind("<Configure>", self._sync)

    def set_outline(self, color):
        self.outline = color or EDGE or None
        self._sync()

    def _sync(self, _=None):
        w = self.winfo_width()
        h = self.body.winfo_reqheight() + 2 * self.pad
        if int(float(self.cget("height"))) != h:
            self.configure(height=h)
        self.itemconfigure(self.win, width=max(1, w - 2 * self.pad))
        self.delete("bg")
        rrect(self, 1, 1, w - 2, h - 2, self.radius, fill=self.fill, outline=self.outline or self.fill,
              width=(px(2) if self.outline != EDGE else 1) if self.outline else 1, tags="bg")
        if SHEEN and self.outline == EDGE and w > 2 * self.radius:
            self.create_line(self.radius, 2, w - self.radius, 2, fill=SHEEN, tags="bg")
        self.tag_lower("bg")


class Pill(tk.Canvas):
    def __init__(self, master, text, command, bg, primary=False, icon=None, font_size=9, padx=14, pady=7,
                 fill=None, fg=None):
        self.f = tkfont.Font(family=UI, size=font_size, weight="bold" if primary else "normal")
        self.fi = tkfont.Font(family=ICON, size=font_size)
        self.text, self.icon = text, icon
        iw = self.fi.measure(icon) + px(8) if icon else 0
        w = self.f.measure(text) + iw + 2 * px(padx)
        h = self.f.metrics("linespace") + 2 * px(pady)
        super().__init__(master, width=w, height=h, bg=bg, highlightthickness=0, cursor="hand2")
        self.w, self.h, self.iw, self.command = w, h, iw, command
        self.base = fill or (ACC if primary else CHIP)
        self.hover = mix(self.base, TXT, 0.10)
        self.fg = fg or (ACC_FG if primary else TXT)
        self.selected = False
        self.draw(self.base)
        self.bind("<Button-1>", lambda e: self.command() if self.command else None)
        self.bind("<Enter>", lambda e: self.draw(self.hover if not self.selected else self._sel_fill()))
        self.bind("<Leave>", lambda e: self.draw(self._sel_fill() if self.selected else self.base))

    def _sel_fill(self):
        return ACC

    def draw(self, fill):
        self.delete("all")
        rrect(self, 0, 0, self.w - 1, self.h - 1, max(px(3), int(self.h // 2 * CORNER)), fill=fill, outline=fill)
        fg = ACC_FG if self.selected else self.fg
        x = self.w // 2
        if self.icon:
            x0 = (self.w - (self.iw + self.f.measure(self.text))) // 2
            self.create_text(x0, self.h // 2, text=self.icon, font=self.fi, fill=fg, anchor="w")
            self.create_text(x0 + self.iw, self.h // 2, text=self.text, font=self.f, fill=fg, anchor="w")
        else:
            self.create_text(x, self.h // 2, text=self.text, font=self.f, fill=fg)

    def set_selected(self, sel):
        self.selected = sel
        self.draw(self._sel_fill() if sel else self.base)


class Pills(tk.Frame):
    """Option picker made of rounded pills (one selected)."""

    def __init__(self, master, options, value, on_change, bg=None, per_row=5, strict=True):
        bg = bg or CARD
        super().__init__(master, bg=bg)
        self.options, self.on_change, self.cells, self.strict = options, on_change, {}, strict
        self.per_row, self._layout, self._pills = per_row, None, []
        for val, text in options:
            p = Pill(self, text, lambda v=val: self.pick(v), bg=bg)
            self._pills.append(p)
            self.cells[self._k(val)] = p
        self._flow(10 ** 6)
        master.bind("<Configure>", lambda e: self._flow(e.width), add="+")
        self.set(value)

    def _flow(self, avail):
        """Flow layout: up to per_row pills a line, and a new line whenever the next pill would not fit
        (so a narrow window wraps the pills instead of cutting the last one off)."""
        gap = px(6)
        lines, x, n = [], 0, 0
        for p in self._pills:
            w = p.w + gap
            if lines and (n >= self.per_row or x + w > avail + gap):
                x, n = 0, 0
            if n == 0:
                lines.append([])
            lines[-1].append(p)
            x += w
            n += 1
        layout = tuple(len(ln) for ln in lines)
        if layout == self._layout:
            return
        self._layout = layout
        vpad = px(3)
        y, width = 0, 0
        for ln in lines:
            x, h = 0, 0
            for p in ln:
                p.place(x=x, y=y + vpad)
                x += p.w + gap
                h = max(h, p.h)
            width = max(width, x)
            y += h + 2 * vpad
        self.configure(width=width, height=y)

    @staticmethod
    def _k(v):
        return f"{type(v).__name__}:{v}"

    def set(self, value):
        if self._k(value) not in self.cells and self.strict:
            value = self.options[0][0]
        self.value = value
        for k, p in self.cells.items():
            p.set_selected(k == self._k(value))

    def pick(self, value):
        self.set(value)
        self.on_change()


class Switch(tk.Canvas):
    def __init__(self, master, value, on_change, bg=None):
        bg = bg or CARD
        super().__init__(master, width=px(50), height=px(28), bg=bg, highlightthickness=0, cursor="hand2")
        self.value, self.on_change = bool(value), on_change
        self.bind("<Button-1>", lambda e: self.toggle())
        self.draw()

    def draw(self):
        self.delete("all")
        w, h = px(50), px(28)
        c = (SWON or ACC) if self.value else OFF
        rrect(self, 1, 1, w - 2, h - 2, h // 2, fill=c, outline=c)
        x = w - h // 2 - 1 if self.value else h // 2 + 1
        r = h // 2 - px(4)
        self.create_oval(x - r, h // 2 - r, x + r, h // 2 + r, fill="#ffffff", outline="#ffffff")

    def set(self, v):
        self.value = bool(v)
        self.draw()

    def toggle(self):
        self.set(not self.value)
        self.on_change()


class Slider(tk.Canvas):
    """Rounded slider from lo..hi, filled from zero, with a value label."""

    def __init__(self, master, value, on_change, lo=-500, hi=500, step=10, unit=" ms", bg=None, width=420):
        bg = bg or CARD
        super().__init__(master, width=px(width), height=px(34), bg=bg, highlightthickness=0, cursor="hand2")
        self.lo, self.hi, self.step, self.unit, self.on_change = lo, hi, step, unit, on_change
        self.value = int(value)
        self.bind("<Button-1>", self._drag)
        self.bind("<B1-Motion>", self._drag)
        self.bind("<ButtonRelease-1>", lambda e: self.on_change())
        self.draw()

    def _x(self, v):
        w = int(self["width"])
        left, right = px(10), w - px(90)
        return left + (v - self.lo) / (self.hi - self.lo) * (right - left), left, right

    def _drag(self, e):
        _, left, right = self._x(0)
        t = min(1.0, max(0.0, (e.x - left) / (right - left)))
        v = self.lo + t * (self.hi - self.lo)
        self.value = int(round(v / self.step) * self.step)
        self.draw()

    def draw(self):
        self.delete("all")
        h = px(34)
        x, left, right = self._x(self.value)
        x0, _, _ = self._x(0)
        th = px(6)
        rrect(self, left, h / 2 - th / 2, right, h / 2 + th / 2, th / 2, fill=CHIP, outline=CHIP)
        a, b = sorted((x0, x))
        if b - a > 1:
            self.create_rectangle(a, h / 2 - th / 2, b, h / 2 + th / 2, fill=ACC, width=0)
        self.create_line(x0, h / 2 - px(9), x0, h / 2 + px(9), fill=FAINT, width=px(2))
        r = px(9)
        self.create_oval(x - r, h / 2 - r, x + r, h / 2 + r, fill="#ffffff", outline=ACC, width=px(2))
        self.create_text(right + px(18), h / 2, text=f"{self.value:+d}{self.unit}" if self.value else f"0{self.unit}",
                         font=(UI, 10, "bold"), fill=TXT, anchor="w")

    def get(self):
        return self.value

    def set(self, v):
        self.value = int(v)
        self.draw()


class NavItem(tk.Canvas):
    def __init__(self, master, name, icon, command):
        super().__init__(master, width=px(204), height=px(44), bg=NAVBG, highlightthickness=0, cursor="hand2")
        self.name, self.icon, self.command, self.active = name, icon, command, False
        self.bind("<Button-1>", lambda e: command(name))
        self.bind("<Enter>", lambda e: self.draw(hover=True))
        self.bind("<Leave>", lambda e: self.draw())
        self.draw()

    def draw(self, hover=False):
        self.delete("all")
        w, h = px(204), px(44)
        if self.active or hover:
            rrect(self, 0, 0, w - 1, h - 1, max(px(3), int(px(10) * CORNER)), fill=NAVSEL if self.active else NAVHOV,
                  outline="")
        if self.active:
            rrect(self, 0, px(12), px(4), h - px(12), px(2), fill=ACC, outline=ACC)
        col = TXT if self.active else DIM
        self.create_text(px(20), h // 2, text=self.icon, font=(ICON, 12), fill=ACC if self.active else DIM, anchor="w")
        self.create_text(px(52), h // 2, text=self.name, font=(UI, 10, "bold" if self.active else "normal"),
                         fill=col, anchor="w")

    def set_active(self, a):
        self.active = a
        self.draw()


class ScrollPage(tk.Frame):
    def __init__(self, master):
        super().__init__(master, bg=BG)
        self.canvas = tk.Canvas(self, bg=BG, highlightthickness=0)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.inner = tk.Frame(self.canvas, bg=BG)
        self.win = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.inner.bind("<Configure>", lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(self.win, width=e.width))

    def scroll(self, e):
        if self.inner.winfo_reqheight() > self.canvas.winfo_height():
            self.canvas.yview_scroll(int(-e.delta / 120) * 3, "units")


# ---------------- app ----------------
class App(tk.Tk):
    def __init__(self):
        global K
        super().__init__()
        self._calls = queue.SimpleQueue()  # before any widget: worker threads (thumbnails) may queue calls early
        self._mpv_jobs = queue.SimpleQueue()  # player commands, sent in order by one worker thread
        threading.Thread(target=self._mpv_worker, daemon=True).start()
        self._dpi = self.winfo_fpixels("1i")  # 96 = 100 %, 144 = 150 % Windows scaling
        self.cfg = load_cfg()
        self._apply_scale()
        self.title("FlowFrame")
        self.geometry(f"{px(1180)}x{px(760)}")
        apply_cfg_theme(self.cfg)
        self.configure(bg=BG)
        self.controls, self.pages, self.nav = {}, {}, {}
        self.mpv_proc = None
        self.tray = None
        self.converting = False
        self.current = None
        self.hist = load_hist()  # continue watching
        for e in self.hist:  # older versions kept titles like "Downloaded From ...": name them again
            e["title"] = best_title(e.get("title"), name_in_url(e["path"])) or "Stremio video"
        self._now, self._hist_tick = None, 0
        self._names = {}  # stream link -> file name from its server (None while asking)
        self._shown_title = None
        unnamed = [e["path"] for e in self.hist if e["title"] == "Stremio video" and re.match(r"^https?://", e["path"])]
        if unnamed:
            def ask_all():
                got = {p: name_from_server(p) for p in unnamed}
                self.call_soon(lambda: self._name_history(got))
            threading.Thread(target=ask_all, daemon=True).start()
        self._icon_img = make_icon_image()
        if self._icon_img is not None:
            from PIL import ImageTk
            self._tk_icon = ImageTk.PhotoImage(self._icon_img.resize((64, 64)))
            self.iconphoto(True, self._tk_icon)
        self._dark_titlebar()
        self._build()
        self.show_page("Home")
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.bind_all("<MouseWheel>", lambda e: self.pages[self.current].scroll(e))
        self._pump_calls()
        self._start_tray()
        self._start_single_instance_server()
        self.after(800, self._poll)
        self.after(4000, self._gpu_test)  # first run with a GPU mode: measure the GPU once

    def _mpv_worker(self):
        while True:
            job = self._mpv_jobs.get()
            try:
                job()
            except Exception:  # a dead or busy player must never kill the worker
                pass

    def mpv_async(self, *cmd):
        """Send a command to the player without blocking the UI. mpv can take seconds to answer (re-adding
        the interpolation filter restarts VapourSynth), and waiting for it on the Tk thread froze the app."""
        self._mpv_jobs.put(lambda: mpv_query(*cmd))

    def call_soon(self, fn, *args):
        """Run fn(*args) on the Tk thread. Safe from any thread: worker threads must never call Tk
        themselves (not even after()), because a Tk call from a thread while the UI is rebuilding
        (theme change) can deadlock the whole app."""
        self._calls.put((fn, args))

    def _pump_calls(self):
        try:
            while True:
                fn, args = self._calls.get_nowait()
                try:
                    fn(*args)
                except tk.TclError:  # its widget was rebuilt meanwhile
                    pass
        except queue.Empty:
            pass
        self.after(30, self._pump_calls)

    def _apply_scale(self):
        """UI size: Windows scaling x the user's size choice, for both pixel sizes and font points."""
        global K
        scale = float(self.cfg.get("ui_scale", 1.0) or 1.0)
        K = self._dpi / 96.0 * scale
        self.tk.call("tk", "scaling", self._dpi / 72.0 * scale)
        self.minsize(min(px(1040), self.winfo_screenwidth() - 40), min(px(620), self.winfo_screenheight() - 80))

    def _dark_titlebar(self):
        """Dark/light title bar, plus the Windows 11 glass backdrop for glass themes."""
        try:
            self.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(self.winfo_id())
            dwm = ctypes.windll.dwmapi
            val = ctypes.c_int(0 if self.cfg.get("theme") == "Light" else 1)
            dwm.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(val), ctypes.sizeof(val))

            class Margins(ctypes.Structure):
                _fields_ = [("l", ctypes.c_int), ("r", ctypes.c_int), ("t", ctypes.c_int), ("b", ctypes.c_int)]

            m = -1 if GLASS else 0  # -1: the whole window becomes glass (black pixels show the backdrop)
            dwm.DwmExtendFrameIntoClientArea(hwnd, ctypes.byref(Margins(m, m, m, m)))
            kind = ctypes.c_int({"acrylic": 3, "mica": 2}.get(GLASS, 1))  # DWMWA_SYSTEMBACKDROP_TYPE
            dwm.DwmSetWindowAttribute(hwnd, 38, ctypes.byref(kind), ctypes.sizeof(kind))
        except (AttributeError, OSError):
            pass

    # ----- layout -----
    def _build(self):
        nav = tk.Frame(self, bg=NAVBG, width=px(236))
        nav.pack(side="left", fill="y")
        nav.pack_propagate(False)
        brand = tk.Frame(nav, bg=NAVBG)
        brand.pack(fill="x", padx=px(16), pady=(px(22), px(26)))
        if self._icon_img is not None:
            from PIL import ImageTk
            self._brand_img = ImageTk.PhotoImage(self._icon_img.resize((px(40), px(40))))
            tk.Label(brand, image=self._brand_img, bg=NAVBG).pack(side="left")
        bt = tk.Frame(brand, bg=NAVBG)
        bt.pack(side="left", padx=px(10))
        tk.Label(bt, text="FlowFrame", font=(UIB, 15, "bold"), bg=NAVBG, fg=TXT).pack(anchor="w")
        tk.Label(bt, text="smooth video", font=(UI, 8), bg=NAVBG, fg=DIM).pack(anchor="w")
        for name, icon in NAV:
            item = NavItem(nav, name, icon, self.show_page)
            item.pack(padx=px(16), pady=px(2))
            self.nav[name] = item

        # interpolation master switch card at the bottom of the nav
        sw = Card(nav, fill=SWCARD, outer=NAVBG, pad=14, radius=14)
        sw.pack(side="bottom", fill="x", padx=px(16), pady=px(18))
        row = tk.Frame(sw.body, bg=SWCARD)
        row.pack(fill="x")
        txt = tk.Frame(row, bg=SWCARD)
        txt.pack(side="left")
        tk.Label(txt, text="Interpolation", font=(UI, 10, "bold"), bg=SWCARD, fg=TXT).pack(anchor="w")
        self.state_lbl = tk.Label(txt, font=(UI, 8), bg=SWCARD)
        self.state_lbl.pack(anchor="w")
        self.switch = Switch(row, self.cfg["enabled"], self._on_switch, bg=SWCARD)
        self.switch.pack(side="right")

        self.content = tk.Frame(self, bg=BG)
        self.content.pack(side="left", fill="both", expand=True)
        self._build_home()
        for name, cards in PAGES.items():
            page = self._page(name)
            if name == "Player":
                self._build_default_player_card(page)
            for title, rows in cards:
                self._settings_card(page, title, rows)
                if title == "CPU / GPU":
                    self._build_gpu_status(page)
            if name == "Audio & Sync":
                self._button_row(page, [("\uE895", "Re-sync now", self.resync, True),
                                        ("\uE72C", "Reset audio delay", self.reset_delay, False)])
            if name == "Convert":
                self._build_convert_card(page)
        self._build_appearance()
        self._paint_state()

    def _rebuild(self):
        """Re-create every widget with the new colour theme, keeping the current page."""
        page = self.current
        self._apply_scale()
        apply_cfg_theme(self.cfg)
        for w in self.winfo_children():
            w.destroy()
        self.controls, self.pages, self.nav, self.current = {}, {}, {}, None
        self.configure(bg=BG)
        self._build()
        self.show_page(page or "Home")
        self._dark_titlebar()

    def _page(self, name):
        page = ScrollPage(self.content)
        self.pages[name] = page
        head = tk.Frame(page.inner, bg=BG)
        head.pack(fill="x", padx=px(32), pady=(px(26), px(14)))
        tk.Label(head, text=name, font=(UIB, 22, "bold"), bg=BG, fg=TXT).pack(anchor="w")
        tk.Label(head, text=PAGE_SUB[name], font=(UI, 10), bg=BG, fg=DIM).pack(anchor="w")
        return page

    def show_page(self, name):
        if self.current:
            self.pages[self.current].pack_forget()
        self.current = name
        self.pages[name].pack(fill="both", expand=True)
        for n, item in self.nav.items():
            item.set_active(n == name)
        if name == "Player":
            self._refresh_defaults()

    def _section_title(self, parent, text):
        tk.Label(parent, text=text.upper(), font=(UI, 8, "bold"), bg=BG, fg=FAINT).pack(
            anchor="w", padx=px(34), pady=(px(14), px(6)))

    def _settings_card(self, page, title, rows):
        self._section_title(page.inner, title)
        card = Card(page.inner)
        card.pack(fill="x", padx=px(28), pady=(0, px(6)))
        for i, (key, label, hint, kind) in enumerate(rows):
            if i:
                tk.Frame(card.body, bg=LINE, height=1).pack(fill="x", pady=px(10))
            r = tk.Frame(card.body, bg=CARD)
            r.pack(fill="x")
            left = tk.Frame(r, bg=CARD, width=px(290))
            left.pack(side="left", fill="y")
            left.pack_propagate(False)
            tk.Label(left, text=label, font=(UI, 10, "bold"), bg=CARD, fg=TXT, anchor="w").pack(fill="x")
            tk.Label(left, text=hint, font=(UI, 8), bg=CARD, fg=DIM, anchor="w", justify="left",
                     wraplength=px(270)).pack(fill="x")
            right = tk.Frame(r, bg=CARD)
            right.pack(side="left", fill="x", expand=True)
            self.controls[key] = self._make_control(right, key, kind)
            left.configure(height=max(px(44), right.winfo_reqheight()))

    def _build_gpu_status(self, page):
        card = Card(page.inner)
        card.pack(fill="x", padx=px(28), pady=(0, px(6)))
        self.proc_help = tk.Label(card.body, font=(UI, 9), bg=CARD, fg=DIM, justify="left", anchor="w",
                                  wraplength=px(700))
        self.proc_help.pack(fill="x")
        # wrap to the card's real width (the window can be any size)
        self.proc_help.bind("<Configure>", lambda e: e.widget.config(wraplength=max(px(200), e.width - px(8))))
        row = tk.Frame(card.body, bg=CARD)
        row.pack(fill="x", pady=(px(10), 0))
        self.gpu_lbl = tk.Label(row, font=(UI, 9, "bold"), bg=CARD, fg=TXT, anchor="w")
        self.gpu_lbl.pack(side="left")
        Pill(row, "Test GPU again", lambda: self._gpu_test(force=True), bg=CARD, icon="\uE9D9",
             font_size=9, padx=14, pady=6).pack(side="right")
        self._paint_gpu()

    def _paint_gpu(self, testing=None):
        try:
            self.proc_help.config(text=PROCESSING_HELP.get(self.cfg.get("processing", "auto"), ""))
            self.gpu_lbl.config(text=testing or gpu_summary(self.cfg, load_gpu()), fg=ACC if testing else TXT)
        except (tk.TclError, AttributeError):
            pass

    def _gpu_test(self, force=False):
        """Run the GPU speed test in the background when GPU modes need it (once per GPU and RIFE model)."""
        if getattr(self, "_gpu_testing", False):
            return
        data = load_gpu()
        model = self.cfg.get("rife_model")
        if not force and (self.cfg.get("processing") not in ("auto", "gpu")
                          or (data and model in (data.get("pps") or {}))):
            return
        if self._player_running() and not force:  # don't load the GPU under a playing video; try later
            self.after(30000, self._gpu_test)
            return
        self._gpu_testing = True
        self._paint_gpu("Testing your GPU…")

        def work():
            res = run_gpu_test(model, lambda t: self.call_soon(self._paint_gpu, t))
            self.call_soon(done, res)

        def done(res):
            self._gpu_testing = False
            self._paint_gpu(None if res else "GPU test failed (RIFE not available) · MVTools will be used")
            if res:
                self._reload_player()

        threading.Thread(target=work, daemon=True).start()

    def _button_row(self, page, buttons):
        row = tk.Frame(page.inner, bg=BG)
        row.pack(fill="x", padx=px(28), pady=px(12))
        for icon, text, cmd, primary in buttons:
            Pill(row, text, cmd, bg=BG, primary=primary, icon=icon, font_size=10, padx=18, pady=9).pack(
                side="left", padx=(0, px(10)))
        return row

    def _make_control(self, parent, key, kind):
        if kind in ("entry", "text"):
            var = tk.StringVar(value=str(self.cfg[key]))
            box = tk.Frame(parent, bg=CHIP, padx=px(10), pady=px(6))
            box.pack(anchor="w")
            e = tk.Entry(box, textvariable=var, width=14 if kind == "text" else 8, font=(UI, 10), bg=CHIP, fg=TXT,
                         insertbackground=TXT, relief="flat", bd=0)
            e.pack()
            e.bind("<Return>", lambda ev: self._changed(key))
            e.bind("<FocusOut>", lambda ev: self._changed(key))
            return (kind, var)
        if kind == "slider":
            sl = Slider(parent, self.cfg[key], lambda: self._changed(key))
            sl.pack(anchor="w")
            return ("slider", sl)
        if kind == ON_OFF:
            sw = Switch(parent, self.cfg[key], lambda: self._changed(key))
            sw.pack(anchor="w", pady=px(6))
            return ("switch", sw)
        pills = Pills(parent, kind, self.cfg[key], lambda: self._changed(key))
        pills.pack(anchor="w")
        return ("pills", pills)

    def _get(self, key):
        typ, w = self.controls[key]
        if typ in ("pills", "switch"):
            return w.value
        if typ == "slider":
            return int(w.get())
        if typ == "text":
            return w.get().strip()
        try:
            return float(w.get())
        except ValueError:
            return self.cfg[key]

    def _set(self, key, v):
        self.controls[key][1].set(v)

    # ----- appearance page -----
    def _build_appearance(self):
        page = self._page("Appearance")
        self._section_title(page.inner, "Theme")
        card = Card(page.inner)
        card.pack(fill="x", padx=px(28), pady=(0, px(6)))
        grid = tk.Frame(card.body, bg=CARD)
        grid.pack(anchor="w")
        for i, name in enumerate(THEME_ORDER):
            self._theme_tile(grid, name).grid(row=i // 3, column=i % 3, padx=(0, px(14)), pady=px(7), sticky="w")
        if any(t.get("GLASS") for t in THEMES.values()):
            note = ("Glass themes blur what is behind the window (Windows 11 Acrylic / Mica). They turn solid while "
                    "FlowFrame is in the background." if GLASS_OK else
                    "Glass effects need Windows 11 (22H2 or newer); here glass themes use a solid dark background.")
            tk.Label(card.body, text="  " + note, font=(UI, 8), bg=CARD, fg=DIM, justify="left", anchor="w",
                     wraplength=px(700)).pack(fill="x", pady=(px(8), 0))

        self._section_title(page.inner, "Accent colour")
        card = Card(page.inner)
        card.pack(fill="x", padx=px(28), pady=(0, px(6)))
        tk.Label(card.body, text="Buttons, switches, the selected page and the fps readout use this colour.",
                 font=(UI, 9), bg=CARD, fg=DIM).pack(anchor="w", pady=(0, px(10)))
        row = tk.Frame(card.body, bg=CARD)
        row.pack(anchor="w")
        cur = self.cfg.get("accent", "")
        base = dict(GLASS=None)
        base.update(THEMES.get(self.cfg.get("theme"), THEMES["Aurora"]))
        self._swatch(row, base["ACC"], "Theme colour", not cur, lambda: self._set_look("accent", ""), mark="A")
        tk.Frame(row, bg=LINE, width=1, height=px(26)).pack(side="left", padx=(px(4), px(12)))
        for name, col in ACCENTS:
            self._swatch(row, col, name, cur.lower() == col, lambda c=col: self._set_look("accent", c))
        custom = cur and cur.lower() not in [c for _, c in ACCENTS]
        self._swatch(row, cur if custom else CHIP, "Any colour…", custom, self._pick_accent, mark="+")
        self.accent_hint = tk.Label(card.body, text=" ", font=(UI, 8), bg=CARD, fg=FAINT)
        self.accent_hint.pack(anchor="w", pady=(px(8), 0))

        self._section_title(page.inner, "Style")
        card = Card(page.inner)
        card.pack(fill="x", padx=px(28), pady=(0, px(6)))
        rows = [("corners", "Corners", "Shape of cards and buttons",
                 [("round", "Round"), ("soft", "Soft"), ("square", "Square")]),
                ("ui_scale", "Size", "Text and controls, on top of Windows display scaling",
                 [(0.9, "Compact"), (1.0, "Normal"), (1.1, "Large"), (1.25, "Extra large")])]
        for i, (key, label, hint, opts) in enumerate(rows):
            if i:
                tk.Frame(card.body, bg=LINE, height=1).pack(fill="x", pady=px(10))
            r = tk.Frame(card.body, bg=CARD)
            r.pack(fill="x")
            left = tk.Frame(r, bg=CARD, width=px(290))
            left.pack(side="left", fill="y")
            left.pack_propagate(False)
            tk.Label(left, text=label, font=(UI, 10, "bold"), bg=CARD, fg=TXT, anchor="w").pack(fill="x")
            tk.Label(left, text=hint, font=(UI, 8), bg=CARD, fg=DIM, anchor="w", justify="left",
                     wraplength=px(270)).pack(fill="x")
            right = tk.Frame(r, bg=CARD)
            right.pack(side="left", fill="x", expand=True)
            val = self.cfg.get(key, DEFAULTS[key])
            p = Pills(right, opts, float(val) if key == "ui_scale" else val, None)
            p.on_change = lambda k=key, w=p: self._set_look(k, w.value)
            p.pack(anchor="w")
            left.configure(height=max(px(44), right.winfo_reqheight()))
        self._button_row(page, [("", "Reset appearance", self._reset_look, False)])

    def _theme_tile(self, parent, name):
        """Mini picture of FlowFrame in a theme; click to use it."""
        t = dict(GLASS=None, EDGE="")
        t.update(THEMES[name])
        w, h = px(196), px(128)
        c = tk.Canvas(parent, width=w, height=h + px(30), bg=CARD, highlightthickness=0, cursor="hand2")
        glass = t["GLASS"] if GLASS_OK else None
        backdrop = {"acrylic": "#4b4b5a", "mica": "#202027"}.get(glass)

        def col(x):  # what a colour looks like on glass (added to the backdrop), then drawn for this window
            if backdrop and x is not None:
                x = "#%02x%02x%02x" % tuple(min(255, a + b) for a, b in zip(_rgb(x), _rgb(backdrop)))
            return on_glass(x)

        sel = self.cfg.get("theme", "Aurora") == name
        r = max(px(3), int(px(12) * CORNER))
        rrect(c, 1, 1, w - 2, h - 2, r, fill=col(t["BG"]), outline=ACC if sel else LINE, width=px(2) if sel else 1)
        if glass:  # soft blurred blobs behind the glass
            for (x, y, rr, cc) in ((0.25, 0.75, 0.33, "#6a5acd"), (0.8, 0.3, 0.3, "#2f8fbf")):
                cc = mix(col(t["BG"]), cc, 0.35)
                c.create_oval(w * x - h * rr, h * y - h * rr, w * x + h * rr, h * y + h * rr, fill=cc, outline="")
        nav_w = int(w * 0.27)
        c.create_rectangle(px(4), px(4), nav_w, h - px(5), fill=col(t["NAVBG"]), outline="")
        for i in range(4):
            y = px(26) + i * px(16)
            if i == 0:
                rrect(c, px(9), y - px(5), nav_w - px(5), y + px(6), px(3), fill=col(t["NAVSEL"]), outline="")
            c.create_rectangle(px(14), y - 1, px(14) + (px(26) if i else px(30)), y + 1,
                               fill=col(t["ACC"] if i == 0 else t["DIM"]), outline="")
        cx0, cx1 = nav_w + px(10), w - px(10)
        rrect(c, cx0, px(14), cx1, px(62), max(px(3), int(px(8) * CORNER)), fill=col(t["CARD"]),
              outline=col(t.get("EDGE") or t["CARD"]))
        for i in range(cx1 - cx0 - px(8)):
            c.create_line(cx0 + px(4) + i, px(18), cx0 + px(4) + i + 1, px(18),
                          fill=col(mix(t["ACC"], t["ACC2"], i / (cx1 - cx0))), width=px(3))
        c.create_text(cx0 + px(10), px(40), text="48.0", font=(UIB, 11, "bold"), fill=col(t["ACC"]), anchor="w")
        c.create_rectangle(cx0 + px(56), px(38), cx0 + px(100), px(41), fill=col(t["DIM"]), outline="")
        rrect(c, cx0, px(70), cx1, px(112), max(px(3), int(px(8) * CORNER)), fill=col(t["CARD"]),
              outline=col(t.get("EDGE") or t["CARD"]))
        rrect(c, cx0 + px(8), px(80), cx0 + px(48), px(94), px(7), fill=col(t["ACC"]), outline="")
        rrect(c, cx0 + px(54), px(80), cx0 + px(94), px(94), px(7), fill=col(t["CHIP"]), outline="")
        rrect(c, cx1 - px(34), px(80), cx1 - px(10), px(94), px(7), fill=col(t.get("SWON") or t["ACC"]), outline="")
        c.create_oval(cx1 - px(22), px(82), cx1 - px(12), px(92), fill="#ffffff", outline="")
        c.create_text(px(4), h + px(15), text=name, font=(UI, 9, "bold" if sel else "normal"),
                      fill=TXT if sel else DIM, anchor="w")
        if sel:
            c.create_text(w - px(4), h + px(15), text="", font=(ICON, 10), fill=ACC, anchor="e")
        if glass:
            c.create_text(w - (px(22) if sel else px(4)), h + px(15), text="glass", font=(UI, 8), fill=FAINT,
                          anchor="e")
        c.bind("<Button-1>", lambda e: self._set_look("theme", name))
        return c

    def _swatch(self, parent, colour, name, selected, command, mark=""):
        d = px(30)
        c = tk.Canvas(parent, width=d + px(8), height=d + px(8), bg=CARD, highlightthickness=0, cursor="hand2")
        c.pack(side="left", padx=(0, px(4)))
        if selected:
            c.create_oval(1, 1, d + px(7), d + px(7), outline=TXT, width=px(2))
        shown = colour if colour == CHIP else on_glass(colour)
        c.create_oval(px(4), px(4), d + px(4), d + px(4), fill=shown, outline=mix(shown, "#ffffff", 0.25))
        if mark:
            r, g, b = _rgb(colour)
            c.create_text(d // 2 + px(4), d // 2 + px(4), text=mark, font=(UI, 10, "bold"),
                          fill="#111111" if 0.299 * r + 0.587 * g + 0.114 * b > 165 else "#ffffff")
        c.bind("<Button-1>", lambda e: command())
        c.bind("<Enter>", lambda e: self.accent_hint.config(text=name) if hasattr(self, "accent_hint") else None)
        c.bind("<Leave>", lambda e: self.accent_hint.config(text=" ") if hasattr(self, "accent_hint") else None)

    def _pick_accent(self):
        from tkinter import colorchooser
        cur = self.cfg.get("accent") or ACC
        rgb, hexcol = colorchooser.askcolor(color=cur, title="FlowFrame accent colour", parent=self)
        if hexcol:
            self._set_look("accent", hexcol.lower())

    def _set_look(self, key, value):
        if self.cfg.get(key) == value:
            return
        self.cfg[key] = value
        self._write_cfg()
        self._rebuild_when_released()

    def _reset_look(self):
        for k in ("theme", "accent", "corners", "ui_scale"):
            self.cfg[k] = DEFAULTS[k]
        self._write_cfg()
        self._rebuild_when_released()

    def _rebuild_when_released(self):
        """Rebuild only after the mouse button that clicked the tile/pill is let go. Destroying the
        clicked widget while the button is still down leaves Tk's pointer state on a dead window, and
        from then on every click in the app is lost (the app looks frozen after changing the theme)."""
        if getattr(self, "_rebuild_pending", False):
            return
        self._rebuild_pending = True

        def wait():
            try:
                down = ctypes.windll.user32.GetAsyncKeyState(0x01) & 0x8000 or                     ctypes.windll.user32.GetAsyncKeyState(0x02) & 0x8000
            except (AttributeError, OSError):
                down = False
            if down:
                self.after(25, wait)
                return
            self.after(60, run)  # let Tk handle the ButtonRelease first

        def run():
            self._rebuild_pending = False
            self._rebuild()

        wait()

    # ----- home page -----
    def _build_home(self):
        page = self._page("Home")
        self.quick = {}

        # (1) hero with the motion demo + (3) quick settings, side by side
        band = tk.Frame(page.inner, bg=BG)
        band.pack(fill="x", padx=px(28))
        band.columnconfigure(0, weight=11, uniform="band")
        band.columnconfigure(1, weight=9, uniform="band")
        self._build_hero(band).grid(row=0, column=0, sticky="nsew", padx=(0, px(8)))
        self._build_quick(band).grid(row=0, column=1, sticky="new", padx=(px(8), 0))

        # live stats of what is playing
        self._section_title(page.inner, "Now playing")
        hero = Card(page.inner, radius=20, pad=0)
        hero.pack(fill="x", padx=px(28))
        strip = tk.Canvas(hero.body, height=px(6), bg=CARD, highlightthickness=0)
        strip.pack(fill="x")
        strip.bind("<Configure>", lambda e: self._gradient(strip, e.width, px(6)))
        inner = tk.Frame(hero.body, bg=CARD)
        inner.pack(fill="x", padx=px(26), pady=(px(18), px(22)))
        top = tk.Frame(inner, bg=CARD)
        top.pack(fill="x")
        tk.Label(top, text="\uE714", font=(ICON, 14), bg=CARD, fg=ACC).pack(side="left")
        self.now_lbl = tk.Label(top, text="Nothing playing", font=(UI, 11, "bold"), bg=CARD, fg=TXT, anchor="w")
        self.now_lbl.pack(side="left", padx=px(10), fill="x", expand=True)
        self.badge = tk.Label(top, text="", font=(UI, 8, "bold"), bg=CARD, fg=DIM)
        self.badge.pack(side="right")

        fps = tk.Frame(inner, bg=CARD)
        fps.pack(fill="x", pady=(px(16), px(6)))
        self.big_src = tk.Label(fps, text="—", font=(UIB, 34, "bold"), bg=CARD, fg=DIM)
        self.big_src.pack(side="left")
        tk.Label(fps, text="  \uE72A  ", font=(ICON, 18), bg=CARD, fg=FAINT).pack(side="left")
        self.big_out = tk.Label(fps, text="—", font=(UIB, 34, "bold"), bg=CARD, fg=ACC)
        self.big_out.pack(side="left")
        tk.Label(fps, text=" fps", font=(UI, 14), bg=CARD, fg=DIM).pack(side="left", anchor="s", pady=px(10))

        chips = tk.Frame(inner, bg=CARD)
        chips.pack(fill="x", pady=(px(6), 0))
        self.chip = {}
        for key, icon in (("sync", "\uE895"), ("drop", "\uE7BA"), ("res", "\uE740"), ("prof", "\uE9E9")):
            c = tk.Frame(chips, bg=CHIP, padx=px(12), pady=px(6))
            c.pack(side="left", padx=(0, px(8)))
            tk.Label(c, text=icon, font=(ICON, 9), bg=CHIP, fg=DIM).pack(side="left")
            lbl = tk.Label(c, text="—", font=(UI, 9), bg=CHIP, fg=TXT)
            lbl.pack(side="left", padx=(px(6), 0))
            self.chip[key] = lbl
        self.stats_btn = Pill(chips, "Stats on video", self._toggle_stats, bg=CARD, icon="",
                              font_size=9, padx=14, pady=6)
        self.stats_btn.pack(side="right")
        self.stats_btn.set_selected(bool(self.cfg.get("stats")))

        self._button_row(page, [("\uE768", "Open & play video", self.play, True),
                                ("\uE8AB", "Convert a file", lambda: self.show_page("Convert"), False),
                                ("\uE895", "Re-sync", self.resync, False)])

        # (2) continue watching, or (5) a friendly start when there is nothing yet
        self._section_title(page.inner, "Continue watching")
        self.cont = tk.Frame(page.inner, bg=BG)
        self.cont.pack(fill="x", padx=px(28))
        self._fill_continue()

        self._section_title(page.inner, "Profile")
        grid = tk.Frame(page.inner, bg=BG)
        grid.pack(fill="x", padx=px(28))
        self.prof_cards = {}
        for i, name in enumerate(PROFILES):
            icon, note = PROFILE_INFO[name]
            c = Card(grid, pad=18, radius=16)
            c.grid(row=0, column=i, sticky="ew", padx=(0 if i == 0 else px(6), 0 if i == 3 else px(6)))
            grid.columnconfigure(i, weight=1, uniform="p")
            il = tk.Label(c.body, text=icon, font=(ICON, 18), bg=CARD, fg=ACC)
            il.pack(anchor="w")
            nl = tk.Label(c.body, text=name, font=(UIB, 13, "bold"), bg=CARD, fg=TXT)
            nl.pack(anchor="w", pady=(px(8), 0))
            dl = tk.Label(c.body, text=note, font=(UI, 8), bg=CARD, fg=DIM)
            dl.pack(anchor="w")
            for w in (c, c.body, il, nl, dl):
                w.bind("<Button-1>", lambda e, p=name: self.pick_profile(p))
                w.configure(cursor="hand2")
            self.prof_cards[name] = c
        self.custom_note = tk.Label(page.inner, text="", font=(UI, 9), bg=BG, fg=WARN)
        self.custom_note.pack(anchor="w", padx=px(34), pady=(px(8), 0))

        self._section_title(page.inner, "Shortcuts in the player")
        sc = Card(page.inner)
        sc.pack(fill="x", padx=px(28), pady=(0, px(28)))
        for keys, what in (("Ctrl + I", "Interpolation on / off"), ("Ctrl + Y", "Re-sync audio and video"),
                           ("F", "Fullscreen"), ("Space", "Pause"), ("← / →", "Seek 5 s")):
            r = tk.Frame(sc.body, bg=CARD)
            r.pack(fill="x", pady=px(3))
            tk.Label(r, text=keys, font=(UI, 9, "bold"), bg=CHIP, fg=TXT, padx=px(10), pady=px(3)).pack(side="left")
            tk.Label(r, text=what, font=(UI, 9), bg=CARD, fg=DIM).pack(side="left", padx=px(12))
        self._paint_profile(self.cfg.get("profile", "Balanced"))

    # (1) hero: "Every frame, smoother." and two balls - one moving like 24 fps film, one like FlowFrame
    def _build_hero(self, parent):
        c = tk.Canvas(parent, bg=BG, highlightthickness=0, height=px(262))
        self.hero_c = c
        for a in ("hero_sub", "hero_lane2"):
            self.__dict__.pop(a, None)
        self._hero = dict(size=None, t0=time.perf_counter(), imgs=[], balls=None)
        c.bind("<Configure>", lambda e: self._hero_layout(e.width, e.height))
        if not getattr(self, "_hero_running", False):
            self._hero_running = True
            self._hz = screen_hz()
            self._hero_next = time.perf_counter()
            self.after(50, self._hero_tick)
        return c

    def _hero_colors(self):
        return on_glass(mix(ACC, "#000000", 0.15)), on_glass(mix(ACC2, "#000000", 0.30))

    def _hero_layout(self, w, h):
        if w < 50 or h < 50 or self._hero["size"] == (w, h):
            return
        self._hero["size"] = (w, h)
        c = self.hero_c
        c.delete("all")
        hs = self._hero
        hs["imgs"] = []
        rad = max(px(3), int(px(22) * CORNER))
        c1, c2 = self._hero_colors()
        if Image is not None:
            bg = pil_rounded(pil_gradient(w, h, c1, c2), rad, on_glass(BG) if not GLASS else "#000000")
            hs["imgs"].append(ImageTk.PhotoImage(bg))
            c.create_image(0, 0, image=hs["imgs"][-1], anchor="nw")
        else:
            rrect(c, 0, 0, w - 1, h - 1, rad, fill=c1, outline=c1)
        pad = px(24)
        c.create_text(pad, pad, text="MOTION INTERPOLATION", font=(UI, 8, "bold"), fill="#e8e0ff", anchor="nw")
        c.create_text(pad, pad + px(20), text="Every frame, smoother.", font=(UIB, 20, "bold"), fill="#ffffff",
                      anchor="nw")
        self.hero_sub = c.create_text(pad, pad + px(62), text="", font=(UI, 9), fill="#f4efff", anchor="nw")
        self._hero_summary()

        # lanes
        top = pad + px(98)
        lane_h = (h - top - px(16)) / 2
        label_w = px(128)
        r = px(9)
        hs["lanes"] = []
        for i, text in enumerate(("24 fps film", "FlowFrame")):
            cy = int(top + lane_h * i + lane_h / 2)
            f = tkfont.Font(family=UI, size=9, weight="bold")
            pw, ph = f.measure(text) + px(22), px(26)
            if Image is not None:
                hs["imgs"].append(ImageTk.PhotoImage(pil_pill(pw, ph, (0, 0, 0, 60))))
                c.create_image(pad, cy, image=hs["imgs"][-1], anchor="w")
                tw, th = w - pad - (pad + label_w), px(4)
                hs["imgs"].append(ImageTk.PhotoImage(pil_pill(max(th, tw), th, (255, 255, 255, 50))))
                c.create_image(pad + label_w, cy, image=hs["imgs"][-1], anchor="w")
            lbl = c.create_text(pad + px(11), cy, text=text, font=f, fill="#ffffff", anchor="w")
            if i == 1:
                self.hero_lane2 = lbl
            hs["lanes"].append((cy, pad + label_w + r, w - pad - r))
        # balls: smooth lane gets a soft trail
        if Image is not None:
            hs["ball_img"] = ImageTk.PhotoImage(pil_dot(r, "#ffffff"))
            # a soft continuous streak (many faint dots close together) instead of a few separate ghosts,
            # which read as a "sliced" ball at speed
            hs["trail_img"] = [ImageTk.PhotoImage(pil_dot(max(2, int(r * (1 - k * 0.045))), "#ffffff",
                                                          int(60 * (1 - k / (TRAIL_N + 1)) ** 1.5)))
                               for k in range(1, TRAIL_N + 1)]
            hs["trail"] = [c.create_image(0, 0, image=im) for im in reversed(hs["trail_img"])]
            hs["balls"] = [c.create_image(0, 0, image=hs["ball_img"]) for _ in range(2)]
        else:
            hs["trail"] = []
            hs["balls"] = [c.create_oval(0, 0, 2 * r, 2 * r, fill="#ffffff", outline="") for _ in range(2)]
        hs["r"] = r
        self._hero_draw(time.perf_counter() - hs["t0"])

    def _hero_summary(self):
        if not hasattr(self, "hero_sub"):
            return
        c = self.cfg
        on = c.get("enabled", True)
        t = {"x2": "2× frames", "x2.5": "2.5× frames", "x3": "3× frames", "x4": "4× frames", "screen": f"{self._hz} fps",
             "custom": f"{c.get('custom_fps', 60):g} fps"}.get(str(c.get("target")), f"{c.get('target')} fps")
        text = (f"{t} on this {self._hz} Hz screen  ·  {c.get('profile', 'Balanced')} profile" if on
                else "Interpolation is off — videos play at their own frame rate")
        self.hero_c.itemconfigure(self.hero_sub, text=text)
        if hasattr(self, "hero_lane2"):
            self.hero_c.itemconfigure(self.hero_lane2, text="FlowFrame" if on else "Interpolation off")

    @staticmethod
    def _hero_pos(t):
        import math
        period = 3.6  # slower: at 60 Hz a faster ball jumps so far each frame that it looks broken
        return 0.5 - 0.5 * math.cos((t % period) / period * 2 * math.pi)

    def _hero_draw(self, t):
        hs = self._hero
        if not hs.get("balls"):
            return
        c, r = self.hero_c, hs["r"]
        smooth = self.cfg.get("enabled", True)
        for i, (cy, x0, x1) in enumerate(hs["lanes"]):
            film = i == 0 or not smooth
            shown = int((t + 0.001) * 24) / 24 if film else t
            x = x0 + (x1 - x0) * self._hero_pos(shown)
            if Image is not None:
                c.coords(hs["balls"][i], round(x), cy)
            else:
                c.coords(hs["balls"][i], x - r, cy - r, x + r, cy + r)
            if i == 1:
                for k, item in enumerate(hs["trail"]):  # oldest first
                    tx = x0 + (x1 - x0) * self._hero_pos(t - (TRAIL_N - k) * TRAIL_STEP)
                    c.coords(item, round(tx), cy if smooth else -100)

    def _hero_tick(self):
        """Frame loop locked to the monitor's vblanks. Each tick runs ~30% into a refresh (well clear of
        the compositor's deadline) and draws the balls where they belong at the next vblank, so every
        refresh gets exactly one evenly spaced step. A free-running 1/Hz timer drifts against the
        screen and, near a vblank, puts two updates in one refresh and none in the next (a visible hitch)."""
        if not self._hero_running:
            return
        try:
            visible = (self.current == "Home" and self.state() in ("normal", "zoomed")
                       and self.hero_c.winfo_viewable())
        except tk.TclError:
            return
        self._timer_res(visible)
        now = time.perf_counter()
        vt = vblank_timing() if visible else None
        if vt:
            vb, p = vt
            shown = vb + (math.floor((now - vb) / p) + 1) * p  # the vblank this draw will appear at (DWM may report the upcoming one)
            if shown - now < 0.25 * p:  # too close to make it: aim for the one after
                shown += p
            self._hero_draw(shown - self._hero["t0"])
            self._hero_next = shown + 0.3 * p
            self.after(max(1, round((self._hero_next - time.perf_counter()) * 1000)), self._hero_tick)
        elif visible:
            self._hero_draw(now - self._hero["t0"])
            step = 1.0 / self._hz
            self._hero_next += step
            if self._hero_next < now:  # fell behind (window was busy): start the rhythm again
                self._hero_next = now + step
            self.after(max(1, int((self._hero_next - time.perf_counter()) * 1000)), self._hero_tick)
        else:
            self._hero_next = now
            self.after(200, self._hero_tick)

    def _timer_res(self, fine):
        if fine == getattr(self, "_fine_timer", False):
            return
        self._fine_timer = fine
        try:
            (ctypes.windll.winmm.timeBeginPeriod if fine else ctypes.windll.winmm.timeEndPeriod)(1)
        except (AttributeError, OSError):
            pass

    # (3) quick settings
    def _build_quick(self, parent):
        card = Card(parent, radius=22, pad=22)
        b = card.body
        tk.Label(b, text="Quick settings", font=(UIB, 12, "bold"), bg=CARD, fg=TXT).pack(anchor="w")

        def row(label, key, options, on_pick=None):
            tk.Label(b, text=label, font=(UI, 9), bg=CARD, fg=DIM).pack(anchor="w", pady=(px(12), px(4)))
            pills = Pills(b, options, self.cfg.get(key), lambda: (on_pick or self._quick_pick)(key, pills.value),
                          per_row=6, strict=False)
            pills.pack(anchor="w")
            self.quick[key] = pills

        row("Target frame rate", "target", [("x2", "x2"), ("x2.5", "x2.5"), ("60", "60 fps"), ("screen", "Screen")])
        row("Quality profile", "profile", [(n, n) for n in PROFILES], lambda k, v: self.pick_profile(v))
        row("Audio sync", "video_sync", [("display-resample", "Smooth"), ("audio", "Classic")])
        return card

    def _quick_pick(self, key, value):
        if key in self.controls:
            self._set(key, value)
        self.cfg[key] = value
        self._changed(key)

    def _sync_quick(self):
        for key, pills in getattr(self, "quick", {}).items():
            pills.set(self.cfg.get(key))
        if hasattr(self, "hero_c"):
            self._hero_summary()

    # (2) continue watching
    def _fill_continue(self):
        for w in self.cont.winfo_children():
            w.destroy()
        self._cont_imgs = []
        if not self.hist:
            self._empty_state(self.cont)
            return
        grid = tk.Frame(self.cont, bg=BG)
        grid.pack(fill="x")
        for i in range(4):
            grid.columnconfigure(i, weight=1, uniform="cw")
        for i, e in enumerate(self.hist[:4]):
            self._recent_card(grid, e).grid(row=0, column=i, sticky="new",
                                            padx=(0 if i == 0 else px(6), 0 if i == 3 else px(6)))

    def _recent_card(self, parent, e):
        card = Card(parent, pad=8, radius=18)
        b = card.body
        art = tk.Canvas(b, height=px(132), bg=CARD, highlightthickness=0, cursor="hand2")
        art.pack(fill="x")
        title = tk.Label(b, text=e["title"], font=(UI, 10, "bold"), bg=CARD, fg=TXT, anchor="w")
        title.pack(fill="x", padx=px(4), pady=(px(8), 0))
        dur, pos = e.get("dur") or 0, e.get("pos") or 0
        left = f"{max(1, int((dur - pos) // 60))} min left" if dur else f"at {int(pos // 60)}:{int(pos % 60):02d}"
        sub = tk.Label(b, text=left, font=(UI, 9), bg=CARD, fg=DIM, anchor="w")
        sub.pack(fill="x", padx=px(4), pady=(0, px(4)))
        state = dict(size=None, thumb=None)

        def paint(w=None):
            w = w or art.winfo_width()
            h = px(132)
            if w < 20:
                return
            state["size"] = w
            art.delete("all")
            rad = max(px(3), int(px(13) * CORNER))
            if Image is not None:
                if state["thumb"]:
                    try:
                        im = Image.open(state["thumb"]).convert("RGB")
                        s = max(w / im.width, h / im.height)
                        im = im.resize((max(w, int(im.width * s)), max(h, int(im.height * s))), Image.LANCZOS)
                        im = im.crop(((im.width - w) // 2, (im.height - h) // 2, (im.width - w) // 2 + w,
                                      (im.height - h) // 2 + h))
                    except OSError:
                        im = None
                else:
                    im = None
                if im is None:
                    im = pil_gradient(w, h, on_glass(mix(ACC, CARD, 0.45)), on_glass(mix(ACC2, CARD, 0.6)))
                if dur:  # progress bar along the bottom
                    d = ImageDraw.Draw(im)
                    bh = px(4)
                    d.rectangle((0, h - bh, w, h), fill=(0, 0, 0))
                    fw = int(w * min(1.0, pos / dur))
                    for x in range(fw):
                        d.line((x, h - bh, x, h), fill=tuple(_rgb(mix(ACC, ACC2, x / max(1, w)))))
                im = pil_rounded(im, rad, on_glass(CARD))
                tkimg = ImageTk.PhotoImage(im)
                self._cont_imgs.append(tkimg)
                art.create_image(0, 0, image=tkimg, anchor="nw")
                if not state["thumb"]:
                    art.create_text(w - px(14), h - px(10), text=self._initials(e["title"]), anchor="se",
                                    font=(UIB, 28, "bold"), fill=on_glass(mix(mix(ACC, ACC2, 0.7), "#ffffff", 0.25)))
                pl = ImageTk.PhotoImage(pil_dot(px(22), "#000000", 110))
                self._cont_imgs.append(pl)
                art.create_image(w // 2, h // 2, image=pl)
            else:
                rrect(art, 0, 0, w - 1, h - 1, rad, fill=ACC, outline=ACC)
            art.create_text(w // 2 + px(2), h // 2, text="\uE768", font=(ICON, 14), fill="#ffffff")
            kind = source_kind(e["path"])
            f = tkfont.Font(family=UI, size=7, weight="bold")
            bw = f.measure(kind) + px(14)
            rrect(art, px(8), px(8), px(8) + bw, px(8) + px(20), px(5), fill="#000000", outline="#000000")
            art.create_text(px(8) + bw // 2, px(18), text=kind, font=f, fill="#ffffff")

        art.bind("<Configure>", lambda ev: paint(ev.width) if ev.width != state["size"] else None)
        play = lambda ev=None: self.play(e["path"])
        menu = tk.Menu(self, tearoff=0)
        menu.add_command(label="Play", command=play)
        menu.add_command(label="Remove from Continue watching", command=lambda: self._forget(e["path"]))
        for w in (card, b, art, title, sub):
            w.bind("<Button-1>", play)
            w.bind("<Button-3>", lambda ev: menu.tk_popup(ev.x_root, ev.y_root))
            w.configure(cursor="hand2")
        for w in (card, b, title, sub, art):
            w.bind("<Enter>", lambda ev: card.set_outline(ACC), add="+")
            w.bind("<Leave>", lambda ev: card.set_outline(None), add="+")

        if Image is not None and os.path.isfile(e["path"]):
            def work():
                t = thumbnail(e["path"], pos)
                if t:
                    self.call_soon(lambda: (state.update(thumb=t), paint()) if art.winfo_exists() else None)
            threading.Thread(target=work, daemon=True).start()
        return card

    @staticmethod
    def _initials(title):
        words = [w for w in re.split(r"[\s._\-]+", title or "") if w and w[0].isalnum()]
        return "".join(w[0].upper() for w in words[:2]) or "▶"

    def _forget(self, path):
        self.hist[:] = [e for e in self.hist if e["path"] != path]
        save_hist(self.hist)
        self._fill_continue()

    # (5) empty state: how to get started
    def _empty_state(self, parent):
        card = Card(parent, radius=22, pad=26)
        card.pack(fill="x")
        b = card.body
        top = tk.Frame(b, bg=CARD)
        top.pack(fill="x")
        size = px(76)
        circ = tk.Canvas(top, width=size, height=size, bg=CARD, highlightthickness=0)
        circ.pack(side="left", anchor="n")
        if Image is not None:
            ss = 4
            m = Image.new("L", (size * ss, size * ss), 0)
            ImageDraw.Draw(m).ellipse((0, 0, size * ss - 1, size * ss - 1), fill=255)
            m = m.resize((size, size), Image.LANCZOS)
            base = Image.new("RGB", (size, size), on_glass(CARD))
            base.paste(pil_gradient(size, size, on_glass(ACC), on_glass(ACC2)), (0, 0), m)
            self._cont_imgs.append(ImageTk.PhotoImage(base))
            circ.create_image(0, 0, image=self._cont_imgs[-1], anchor="nw")
        else:
            circ.create_oval(0, 0, size, size, fill=ACC, outline="")
        circ.create_text(size // 2, size // 2, text="\uE8B2", font=(ICON, 22), fill="#ffffff")
        txt = tk.Frame(top, bg=CARD)
        txt.pack(side="left", fill="x", expand=True, padx=(px(20), 0))
        tk.Label(txt, text="Nothing to continue yet", font=(UIB, 14, "bold"), bg=CARD, fg=TXT).pack(anchor="w")
        tk.Label(txt, text="Videos you start show up here, so you can pick up right where you stopped.",
                 font=(UI, 10), bg=CARD, fg=DIM).pack(anchor="w", pady=(px(2), px(12)))
        btns = tk.Frame(txt, bg=CARD)
        btns.pack(anchor="w")
        Pill(btns, "Open & play video", self.play, bg=CARD, primary=True, icon="\uE768", font_size=10, padx=18,
             pady=9).pack(side="left")
        Pill(btns, "Set up for Stremio", lambda: self.show_page("Player"), bg=CARD, icon="\uE713", font_size=10,
             padx=16, pady=9).pack(side="left", padx=px(10))

        tk.Frame(b, bg=LINE, height=1).pack(fill="x", pady=(px(22), px(16)))
        tk.Label(b, text="Watch Stremio with smooth motion", font=(UI, 11, "bold"), bg=CARD, fg=TXT).pack(anchor="w")
        steps = tk.Frame(b, bg=CARD)
        steps.pack(fill="x", pady=(px(10), 0))
        for i, (head, note) in enumerate((
                ("Make FlowFrame the default", "Player page → Make FlowFrame the default (.m3u)"),
                ("Pick the M3U playlist player", "Stremio → Settings → Player → external player"),
                ("Play any movie", "It opens here, smooth and in sync"))):
            steps.columnconfigure(i, weight=1, uniform="st")
            st = tk.Frame(steps, bg=CHIP, padx=px(12), pady=px(12))
            st.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else px(5), 0 if i == 2 else px(5)))
            dot = tk.Canvas(st, width=px(30), height=px(30), bg=CHIP, highlightthickness=0)
            dot.pack(side="left", anchor="n")
            if Image is not None:
                self._cont_imgs.append(ImageTk.PhotoImage(pil_dot(px(15), mix(ACC, ACC2, i / 2))))
                dot.create_image(px(15), px(15), image=self._cont_imgs[-1])
            else:
                dot.create_oval(0, 0, px(30), px(30), fill=ACC, outline="")
            dot.create_text(px(15), px(15), text=str(i + 1), font=(UI, 10, "bold"), fill="#ffffff")
            t = tk.Frame(st, bg=CHIP)
            t.pack(side="left", fill="x", expand=True, padx=(px(10), 0))
            tk.Label(t, text=head, font=(UI, 9, "bold"), bg=CHIP, fg=TXT, anchor="w").pack(fill="x")
            tk.Label(t, text=note, font=(UI, 8), bg=CHIP, fg=DIM, anchor="w", justify="left",
                     wraplength=px(210)).pack(fill="x")

    def _gradient(self, c, w, h):
        c.delete("all")
        steps = max(1, w // 4)
        for i in range(steps):
            x = i * w / steps
            c.create_rectangle(x, 0, x + w / steps + 1, h, fill=mix(ACC, ACC2, i / steps), width=0)

    # ----- player page: default apps -----
    def _build_default_player_card(self, page):
        self._section_title(page.inner, "Default video player")
        card = Card(page.inner)
        card.pack(fill="x", padx=px(28), pady=(0, px(6)))
        tk.Label(card.body, text="Open movies from Stremio and video files directly in FlowFrame.",
                 font=(UI, 9), bg=CARD, fg=DIM).pack(anchor="w", pady=(0, px(10)))
        self.def_rows = {}
        for ext, label in ((".m3u", "Stremio playlists (.m3u)"), (".mkv", "MKV videos"), (".mp4", "MP4 videos"),
                           (".avi", "AVI videos"), (".webm", "WebM videos")):
            r = tk.Frame(card.body, bg=CARD)
            r.pack(fill="x", pady=px(4))
            tk.Label(r, text=label, font=(UI, 10), bg=CARD, fg=TXT, width=26, anchor="w").pack(side="left")
            icon = tk.Label(r, text="", font=(ICON, 10), bg=CARD)
            icon.pack(side="left")
            name = tk.Label(r, text="", font=(UI, 10, "bold"), bg=CARD)
            name.pack(side="left", padx=px(8))
            self.def_rows[ext] = (icon, name)
        btns = tk.Frame(card.body, bg=CARD)
        btns.pack(fill="x", pady=(px(14), 0))
        Pill(btns, "Make FlowFrame the default", self.make_default, bg=CARD, primary=True, icon="\uE734",
             font_size=10, padx=18, pady=9).pack(side="left")
        Pill(btns, "Refresh", self._refresh_defaults, bg=CARD, icon="\uE72C", font_size=10, padx=16, pady=9).pack(
            side="left", padx=px(10))
        Pill(btns, "Remove FlowFrame", self.remove_default, bg=CARD, icon="\uE74D", font_size=10, padx=16,
             pady=9).pack(side="left")

    def _refresh_defaults(self):
        for ext, (icon, name) in self.def_rows.items():
            try:
                who, ours = default_handler(ext)
            except OSError:
                who, ours = "Unknown", False
            icon.config(text="\uE73E" if ours else "\uE7BA", fg=OK if ours else WARN)
            name.config(text=who, fg=OK if ours else TXT)

    def make_default(self):
        try:
            register_file_types()
        except OSError as e:
            messagebox.showerror("FlowFrame", f"Could not register file types:\n{e}")
            return
        messagebox.showinfo("FlowFrame", "FlowFrame is registered as a video player.\n\n"
                            "Windows now opens its Default apps page: click \"Set default\" "
                            "(or pick FlowFrame for .m3u, .mkv and .mp4), then come back and press Refresh.")
        open_default_apps_page()

    def remove_default(self):
        if messagebox.askyesno("FlowFrame", "Remove FlowFrame from the list of video players?\n"
                                            "Windows will go back to its own player for these files."):
            unregister_file_types()
            self._refresh_defaults()

    # ----- convert page -----
    def _build_convert_card(self, page):
        self._section_title(page.inner, "File")
        card = Card(page.inner)
        card.pack(fill="x", padx=px(28), pady=(0, px(28)))
        self.conv_name = tk.Label(card.body, text="Choose a video to make a smooth copy of it.", font=(UI, 10),
                                  bg=CARD, fg=DIM, anchor="w")
        self.conv_name.pack(fill="x")
        self.progress = tk.Canvas(card.body, height=px(10), bg=CARD, highlightthickness=0)
        self.progress.pack(fill="x", pady=px(14))
        self.progress.bind("<Configure>", lambda e: self._set_progress(self._prog[0], self._prog[1]))
        self._prog = (0.0, "")
        self.progress_txt = tk.Label(card.body, text="", font=(UI, 9), bg=CARD, fg=DIM, anchor="w")
        self.progress_txt.pack(fill="x")
        btns = tk.Frame(card.body, bg=CARD)
        btns.pack(fill="x", pady=(px(12), 0))
        Pill(btns, "Choose video & convert", self.convert, bg=CARD, primary=True, icon="\uE8E5", font_size=10,
             padx=18, pady=9).pack(side="left")
        self.open_folder_btn = Pill(btns, "Open output folder", self.open_output_folder, bg=CARD, icon="\uE838",
                                    font_size=10, padx=16, pady=9)
        self.last_output = None

    # ----- profiles / state -----
    def _paint_profile(self, name):
        for p, c in self.prof_cards.items():
            c.set_outline(ACC if p == name else None)
        self.custom_note.config(text="Custom settings — pick a profile to reset" if name == "Custom" else "")
        self.cfg["profile"] = name
        self._sync_quick()

    def pick_profile(self, name):
        for k, v in PROFILES.get(name, {}).items():
            if k in self.controls:
                self._set(k, v)
        self._paint_profile(name)
        self.save(reload_engine=True)

    def _on_switch(self):
        self.cfg["enabled"] = self.switch.value
        self._paint_state()
        self.save(reload_engine=True)
        self._sync_quick()

    def _paint_state(self):
        on = self.cfg["enabled"]
        self.state_lbl.config(text="On · " + self.cfg.get("profile", "") if on else "Off", fg=ACC if on else DIM)

    def _changed(self, key):
        if key in PROFILE_KEYS:
            self._paint_profile("Custom")
        self.cfg[key] = self._get(key)
        live = {"audio_delay": ("audio-delay", self.cfg["audio_delay"] / 1000.0),
                "video_sync": ("video-sync", self.cfg["video_sync"]),
                "fullscreen": ("fullscreen", self.cfg["fullscreen"]),
                "ontop": ("ontop", self.cfg["ontop"]),
                "sub_on": ("sub-visibility", self.cfg["sub_on"])}
        if key in live:
            self.mpv_async("set_property", *live[key])
        if key == "stats":
            self._apply_stats(self.cfg["stats"])
        if key == "processing":
            self.mpv_async("set_property", "hwdec", self._hwdec())
            self._paint_gpu()
            self._gpu_test()
        if key == "rife_model":
            self._paint_gpu()
            self._gpu_test()
        if key == "autosync":
            self.mpv_async("script-message", "flowframe-autosync", "yes" if self.cfg["autosync"] else "no")
        if key == "autostart":
            try:
                set_autostart(self.cfg["autostart"])
            except OSError as e:
                messagebox.showerror("FlowFrame", f"Could not change Windows startup:\n{e}")
        self.save(reload_engine=key in ENGINE_KEYS)
        self._sync_quick()

    def _write_cfg(self):
        os.makedirs(CFG_DIR, exist_ok=True)
        with open(CFG_PATH, "w", encoding="utf-8") as f:
            json.dump(self.cfg, f, indent=2)

    def save(self, reload_engine=False):
        for key in self.controls:
            self.cfg[key] = self._get(key)
        self.cfg["enabled"] = self.switch.value
        self.cfg["overlap"] = int(self.cfg["blksize"]) // 2
        self._write_cfg()
        self._paint_state()
        if reload_engine:
            self._reload_player()
        self._update_tray()

    # ----- player -----
    def _player_running(self):
        return self.mpv_proc is not None and self.mpv_proc.poll() is None

    def _reload_player(self):
        if self._player_running():
            # same filter string would be ignored by mpv, so remove and re-add to re-read settings
            self.mpv_async("vf", "remove", "@ff")
            self.mpv_async("vf", "add", vf_string())
            self.mpv_async("show-text", "FlowFrame: " + ("ON · " + self.cfg["profile"] if self.cfg["enabled"] else "OFF"),
                      1500)

    def resync(self):
        self.mpv_async("script-message", "flowframe-resync")

    def reset_delay(self):
        self._set("audio_delay", 0)
        self._changed("audio_delay")

    def _toggle_stats(self):
        self._apply_stats(not self.cfg.get("stats"))

    def _apply_stats(self, on, from_player=False):
        """One switch for the stats overlay: Home button, Player page setting and the button on the video."""
        self.cfg["stats"] = bool(on)
        if "stats" in self.controls:
            self._set("stats", bool(on))
        self._write_cfg()
        try:
            self.stats_btn.set_selected(bool(on))
        except (tk.TclError, AttributeError):
            pass
        if not from_player:
            self.mpv_async("script-message", "flowframe-stats", "yes" if on else "no")

    def _hwdec(self):
        return "no" if self.cfg.get("processing") == "cpu" else "auto-copy"

    def _mpv_args(self):
        c = self.cfg
        a = [f"--hwdec={self._hwdec()}", f"--video-sync={c['video_sync']}", f"--audio-delay={c['audio_delay'] / 1000.0}",
             "--force-window=yes", "--keep-open=yes", f"--save-position-on-quit={'yes' if c['resume'] else 'no'}",
             f"--fullscreen={'yes' if c['fullscreen'] else 'no'}", f"--ontop={'yes' if c['ontop'] else 'no'}",
             f"--sub-visibility={'yes' if c['sub_on'] else 'no'}",
             f"--script-opts=flowframe_autosync-enabled={'yes' if c['autosync'] else 'no'},"
             f"flowframe_stats-enabled={'yes' if c.get('stats') else 'no'}",
             f"--input-ipc-server={PIPE}", f"--vf={vf_string()}", f"--input-conf={INPUT_CONF}",
             f"--script={AUTOSYNC}", f"--script={STATS_LUA}", "--title=${media-title} — FlowFrame"]
        if c["alang"]:
            a.append(f"--alang={c['alang']}")
        if c["slang"]:
            a.append(f"--slang={c['slang']}")
        return a

    def play(self, path=None):
        path = path or filedialog.askopenfilename(title="Open video", filetypes=[
            ("Video", " ".join("*" + e for e in VIDEO_EXTS)), ("All files", "*.*")])
        if not path:
            return
        if not os.path.exists(MPV):
            messagebox.showerror("FlowFrame", f"Player not found:\n{MPV}")
            return
        self.save()
        if self._player_running():
            self.mpv_async("loadfile", path)
            return
        self.mpv_proc = subprocess.Popen([MPV, path] + self._mpv_args(), env=engine_env())

    def _poll(self):
        def work():
            if not self._player_running():
                return None
            return {k: mpv_query("get_property", p, timeout=0.8) for k, p in (
                ("src", "container-fps"), ("out", "estimated-vf-fps"), ("sync", "avsync"),
                ("drop", "frame-drop-count"), ("vf", "vf"), ("title", "media-title"),
                ("w", "video-params/w"), ("h", "video-params/h"), ("pause", "pause"),
                ("stats", "user-data/flowframe-stats"),
                ("path", "path"), ("pos", "time-pos"), ("dur", "duration"))}

        def done(d):
            try:
                show(d)
            except tk.TclError:  # the page was rebuilt (theme change) while we were asking mpv
                pass
            self.after(1000, self._poll)

        def show(d):
            self._track(d)
            if d is None:
                self.now_lbl.config(text="Nothing playing — open a video or play one from Stremio")
                self.badge.config(text="")
                self.big_src.config(text="—")
                self.big_out.config(text="—")
                for k in self.chip:
                    self.chip[k].config(text="—", fg=TXT)
                self.chip["prof"].config(text=self.cfg.get("profile", ""))
            else:
                active = any(f.get("label") == "ff" and f.get("enabled", True) for f in (d["vf"] or []))
                title = self._title(d.get("path"), d["title"]) if d.get("path") else (d["title"] or "")
                self.now_lbl.config(text=(title[:80] + "…") if len(title) > 80 else title or "Playing")
                state = "PAUSED" if d["pause"] else ("SMOOTH" if active and self.cfg["enabled"] else "ORIGINAL")
                self.badge.config(text="● " + state, fg=ACC if state == "SMOOTH" else DIM)
                self.big_src.config(text=f"{d['src']:.3f}" if isinstance(d["src"], float) else "—")
                self.big_out.config(text=f"{d['out']:.2f}" if isinstance(d["out"], float) else "—",
                                    fg=ACC if active and self.cfg["enabled"] else DIM)
                if isinstance(d["sync"], float):
                    ms = d["sync"] * 1000
                    self.chip["sync"].config(text=f"A-V {ms:+.0f} ms", fg=OK if abs(ms) < 45 else BAD)
                else:
                    self.chip["sync"].config(text="A-V —", fg=TXT)
                self.chip["drop"].config(text=f"{d['drop'] or 0} dropped", fg=WARN if d["drop"] else TXT)
                self.chip["res"].config(text=f"{d['w']}×{d['h']}" if d["w"] else "—")
                if isinstance(d.get("stats"), bool) and d["stats"] != bool(self.cfg.get("stats")):
                    self._apply_stats(d["stats"], from_player=True)  # switched with the button on the video
                self.chip["prof"].config(text=self.cfg.get("profile", ""))

        threading.Thread(target=lambda: self.call_soon(done, work()), daemon=True).start()

    def _title(self, path, media_title):
        """Clean name for what is playing: movie name, or 'Show S02 E05'. Streams are asked for their file name once."""
        if re.match(r"^https?://", path or "") and path not in self._names:
            self._names[path] = None

            def ask():
                name = name_from_server(path)
                self.call_soon(lambda: self._got_name(path, name))
            threading.Thread(target=ask, daemon=True).start()
        old = next((e.get("title") for e in self.hist if e["path"] == path), None)
        t = best_title(self._names.get(path), name_in_url(path), media_title, old) or "Stremio video"
        want = (path, t if t != "Stremio video" else "")
        if path and self._shown_title != want:  # the player window shows the clean name too ("" = its own)
            self._shown_title = want
            self.mpv_async("set_property", "force-media-title", want[1])
        return t

    def _name_history(self, got):
        changed = False
        for e in self.hist:
            t = best_title(got.get(e["path"]))
            if t:
                e["title"], changed = t, True
        if changed:
            save_hist(self.hist)
            self._fill_continue()

    def _got_name(self, path, name):
        self._names[path] = name

    def _track(self, d):
        """Keep the Continue watching list up to date from the running player."""
        now = None
        if d and d.get("path") and isinstance(d.get("pos"), (int, float)):
            now = (d["path"], self._title(d["path"], d.get("title")), float(d["pos"]),
                   float(d["dur"]) if isinstance(d.get("dur"), (int, float)) else 0.0)
        prev = self._now
        if prev and (now is None or now[0] != prev[0]):  # stopped, or another video started
            remember(self.hist, *prev)
            save_hist(self.hist)
            self._fill_continue()
        self._now = now
        self._hist_tick += 1
        if now and self._hist_tick % 10 == 0:  # also save while playing, in case of a crash
            h = [dict(e) for e in self.hist]
            remember(h, *now)
            save_hist(h)

    # ----- conversion -----
    def _set_progress(self, frac, text):
        self._prog = (frac, text)
        c = self.progress
        c.delete("all")
        w, h = c.winfo_width(), px(10)
        rrect(c, 0, 0, w - 1, h - 1, h // 2, fill=CHIP, outline=CHIP)
        fw = int(w * max(0.0, min(frac, 1.0)))
        if fw > h:
            rrect(c, 0, 0, fw, h - 1, h // 2, fill=ACC, outline=ACC)
        self.progress_txt.config(text=text)

    def convert(self):
        if self.converting:
            messagebox.showinfo("FlowFrame", "A conversion is already running.")
            return
        src = filedialog.askopenfilename(title="Video to convert", filetypes=[
            ("Video", " ".join("*" + e for e in VIDEO_EXTS if not e.startswith(".m3u"))), ("All files", "*.*")])
        if not src:
            return
        ext = "." + self.cfg["conv_format"]
        dst = filedialog.asksaveasfilename(title="Save smooth video as", defaultextension=ext,
                                           initialfile=os.path.splitext(os.path.basename(src))[0] + "_smooth" + ext,
                                           filetypes=[("Video", "*" + ext)])
        if not dst:
            return
        self.save()
        self.show_page("Convert")
        self.converting = True
        self.conv_name.config(text=os.path.basename(src) + "  →  " + os.path.basename(dst), fg=TXT)
        self._set_progress(0, "Indexing video…")
        self.open_folder_btn.pack_forget()
        threading.Thread(target=self._convert_worker, args=(src, dst), daemon=True).start()

    def _convert_worker(self, src, dst):
        env = engine_env()
        # .w64 has no 4 GB limit (a 2 h 5.1 movie is ~8 GB of float audio)
        wav = os.path.join(tempfile.gettempdir(), f"flowframe_{os.getpid()}.w64")
        ok, err = False, ""
        try:
            info = source_info(src)
            # audio aligned to the first video frame (engine output 1); may be absent
            a = subprocess.run([VSPIPE, "-o", "1", "-c", "w64", "-a", f"input={src}", ENGINE, wav],
                               env=env, capture_output=True, creationflags=NO_WINDOW)
            has_audio = a.returncode == 0 and os.path.exists(wav) and os.path.getsize(wav) > 1000
            vsp = subprocess.Popen([VSPIPE, "-p", "-c", "y4m", "-a", f"input={src}", ENGINE, "-"], env=env,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=NO_WINDOW)
            mkv = dst.lower().endswith(".mkv")
            cmd = [FFMPEG, "-y", "-v", "error", "-i", "-"]
            if has_audio:
                cmd += ["-i", wav]
            cmd += ["-i", src, "-map", "0:v"]
            if has_audio:
                cmd += ["-map", "1:a", "-c:a", "aac", "-b:a", "384k" if info["channels"] > 2 else "256k"]
            k = "2" if has_audio else "1"
            # keep subtitles, chapters and titles of the original (MKV can hold every subtitle type)
            cmd += ["-map_metadata", k, "-map_chapters", k]
            if mkv and info["subs"]:
                cmd += ["-map", k + ":s?", "-c:s", "copy"]
            if has_audio and info["audio_lang"]:
                cmd += ["-metadata:s:a:0", "language=" + info["audio_lang"]]
            crf = int(self.cfg["conv_quality"])
            if info["deep"]:  # 10-bit / HDR: HEVC Main10 plays on TVs and phones, H.264 10-bit mostly doesn't
                cmd += ["-c:v", "libx265", "-preset", "medium", "-crf", str(crf + 2), "-pix_fmt", "yuv420p10le",
                        "-x265-params", "log-level=error"]
                if not mkv:
                    cmd += ["-tag:v", "hvc1"]
            else:
                cmd += ["-c:v", "libx264", "-preset", "medium", "-crf", str(crf), "-pix_fmt", "yuv420p"]
            for opt, val in info["color"].items():  # keep HDR / colour tags
                cmd += ["-" + opt, val]
            # no -shortest: it would stop at the last subtitle; audio is already aligned to the video
            cmd += ["-max_interleave_delta", "0", dst]
            ff = subprocess.Popen(cmd, stdin=vsp.stdout, stderr=subprocess.PIPE, creationflags=NO_WINDOW)
            vsp.stdout.close()
            start, buf = time.time(), b""
            while True:
                ch = vsp.stderr.read(64)
                if not ch:
                    break
                buf = (buf + ch)[-200:]
                m = re.findall(rb"Frame: (\d+)/(\d+)", buf)
                if m:
                    n, total = int(m[-1][0]), int(m[-1][1])
                    el = time.time() - start
                    eta = el / n * (total - n) if n else 0
                    self.call_soon(self._set_progress, n / total,
                               f"{n:,} / {total:,} frames  ·  {n / el if el else 0:.0f} fps  ·  ~{eta:.0f} s left")
            err = ff.stderr.read().decode(errors="replace")[-300:]
            ok = ff.wait() == 0 and vsp.wait() == 0
        except OSError as e:
            err = str(e)
        finally:
            if os.path.exists(wav):
                os.remove(wav)
        self.converting = False
        self.last_output = dst if ok else None
        self.call_soon(self._convert_done, ok, dst, err)

    def _convert_done(self, ok, dst, err):
        self._set_progress(1.0 if ok else 0.0, ("Done — saved " + os.path.basename(dst)) if ok
                           else ("Conversion failed. " + err))
        if ok:
            self.open_folder_btn.pack(side="left", padx=px(10))
            if self.tray:
                self.tray.notify("Smooth copy saved: " + os.path.basename(dst), "FlowFrame")

    def open_output_folder(self):
        if self.last_output:
            subprocess.Popen(["explorer", "/select,", os.path.normpath(self.last_output)])

    # ----- tray -----
    def _start_tray(self):
        if pystray is None:
            return
        M = pystray.MenuItem

        def ui(fn):
            return lambda icon, item: self.call_soon(fn)

        prof_items = [M(p, ui(lambda p=p: self.pick_profile(p)), checked=lambda item, p=p: self.cfg["profile"] == p,
                        radio=True) for p in PROFILES]
        self.tray = pystray.Icon("FlowFrame", self._icon_img.resize((64, 64)), "FlowFrame", menu=pystray.Menu(
            M("Show FlowFrame", ui(self.show), default=True),
            M("Frame interpolation", ui(lambda: (self.switch.toggle())), checked=lambda item: self.cfg["enabled"]),
            M("Profile", pystray.Menu(*prof_items)),
            pystray.Menu.SEPARATOR,
            M("Open & play video…", ui(self.play)),
            M("Re-sync audio/video", ui(self.resync)),
            M("Convert file…", ui(self.convert)),
            pystray.Menu.SEPARATOR,
            M("Exit", ui(self.quit_app)),
        ))
        self.tray.run_detached()

    def _update_tray(self):
        if self.tray:
            self.tray.title = "FlowFrame · " + ("ON · " + self.cfg["profile"] if self.cfg["enabled"] else "OFF")
            self.tray.update_menu()

    def show(self):
        self.deiconify()
        self.lift()
        self.focus_force()

    def on_close(self):
        if self.tray and self.cfg.get("tray", True):
            self.withdraw()
            self.tray.notify("FlowFrame keeps running in the tray.", "FlowFrame")
        else:
            self.quit_app()

    def _start_single_instance_server(self):
        try:
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv.bind(("127.0.0.1", SINGLE_PORT))
            srv.listen(4)
        except OSError:
            return

        def loop():
            while True:
                try:
                    conn, _ = srv.accept()
                    with conn:
                        data = conn.makefile("rb").readline().decode("utf-8", "replace").strip()
                    self.call_soon(lambda d=data: self.play(d) if d and os.path.exists(d) else self.show())
                except OSError:
                    return

        threading.Thread(target=loop, daemon=True).start()

    def quit_app(self):
        if self._now:
            remember(self.hist, *self._now)
            save_hist(self.hist)
        self._timer_res(False)
        if self.tray:
            self.tray.stop()
        self.destroy()


if __name__ == "__main__":
    arg = sys.argv[1] if len(sys.argv) > 1 else ""
    if arg == "--register":
        register_file_types()
        sys.exit(0)
    if arg == "--unregister":
        unregister_file_types()
        sys.exit(0)
    file_arg = arg if arg and os.path.exists(arg) else ""
    if hand_to_running_app(file_arg):  # already running: play there (or just show its window)
        sys.exit(0)
    app = App()
    if (file_arg or arg == "--tray") and app.tray and app.cfg.get("tray", True):
        app.withdraw()  # opened from a file / Stremio / Windows startup: stay in the tray
    if file_arg:
        app.after(300, lambda: app.play(file_arg))
    app.mainloop()
