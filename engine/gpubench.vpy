# FlowFrame GPU speed test: RIFE x2 on a synthetic clip, run by the app with
#   vspipe -p -a gpu=0 -a threads=2 -a model=<dir> -a width=960 -a height=540 -a frames=48 gpubench.vpy .
# vspipe reports the output fps; the app turns it into pixels/second. The Vulkan GPU list goes to stderr.
import os

import vapoursynth as vs

core = vs.core
g = globals()


def arg(name, default):
    v = g.get(name, default)
    return v.decode("utf-8") if isinstance(v, bytes) else v


here = os.path.dirname(os.path.abspath(g.get("__file__") or "."))
if not os.path.isdir(os.path.join(here, "rife-models")):
    here = os.getcwd()
w, h, n = int(arg("width", 960)), int(arg("height", 540)), int(arg("frames", 48))
# frames alternate between two colours so consecutive frames differ (RIFE speed does not depend on content)
one = core.std.BlankClip(width=w, height=h, format=vs.RGBS, length=(n + 1) // 2, fpsnum=12, fpsden=1, color=[0.2, 0.4, 0.8])
two = core.std.BlankClip(one, color=[0.9, 0.5, 0.1])
clip = core.std.AssumeFPS(core.std.Interleave([one, two]), fpsnum=24, fpsden=1)
out = core.rife.RIFE(clip, model_path=os.path.join(here, "rife-models", arg("model", "rife-v4.6_ensembleFalse")),
                     factor_num=2, factor_den=1, gpu_id=int(arg("gpu", 0)), gpu_thread=int(arg("threads", 2)))
out.set_output()
