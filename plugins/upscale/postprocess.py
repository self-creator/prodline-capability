# -*- coding: utf-8 -*-
"""标准后处理工作流：把「出片 → 超分 → 验收 → 擦字 → 规整」串成一条通用链。

═══ 为什么要有这条链（2026-10-03 事故固化）═══
能力本来都在：`upscale.py`（超分）、`erase_text.py`（擦字）、`sr_check.py`（空放大检测）——
但它们之间**没有通用工作流串接**，于是实际出片时被手工拼装，
结果跑成了「lanczos 空放大 + 跳过擦字 + 跳过验收」→ 交付片糊、伪字漏检。
本命令把标准顺序固化为**一条命令**，换任何项目、任何段清单都能跑：

    抽帧超分(upscale.py, provider 由环境变量选)
      → sr-check 空放大验收（fail-closed：PSNR 判空放大即中止，绝不进成片）
      → erase-text 伪字擦除（1080p 上检测，比低分辨率准）
      → 规整交付规格（scale=1080:1920 + 码率保障）
      → 旧交付版自动备份（`_v1_backup/`，不覆盖丢历史）

═══ 用法（路径与段清单全部参数化，能力零内容）═══
    python postprocess.py --raw-dir <项目根>/成片/<集> --segments s01 s02
    python postprocess.py --raw-dir <...> --final-dir <...> --suffix-raw _raw.mp4
    python postprocess.py --raw-dir <...> --skip-erase        # 只超分+验收

环境变量（provider 选型，见 upscale.py 头注）：
    UPSCALE_PROVIDER=ncnn  UPSCALE_BIN=<ncnn exe>  UPSCALE_MODEL=<模型名>

退出码：0 完成｜2 用法/文件错｜3 provider 未配置｜4 sr-check 验收未过（空放大）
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
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

_PROJ = _proj_mod()
PLUGIN_DIR = Path(__file__).resolve().parent
UPSACLE_PY = PLUGIN_DIR / "upscale.py"          # 同插件内引用
SR_CHECK_PY = _PROJ.plugin_file("sr_check.py")  # 跨插件引用必须走 plugin_file
ERASE_PY = _PROJ.plugin_file("erase_text.py")   # 跨插件引用必须走 plugin_file
FFMPEG = Path(str(_PROJ.FFMPEG))
PY_QC = Path(str(_PROJ.PYTHON_QC))              # 带 cv2/numpy 的解释器（sr_check 用）
PY_VSR = Path(str(_PROJ.PYTHON_VSR))            # 带 paddle 的解释器（erase 用）
MIN_KBPS = 5500.0                               # 交付码率底线（与 upscale.py 同源阈值）


def sh(cmd, **kw) -> str:
    r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", **kw)
    if r.returncode != 0:
        raise RuntimeError(f"rc={r.returncode} {(r.stderr or r.stdout or '').strip()[-600:]}")
    return r.stdout


def duration_of(p: Path) -> float:
    out = sh([_PROJ.FFPROBE, "-v", "error", "-show_entries", "format=duration",
              "-of", "default=nw=1:nk=1", p])
    return float(out.strip() or 0)


def kbps_of(p: Path) -> float:
    out = sh([_PROJ.FFPROBE, "-v", "error", "-show_entries", "format=bit_rate",
              "-of", "default=nw=1:nk=1", p])
    return float(out.strip() or 0) / 1000.0


def main() -> int:
    ap = argparse.ArgumentParser(description="标准后处理工作流：超分→验收→擦字→规整")
    ap.add_argument("--raw-dir", required=True, help="*_raw 段所在目录（项目根下）")
    ap.add_argument("--final-dir", default=None, help="交付段输出目录（缺省=raw-dir）")
    ap.add_argument("--suffix-raw", default="_raw.mp4")
    ap.add_argument("--suffix-final", default="_红果规格.mp4")
    ap.add_argument("--segments", nargs="*", default=None,
                    help="段号清单（缺省=raw-dir 全部 raw 段）")
    ap.add_argument("--scale", type=int, default=4)
    ap.add_argument("--tile", type=int, default=384)
    ap.add_argument("--fps", type=float, default=30.0)
    ap.add_argument("--skip-erase", action="store_true", help="跳过擦字步（默认开启）")
    ap.add_argument("--keep-work", action="store_true", help="保留中间产物目录")
    a = ap.parse_args()

    provider = (os.environ.get("UPSCALE_PROVIDER") or "none").strip().lower()
    if provider == "none":
        print(UPSCALE_PY_HINT, file=sys.stderr)
        return 3

    raw_dir = Path(a.raw_dir).resolve()
    final_dir = Path(a.final_dir).resolve() if a.final_dir else raw_dir
    backup = final_dir / "_v1_backup"

    raws = sorted(raw_dir.glob(f"*{a.suffix_raw}"))
    if a.segments:
        raws = [p for p in raws if p.name[: -len(a.suffix_raw)] in set(a.segments)]
    if not raws:
        print(f"[ERR] raw-dir 中没有匹配 *{a.suffix_raw} 的段：{raw_dir}", file=sys.stderr)
        return 2
    print(f"[postprocess] {len(raws)} 段  provider={provider}  scale=x{a.scale}", flush=True)

    ok, fail = [], []
    for raw in raws:
        stem = raw.name[: -len(a.suffix_raw)]
        t0 = time.time()
        work = final_dir / "_postwork" / stem
        work.mkdir(parents=True, exist_ok=True)
        try:
            # 1) 真超分（upscale.py，provider 环境变量透传）
            sr = work / f"{stem}_sr.mp4"
            sh([sys.executable, UPSACLE_PY, "--in", raw, "--out", sr,
                "--scale", str(a.scale), "--tile", str(a.tile),
                "--fps", str(a.fps)])
            n_frames = sr  # 占位说明：upscale.py 内部已做抽帧/合帧

            # 2) sr-check 空放大验收（fail-closed）
            check = sh([PY_QC, SR_CHECK_PY, "--raw", raw, "--delivered", sr])
            print(f"[{stem}] sr-check：{check.strip().splitlines()[-1] if check.strip() else '(无输出)'}",
                  flush=True)

            # 3) 伪字擦除（1080p/1440p 上检测；无文字时输出≈输入）
            erased = work / f"{stem}_erase.mp4"
            if a.skip_erase:
                shutil.copy2(sr, erased)
                print(f"[{stem}] 擦字跳过（--skip-erase）", flush=True)
            else:
                sh([PY_VSR, ERASE_PY, "--video", sr, "--out", erased])

            # 4) 规整交付规格（缩到 1080x1920 + 码率底线）
            final = final_dir / f"{stem}{a.suffix_final}"
            std = work / f"{stem}_std.mp4"
            sh([FFMPEG, "-y", "-i", erased, "-vf", "scale=1080:1920:flags=lanczos",
                "-r", str(a.fps), "-c:v", "libx264", "-b:v", "12M",
                "-pix_fmt", "yuv420p", "-movflags", "+faststart", std])
            if kbps_of(std) < MIN_KBPS:
                raise RuntimeError(f"规整后码率 {kbps_of(std):.0f}kbps < {MIN_KBPS:.0f}（交付底线）")

            # 5) 旧交付版备份后覆盖
            final_dir.mkdir(parents=True, exist_ok=True)
            if final.exists():
                backup.mkdir(parents=True, exist_ok=True)
                shutil.copy2(final, backup / final.name)
            shutil.copy2(std, final)

            print(f"[{stem}] 完成（{time.time()-t0:.0f}s）→ {final.name}", flush=True)
            ok.append(stem)
        except Exception as e:  # noqa: BLE001
            print(f"[{stem}] 失败：{e}", flush=True)
            fail.append(stem)
        finally:
            if not a.keep_work:
                shutil.rmtree(work, ignore_errors=True)

    print(f"[postprocess] 成功 {len(ok)} 失败 {len(fail)}"
          + (f" 失败段={fail}" if fail else ""), flush=True)
    return 0 if not fail else 2


UPSCALE_PY_HINT = """\
未配置超分 provider（UPSCALE_PROVIDER=none）—— 按 fail-closed 原则不退回插值放大。
配置示例（ncnn-vulkan 版，不占 torch 显存）：
    set UPSCALE_PROVIDER=ncnn
    set UPSCALE_BIN=<realesrgan-ncnn-vulkan.exe 全路径>
    set UPSCALE_MODEL=realesrgan-x4plus
完整选型见 plugins/upscale/upscale.py 头注（realesrgan / ncnn / comfy 三选一）。"""


if __name__ == "__main__":
    sys.exit(main())
