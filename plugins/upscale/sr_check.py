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

═══ 判据：为什么不能用"绝对 35 dB"═══
2026-10-01 三家复核一致指出（**三家独立命中同一处**）：**绝对阈值站不住**。

  · 原片本身很糊 ⇒ 回缩比对天然高 PSNR ⇒ 合格素材被误判"空放大"
  · 优质超分回缩后低频结构主导 ⇒ PSNR 也可能 >35 ⇒ 真超分被误判"空放大"

⇒ 改用**相对基线**：脚本自己造一条「纯插值对照」——把原片用 lanczos 放大到交付尺寸
  再缩回原尺寸，算它与原片的 PSNR（这就是"什么都不补"应有的样子），记为 `baseline`。
  **真超分必须比"纯插值"明显更不像原片**（至少低 `DELTA_DB`，默认 3 dB）才算补出了东西。

    empty_threshold = min(35 dB 兜底, baseline - 3 dB)
    psnr >= empty_threshold  ⇒ 空放大 ⇒ FAIL

  `min()` 的两头各有分工：`baseline-3` 防"原片糊就误判"（baseline 低 ⇒ 阈值跟着低），
  35 dB 兜底防"baseline 异常低时把什么都放行"。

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

PSNR_EMPTY = 35.0        # 绝对兜底阈值（与 baseline 取 min，见模块 docstring）
DELTA_DB = 3.0           # 真超分相对「纯插值对照」至少要低这么多 dB
SHARP_GAIN_MIN = 1.05    # 回缩后清晰度相对原始至少提升 5% 才算"补出东西"
SHARP_FLOOR = 1e-6       # 原片清晰度近零时比值失稳 ⇒ 该判据旁路并明示
FRAME_WARN_RATIO = 0.8   # 实际比对帧数 < 预期的 80% ⇒ 警告
DURATION_WARN_SEC = 0.1  # 两片时长差 > 此值 ⇒ 警告（尾部可能错配）
DURATION_FAIL_SEC = 0.5  # 两片时长差 > 此值 ⇒ UNVERIFIED（大概率丢帧/音画错位，第 i 帧已不是同一帧）
FRAME_FAIL_RATIO = 0.5   # < 50% ⇒ **UNVERIFIED（退出码 4）**：没比对够，不能算通过

# 红果交付硬规范（**缺省值**，可用 --spec-* 覆盖；交付规格与出片尺寸是两件事）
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


def open_frames(path: Path, ffmpeg: Path, w: int, h: int, fps: float,
                pre_vf: list[str] | None = None):
    """以 rawvideo bgr24 逐帧吐出（缩放/重采样交给 ffmpeg，比 Python 循环快）。

    `pre_vf` 用来造对照链路：例 `["scale=1080:1920:flags=lanczos"]` 表示
    "先按纯插值放大到交付尺寸"，随后本函数仍会缩回 `w x h` ⇒ 得到插值对照帧。

    ⚠ 帧对齐约定（三家复核指出必须有显式策略）：
    两片**都**过 `fps=` 滤镜 ⇒ 由 ffmpeg 按**时间轴**重采样到同一帧率，
    且都从第 0 秒起算 ⇒ 第 i 帧配第 i 帧。不做"按序号硬配"。
    """
    vf = list(pre_vf or [])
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
                    help=f"绝对兜底阈值：与「基线-{DELTA_DB}dB」取 min（默认 {PSNR_EMPTY}）")
    ap.add_argument("--delta-db", type=float, default=DELTA_DB,
                    help=f"真超分相对插值基线至少要低多少 dB（默认 {DELTA_DB}）")
    ap.add_argument("--baseline", choices=["auto", "none"], default="auto",
                    help="插值对照基线：auto=脚本自己造一条纯插值对照（默认，推荐）；"
                         "none=只用绝对阈值（**不推荐**：原片糊时会误判）")
    ap.add_argument("--max-frames", type=int, default=300, help="最多比对帧数（默认 300）")
    ap.add_argument("--spec-w", type=int, default=SPEC_W, help="交付宽（缺省红果 1080）")
    ap.add_argument("--spec-h", type=int, default=SPEC_H, help="交付高（缺省红果 1920）")
    ap.add_argument("--spec-fps-min", type=float, default=SPEC_FPS_MIN)
    ap.add_argument("--spec-kbps-min", type=float, default=SPEC_KBPS_MIN)
    ap.add_argument("--json", default=None, help="机器可读结果落盘路径")
    args = ap.parse_args()
    # 交付规格参数也要校验：非法值会一路穿透到 ffmpeg，异常或资源耗尽时才炸就晚了
    for label, v in (("--spec-w", args.spec_w), ("--spec-h", args.spec_h)):
        if v <= 0:
            print(f"[ERR] {label} 必须为正整数：{v}", file=sys.stderr)
            return 2
    if args.spec_fps_min < 0 or args.spec_kbps_min < 0:
        print("[ERR] --spec-fps-min / --spec-kbps-min 不得为负", file=sys.stderr)
        return 2
    # 复核 r3（混元）：数值参数只判负数不够，非正整数同样会穿透到 ffmpeg
    if args.max_frames < 3:
        print(f"[ERR] --max-frames 必须 >= 3（当前 {args.max_frames}）", file=sys.stderr)
        return 2
    if args.max_psnr <= 0 or args.delta_db <= 0:
        print(f"[ERR] --max-psnr / --delta-db 必须为正（当前 "
              f"{args.max_psnr} / {args.delta_db}）", file=sys.stderr)
        return 2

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

    # 统一到「原始分辨率 + 同一帧率」比对：交付片缩回，与 raw 逐帧对
    # ⚠ 对齐策略（三家复核要求显式定义）：取**两片较低的帧率**（少造复制帧），
    #   两片都过 fps 滤镜由 ffmpeg 按时间轴重采样 ⇒ 第 i 帧配第 i 帧，不是按序号硬配。
    cands = [f for f in (ri["fps"], di["fps"]) if f > 0]
    fps = min(cands) if cands else 30.0
    # 复核 r3（DeepSeek 分级建议 / 混元 fail-closed 要求）：时长差**分级**——
    #   小差异只警告；大到「第 i 帧已不是同一帧」时，比对结果没有意义 ⇒ UNVERIFIED。
    if ri["duration"] and di["duration"]:
        gap = abs(ri["duration"] - di["duration"])
        if gap > DURATION_FAIL_SEC:
            print(f"[ERR] 两片时长差 {gap:.2f}s > {DURATION_FAIL_SEC}s ⇒ UNVERIFIED："
                  f"大概率丢帧或音画错位，此时配对的第 i 帧不是同一帧，结论不可信",
                  file=sys.stderr)
            return 4
        if gap > DURATION_WARN_SEC:
            print(f"[WARN] 两片时长差 {gap:.2f}s（>{DURATION_WARN_SEC}s）："
                  f"尾部可能错配，比对帧数以较短者为准", file=sys.stderr)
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

    if n < 3:
        print(f"[ERR] 只比对到 {n} 帧（<3）：素材损坏 / 帧率异常 / 两片无法对齐", file=sys.stderr)
        return 2
    durs = [d for d in (ri["duration"], di["duration"]) if d > 0]
    expect = int(min(durs) * fps) if durs else 0
    # 与 flicker 的 UNVERIFIED 保持一致：比对帧数严重不足 ⇒ **没判定**，不是通过
    if expect and n < expect * FRAME_FAIL_RATIO:
        print(f"[ERR] 实际只比对 {n} 帧，不足预期 {expect} 帧的 "
              f"{FRAME_FAIL_RATIO:.0%} ⇒ UNVERIFIED（有一路提前结束，结论不可信）",
              file=sys.stderr)
        return 4
    if expect and n < expect * FRAME_WARN_RATIO:
        print(f"[WARN] 实际比对 {n} 帧，少于预期 {expect} 帧的 "
              f"{FRAME_WARN_RATIO:.0%}（有一路提前结束）", file=sys.stderr)

    psnr = float(np.mean(psnrs))
    sr, sb = float(np.mean(sharp_raw)), float(np.mean(sharp_back))
    gain = (sb / sr) if sr > SHARP_FLOOR else 0.0

    # ---- 插值对照基线 ----
    # 三家复核一致指出：绝对阈值在原片糊 / 优质超分两种情况下都会误判。
    # 这里**自己造一条纯插值对照**（原片 lanczos 放大到交付尺寸 → 再缩回），
    # 它的 PSNR 就是"什么都不补"应有的样子；真超分必须明显低于它。
    baseline = None
    if args.baseline == "auto" and di["w"] and di["h"]:
        try:
            pr2, _, _ = open_frames(raw_p, ffmpeg, ri["w"], ri["h"], fps)
            pb, _, _ = open_frames(raw_p, ffmpeg, ri["w"], ri["h"], fps,
                                   pre_vf=[f"scale={di['w']}:{di['h']}:flags=lanczos"])
            bs: list[float] = []
            try:
                for _ in range(n):
                    a = read_frame(pr2, ri["w"], ri["h"])
                    b = read_frame(pb, ri["w"], ri["h"])
                    if a is None or b is None:
                        break
                    bs.append(float(cv2.PSNR(a, b)))
            finally:
                for p in (pr2, pb):
                    try:
                        p.stdout.close()
                        p.terminate()
                    except Exception:
                        pass
            if len(bs) >= 3:
                baseline = float(np.mean(bs))
        except (OSError, ValueError, RuntimeError, cv2.error) as exc:
            # 复核 r3：except **收窄**到「解码/管道/数值」类，其余异常让它炸（fail-fast），
            # 不把权限错误、逻辑错误伪装成"基线算不出来"静默吞掉。
            print(f"[ERR] 插值对照基线算不出来（{type(exc).__name__}: {exc}）", file=sys.stderr)
        # 复核 r3（混元 + DeepSeek 一致命中）：基线不可用时**退回绝对阈值 = 把阈值放宽**
        #   （43 dB → 35 dB），是**放行倾向**，与 fail-closed 冲突 ⇒ 一律 UNVERIFIED。
        #   同时这里也统一了「基线帧数 <3」与「比对帧数 <3」两个分支（r3 指出二者动作矛盾）。
        if baseline is None and args.baseline == "auto":
            print("[ERR] 插值对照基线不可用 ⇒ UNVERIFIED："
                  "没有对照就没有判据，此时出 PASS/FAIL 都是猜", file=sys.stderr)
            return 4

    threshold = max(args.max_psnr, baseline - args.delta_db) if baseline else args.max_psnr
    # 复核 r3（DeepSeek 情形③）：原片极糊时 baseline 本身就低，max() 会退化为绝对阈值 35，
    #   此时「>=35」已不代表"像原片"，绝对下限与基线语义脱钩 ⇒ 判据失效，UNVERIFIED。
    if baseline is not None and baseline < args.max_psnr + args.delta_db:
        print(f"[ERR] 纯插值对照基线仅 {baseline:.2f} dB < "
              f"{args.max_psnr + args.delta_db:.2f} dB（原片本身极糊或放大倍数过小）⇒ "
              f"UNVERIFIED：阈值退化为绝对下限，判据已失去语义", file=sys.stderr)
        return 4
    print("\n— 回缩比对（交付片缩回原始分辨率后与原始逐帧比）—")
    print(f"  比对帧数: {n}   对齐帧率: {fps:g}fps")
    print(f"  交付片回缩 PSNR: {psnr:.2f} dB")
    if baseline is not None:
        print(f"  纯插值对照基线: {baseline:.2f} dB  （原片放大到 {di['w']}x{di['h']} 再缩回）")
    # ⚠ 是 **max** 不是 min（2026-10-01 r2 复核抓出的方向错误）：
    #   用 min 时，正常基线（≈46 dB）下 baseline-3 恒大于 35 ⇒ 阈值恒为 35 ⇒ 基线形同虚设。
    #   max 的语义是「两条都满足才判空放大」：既明显像原片（≥35），
    #   又不比纯插值对照更好（≥baseline-δ）⇒ 才判它没补出东西。
    print(f"  空放大阈值: {threshold:.2f} dB = max(绝对 {args.max_psnr}, "
          f"基线-{args.delta_db})  **两条都满足才判空放大**")
    print(f"  清晰度(拉普拉斯方差): 原始 {sr:.1f} → 回缩后 {sb:.1f}  （x{gain:.2f}）")

    reasons = []
    if psnr >= threshold:
        tail = (f"，且不低于纯插值对照（{baseline:.2f} dB）" if baseline is not None else "")
        reasons.append(f"空放大：回缩 PSNR {psnr:.2f} dB >= 阈值 {threshold:.2f} dB{tail}，"
                       f"放大的 {di['w']}x{di['h']} 里装的信息量 = {ri['w']}x{ri['h']}")
    if sr < SHARP_FLOOR:
        print("  [WARN] 原片清晰度近零 ⇒ 清晰度比值判据**旁路**（比值在此失稳）", file=sys.stderr)
    elif gain < SHARP_GAIN_MIN:
        reasons.append(f"回缩后清晰度仅 x{gain:.2f}（< {SHARP_GAIN_MIN}），未补出高频细节")

    # 交付规格体检（**缺省红果硬规范**；可用 --spec-* 覆盖 —— 交付规格与出片尺寸是两件事）
    spec = []
    if (di["w"], di["h"]) != (args.spec_w, args.spec_h):
        spec.append(f"分辨率 {di['w']}x{di['h']} ≠ {args.spec_w}x{args.spec_h}")
    if 0 < di["fps"] < args.spec_fps_min:
        spec.append(f"帧率 {di['fps']}fps < {args.spec_fps_min}fps")
    if 0 < di["kbps"] < args.spec_kbps_min:
        spec.append(f"码率 {di['kbps']}kbps < {args.spec_kbps_min}kbps")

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

    out = {"raw": ri, "delivered": di, "frames": n, "fps_aligned": fps,
           "scale_x": round(scale_x, 4),
           "psnr_db": round(psnr, 2),
           "baseline_psnr_db": None if baseline is None else round(baseline, 2),
           "empty_threshold_db": round(threshold, 2),
           "sharp_raw": round(sr, 2), "sharp_back": round(sb, 2),
           "sharp_gain": round(gain, 3), "spec_problems": spec, "reasons": reasons,
           "verdict": "PASS" if ok else "FAIL"}
    if args.json:
        Path(args.json).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"  JSON: {args.json}")
    return 0 if ok else 3


if __name__ == "__main__":
    sys.exit(main())
