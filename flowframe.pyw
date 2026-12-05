"""FlowFrame - free real-time frame interpolation (MVTools / RIFE engine, mpv player).

Control centre with live playback stats, profiles, player settings, default-player setup,
tray icon, single-instance file hand-off and file conversion.
"""
import json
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
    import pystray
    from PIL import Image, ImageDraw
except ImportError:  # tray icon is optional
    pystray = None

APP_DIR = os.path.dirname(os.path.abspath(__file__))
RUNTIME = os.path.join(APP_DIR, "runtime")
ENGINE = os.path.join(APP_DIR, "engine", "flowframe.vpy")
INPUT_CONF = os.path.join(APP_DIR, "engine", "input.conf")
AUTOSYNC = os.path.join(APP_DIR, "engine", "autosync.lua")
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
    "fullscreen": False, "ontop": False, "resume": True, "hwdec": "auto-copy", "alang": "", "slang": "",
    "sub_on": True, "autostart": False, "autosync": True,
    # convert
    "conv_format": "mkv", "conv_quality": 17,
    "theme": "Aurora",
    # which app plays videos: "flowframe" (smooth) or another player's id / "custom"
    "player": "flowframe", "player_exe": "",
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
        ("Processing", [
            ("downscale", "Decrease frame size", "Process at lower resolution for speed",
             [(0, "Off"), (1080, "1080p"), (720, "720p"), (576, "576p")]),
            ("auto_4k", "4K videos", "Lighter settings keep 4K at full speed",
             [(True, "Auto lighter settings"), (False, "Use profile as-is")]),
            ("threads", "Processing threads", "Auto uses every core",
             [(0, "Auto"), (4, "4"), (8, "8"), (12, "12"), (16, "16")]),
        ]),
    ],
    "Player": [
        ("Playback", [
            ("fullscreen", "Start in fullscreen", "Videos open fullscreen", ON_OFF),
            ("ontop", "Always on top", "Player stays above other windows", ON_OFF),
            ("resume", "Resume where I stopped", "Remembers the position of each video", ON_OFF),
            ("hwdec", "Hardware decoding", "GPU decodes the video, CPU interpolates",
             [("auto-copy", "Auto"), ("no", "Off")]),
        ]),
        ("Languages & subtitles", [
            ("alang", "Preferred audio language", "e.g. hin,eng  (blank = file default)", "text"),
            ("sub_on", "Subtitles", "Show subtitles when available", ON_OFF),
            ("slang", "Preferred subtitle language", "e.g. eng,hin", "text"),
        ]),
        ("App", [
            ("theme", "Theme", "Colour combination of FlowFrame",
             [(t, t) for t in ("Aurora", "Teal", "Sunset", "Ocean", "Light")]),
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
            ("engine", "Engine", "RIFE AI is best quality but slow on this GPU",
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
                              "auto_4k", "threads", "overlap"}
NAV = [("Home", "\uE80F"), ("Interpolation", "\uE714"), ("Performance", "\uE9D9"), ("Player", "\uE768"),
       ("Audio & Sync", "\uE767"), ("Convert", "\uE8AB")]
PAGE_SUB = {
    "Home": "Your smooth-motion control centre",
    "Interpolation": "How new in-between frames are made",
    "Performance": "Keep playback real-time on any video",
    "Player": "Default player, playback and languages",
    "Audio & Sync": "Lip-sync stays locked automatically",
    "Convert": "Save a smooth high-fps copy of a video",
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
BG = NAVBG = CARD = CHIP = LINE = TXT = DIM = FAINT = ACC = ACC2 = ACC_FG = NAVSEL = NAVHOV = SWCARD = OFF = ""
OK = WARN = BAD = ""


def apply_theme(name):
    globals().update(THEMES.get(name, THEMES["Aurora"]))


apply_theme("Aurora")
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


def register_file_types():
    """Register FlowFrame as a video player for the current user (HKCU only, fully reversible)."""
    import winreg
    make_icon_file()
    cmd = f'"{_pythonw()}" "{os.path.abspath(__file__)}" "%1"'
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
        return "FlowFrame", True
    if not prog:
        return "Not set", False
    if "vlc" in p:
        return "VLC", False
    if p.startswith("appx") or "wmp" in p or "zune" in p:
        return "Windows Media Player", False
    return prog.split("\\")[-1].split(".")[0], False


KNOWN_PLAYERS = [  # id, name, candidate paths (first that exists wins)
    ("vlc", "VLC", [r"%ProgramFiles%\VideoLAN\VLC\vlc.exe", r"%ProgramFiles(x86)%\VideoLAN\VLC\vlc.exe"]),
    ("mpc-hc", "MPC-HC", [r"%ProgramFiles%\MPC-HC\mpc-hc64.exe", r"%ProgramFiles(x86)%\MPC-HC\mpc-hc.exe",
                          r"%ProgramFiles(x86)%\K-Lite Codec Pack\MPC-HC64\mpc-hc64.exe",
                          r"%ProgramFiles%\K-Lite Codec Pack\MPC-HC64\mpc-hc64.exe"]),
    ("mpc-be", "MPC-BE", [r"%ProgramFiles%\MPC-BE x64\mpc-be64.exe", r"%ProgramFiles%\MPC-BE\mpc-be64.exe",
                          r"%ProgramFiles(x86)%\MPC-BE\mpc-be.exe"]),
    ("potplayer", "PotPlayer", [r"%ProgramFiles%\DAUM\PotPlayer\PotPlayerMini64.exe",
                                r"%ProgramFiles%\PotPlayer\PotPlayerMini64.exe",
                                r"%ProgramFiles(x86)%\DAUM\PotPlayer\PotPlayerMini.exe"]),
    ("kmplayer", "KMPlayer", [r"%ProgramFiles%\KMPlayer 64X\KMPlayer64.exe",
                              r"%ProgramFiles(x86)%\The KMPlayer\KMPlayer.exe"]),
    ("wmp", "Windows Media Player", [r"%ProgramFiles%\Windows Media Player\wmplayer.exe",
                                     r"%ProgramFiles(x86)%\Windows Media Player\wmplayer.exe"]),
]


def find_players():
    """[(id, name, exe)] of the video players installed on this PC."""
    found = []
    for pid, name, paths in KNOWN_PLAYERS:
        for path in paths:
            path = os.path.expandvars(path)
            if os.path.isfile(path):
                found.append((pid, name, path))
                break
    return found


def open_default_apps_page():
    os.startfile("ms-settings:defaultapps?registeredAppUser=FlowFrame")


def set_autostart(on):
    import winreg
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
        if on:
            winreg.SetValueEx(k, "FlowFrame", 0, winreg.REG_SZ,
                              f'"{_pythonw()}" "{os.path.abspath(__file__)}" --tray')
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


class Card(tk.Canvas):
    """Rounded card; put widgets in .body"""

    def __init__(self, master, fill=None, pad=20, radius=16, outer=None, outline=None):
        fill, outer = fill or CARD, outer or BG
        super().__init__(master, bg=outer, highlightthickness=0, height=10)
        self.fill, self.pad, self.radius, self.outline = fill, px(pad), px(radius), outline
        self.body = tk.Frame(self, bg=fill)
        self.win = self.create_window(self.pad, self.pad, window=self.body, anchor="nw")
        self.body.bind("<Configure>", self._sync)
        self.bind("<Configure>", self._sync)

    def set_outline(self, color):
        self.outline = color
        self._sync()

    def _sync(self, _=None):
        w = self.winfo_width()
        h = self.body.winfo_reqheight() + 2 * self.pad
        if int(float(self.cget("height"))) != h:
            self.configure(height=h)
        self.itemconfigure(self.win, width=max(1, w - 2 * self.pad))
        self.delete("bg")
        rrect(self, 1, 1, w - 2, h - 2, self.radius, fill=self.fill, outline=self.outline or self.fill,
              width=px(2) if self.outline else 1, tags="bg")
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
        rrect(self, 0, 0, self.w - 1, self.h - 1, self.h // 2, fill=fill, outline=fill)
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

    def __init__(self, master, options, value, on_change, bg=None, per_row=5):
        bg = bg or CARD
        super().__init__(master, bg=bg)
        self.options, self.on_change, self.cells = options, on_change, {}
        row = None
        for i, (val, text) in enumerate(options):
            if i % per_row == 0:  # flow layout: each row packs its own pills, so widths don't leave gaps
                row = tk.Frame(self, bg=bg)
                row.pack(anchor="w")
            p = Pill(row, text, lambda v=val: self.pick(v), bg=bg)
            p.pack(side="left", padx=(0, px(6)), pady=px(3))
            self.cells[self._k(val)] = p
        self.set(value)

    @staticmethod
    def _k(v):
        return f"{type(v).__name__}:{v}"

    def set(self, value):
        if self._k(value) not in self.cells:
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
        c = ACC if self.value else OFF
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
            rrect(self, 0, 0, w - 1, h - 1, px(10), fill=NAVSEL if self.active else NAVHOV, outline="")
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
        K = self.winfo_fpixels("1i") / 96.0  # display scaling (1.0 = 100%, 1.5 = 150%)
        self.title("FlowFrame")
        self.geometry(f"{px(1180)}x{px(760)}")
        self.minsize(px(1040), px(620))
        self.configure(bg=BG)
        self.cfg = load_cfg()
        apply_theme(self.cfg.get("theme", "Aurora"))
        self.configure(bg=BG)
        self.controls, self.pages, self.nav = {}, {}, {}
        self.mpv_proc = None
        self.tray = None
        self.converting = False
        self.current = None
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
        self._start_tray()
        self._start_single_instance_server()
        self.after(800, self._poll)

    def _dark_titlebar(self):
        try:
            self.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(self.winfo_id())
            val = ctypes.c_int(0 if self.cfg.get("theme") == "Light" else 1)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(val), ctypes.sizeof(val))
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
                self._build_player_choice_card(page)
                self._build_default_player_card(page)
            for title, rows in cards:
                self._settings_card(page, title, rows)
            if name == "Audio & Sync":
                self._button_row(page, [("\uE895", "Re-sync now", self.resync, True),
                                        ("\uE72C", "Reset audio delay", self.reset_delay, False)])
            if name == "Convert":
                self._build_convert_card(page)
        self._paint_state()

    def _rebuild(self):
        """Re-create every widget with the new colour theme, keeping the current page."""
        page = self.current
        apply_theme(self.cfg.get("theme", "Aurora"))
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

    # ----- home page -----
    def _build_home(self):
        page = self._page("Home")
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

        self._button_row(page, [("\uE768", "Open & play video", self.play, True),
                                ("\uE8AB", "Convert a file", lambda: self.show_page("Convert"), False),
                                ("\uE895", "Re-sync", self.resync, False)])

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

    def _gradient(self, c, w, h):
        c.delete("all")
        steps = max(1, w // 4)
        for i in range(steps):
            x = i * w / steps
            c.create_rectangle(x, 0, x + w / steps + 1, h, fill=mix(ACC, ACC2, i / steps), width=0)

    # ----- player page: default apps -----
    # ----- which app plays the videos -----
    def _player_name(self):
        pid = self.cfg.get("player", "flowframe")
        if pid == "custom":
            exe = self.cfg.get("player_exe", "")
            return os.path.splitext(os.path.basename(exe))[0] or "Other app"
        return {i: n for i, n, _ in find_players()}.get(pid, "FlowFrame")

    def _external_player(self):
        """exe of the chosen non-FlowFrame player, or None to play in FlowFrame."""
        pid = self.cfg.get("player", "flowframe")
        if pid == "flowframe":
            return None
        if pid == "custom":
            exe = self.cfg.get("player_exe", "")
        else:
            exe = {i: e for i, _, e in find_players()}.get(pid, "")
        if exe and os.path.isfile(exe):
            return exe
        messagebox.showwarning("FlowFrame", f"{self._player_name()} was not found, so this video will play "
                                            "in FlowFrame. Pick another player on the Player page.")
        return None

    def _build_player_choice_card(self, page):
        self._section_title(page.inner, "Play videos in")
        card = Card(page.inner)
        card.pack(fill="x", padx=px(28), pady=(0, px(6)))
        tk.Label(card.body, text="Videos you open (files, Stremio, the Open button) start in this player.",
                 font=(UI, 9), bg=CARD, fg=DIM).pack(anchor="w", pady=(0, px(10)))
        opts = [("flowframe", "FlowFrame · smooth")] + [(i, n) for i, n, _ in find_players()]
        custom = self.cfg.get("player_exe", "")
        opts.append(("custom", (os.path.splitext(os.path.basename(custom))[0] if custom else "Other app") + " …"))
        self.player_pills = Pills(card.body, opts, self.cfg.get("player", "flowframe"), self._on_player_pick,
                                  per_row=4)
        self.player_pills.pack(anchor="w")
        self.player_note = tk.Label(card.body, font=(UI, 9), bg=CARD, anchor="w", justify="left",
                                    wraplength=px(640))
        self.player_note.pack(fill="x", pady=(px(10), 0))
        self._paint_player_note()

    def _on_player_pick(self):
        pid = self.player_pills.value
        if pid == "custom":
            exe = filedialog.askopenfilename(title="Choose a video player", filetypes=[("Programs", "*.exe")],
                                             initialdir=os.environ.get("ProgramFiles", "C:\\"))
            if not exe:  # cancelled: keep the previous choice
                self.player_pills.set(self.cfg.get("player", "flowframe"))
                return
            self.cfg["player_exe"] = os.path.normpath(exe)
            self.cfg["player"] = "custom"
            self._write_cfg()
            self.after(10, self._rebuild)  # refresh the pill text with the program's name
            return
        self.cfg["player"] = pid
        self._write_cfg()
        self._paint_player_note()

    def _paint_player_note(self):
        if self.cfg.get("player", "flowframe") == "flowframe":
            self.player_note.config(fg=OK, font=(UI, 9), text="✓  Motion is smoothed, with auto A/V sync and live settings.")
        else:
            self.player_note.config(fg=WARN, font=(UI, 9),
                                    text=f"⚠  Videos will play in {self._player_name()} as normal, WITHOUT "
                                         "FlowFrame smoothing. To smooth one, use Convert, or switch back here.")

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
            mpv_query("set_property", *live[key])
        if key == "autosync":
            mpv_query("script-message", "flowframe-autosync", "yes" if self.cfg["autosync"] else "no")
        if key == "theme":
            self.cfg["theme"] = self._get("theme")
            self._write_cfg()
            self.after(10, self._rebuild)
            return
        if key == "autostart":
            try:
                set_autostart(self.cfg["autostart"])
            except OSError as e:
                messagebox.showerror("FlowFrame", f"Could not change Windows startup:\n{e}")
        self.save(reload_engine=key in ENGINE_KEYS)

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
            mpv_query("vf", "remove", "@ff")
            mpv_query("vf", "add", vf_string())
            mpv_query("show-text", "FlowFrame: " + ("ON · " + self.cfg["profile"] if self.cfg["enabled"] else "OFF"),
                      1500)

    def resync(self):
        mpv_query("script-message", "flowframe-resync")

    def reset_delay(self):
        self._set("audio_delay", 0)
        self._changed("audio_delay")

    def _mpv_args(self):
        c = self.cfg
        a = [f"--hwdec={c['hwdec']}", f"--video-sync={c['video_sync']}", f"--audio-delay={c['audio_delay'] / 1000.0}",
             "--force-window=yes", "--keep-open=yes", f"--save-position-on-quit={'yes' if c['resume'] else 'no'}",
             f"--fullscreen={'yes' if c['fullscreen'] else 'no'}", f"--ontop={'yes' if c['ontop'] else 'no'}",
             f"--sub-visibility={'yes' if c['sub_on'] else 'no'}",
             f"--script-opts=flowframe_autosync-enabled={'yes' if c['autosync'] else 'no'}",
             f"--input-ipc-server={PIPE}", f"--vf={vf_string()}", f"--input-conf={INPUT_CONF}",
             f"--script={AUTOSYNC}", "--title=${media-title} — FlowFrame"]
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
        exe = self._external_player()
        if exe:  # user chose another player on the Player page
            try:
                subprocess.Popen([exe, path], cwd=os.path.dirname(exe))
            except OSError as e:
                messagebox.showerror("FlowFrame", f"Could not start {self._player_name()}:\n{e}")
            return
        if not os.path.exists(MPV):
            messagebox.showerror("FlowFrame", f"Player not found:\n{MPV}")
            return
        self.save()
        if self._player_running():
            mpv_query("loadfile", path)
            return
        self.mpv_proc = subprocess.Popen([MPV, path] + self._mpv_args(), env=engine_env())

    def _poll(self):
        def work():
            if not self._player_running():
                return None
            return {k: mpv_query("get_property", p, timeout=0.8) for k, p in (
                ("src", "container-fps"), ("out", "estimated-vf-fps"), ("sync", "avsync"),
                ("drop", "frame-drop-count"), ("vf", "vf"), ("title", "media-title"),
                ("w", "video-params/w"), ("h", "video-params/h"), ("pause", "pause"))}

        def done(d):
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
                title = d["title"] or ""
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
                self.chip["prof"].config(text=self.cfg.get("profile", ""))
            self.after(1000, self._poll)

        threading.Thread(target=lambda: self.after(0, done, work()), daemon=True).start()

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
        wav = os.path.join(tempfile.gettempdir(), f"flowframe_{os.getpid()}.wav")
        ok, err = False, ""
        try:
            # audio aligned to the first video frame (engine output 1); may be absent
            a = subprocess.run([VSPIPE, "-o", "1", "-c", "wav", "-a", f"input={src}", ENGINE, wav],
                               env=env, capture_output=True, creationflags=NO_WINDOW)
            has_audio = a.returncode == 0 and os.path.exists(wav) and os.path.getsize(wav) > 1000
            vsp = subprocess.Popen([VSPIPE, "-p", "-c", "y4m", "-a", f"input={src}", ENGINE, "-"], env=env,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=NO_WINDOW)
            cmd = [FFMPEG, "-y", "-v", "error", "-i", "-"]
            if has_audio:
                cmd += ["-i", wav, "-map", "0:v", "-map", "1:a", "-c:a", "aac", "-b:a", "256k"]
            cmd += ["-c:v", "libx264", "-preset", "medium", "-crf", str(self.cfg["conv_quality"]), "-shortest", dst]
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
                    self.after(0, self._set_progress, n / total,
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
        self.after(0, self._convert_done, ok, dst, err)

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
            return lambda icon, item: self.after(0, fn)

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
                    self.after(0, lambda d=data: self.play(d) if d and os.path.exists(d) else self.show())
                except OSError:
                    return

        threading.Thread(target=loop, daemon=True).start()

    def quit_app(self):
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
