# -*- coding: utf-8 -*-
"""
LatentSync 可行性实测：<显存档> 能否跑 1.6？我们的角色能否被人脸检测器认出？

三组对照：
  T1  官方 demo1（真人脸、正面）        —— 环境基线，验证链路能跑通
  T2  <主角> 正面特写（静图转视频）      —— 我们的写实 CG 人脸，正面
  T3  <主角> 45 度侧脸                  —— 验证 45° 与"小脸"的边界

驱动音频统一用 <主角> 的一句短台词（项目侧配置，约 3.5s）。

每组记录：耗时、峰值显存、退出码、产物规格。**GPU 空闲时才跑。**

素材（角色名 / 参考图 / 驱动音频）取自项目侧 `产线/_project_data/cast.json`
的 `probes.lipsync_probe`，**不在本文件里**。

用法：
  python lipsync_probe.py                # 跑全部
  python lipsync_probe.py T2 T3          # 只跑指定组
  python lipsync_probe.py --model 1.5    # 强制用 1.5（256）兜底
"""


# --- 路径真相源（由 tools/decouple_paths.py 注入；单一真相源 = <能力仓库根>/proj.py）---
def _proj_mod():
    """返回路径真相源模块。换机只需设 PRODLINE_PROJECT / PRODLINE_SOFT。"""
    import sys as _s
    from pathlib import Path as _P
    for _p in _P(__file__).resolve().parents:
        if (_p / "proj.py").exists():
            if str(_p) not in _s.path:
                _s.path.insert(0, str(_p))
            import proj
            return proj
    raise RuntimeError("找不到 proj.py（能力仓库根 — 路径真相源缺失）")
# --- 注入结束 ---
import argparse
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

LS = Path(str(_proj_mod().LATENTSYNC_ROOT))
PY = LS / ".venv" / "Scripts" / "python.exe"
FFMPEG = Path(str(_proj_mod().SOFT) + r"\ffmpeg\ffmpeg.exe")   # 注意：在 <SOFT>\ffmpeg\ 根下，不在 bin/
FFPROBE = Path(str(_proj_mod().H3_ROOT) + r"\.h3-workbench\bin\ffprobe.exe")
NVSMI = "nvidia-smi"

PRJ = Path(str(_proj_mod().PROJ))
_LP = _proj_mod().cast_probe("lipsync_probe", {}) or {}
CHAR = _LP.get("char") or _proj_mod().cast_default("human")
FRONT = _LP.get("front") or "01-正面特写.png"
PROFILE = _LP.get("profile") or "02-45度侧脸.png"
_REF_REL = _LP.get("ref_dir")
_AUD_REL = _LP.get("audio")
AUDIO_SEC = _LP.get("audio_sec") or 4.0
if not CHAR or not _REF_REL or not _AUD_REL:
    raise SystemExit(
        "✗ 取不到实测素材 —— 请在项目侧 `产线/_project_data/cast.json` 里配置 "
        "`probes.lipsync_probe`：\n"
        "  { \"char\": \"<主角>\", \"ref_dir\": \"<参考图目录>\",\n"
        "    \"front\": \"01-正面特写.png\", \"profile\": \"02-45度侧脸.png\",\n"
        "    \"audio\": \"<驱动音频路径>\", \"audio_sec\": 3.5 }"
    )
REF = PRJ / _REF_REL
SEG02 = PRJ / _AUD_REL
OUT = PRJ / (_LP.get("out_dir") or "产线/_probe_out/lipsync")
IN = OUT / "_in"

CFG16 = "configs/unet/stage2_512.yaml"   # LatentSync 1.6 / 512
CFG15 = "configs/unet/stage2.yaml"       # LatentSync 1.5 / 256


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", **kw)


def duration(path):
    if not Path(path).exists():
        return None
    r = run([str(FFPROBE), "-v", "error", "-show_entries", "format=duration",
             "-of", "csv=p=0", str(path)])
    try:
        return float(r.stdout.strip())
    except Exception:
        return None


def vinfo(path):
    r = run([str(FFPROBE), "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height,r_frame_rate,nb_frames",
             "-of", "default=nw=1", str(path)])
    return r.stdout.strip().replace("\n", " ")


def still_to_video(img: Path, secs: float, out: Path, size=None):
    """静图 → 定长视频（25fps），用于口型实测。"""
    out.parent.mkdir(parents=True, exist_ok=True)
    vf = [f"fps=25", "format=yuv420p"]
    if size:
        vf.insert(0, f"scale={size[0]}:{size[1]}:force_original_aspect_ratio=increase")
        vf.insert(1, f"crop={size[0]}:{size[1]}")
        vf.insert(2, "setsar=1")
    cmd = [str(FFMPEG), "-y", "-hide_banner", "-loglevel", "error",
           "-loop", "1", "-i", str(img), "-t", str(secs), "-r", "25",
           "-vf", ",".join(vf), "-c:v", "libx264", "-crf", "16",
           "-preset", "veryfast", "-pix_fmt", "yuv420p", str(out)]
    r = run(cmd)
    if r.returncode != 0:
        raise RuntimeError(f"静图转视频失败：{r.stderr[:300]}")
    return out


class VramSampler:
    """后台每 1.5s 采样一次显存峰值（nvidia-smi）。"""

    def __init__(self, interval=1.5):
        self.interval = interval
        self.peak = 0
        self._stop = threading.Event()
        self._t = None

    def _loop(self):
        while not self._stop.is_set():
            r = run([NVSMI, "--query-gpu=memory.used,utilization.gpu",
                     "--format=csv,noheader,nounits"])
            line = r.stdout.strip().splitlines()
            if line:
                parts = [p.strip() for p in line[0].split(",")]
                try:
                    used = int(parts[0])
                    self.peak = max(self.peak, used)
                except Exception:
                    pass
            self._stop.wait(self.interval)

    def __enter__(self):
        self._t = threading.Thread(target=self._loop, daemon=True)
        self._t.start()
        return self

    def __exit__(self, *a):
        self._stop.set()
        if self._t:
            self._t.join(timeout=3)


def run_latentsync(video: Path, audio: Path, out: Path, cfg: str,
                   steps: int, gs: float, deepcache: bool, seed: int):
    out.parent.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["PATH"] = str(FFMPEG.parent) + os.pathsep + env.get("PATH", "")
    env["HF_ENDPOINT"] = "https://hf-mirror.com"
    env["HF_HOME"] = str(LS / ".hf_home")
    env["PYTHONIOENCODING"] = "utf-8"
    cmd = [str(PY), "-m", "scripts.inference",
           "--unet_config_path", cfg,
           "--inference_ckpt_path", "checkpoints/latentsync_unet.pt",
           "--inference_steps", str(steps),
           "--guidance_scale", str(gs),
           "--video_path", str(video),
           "--audio_path", str(audio),
           "--video_out_path", str(out),
           "--seed", str(seed)]
    if deepcache:
        cmd.append("--enable_deepcache")
    logf = out.with_suffix(".log")
    t0 = time.time()
    with VramSampler() as vs:
        with open(logf, "w", encoding="utf-8") as f:
            p = subprocess.run(cmd, cwd=str(LS), env=env,
                               stdout=f, stderr=subprocess.STDOUT)
    el = time.time() - t0
    tail = logf.read_text(encoding="utf-8", errors="replace")[-1200:]
    return p.returncode, el, vs.peak, tail


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("which", nargs="*", default=None, help="只跑 T1/T2/T3")
    ap.add_argument("--model", choices=["1.6", "1.5", "auto"], default="auto")
    ap.add_argument("--steps", type=int, default=20)
    ap.add_argument("--guidance-scale", type=float, default=1.0)
    ap.add_argument("--no-deepcache", action="store_true")
    ap.add_argument("--seed", type=int, default=1247)
    a = ap.parse_args()

    if not PY.exists():
        sys.exit(f"[ERR] venv 不存在：{PY}")
    if not SEG02.exists():
        sys.exit(f"[ERR] 驱动音频不存在：{SEG02}")
    OUT.mkdir(parents=True, exist_ok=True)
    IN.mkdir(parents=True, exist_ok=True)

    print("== 准备测试输入 ==")
    t2v = still_to_video(REF / FRONT, AUDIO_SEC, IN / "T2_正面特写.mp4")
    t3v = still_to_video(REF / PROFILE, AUDIO_SEC, IN / "T3_45度侧脸.mp4")
    print(f"  T2 输入 {t2v.name}  {vinfo(t2v)}")
    print(f"  T3 输入 {t3v.name}  {vinfo(t3v)}")

    demo_v = LS / "assets" / "demo1_video.mp4"
    demo_a = LS / "assets" / "demo1_audio.wav"

    tests = [
        ("T1", "官方demo1(真人正面)", demo_v, demo_a),
        ("T2", f"{CHAR}-正面特写", t2v, SEG02),
        ("T3", f"{CHAR}-45度侧脸", t3v, SEG02),
    ]
    want = set(a.which) if a.which else {"T1", "T2", "T3"}

    # 显存前置检查：GPU 被占满时不要开跑
    r = run([NVSMI, "--query-gpu=memory.used,memory.total", "--format=csv,noheader,nounits"])
    try:
        used, total = [int(x.strip()) for x in r.stdout.strip().split(",")]
        free = total - used
    except Exception:
        used = total = free = 0
    print(f"\n== 显存现状 == 已用 {used} / {total} MiB  空闲 {free} MiB")
    if free < 3000:
        print("  ⚠️ 空闲显存不足 3GB，GPU 可能被别的任务占用（如 H3）。建议等它跑完再测。")

    results = []
    for code, name, video, audio in tests:
        if code not in want:
            continue
        cfg = CFG16 if a.model in ("1.6", "auto") else CFG15
        model = "1.6" if cfg == CFG16 else "1.5"
        out = OUT / f"{code}_{name.replace('/', '_')}.mp4"
        print(f"\n{'='*66}\n[{code}] {name}  model={model} steps={a.steps} "
              f"gs={a.guidance_scale} deepcache={not a.no_deepcache}")
        print(f"  视频 {video.name}  {vinfo(video) if video.exists() else '(缺)'}")
        print(f"  音频 {Path(audio).name}  {duration(audio)}s")
        rc, el, peak, tail = run_latentsync(
            video, Path(audio), out, cfg, a.steps, a.guidance_scale,
            not a.no_deepcache, a.seed)
        ok = (rc == 0 and out.exists())
        oi = vinfo(out) if out.exists() else ""
        print(f"  -> 退出码 {rc}  耗时 {el/60:.2f} min  峰值显存 {peak} MiB  "
              f"{'✅' if ok else '❌'}")
        if oi:
            print(f"  -> 产物 {out.name}  {oi}")
        if not ok:
            print("  -> 日志尾部：")
            for ln in tail.strip().splitlines()[-14:]:
                print("     " + ln)
        results.append((code, name, model, rc, el, peak, ok, out))

    print(f"\n{'='*66}\n== 汇总 ==")
    print(f"{'组':4s} {'说明':22s} {'模型':5s} {'耗时':>9s} {'峰值显存':>10s}  结果")
    for code, name, model, rc, el, peak, ok, out in results:
        print(f"{code:4s} {name:22s} {model:5s} {el/60:8.2f}m {peak:8d}MiB  "
              f"{'✅ OK' if ok else '❌ 失败'}")
    print(f"\n产物目录：{OUT}")


if __name__ == "__main__":
    main()
