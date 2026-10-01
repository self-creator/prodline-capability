# -*- coding: utf-8 -*-
"""空放大检测 —— 证明「放大到底有没有补出细节」。

═══ 它要解决什么问题 ═══
出片只有 360x640，交付要 1080x1920，中间必然要放大 3 倍。
放大有两类：

  · **插值放大**（lanczos / bicubic / unsharp）—— 像素变多，**信息不变**
  · **生成式超分**（GAN / Diffusion）—— 像素变多，**信息也变多**

肉眼分不清，但**回缩一测就露馅**：

    把交付片（1080x1920）缩回原始分辨率（360x640），与原始 raw 逐帧比对。
    · PSNR 很高  ⇒ 缩回来几乎一样 ⇒ 放大没创造任何新细节 = **空放大**
    · PSNR 较低  ⇒ 缩回来明显不同 ⇒ 超分真的补出了高频

判据（**保守、只判"没补出东西"这一件事**）：
    PSNR >= 35 dB ⇒ 肉眼无差 ⇒ 判 FAIL（放大白做，体积涨 30 倍信息没涨）

═══ 为什么阈值是 35 dB ═══
图像质量评价通例：PSNR > 35 dB 视为「肉眼难以分辨差异」。
**注意方向**：别的门禁都是"越高越好"，**这里 PSNR 越高越坏**——
因为这里的 PSNR 比的是"缩回去像不像原片"，越像 = 越没加东西。

═══ 用法 ═══
    python sr_check.py --raw <原始片> --delivered <交付片> [--json out.json]

退出码：0 = PASS（确实补出了细节）｜3 = FAIL（空放大 / 规格不达标）｜2 = 用法或文件错
"""
from __future__ import annotations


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
import json
import shutil
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np

PSNR_EMPTY = 35.0        # >= 此值 = 空放大（**越高越坏**，见模块 docstring）
SHARP_GAIN_MIN = 1.05    # 回缩后清晰度相对原始至少提升 5% 才算"补出东西"

# 红果交付硬规范
SPEC_W, SPEC_H = 1080, 1920
SPEC_FPS_MIN = 25
SPEC_KBPS_MIN = 5500


def _tools():
    proj = _proj_mod()
    ffm = Path(str(proj.FFMPEG))
    ffp = Path(str(proj.FFPROBE))
    if not ffm.exists():
        w = shutil.which("ffmpeg")
        ffm = Path(w) if w else ffm
    if not ffp.exists():
        w = shutil.which("ffprobe")
        ffp = Path(w) if w else ffp
    return ffm, ffp


def probe(path: Path, ffprobe: Path) -> dict:
    cmd = [str(ffprobe), "-v", "error", "-select_streams", "v:0",
           "-show_entries", "stream=width,height,r_frame_rate,nb_frames,bit_rate",
           "-show_entries", "format=duration", "-of", "json", str(path)]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise RuntimeError(f"ffprobe 失败：{r.stderr.strip()[:200]}")
    obj = json.loads(r.stdout or "{}")
    st = (obj.get("streams") or [{}])[0]
    fmt = obj.get("format") or {}
    fr = st.get("r_frame_rate") or "0/1"
    try:
        n, d = fr.split("/")
        fps = float(n) / float(d) if float(d) else 0.0
    except Exception:
        fps = 0.0
    kbps = 0.0
    for src in (st.get("bit_rate"), fmt.get("bit_rate")):
        if src and str(src).isdigit():
            kbps = int(src) / 1000.0
            break
    return {
        "w": int(st.get("width") or 0), "h": int(st.get("height") or 0),
        "fps": round(fps, 3), "kbps": round(kbps, 1),
        "duration": round(float(fmt.get("duration") or 0), 3),
    }


def open_frames(path: Path, ffmpeg: Path, w: int, h: int, fps: float):
    """以 rawvideo bgr24 逐帧吐出（缩放/重采样交给 ffmpeg，比 Python 循环快）。"""
    vf = []
    if w and h:
        vf.append(f"scale={w}:{h}:flags=lanczos")
    if fps:
        vf.append(f"fps={fps:g}")
    cmd = [str(ffmpeg), "-v", "error", "-i", str(path)]
    if vf:
        cmd += ["-vf", ",".join(vf)]
    cmd += ["-pix_fmt", "bgr24", "-f", "rawvideo", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    return p, w, h


def read_frame(p, w, h):
    n = w * h * 3
    buf = p.stdout.read(n)
    if not buf or len(buf) < n:
        return None
    return np.frombuffer(buf, dtype=np.uint8).reshape(h, w, 3)


def sharpness(bgr) -> float:
    g = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    return float(cv2.Laplacian(g, cv2.CV_64F).var())


def main() -> int:
    ap = argparse.ArgumentParser(description="空放大检测：放大到底有没有补出细节")
    ap.add_argument("--raw", required=True, help="原始片（未放大的那一版）")
    ap.add_argument("--delivered", required=True, help="交付片（放大/超分后的那一版）")
    ap.add_argument("--max-psnr", type=float, default=PSNR_EMPTY,
                    help=f"回缩 PSNR 阈值，>= 此值判空放大（默认 {PSNR_EMPTY}）")
    ap.add_argument("--max-frames", type=int, default=300, help="最多比对帧数（默认 300）")
    ap.add_argument("--json", default=None, help="机器可读结果落盘路径")
    args = ap.parse_args()

    raw_p, del_p = Path(args.raw), Path(args.delivered)
    for p in (raw_p, del_p):
        if not p.exists():
            print(f"[ERR] 文件不存在：{p}", file=sys.stderr)
            return 2

    ffmpeg, ffprobe = _tools()
    if not Path(ffmpeg).exists() or not Path(ffprobe).exists():
        print(f"[ERR] 找不到 ffmpeg/ffprobe：{ffmpeg} / {ffprobe}", file=sys.stderr)
        return 2

    ri, di = probe(raw_p, ffprobe), probe(del_p, ffprobe)
    print("— 素材规格 —")
    for tag, i in (("原始", ri), ("交付", di)):
        print(f"  {tag}: {i['w']}x{i['h']}  {i['fps']}fps  {i['kbps']}kbps  {i['duration']}s")
    scale_x = (di["w"] / ri["w"]) if ri["w"] else 0
    print(f"  放大倍数: x{scale_x:.3f}（面积 x{scale_x * scale_x:.2f}）")

    # 统一到「原始分辨率 + 原始帧率」比对：交付片缩回，与 raw 逐帧对
    fps = ri["fps"] or di["fps"] or 30.0
    pr, _, _ = open_frames(raw_p, ffmpeg, ri["w"], ri["h"], fps)
    pd, _, _ = open_frames(del_p, ffmpeg, ri["w"], ri["h"], fps)

    psnrs, sharp_raw, sharp_back = [], [], []
    n = 0
    try:
        while n < args.max_frames:
            a = read_frame(pr, ri["w"], ri["h"])
            b = read_frame(pd, ri["w"], ri["h"])
            if a is None or b is None:
                break
            psnrs.append(float(cv2.PSNR(a, b)))
            sharp_raw.append(sharpness(a))
            sharp_back.append(sharpness(b))
            n += 1
    finally:
        for p in (pr, pd):
            try:
                p.stdout.close()
                p.terminate()
            except Exception:
                pass

    if n == 0:
        print("[ERR] 没有比对到任何帧（素材可能损坏或帧率异常）", file=sys.stderr)
        return 2

    psnr = float(np.mean(psnrs))
    sr, sb = float(np.mean(sharp_raw)), float(np.mean(sharp_back))
    gain = (sb / sr) if sr > 0 else 0.0
    print("\n— 回缩比对（交付片缩回原始分辨率后与原始逐帧比）—")
    print(f"  比对帧数: {n}")
    print(f"  PSNR: {psnr:.2f} dB   （阈值 {args.max_psnr} dB；**越高 = 越没补出东西**）")
    print(f"  清晰度(拉普拉斯方差): 原始 {sr:.1f} → 回缩后 {sb:.1f}  （x{gain:.2f}）")

    reasons = []
    if psnr >= args.max_psnr:
        reasons.append(f"空放大：回缩 PSNR {psnr:.2f} dB >= {args.max_psnr} dB，"
                       f"放大的 {di['w']}x{di['h']} 里装的信息量 = {ri['w']}x{ri['h']}")
    if gain < SHARP_GAIN_MIN:
        reasons.append(f"回缩后清晰度仅 x{gain:.2f}（< {SHARP_GAIN_MIN}），未补出高频细节")

    spec = []
    if (di["w"], di["h"]) != (SPEC_W, SPEC_H):
        spec.append(f"分辨率 {di['w']}x{di['h']} ≠ {SPEC_W}x{SPEC_H}")
    if 0 < di["fps"] < SPEC_FPS_MIN:
        spec.append(f"帧率 {di['fps']}fps < {SPEC_FPS_MIN}fps")
    if 0 < di["kbps"] < SPEC_KBPS_MIN:
        spec.append(f"码率 {di['kbps']}kbps < {SPEC_KBPS_MIN}kbps")

    ok = not reasons and not spec
    print("\n— 判定 —")
    if spec:
        print("  规格：✗ " + "；".join(spec))
    else:
        print("  规格：✓ 符合交付硬规范")
    if reasons:
        print("  画质：✗ " + "；".join(reasons))
    else:
        print("  画质：✓ 放大确实补出了新细节")
    print(f"  结论：{'PASS' if ok else 'FAIL'}")

    out = {"raw": ri, "delivered": di, "frames": n, "scale_x": round(scale_x, 4),
           "psnr_db": round(psnr, 2), "sharp_raw": round(sr, 2), "sharp_back": round(sb, 2),
           "sharp_gain": round(gain, 3), "spec_problems": spec, "reasons": reasons,
           "verdict": "PASS" if ok else "FAIL"}
    if args.json:
        Path(args.json).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"  JSON: {args.json}")
    return 0 if ok else 3


if __name__ == "__main__":
    sys.exit(main())
