#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""画风巡检拼图生成器（CPU，不占 GPU）。

给 gate_style.py 的台账提供「人眼确认」素材：对指定段各抽**中帧**，
横向 2 列拼图输出一张 PNG，供人眼判断画风是否为 3D 卡通。

注意：**必须取中帧**，不能取 t=0 —— Ref2VA 出片的首帧常常就是
参考图本身，拿首帧判画风会得到"参考图"而非"出片"的结论。

用法：
  python _style_sheet.py --ep 1 --shots 1-4A 1-7b 1-7c 1-8 --out 成片/E1/_stylecheck/STYLE_巡检_E1_新增4段_0930.png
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
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJ = Path(_proj_mod().PROJ.as_posix())
FFMPEG = Path(_proj_mod().SOFT.as_posix() + r"/ffmpeg/ffmpeg")


def duration_of(path: Path) -> float:
    """用 ffmpeg -i 的 stderr 解析时长（-show_entries 在本机不稳定）。"""
    r = subprocess.run([str(FFMPEG), "-hide_banner", "-i", str(path)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", r.stderr or "")
    if not m:
        raise RuntimeError(f"解析不到时长：{path}")
    h, mi, s = int(m.group(1)), int(m.group(2)), float(m.group(3))
    return h * 3600 + mi * 60 + s


def grab(path: Path, t: float, out: Path, width: int = 540) -> None:
    subprocess.run([str(FFMPEG), "-v", "error", "-ss", f"{t:.2f}", "-i", str(path),
                    "-frames:v", "1", "-vf", f"scale={width}:-1", "-q:v", "2",
                    str(out), "-y"], check=True)
    if not out.exists():
        raise RuntimeError(f"抽帧失败（未落盘）：{out}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ep", default="1")
    ap.add_argument("--shots", nargs="+", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--at", type=float, default=0.5, help="取帧位置（占时长比例，默认 0.5=中帧）")
    ap.add_argument("--cols", type=int, default=2)
    args = ap.parse_args()

    ep_dir = PROJ / "成片" / f"E{args.ep}"
    out = Path(args.out) if Path(args.out).is_absolute() else PROJ / args.out
    tmp = out.parent / "_tmp_sheet"
    tmp.mkdir(parents=True, exist_ok=True)

    tiles: list[Path] = []
    for s in args.shots:
        f = ep_dir / f"{s}_红果规格.mp4"
        if not f.exists():
            print(f"⚠ 缺素材，跳过：{f.name}")
            continue
        d = duration_of(f)
        t = max(0.0, d * args.at)
        p = tmp / f"{s}.png"
        grab(f, t, p)
        print(f"  {s:8s} 时长 {d:6.2f}s → 取 {t:5.2f}s  → {p.name}")
        tiles.append(p)

    if len(tiles) < 2:
        print("✗ 可用素材不足 2 个，无法拼图")
        return 2

    # 用 scale+pad 统一尺寸后 tile 拼接：不同素材高度可能差几个像素
    cols = args.cols
    rows = (len(tiles) + cols - 1) // cols
    inputs: list[str] = []
    for p in tiles:
        inputs += ["-i", str(p)]
    # 先统一到同一高度 960（540 宽的 16:9 竖屏约 960），再 tile
    fc = ("[0:v]scale=540:960:force_original_aspect_ratio=decrease,"
          "pad=540:960:(ow-iw)/2:(oh-ih)/2:color=black[v0];")
    for i in range(1, len(tiles)):
        fc += (f"[{i}:v]scale=540:960:force_original_aspect_ratio=decrease,"
               f"pad=540:960:(ow-iw)/2:(oh-ih)/2:color=black[v{i}];")
    # xstack 的 layout 必须显式给出每个输入的位置（tile 过滤器对单帧输入无效）
    layout = "|".join(
        f"{ (i % cols) * 540 }_{ (i // cols) * 960 }" for i in range(len(tiles))
    )
    cat = "".join(f"[v{i}]" for i in range(len(tiles)))
    fc += f"{cat}xstack=inputs={len(tiles)}:layout={layout}[o]"

    subprocess.run([str(FFMPEG), "-v", "error", *inputs, "-filter_complex", fc,
                    "-map", "[o]", str(out), "-y"], check=True)
    if not out.exists():
        print("✗ 拼图未落盘")
        return 3
    print(f"✓ 拼图 → {out}  （{cols} 列 × {rows} 行，段序：{' '.join(args.shots)}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
