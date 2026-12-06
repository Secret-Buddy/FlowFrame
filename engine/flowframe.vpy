# FlowFrame engine - motion-compensated frame interpolation (MVTools / RIFE)
# Used two ways:
#   1) inside mpv:   vf=vapoursynth=flowframe.vpy   (mpv provides video_in, container_fps, display_fps)
#   2) by vspipe:    vspipe -a input=<file> flowframe.vpy -    (file conversion)
import json
import math
import os
import struct
from fractions import Fraction

import vapoursynth as vs

core = vs.core

SETTINGS_PATH = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "FlowFrame", "settings.json")

DEFAULTS = {
    "enabled": True,
    "engine": "mvtools",          # mvtools | rife
    "target": "x2",               # x2 | x2.5 | x3 | x4 | 60 | 120 | 144 | screen | custom
    "custom_fps": 60.0,
    "max_source_fps": 31.0,       # don't interpolate sources already faster than this
    "pel": 2,                     # motion vector precision: 1 = pixel, 2 = half, 4 = quarter
    "blksize": 16,                # motion vector grid
    "overlap": 8,
    "search": 3,                  # 0 onetime 1 nstep 2 log 3 exhaustive 4 hex 5 umh
    "searchparam": 2,             # search radius
    "refine": True,               # second pass with half block size (Recalculate)
    "truemotion": True,
    "mode": "flow",               # flow | block_blend | block_mask | block_static
    "masking": "average",         # off | weakest | weak | average | strong | strongest
    "scene_change": "normal",     # low | normal | high
    "downscale": 0,               # 0 = off, otherwise max frame height during processing
    "threads": 0,                 # 0 = auto
    "rife_model": "rife-v4.6_ensembleFalse",
    "rife_gpu": 0,
    "rife_gpu_threads": 2,
    "auto_4k": True,              # playback: lower the size, then the settings, when the CPU can't keep up
    "processing": "auto",         # auto | cpu | hybrid (GPU decode + CPU interpolation) | gpu (RIFE on the GPU)
}
GPU_PATH = os.path.join(os.path.dirname(SETTINGS_PATH), "gpu.json")  # GPU speed test result, written by the app
HEADROOM = 1.25  # live RIFE must run this much faster than the output frame rate

# Live MVTools budget. Measured on a 16-thread laptop CPU (Core Ultra 7 255H), 10-bit HEVC, hardware decode:
# the Balanced profile makes about 250 output frames/s per megapixel of frame. Other settings cost more or less.
MV_RATE = 250.0
MV_HEADROOM = 1.45   # decoding, display and the rest of the PC need the remaining time
MIN_MP = 0.9         # below about 720p, lighter settings look better than an even smaller picture


def mv_cost(cfg):
    """Relative CPU cost of the MVTools settings (Balanced = 1)."""
    pel = {1: 0.55, 2: 1.0}.get(int(cfg["pel"]), 1.67)
    bs = int(cfg["blksize"])
    blk = 0.45 if bs >= 32 else 1.0 if bs >= 16 else 1.87
    sp = 1 + 0.05 * max(0, int(cfg["searchparam"]) - 2)
    return pel * blk * sp * (1.0 if cfg["refine"] else 0.8) * (1.0 if cfg["mode"] == "flow" else 0.85)


def mv_budget(cfg, w, h, dst):
    """For live playback: settings and frame height that keep MVTools real-time on this PC.
    Returns (lighter settings or {}, max height or 0)."""
    rate = MV_RATE * (os.cpu_count() or 8) / 16.0
    need = float(dst) * MV_HEADROOM
    area = w * h / 1e6
    lighter = {}
    for step in ({}, {"pel": min(int(cfg["pel"]), 2), "blksize": max(int(cfg["blksize"]), 16)},
                 {"pel": 1, "blksize": 32, "search": 4, "searchparam": 2, "refine": False,
                  "mode": "block_mask" if cfg["mode"] == "flow" else cfg["mode"]}):
        lighter.update(step)
        allowed = rate / mv_cost(dict(cfg, **lighter)) / need  # megapixels it can do in time
        if allowed >= area:
            return lighter, 0
        if allowed >= MIN_MP:
            break
    return lighter, int(h * math.sqrt(allowed / area)) // 8 * 8

MASK_ML = {"off": 100000.0, "weakest": 250.0, "weak": 160.0, "average": 100.0, "strong": 65.0, "strongest": 35.0}
SCD = {"low": (600, 180), "normal": (400, 130), "high": (250, 90)}
def _engine_dir():
    # vspipe may chdir into the script folder, so a relative __file__ can resolve twice; check candidates
    f = globals().get("__file__") or ""
    for d in (os.path.dirname(os.path.abspath(f)) if f else "", os.getcwd(), os.path.dirname(f)):
        if d and os.path.isdir(os.path.join(d, "rife-models")):
            return d
    return os.getcwd()


ENGINE_DIR = _engine_dir()
BLOCK_MODES = {"block_blend": 0, "block_static": 2, "block_mask": 3}


def load_settings():
    cfg = dict(DEFAULTS)
    try:
        with open(SETTINGS_PATH, "r", encoding="utf-8") as f:
            cfg.update(json.load(f))
    except (OSError, ValueError):
        pass
    return cfg


def load_gpu():
    """The app's GPU speed test: best gpu_id/threads and output pixels per second for each RIFE model."""
    try:
        with open(GPU_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def rife_available(cfg):
    return hasattr(core, "rife") and os.path.isdir(os.path.join(ENGINE_DIR, "rife-models", str(cfg["rife_model"])))


def rife_speed(cfg, gpu):
    """Output pixels/second RIFE managed in the speed test for this model (None = not tested)."""
    if not gpu:
        return None
    return (gpu.get("pps") or {}).get(str(cfg["rife_model"]))


def pick_engine(cfg, clip, dst, live):
    """Which interpolator runs, and the largest frame height RIFE may use (0 = full size)."""
    proc = cfg.get("processing", "auto")
    if proc in ("cpu", "hybrid") or not rife_available(cfg):
        return "mvtools", 0
    gpu = load_gpu()
    if gpu:
        cfg["rife_gpu"], cfg["rife_gpu_threads"] = int(gpu.get("gpu_id", 0)), int(gpu.get("threads", 2))
    if not live:  # converting: no time limit, full size
        return ("rife" if proc == "gpu" or cfg["engine"] == "rife" else "mvtools"), 0
    pps = rife_speed(cfg, gpu)
    need = float(dst) * HEADROOM
    full = clip.width * clip.height
    if proc == "auto":  # RIFE only when this GPU keeps the whole frame real-time, else MVTools on the CPU
        return ("rife", 0) if pps and pps >= need * full else ("mvtools", 0)
    # GPU only: the biggest size this GPU can interpolate in real time (not tested yet: a safe 540p)
    if not pps:
        return "rife", 540
    if pps >= need * full:
        return "rife", 0
    h = int(math.sqrt(pps / need * clip.height / clip.width)) // 8 * 8
    return "rife", max(h, 240)


def target_fps(src, cfg, display):
    t = str(cfg["target"])
    if t.startswith("x"):
        return src * Fraction(t[1:])
    if t == "screen":
        return Fraction(display or 60).limit_denominator(1001)
    if t == "custom":
        return Fraction(float(cfg["custom_fps"])).limit_denominator(1001)
    return Fraction(int(t))


def interp_mvtools(clip, dst, cfg):
    pel, bs = int(cfg["pel"]), int(cfg["blksize"])
    ov = min(int(cfg["overlap"]), bs // 2)
    thscd1, thscd2 = SCD.get(cfg["scene_change"], SCD["normal"])
    sup = core.mv.Super(clip, pel=pel, sharp=2, rfilter=4)
    common = dict(blksize=bs, overlap=ov, search=int(cfg["search"]),
                  searchparam=int(cfg["searchparam"]), truemotion=bool(cfg["truemotion"]))
    bv = core.mv.Analyse(sup, isb=True, **common)
    fv = core.mv.Analyse(sup, isb=False, **common)
    if cfg["refine"] and bs >= 8:
        rs = max(bs // 2, 4)
        rcommon = dict(blksize=rs, overlap=min(ov // 2, rs // 2), search=int(cfg["search"]),
                       searchparam=int(cfg["searchparam"]), truemotion=bool(cfg["truemotion"]))
        bv = core.mv.Recalculate(sup, bv, **rcommon)
        fv = core.mv.Recalculate(sup, fv, **rcommon)
    num, den = dst.numerator, dst.denominator
    if cfg["mode"] == "flow":
        return core.mv.FlowFPS(clip, sup, bv, fv, num=num, den=den, mask=2,
                               ml=MASK_ML.get(cfg["masking"], 100.0), thscd1=thscd1, thscd2=thscd2)
    return core.mv.BlockFPS(clip, sup, bv, fv, num=num, den=den, mode=BLOCK_MODES.get(cfg["mode"], 3),
                            ml=MASK_ML.get(cfg["masking"], 100.0), thscd1=thscd1, thscd2=thscd2)


def interp_rife(clip, src, dst, cfg):
    factor = (dst / src).limit_denominator(100)
    yuv_fmt = clip.format
    # scene-change tags (_SceneChangePrev/_SceneChangeNext) so RIFE doesn't morph across cuts
    # detected on a quarter-size copy, so the CPU does almost nothing in GPU mode
    thscd1, thscd2 = SCD.get(cfg["scene_change"], SCD["normal"])
    small = clip
    if clip.width > 640:
        small = core.resize.Bilinear(clip, clip.width // 4 // 2 * 2, clip.height // 4 // 2 * 2)
    sup = core.mv.Super(small, pel=1, levels=0)
    vec = core.mv.Analyse(sup, isb=True, blksize=16 if small is not clip else 32, overlap=0, search=4)
    tagged = core.mv.SCDetection(small, vec, thscd1=thscd1, thscd2=thscd2)
    clip = core.std.CopyFrameProps(clip, tagged, props=["_SceneChangePrev", "_SceneChangeNext"])
    rgb = core.resize.Bicubic(clip, format=vs.RGBS, matrix_in_s="709")
    model_dir = os.path.join(ENGINE_DIR, "rife-models", str(cfg["rife_model"]))
    out = core.rife.RIFE(rgb, model_path=model_dir, factor_num=factor.numerator,
                         factor_den=factor.denominator, gpu_id=int(cfg["rife_gpu"]),
                         gpu_thread=int(cfg["rife_gpu_threads"]), sc=True, uhd=clip.height > 1600)
    out = core.resize.Bicubic(out, format=yuv_fmt.id, matrix_s="709")
    return core.std.AssumeFPS(out, fpsnum=dst.numerator, fpsden=dst.denominator)


# ---- real source timestamps -------------------------------------------------------------------------------
# mpv only hands the filter a (often rounded) packet duration per frame, so summing durations can drift from the
# audio. Every frame also carries mpv's raw frame record (_MP_IMAGE); its layout has pts, dts, pkt_duration,
# nominal_fps in a row. We locate pts once by finding the pkt_duration/container-fps pair, then read real pts.
_PTS_OFF = [None, 0]  # offset, failed attempts


def _calibrate(props, cfps):
    raw = props.get("_MP_IMAGE")
    num, den = props.get("_DurationNum"), props.get("_DurationDen")
    if raw is None or not num or not den or not cfps:
        return None
    b, dur = bytes(raw), num / den
    for o in range(16, len(b) - 16, 4):
        d1, d2 = struct.unpack_from("<dd", b, o)
        if math.isfinite(d1) and abs(d1 - dur) < 2e-6 and abs(d2 - cfps) < 1e-3:
            return o - 16
    return None


def mp_pts(props, cfps):
    if _PTS_OFF[0] is None:
        if _PTS_OFF[1] > 50:
            return None
        _PTS_OFF[0] = _calibrate(props, cfps)
        if _PTS_OFF[0] is None:
            _PTS_OFF[1] += 1
            return None
    raw = props.get("_MP_IMAGE")
    if raw is None:
        return None
    v = struct.unpack_from("<d", bytes(raw), _PTS_OFF[0])[0]
    return v if math.isfinite(v) and abs(v) < 1e7 else None


def retime_exact(out, orig, src, dst, cfps):
    """Give each output frame the exact span it covers on the SOURCE timeline (from real pts).

    Output frame n sits at source position n*q (q = source frames per output frame); its time is interpolated
    between the real pts of the two source frames around it. Durations are differences of those times, so
    mpv's running sum of durations always equals the real source timestamp: no drift, whatever the container
    says, for VFR streams, rounded timestamps or frames lost before the filter.
    """
    q = src / dst
    last = orig.num_frames - 1
    base = core.std.BlankClip(orig, length=out.num_frames, keep=True)

    def at(off):
        return core.std.FrameEval(base, lambda n: orig[min(int(n * q) + off, last)])

    a0, a1, a2 = at(0), at(1), at(2)
    fallback = retime(out, orig, src, dst)

    def fix(n, f):
        fo = f[0].copy()
        p0, p1, p2 = (mp_pts(x.props, cfps) for x in f[2:5])
        if None in (p0, p1, p2) or p1 <= p0:
            fo.props["_DurationNum"], fo.props["_DurationDen"] = (f[1].props["_DurationNum"],
                                                                f[1].props["_DurationDen"])
            return fo
        k = int(n * q)
        ph0 = float(n * q - k)
        t0 = p0 + ph0 * (p1 - p0)
        k1 = int((n + 1) * q)
        ph1 = float((n + 1) * q - k1)
        t1 = p0 + ((n + 1) * float(q) - k) * (p1 - p0) if k1 == k else p1 + ph1 * (p2 - p1 if p2 > p1 else p1 - p0)
        d = t1 - t0
        if not 0 < d < 1:
            fo.props["_DurationNum"], fo.props["_DurationDen"] = (f[1].props["_DurationNum"],
                                                                f[1].props["_DurationDen"])
            return fo
        fo.props["_DurationNum"], fo.props["_DurationDen"] = int(round(d * 1e9)), 1000000000
        return fo

    return core.std.ModifyFrame(out, [out, fallback, a0, a1, a2], fix)


def retime(out, orig, src, dst):
    """Give every output frame a share of its source frame's REAL duration.

    mpv builds output timestamps as first_pts + sum(durations). Interpolators write uniform durations based on
    the (possibly wrong) container fps, so a 24 vs 23.976 mismatch or a VFR source drifts away from the audio.
    Here the durations of the output frames made from source frame k always add up to that frame's measured
    duration, so the video clock can never drift from the audio clock.
    """
    q = src / dst                       # source frames per output frame
    last = orig.num_frames - 1
    aligned = core.std.FrameEval(core.std.BlankClip(orig, length=out.num_frames, keep=True),
                                 lambda n: orig[min(int(n * q), last)])

    def fix(n, f):
        fo = f[0].copy()
        props = f[1].props
        num, den = props.get("_DurationNum"), props.get("_DurationDen")
        if num and den:
            d = Fraction(num, den) * q
            fo.props["_DurationNum"], fo.props["_DurationDen"] = d.numerator, d.denominator
        elif "_DurationNum" not in fo.props or "_DurationDen" not in fo.props:
            fo.props["_DurationNum"], fo.props["_DurationDen"] = dst.denominator, dst.numerator
        return fo

    return core.std.ModifyFrame(out, [out, aligned], fix)


def process(clip, src_fps, display=None, live=False):
    cfg = load_settings()
    if cfg["threads"]:
        core.num_threads = int(cfg["threads"])
    src = Fraction(src_fps).limit_denominator(1001) if src_fps else Fraction(24000, 1001)
    if not cfg["enabled"] or float(src) > float(cfg["max_source_fps"]):
        return clip
    dst = target_fps(src, cfg, display)
    if dst <= src * Fraction(105, 100):
        return clip
    engine, rife_h = pick_engine(cfg, clip, dst, live)
    orig = clip
    clip = core.std.AssumeFPS(clip, fpsnum=src.numerator, fpsden=src.denominator)
    if clip.format.color_family not in (vs.YUV, vs.GRAY):
        clip = core.resize.Bicubic(clip, format=vs.YUV420P8, matrix_s="709")
    h = int(cfg["downscale"])
    if engine == "rife" and rife_h:
        h = min(h, rife_h) if h else rife_h
    lighter = {}
    if live and engine == "mvtools" and cfg.get("auto_4k", True):
        ch = min(h, clip.height) if h else clip.height
        lighter, fit_h = mv_budget(cfg, clip.width * ch / clip.height, ch, dst)
        cfg.update(lighter)
        if "blksize" in lighter:
            cfg["overlap"] = min(int(cfg["overlap"]), int(cfg["blksize"]) // 2)
        if fit_h:
            h = fit_h
    if h and clip.height > h:
        w = int(round(clip.width * h / clip.height / 2)) * 2
        clip = core.resize.Bicubic(clip, w, h)
    if live:  # what playback is really using, for the app (and tests) to show
        try:
            with open(os.path.join(os.path.dirname(SETTINGS_PATH), "live_engine.json"), "w", encoding="utf-8") as f:
                json.dump({"engine": engine, "height": clip.height, "source_height": orig.height,
                           "processing": cfg.get("processing", "auto"), "lighter": bool(lighter)}, f)
        except OSError:
            pass
    if engine == "rife":
        out = interp_rife(clip, src, dst, cfg)
    else:
        out = interp_mvtools(clip, dst, cfg)
    return retime_exact(out, orig, src, dst, LIVE_CFPS) if live else out


g = globals()
LIVE_CFPS = g.get("container_fps")
if "video_in" in g:  # running inside mpv
    process(g["video_in"], g.get("container_fps"), g.get("display_fps"), live=True).set_output()
else:  # running from vspipe for conversion
    path = g["input"]
    if isinstance(path, bytes):
        path = path.decode("utf-8")
    probe = core.bs.VideoSource(source=path)
    fn, fd = (probe.fps_num, probe.fps_den) if probe.fps_num and probe.fps_den else (24000, 1001)
    # fpsnum/fpsden makes BestSource follow real timestamps (dup/drop frames), so VFR sources stay in sync
    src_clip = core.bs.VideoSource(source=path, fpsnum=fn, fpsden=fd)
    process(src_clip, Fraction(fn, fd)).set_output(0)
    try:
        # adjustdelay=-1: audio is trimmed/padded to start exactly at the first video frame
        core.bs.AudioSource(source=path, adjustdelay=-1).set_output(1)
    except vs.Error:
        pass  # file has no audio track
