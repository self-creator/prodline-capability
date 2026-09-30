"""去除 ImageGen 输出右下角的「AI生成 WORKBUDDY」水印（确定性修补，非重绘）。

背景：
  ImageGen（云端出图）会在画面右下角烧一个白灰双行水印——
  上行「AI生成」、下行「WORKBUDDY」+ 光标。
  红果短剧要求**无水印**；且本项目自有的 AI 标识方案是
  「片头提示 + 左上角「AI生成」角标 + 文件元数据」（见 产线/AI生成内容标识方案.md），
  右下角这个第三方品牌水印既不合规也没必要。

为什么不用云端重绘去水印：
  生成式 erase 会重绘局部，可能连带改动画面（角色一致性、画风都会漂）。
  ffmpeg 的 delogo 是**确定性插值**，盒子外的像素一个字节都不动 —— 对出片素材更安全。

水印几何（实测 1024x1536 的 ImageGen 输出）：
  水印 bbox ≈ x 895–1024 / y 1462–1536
  → 锚定到右下角：x = W-131, y = H-78, w = 129, h = 76
  （按右下角锚定，所以 1024x1024 / 1024x1536 等任意尺寸都能用）

用法：
  python dewatermark.py --image a.png b.png c.png            # 就地覆盖（先备份）
  python dewatermark.py --glob "成片/E1/*_静帧.png" --dry-run # 只列出待处理
  python dewatermark.py --image a.png --outdir cleaned/       # 输出到别处
  python dewatermark.py --image a.png --keep                  # 保留原图（加 _dewm 后缀）

注意：delogo 的盒子不能贴边（需要至少 1px 邻域），脚本会自动内缩。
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
import glob
import shutil
import subprocess
import sys
from pathlib import Path

FFMPEG = Path(str(_proj_mod().H3_ROOT) + r"\.h3-workbench\bin\ffmpeg.exe")
FFPROBE = FFMPEG.with_name("ffprobe.exe")

# 相对右下角的偏移（按 1024x1536 实测标定）
OFF_X, OFF_Y = 131, 78   # 盒子左上角距右下角的距离
BOX_W, BOX_H = 129, 76


def probe_size(p: Path) -> tuple[int, int]:
    r = subprocess.run(
        [str(FFPROBE), "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height", "-of", "csv=p=0", str(p)],
        capture_output=True, text=True)
    try:
        w, h = (r.stdout or "").strip().split(",")[:2]
        return int(w), int(h)
    except Exception:
        return 0, 0


def delogo_filter(w: int, h: int) -> str | None:
    """按图片尺寸算出 delogo 盒子；贴边时自动内缩。"""
    x = max(0, w - OFF_X)
    y = max(0, h - OFF_Y)
    bw, bh = BOX_W, BOX_H
    # delogo 要求盒子完整落在画面内且周围有邻域
    if x + bw > w - 1:
        x = max(0, w - bw - 1)
    if y + bh > h - 1:
        y = max(0, h - bh - 1)
    if w < 200 or h < 200:
        return None
    return f"delogo=x={x}:y={y}:w={bw}:h={bh}"


def run(images: list[Path], outdir: Path | None, keep: bool, dry: bool) -> int:
    if not FFMPEG.exists():
        print(f"[ERR] 找不到 ffmpeg: {FFMPEG}", file=sys.stderr)
        return 2
    ok = 0
    skipped = 0
    for src in images:
        if not src.exists():
            print(f"[SKIP] 不存在: {src}")
            continue
        # 跳过归档/临时件（以 _ 开头的文件与 _废弃*/_原始* 目录）
        if src.name.startswith("_") or any(part.startswith("_") for part in src.parts):
            skipped += 1
            continue
        # 跳过自身产生的备份，否则重复执行会把备份再处理一遍（踩过：沙箱重试导致 .orig.orig）
        if ".orig." in src.name or src.stem.endswith(".orig"):
            skipped += 1
            continue
        w, h = probe_size(src)
        vf = delogo_filter(w, h)
        if not vf:
            print(f"[SKIP] 尺寸过小/读取失败: {src.name} ({w}x{h})")
            continue
        if outdir:
            dst = outdir / src.name
        elif keep:
            dst = src.with_name(f"{src.stem}_dewm{src.suffix}")
        else:
            dst = src
        print(f"{src.name}  {w}x{h}  {vf}  -> {dst}")
        if dry:
            continue
        outdir and outdir.mkdir(parents=True, exist_ok=True)
        # 就地覆盖要先备份，避免 delogo 失败把原图毁了
        tmp = src.with_name(f"_dw_{src.name}")
        r = subprocess.run([str(FFMPEG), "-y", "-v", "error",
                            "-i", str(src), "-vf", vf, str(tmp)],
                           capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        if r.returncode != 0 or not tmp.exists():
            print(f"  [ERR] delogo 失败: {(r.stderr or '')[-300:]}")
            tmp.unlink(missing_ok=True)
            continue
        if not outdir and not keep:
            shutil.copy2(src, src.with_name(f"{src.stem}.orig{src.suffix}"))
        shutil.move(str(tmp), str(dst))
        ok += 1
    print(f"\n完成 {ok} 张（跳过归档/临时 {skipped} 张）；就地覆盖的原图备份为 *.orig.png")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="去除 ImageGen 右下角 WORKBUDDY 水印")
    ap.add_argument("--image", nargs="*", default=[], help="图片路径（可多个）")
    ap.add_argument("--glob", dest="globpat", action="append",
                    help="通配符（可多次，支持 **），如 '成片/E1/*_静帧.png'")
    ap.add_argument("--outdir", help="输出目录（默认就地覆盖）")
    ap.add_argument("--keep", action="store_true", help="保留原图，输出加 _dewm 后缀")
    ap.add_argument("--dry-run", action="store_true", help="只打印将要处理的内容")
    args = ap.parse_args()

    paths = [Path(p) for p in args.image]
    if args.globpat:
        for pat in args.globpat:
            paths += [Path(p) for p in glob.glob(pat, recursive=True)]
    if not paths:
        ap.error("请用 --image 或 --glob 指定图片")
    return run(paths, Path(args.outdir) if args.outdir else None, args.keep, args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
