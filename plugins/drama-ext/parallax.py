#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""parallax.py —— 静帧 → **多层视差 + 真实镜头轨迹** 视频（漫剧的主力形态）

═══ 为什么要有这个能力 ═══
能力仓库里出片只有 H3 一条路，而 H3 是**最贵**的一条。漫剧的主力形态其实是
「批量静帧 + 后期运镜」，但这条能力此前**完全没有对应插件**（见 16 号评估 §6）。

═══ ⚠ 必须满足的红果判据（写在 assemble_e1.py 槽位表里，已实证）═══
    · 连续 3 秒内必须有**真实运动**（角色动作 / 环境运动 / 镜头运动）
    · 三者全无 = 图片轮播，**直接否决**
    · **当前 Ken Burns 只是预览替身，不计入合格**

    ⇒ 单层 zoompan 正是被点名"不计入"的那种。
    ⇒ 本模块生成的是**多层以不同速率运动** ⇒ 层与层之间有**真实相对位移（视差）**，
      这才是镜头运动，不是图片推拉。
    ⇒ 因此：**只给 1 层时本模块拒绝出片**（除非显式 `--allow-single`）——
      那是 Ken Burns，做了也是废片。

═══ 用法 ═══
    # 三层（背景 / 中景 / 前景，最后一层在最上面）
    python parallax.py --layers bg.png,mid.png,fg.png --out 1-2b.mp4 --dur 4 --move pan_right

    # 只打印命令不执行（安全，先看清楚再跑）
    python parallax.py --layers bg.png,fg.png --out x.mp4 --dur 3 --move zoom_in --dry-run

    # 出完立刻用 motion_scan 自检（成片是否真的"在动"）
    python parallax.py --layers bg.png,fg.png --out x.mp4 --dur 3 --selfcheck

镜头运动 `--move`：
    pan_left / pan_right / tilt_up / tilt_down / zoom_in / zoom_out / handheld

退出码：0 正常 ｜ 2 判据不合格（单层推拉 / 自检未过）｜ 3 用法或输入错误
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path


def _proj_mod():
    """路径真相源（能力仓库根 proj.py）—— **不写死任何本机盘符**。"""
    for p in Path(__file__).resolve().parents:
        if (p / "proj.py").exists():
            if str(p) not in sys.path:
                sys.path.insert(0, str(p))
            import proj
            return proj
    raise RuntimeError("找不到 proj.py（能力仓库根 — 路径真相源缺失）")


W, H, FPS = 1080, 1920, 30

# 每种镜头运动：(zoom 幅度, x 位移方向, y 位移方向)
#   zoom 幅度 = 该层在整个时长内的缩放增量（各层按 parallax 系数缩放 ⇒ 形成视差）
#   x/y 方向  = -1 / 0 / 1（位移的符号）
# ⚠ zoom 幅度**不能太小**：位移可用范围 = 入参宽 − 入参宽/zoom。
#   zoom 只到 1.06 时，1080 宽只剩 ~61px 余量，120px 的位移会被 clamp 吃掉
#   ⇒ 画面几乎不动，motion_scan 直接判 FAIL（本机实测过）。
MOVES = {
    "pan_right":  (0.20, -1, 0),
    "pan_left":   (0.20, 1, 0),
    "tilt_down":  (0.20, 0, -1),
    "tilt_up":    (0.20, 0, 1),
    "zoom_in":    (0.26, 0, 0),
    "zoom_out":   (-0.18, 0, 0),
    "handheld":   (0.18, 1, 1),
}

# 运镜前先放大的倍数 —— 给位移留足余量（否则 zoompan 会 clamp）
OVERSCAN = 1.3


def zoompan_filter(zoom_amp: float, dx: int, dy: int, frames: int, zoom0: float = 1.0) -> str:
    """单层的 zoompan 表达式。

    `on` = 输出帧序号。`zoom` 随时间线性变化，`x/y` 让视窗中心随之平移。
    ⚠ `s=1080x1920` 必须显式给：zoompan 默认输出尺寸会跟输入走，不写会错位。
    """
    z = f"min(max({zoom0:.4f}+{zoom_amp:.6f}*on/{max(1, frames)},1.0001),3.0)"
    return (f"zoompan=z='{z}'"
            f":x='iw/2-(iw/zoom/2)+({dx})*on/{max(1, frames)}'"
            f":y='ih/2-(ih/zoom/2)+({dy})*on/{max(1, frames)}'"
            f":d={frames}:s={W}x{H}:fps={FPS}")


def build_cmd(layers: list, out: Path, dur: float, move: str,
              coeffs: list | None, threads: int, fps: int = FPS) -> list:
    """构造 ffmpeg 命令（纯函数，便于 --dry-run 与测试）。"""
    n = len(layers)
    frames = max(1, int(round(dur * fps)))
    z_amp, sx, sy = MOVES[move]

    if coeffs is None:
        # 缺省：背景动得最少、前景动得最多（线性分配，模拟真实透视）
        coeffs = [round(0.25 + 0.75 * i / max(1, n - 1), 3) for i in range(n)]

    cmd = ["-y", "-hide_banner", "-loglevel", "error"]
    for p in layers:
        cmd += ["-loop", "1", "-t", f"{dur:.3f}", "-i", str(p)]

    # 放大到 OVERSCAN 倍再运镜：zoompan 的位移可用范围 = 输入宽 − 输入宽/zoom，
    # 不预留会被 clamp（实测：不放大时 3s 片子的位移几乎全部被吃掉 → 判 FAIL）。
    ow, oh = int(W * OVERSCAN), int(H * OVERSCAN)
    parts, last = [], None
    for i, p in enumerate(layers):
        c = coeffs[i]
        # 位移像素量：给足余量，让视差在画面上肉眼可见（按放大后的画幅给）
        dx, dy = int(sx * 300 * c), int(sy * 520 * c)
        amp_i = z_amp * c
        # 缩小（zoom_out）必须**从放大态出发**，否则 zoom 会被下限 1.0 clamp 住 ⇒ 不动
        z0 = 1.0 if amp_i >= 0 else 1.0 - amp_i
        f = zoompan_filter(amp_i, dx, dy, frames, zoom0=z0)
        tag = f"[v{i}]"
        parts.append(f"[{i}:v]scale={ow}:{oh}:force_original_aspect_ratio=increase,"
                     f"crop={ow}:{oh},{f}{tag}")
        if last is None:
            last = tag
        else:
            nt = f"[o{i}]"
            parts.append(f"{last}{tag}overlay=0:0:format=auto{nt}")
            last = nt

    cmd += ["-filter_complex", ";".join(parts), "-map", last,
            "-t", f"{dur:.3f}", "-r", str(fps),
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart",
            "-threads", str(threads), str(out)]
    return cmd


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--layers", required=True,
                    help="逗号分隔；**先背景后前景**（最后一层在最上面）")
    ap.add_argument("--out", required=True)
    ap.add_argument("--dur", type=float, default=4.0)
    ap.add_argument("--move", default="pan_right", choices=sorted(MOVES))
    ap.add_argument("--parallax", default=None,
                    help="各层运动幅度系数，逗号分隔，层数须一致（缺省线性分配）")
    ap.add_argument("--fps", type=int, default=FPS)
    ap.add_argument("--threads", type=int, default=4,
                    help="默认 4：给正在跑的出片任务留 CPU")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-single", action="store_true",
                    help="允许单层（= Ken Burns，**不计入合格**，仅用于看构图）")
    ap.add_argument("--selfcheck", action="store_true",
                    help="出片后调 motion_scan 验证是否真的在动")
    a = ap.parse_args()

    layers = [x.strip() for x in a.layers.split(",") if x.strip()]
    if not layers:
        print("✗ --layers 为空", file=sys.stderr)
        return 3
    for p in layers:
        if not os.path.exists(p):
            print(f"✗ 图层不存在：{p}", file=sys.stderr)
            return 3

    # ---- fail-closed：单层 = Ken Burns，被判"不计入合格" ----
    if len(layers) < 2 and not a.allow_single:
        print("✗ 只给了 1 层 —— 单层推拉 = Ken Burns，槽位表明写**不计入合格**。\n"
              "  要么补分层的图（背景/中景/前景），要么显式 --allow-single（仅看构图，不得交付）。",
              file=sys.stderr)
        return 2

    coeffs = None
    if a.parallax:
        coeffs = [float(x) for x in a.parallax.split(",")]
        if len(coeffs) != len(layers):
            print(f"✗ --parallax 有 {len(coeffs)} 个系数，但图层有 {len(layers)} 个",
                  file=sys.stderr)
            return 3

    ff = str(_proj_mod().H3_ROOT) + r"\.h3-workbench\bin\ffmpeg.exe"
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = build_cmd(layers, out, a.dur, a.move, coeffs, a.threads, a.fps)

    if a.dry_run:
        print("ffmpeg " + " ".join(str(c) for c in cmd))
        return 0

    print(f"■ 视差合成：{len(layers)} 层 ｜ {a.move} ｜ {a.dur:g}s @ {a.fps}fps → {out.name}")
    r = subprocess.run([ff] + [str(c) for c in cmd],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0 or not out.exists():
        print(f"✗ ffmpeg 失败 rc={r.returncode}\n{r.stderr[-1200:]}", file=sys.stderr)
        return 3
    print(f"  ✓ 已产出 {out}  {out.stat().st_size} 字节")

    if not a.selfcheck:
        return 0

    # ---- 自检：交付判据是"画面真的在动"，不是"我生成了视频" ----
    ms = Path(__file__).resolve().parent / "motion_scan.py"
    if not ms.exists():
        print("  ⚠ 缺 motion_scan.py，无法自检", file=sys.stderr)
        return 0
    print("  → 自检（motion_scan）…")
    # ⚠ motion_scan 要 cv2：必须挑**图像关的解释器**，不能用当前解释器
    #   （托管 python 没装 cv2 ⇒ 自检会因环境缺依赖而误判 FAIL，那是假红）。
    py = sys.executable
    try:
        qc = Path(str(_proj_mod().PYTHON_QC))
        if qc.exists():
            py = str(qc)
    except Exception:      # noqa: BLE001
        pass
    r2 = subprocess.run([py, str(ms), "--video", str(out)],
                        capture_output=True, text=True, encoding="utf-8", errors="replace")
    print(r2.stdout.rstrip() or r2.stderr[-600:])
    return 2 if r2.returncode != 0 else 0


if __name__ == "__main__":
    raise SystemExit(main())
