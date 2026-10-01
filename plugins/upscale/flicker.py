# -*- coding: utf-8 -*-
"""超分闪烁（flicker）检测 —— 逐帧超分最容易翻车的地方。

═══ 为什么需要它 ═══
逐帧超分（Real-ESRGAN 之类）是**每帧独立推理**的：模型对相邻两帧的同一块纹理
可能给出两个略不同的解，于是静止区域也在"抖"，成片看着像老电影闪烁。
放大倍数越高、纹理越碎（树叶/水面/发丝），抖动越明显。

═══ 怎么量化 ═══
两个可解释指标（都不需要人眼标定）：

  · `jitter`  相邻帧**亮度均值**跳变的 RMS —— 画面整体明暗在抖
  · `mad_cv`  相邻帧**平均绝对差**序列的变异系数 —— 运动忽大忽小、不连续

绝对阈值**暂不设定**（本机尚未标定，不编造数字）。有意义的用法是：
拿**原始片**做基准比较——

    python flicker.py --video <超分后> --ref <超分前> --max-gain 2.0

超分只是"补细节"，不该让抖动翻倍。`--max-gain` 给了才判 FAIL，不给只报告。

退出码：0 = PASS｜3 = FAIL（抖动增幅超阈值）｜**4 = UNVERIFIED（未标定，只报告、没判定）**｜2 = 用法或文件错
⚠ 4 与 0 必须分开：把"没判"当"过了"，门禁就等于没有。
"""
from __future__ import annotations


# --- 路径真相源（由 tools/decouple_paths.py 注入；单一真相源 = <能力仓库根>/proj.py）---
def _proj_mod():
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


def _tools():
    proj = _proj_mod()
    ffm = Path(str(proj.FFMPEG))
    ffp = Path(str(proj.FFPROBE))
    if not ffm.exists() and shutil.which("ffmpeg"):
        ffm = Path(shutil.which("ffmpeg"))
    if not ffp.exists() and shutil.which("ffprobe"):
        ffp = Path(shutil.which("ffprobe"))
    return ffm, ffp


def _size(path: Path, ffprobe: Path):
    cmd = [str(ffprobe), "-v", "error", "-select_streams", "v:0",
           "-show_entries", "stream=width,height,r_frame_rate", "-of", "json", str(path)]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    st = (json.loads(r.stdout or "{}").get("streams") or [{}])[0]
    fr = st.get("r_frame_rate") or "0/1"
    try:
        n, d = fr.split("/")
        fps = float(n) / float(d) if float(d) else 0.0
    except Exception:
        fps = 0.0
    return int(st.get("width") or 0), int(st.get("height") or 0), fps


def metrics(path: Path, ffmpeg: Path, ffprobe: Path, max_frames: int = 300) -> dict:
    """抽灰度序列 → 算 jitter / mad_cv（统一重采样到 30fps、缩到 320 宽，只比相对量）。"""
    w, h, _ = _size(path, ffprobe)
    if not w or not h:
        raise RuntimeError(f"读不到分辨率：{path}")
    ow = 320
    oh = max(2, int(round(h * ow / w / 2)) * 2)
    cmd = [str(ffmpeg), "-v", "error", "-i", str(path),
           "-vf", f"scale={ow}:{oh}:flags=area,fps=30",
           "-pix_fmt", "gray", "-f", "rawvideo", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    frames = []
    try:
        while len(frames) < max_frames:
            buf = p.stdout.read(ow * oh)
            if not buf or len(buf) < ow * oh:
                break
            frames.append(np.frombuffer(buf, dtype=np.uint8).reshape(oh, ow).astype(np.float32))
    finally:
        try:
            p.stdout.close()
            p.terminate()
        except Exception:
            pass
    if len(frames) < 3:
        raise RuntimeError(f"帧数不足（{len(frames)}），无法评估闪烁")

    means = np.array([f.mean() for f in frames], dtype=np.float64)
    mads = np.array([float(np.abs(frames[i] - frames[i - 1]).mean())
                     for i in range(1, len(frames))], dtype=np.float64)
    jitter = float(np.sqrt(np.mean(np.diff(means) ** 2)))
    mad_cv = float(mads.std() / mads.mean()) if mads.mean() > 0 else 0.0
    return {"frames": len(frames), "jitter": round(jitter, 4), "mad_cv": round(mad_cv, 4)}


def main() -> int:
    ap = argparse.ArgumentParser(description="超分闪烁检测（需与原始片对照才有绝对意义）")
    ap.add_argument("--video", required=True, help="待检片（一般是超分后）")
    ap.add_argument("--ref", default=None, help="基准片（一般是超分前）")
    ap.add_argument("--max-gain", type=float, default=None,
                    help="相对基准的最大抖动增幅（给了才判 FAIL；本机尚未标定，默认只报告）")
    ap.add_argument("--max-frames", type=int, default=300)
    ap.add_argument("--json", default=None)
    args = ap.parse_args()

    ffmpeg, ffprobe = _tools()
    if not ffmpeg.exists() or not ffprobe.exists():
        print(f"[ERR] 找不到 ffmpeg/ffprobe：{ffmpeg} / {ffprobe}", file=sys.stderr)
        return 2

    v = Path(args.video)
    if not v.exists():
        print(f"[ERR] 文件不存在：{v}", file=sys.stderr)
        return 2

    m = metrics(v, ffmpeg, ffprobe, args.max_frames)
    print(f"— {v.name} —")
    print(f"  帧数 {m['frames']}（重采样 30fps 后）")
    print(f"  jitter（亮度跳变 RMS）: {m['jitter']:.4f}")
    print(f"  mad_cv（运动变异系数）: {m['mad_cv']:.4f}")

    gains, reasons = {}, []
    if args.ref:
        rp = Path(args.ref)
        if not rp.exists():
            print(f"[ERR] 基准片不存在：{rp}", file=sys.stderr)
            return 2
        r = metrics(rp, ffmpeg, ffprobe, args.max_frames)
        print(f"— 基准 {rp.name} —")
        print(f"  jitter {r['jitter']:.4f} / mad_cv {r['mad_cv']:.4f}")
        for k in ("jitter", "mad_cv"):
            g = (m[k] / r[k]) if r[k] > 0 else 0.0
            gains[k] = round(g, 3)
        print(f"  增幅: jitter x{gains['jitter']:.2f} / mad_cv x{gains['mad_cv']:.2f}")
        if args.max_gain:
            bad = [k for k, g in gains.items() if g > args.max_gain]
            if bad:
                reasons.append("抖动增幅超阈值：" +
                               "；".join(f"{k} x{gains[k]:.2f} > {args.max_gain}" for k in bad))

    if args.max_gain and not args.ref:
        print("[WARN] 给了 --max-gain 却没有 --ref：无法算增幅，只报告不判定", file=sys.stderr)

    # ⚠ 没给阈值 = **没判定**，不是通过。退出码单独给 4（UNVERIFIED），
    #   否则调用方会把"没判"当"过了" —— 那正是门禁形同虚设的成因。
    ok = not reasons
    judged = bool(args.max_gain and args.ref)
    if judged:
        print(f"\n结论：{'PASS' if ok else 'FAIL'}")
    else:
        print("\n结论：UNVERIFIED（未标定：缺 --max-gain 或 --ref ⇒ **只报告，不作门禁**）")
        print("      退出码 4，调用方不得把它当通过。")
    if args.json:
        Path(args.json).write_text(json.dumps(
            {"video": str(v), "metrics": m, "ref": args.ref, "gains": gains,
             "reasons": reasons,
             "verdict": "PASS" if ok else "FAIL" if judged else "UNVERIFIED"},
            ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"JSON: {args.json}")
    if not judged:
        return 4
    return 0 if ok else 3


if __name__ == "__main__":
    sys.exit(main())
