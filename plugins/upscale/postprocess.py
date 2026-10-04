# -*- coding: utf-8 -*-
"""标准后处理工作流：把「出片 → 超分 → 验收 → 擦字 → 规整」串成一条通用链。

═══ 为什么要有这条链（2026-10-03 事故固化）═══
能力本来都在：`upscale.py`（超分）、`erase_text.py`（擦字）、`sr_check.py`（空放大检测）——
但它们之间**没有通用工作流串接**，于是实际出片时被手工拼装，
结果跑成了「lanczos 空放大 + 跳过擦字 + 跳过验收」→ 交付片糊、伪字漏检。
本命令把标准顺序固化为**一条命令**，换任何项目、任何段清单都能跑：

    抽帧超分(upscale.py, provider 由环境变量选)
      → sr-check 空放大验收（fail-closed：PSNR 判空放大即中止，绝不进成片）
      → 规整交付规格（scale=1080:1920 + 码率保障）
      → erase-text 伪字擦除（**在 1080p 上检测**，比超分中间态快 1.78 倍且更准）
      → 规格复检（擦字后重编码，须再验一次规格）
      → 旧交付版自动备份（`_v1_backup/`，不覆盖丢历史）

═══ 为什么擦字必须放在规整**之后**（2026-10-04 事故固化）═══
原顺序是「超分 → 擦字 → 规整」，擦字吃的是 x4 中间态 **1440×2560**。
实测：s03（150 帧 / 5 秒）在 1440×2560 上跑 PP-OCRv5 全 CPU 检测
**25 分钟未完成**，单核占用仅 6%；21 段共 1792 帧，按此速率需数小时——
出片瓶颈已从 GPU 超分转移到 CPU 擦字。
面积比 1440×2560 / 1080×1920 = 1.78 倍，缩到交付规格后再检测
**快约 1.78 倍**；且本脚本原注释本就写着"1080p 上检测，比低分辨率准"——
即**原顺序与自己的设计意图相矛盾**。今起固定为「先规整、后擦字」。

═══ 用法（路径与段清单全部参数化，能力零内容）═══
    python postprocess.py --raw-dir <项目根>/成片/<集> --segments s01 s02
    python postprocess.py --raw-dir <...> --final-dir <...> --suffix-raw _raw.mp4
    python postprocess.py --raw-dir <...> --skip-erase        # 只超分+验收+规整
    python postprocess.py --raw-dir <...> --erase-sample 2    # 擦字隔帧检测（更快）

性能备注（2026-10-04 实测定量）：擦字用 PP-OCRv5 **mobile** 检测器（`--fast-det`），
server 版在 CPU 上 ~10 秒/帧、单核占用 5%，是出片瓶颈；且喂 1080p 与 1440x2560
耗时一样（检测器内部固定缩放），**缩小尺寸不提速**。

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
import json
import math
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
# ── 交付规格：唯一来源是 ../spec.py，禁止在此重定义（2026-10-03 UAT 裁定）──
# 事故背景：本文件曾硬编码 SPEC_FPS_MIN=30，而 sr_check.py 硬编码 25 ——
# 同一条"交付帧率下限"两个门禁开口不一。规格常量从今起只准有一处定义。
import sys as _sys
_sys.path.insert(0, str(Path(__file__).resolve().parent))
# SPEC_VERSION：验收记录要能追溯"当时用的是哪套阈值"（帧率下限 25→30 之后尤其重要）
from spec import (SPEC_W, SPEC_H, SPEC_FPS_MIN, SPEC_KBPS_MIN,  # noqa: E402
                  SPEC_VERSION)

MIN_KBPS = SPEC_KBPS_MIN                        # 交付码率底线（同上：单一真相源）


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


def _probe_stream(p: Path) -> dict:
    """取视频流的分辨率/帧率（最终规格校验用，fail-closed）。"""
    out = sh([_PROJ.FFPROBE, "-v", "error", "-select_streams", "v:0",
              "-show_entries", "stream=width,height,r_frame_rate",
              "-of", "default=nw=1", p])
    d = {}
    for line in out.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            d[k.strip()] = v.strip()
    return d


def verify_report(p: Path) -> dict:
    """交付件最终体检 **报告**：规格（分辨率/帧率）+ 码率，带 `spec_version`。

    ⚠ 为什么必须有这一步（2026-10-03 事故）：
    原来把 sr_check 放在超分之后，指望它顺带查出“规格不对”。但它那时看到的是
    x4 中间尺寸（1440x2560），只可能是 FAIL；而真正该查规格的是**规整之后**。
    两个层级的检查不能压在一次判定里 —— 中间态查画质，最终态查规格，分工明确。

    返回 dict：`spec_version` 让这份验收记录能追溯"当时用的是哪套阈值"；
    `problems` 为问题清单（空 = 合格）。
    """
    bad = []
    st = _probe_stream(p)
    try:
        w, h = int(st.get("width", 0)), int(st.get("height", 0))
    except ValueError:
        w = h = 0
    if (w, h) != (SPEC_W, SPEC_H):
        bad.append(f"分辨率 {w}x{h} ≠ {SPEC_W}x{SPEC_H}")
    # ⭐⭐ 帧率必须**白名单放行**：只有「有限数值 且 ≥ 下限」才放行。
    #   旧写法是两条**否定式**判据（`fps<=0` 记问题 / `fps<下限` 记问题），
    #   而 ffprobe 返回 `1e400/1` ⇒ fps=inf、`nan/1` ⇒ fps=nan 时，
    #   `inf<=0` 与 `inf<30` **都是 False**、`nan<=0` 与 `nan<30` **也都是 False**
    #   ⇒ 两条分支都不命中 ⇒ **静默放行**（实测已确认，是 fail-open）。
    #   一张帧率根本读不出来的片子会被当成合格交付。⇒ 一律用 `math.isfinite` 把关。
    raw_fps = st.get("r_frame_rate", "")
    num, _, den = raw_fps.partition("/")
    fps = 0.0
    try:
        fps = float(num) / float(den) if den and float(den) != 0 else 0.0
    except (ValueError, ZeroDivisionError):
        fps = 0.0
    if not num or not den or not math.isfinite(fps) or fps <= 0:
        bad.append(f"帧率不可解析/非有限：r_frame_rate={raw_fps or '(空)'}（解析值 "
                   f"{fps!r}；nan/inf/读不到 一律不得放行）")
    elif fps < SPEC_FPS_MIN:
        bad.append(f"帧率 {fps:.3f}fps < {SPEC_FPS_MIN}fps")
    kb = kbps_of(p)
    if kb < MIN_KBPS:
        bad.append(f"码率 {kb:.0f}kbps < {MIN_KBPS:.0f}kbps")
    return {"spec_version": SPEC_VERSION, "spec": {"w": w, "h": h},
            "fps": fps if math.isfinite(fps) else repr(fps),
            "kbps": round(kb, 1), "problems": bad}


def verify_final(p: Path) -> list:
    """兼容包装：只返回问题清单（旧的调用契约不变）。要 `spec_version` 用 `verify_report`。"""
    return verify_report(p)["problems"]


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
    ap.add_argument("--erase-sample", type=int, default=1,
                    help="擦字检测采样步长（>1 隔帧检测，线性提速；默认 1=逐帧）")
    ap.add_argument("--keep-work", action="store_true", help="保留中间产物目录")
    ap.add_argument("--force", action="store_true", help="交付件已存在也强制重做（默认断点续跑：存在即跳过）")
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
    skipped, rebuilt = [], []          # 跳过（交付件体检通过）/ 重做（旧交付件体检不过）
    for raw in raws:
        stem = raw.name[: -len(a.suffix_raw)]
        t0 = time.time()
        work = final_dir / "_postwork" / stem
        work.mkdir(parents=True, exist_ok=True)
        final = final_dir / f"{stem}{a.suffix_final}"
        if final.exists() and not a.force:
            # 断点续跑：最终交付件已在 ⇒ 该段全链路（超分→验收→规整→擦字→体检）都已走过。
            # 没有这个的话，长跑中途被杀一次，重启就要把前面所有段重烧一遍 GPU（2026-10-03 实测）。
            #
            # ⚠ 2026-10-04 修：旧判据是"final 在 ⇒ 全链路都走过"，**不重新校验该文件**——
            #   中断留下的半截文件、被否决的旧版本都会被当成品一路带下去。
            #   现在必须重跑体检（规格 + 有限帧率 + 码率 + 可读时长），过了才算跳过，不过就重做。
            try:
                rep = verify_report(final)
                dur = duration_of(final)
            except Exception as e:                                     # ffprobe 读不出 ⇒ 当半截
                rep, dur = {"problems": [f"体检读不出：{e}"]}, 0.0
            if not rep["problems"] and dur > 0.05:
                print(f"[{stem}] ✓ 交付件已存在且体检通过（{dur:.2f}s），跳过"
                      f"（--force 可强制重做）", flush=True)
                skipped.append(stem)
                continue
            print(f"[{stem}] ✗ 已存在的交付件体检不过（{('；'.join(rep['problems']))[:200]}；"
                  f"dur={dur:.2f}s）→ 视为半截/旧版本，重做", flush=True)
            rebuilt.append(stem)
        try:
            # 1) 真超分（upscale.py，provider 环境变量透传）
            sr = work / f"{stem}_sr.mp4"
            if sr.exists():
                # 中间件级断点：链路被中断重启时，已超分成功的段不重烧 GPU
                print(f"[{stem}] ↷ 超分中间件已存在，跳过超分", flush=True)
            else:
                sh([sys.executable, UPSACLE_PY, "--in", raw, "--out", sr,
                    "--scale", str(a.scale), "--tile", str(a.tile),
                    "--fps", str(a.fps)])
            n_frames = sr  # 占位说明：upscale.py 内部已做抽帧/合帧

            # 2) sr-check 空放大验收（fail-closed）
            #    ⚠ 必须 --no-spec：此刻是 x4 中间尺寸（1440x2560），交付规格尚未落地。
            #      让 sr_check 顺带查规格 ⇒ 必然 FAIL ⇒ 成功的超分被判死（2026-10-03 事故）。
            check = sh([PY_QC, SR_CHECK_PY, "--raw", raw, "--delivered", sr,
                        "--no-spec"])
            print(f"[{stem}] sr-check：{check.strip().splitlines()[-1] if check.strip() else '(无输出)'}",
                  flush=True)

            # 3) 规整交付规格（缩到 1080x1920 + 码率保障）——final 已在循环开头定义
            #    ⚠ 必须排在擦字**之前**：擦字在上游会吃 x4 中间态 1440x2560，
            #      检测耗时是 1080p 的 1.78 倍（2026-10-04 实测：150 帧跑 25 分钟未完）。
            std = work / f"{stem}_std.mp4"
            sh([FFMPEG, "-y", "-i", sr, "-vf",
                f"scale={SPEC_W}:{SPEC_H}:flags=lanczos",
                "-r", str(a.fps), "-c:v", "libx264", "-b:v", "12M",
                "-pix_fmt", "yuv420p", "-movflags", "+faststart", std])

            # 4) 伪字擦除（**在 1080p 交付规格上检测**；无文字时输出≈输入）
            #    断点续跑：擦字产物已存在则跳过（长跑被杀重启不重烧 CPU）
            #    ⚠ 必须带 --fast-det：PP-OCRv5_server 是大模型，CPU 上实测 ~10 秒/帧、
            #      单核占用仅 5%（2026-10-04 实测定量）。本来以为"缩到 1080p 会快 1.78 倍"
            #      —— **实测推翻**：检测器内部会把输入缩放到固定尺寸，与喂进去的分辨率无关，
            #      1080p 与 1440x2560 耗时几乎一样。真瓶颈是 server 模型本身，
            #      mobile 版（--fast-det）才是有效提速手段；对"检测有无幻觉乱码"这个粗判足够。
            deliver = work / f"{stem}_erase.mp4"
            if a.skip_erase:
                shutil.copy2(std, deliver)
                print(f"[{stem}] 擦字跳过（--skip-erase）", flush=True)
            elif deliver.exists():
                print(f"[{stem}] ↷ 擦字产物已存在，跳过擦字", flush=True)
            else:
                erase_cmd = [PY_VSR, ERASE_PY, "--video", std, "--out", deliver, "--fast-det"]
                if a.erase_sample > 1:
                    erase_cmd += ["--sample", str(a.erase_sample)]
                sh(erase_cmd)

            # 5) **最终规格体检** —— 1080x1920/30fps/5500kbps 在**擦字后**查：
            #    擦字会重编码，规格可能被动过（码率/帧率），故必须查在这之后。
            #    （sr-check 在步骤 2 只判画质，见 verify_final 头注）
            rep = verify_report(deliver)   # 带 spec_version：验收记录可追溯用的哪套阈值
            bad = rep["problems"]
            if bad:
                raise RuntimeError("规整后规格不达标：" + "；".join(bad)
                                   + " ｜ " + json.dumps(rep, ensure_ascii=False))
            print(f"[{stem}] 规格体检 spec_version={rep['spec_version']} ✓", flush=True)

            # 6) 旧交付版备份后覆盖
            final_dir.mkdir(parents=True, exist_ok=True)
            if final.exists():
                backup.mkdir(parents=True, exist_ok=True)
                shutil.copy2(final, backup / final.name)
            shutil.copy2(deliver, final)

            print(f"[{stem}] 完成（{time.time()-t0:.0f}s）→ {final.name}", flush=True)
            ok.append(stem)
        except Exception as e:  # noqa: BLE001
            print(f"[{stem}] 失败：{e}", flush=True)
            fail.append(stem)
            # ⚠ 失败**保留** work 目录（2026-10-03 事故：旧逻辑无条件删掉中间产物，
            #   12 段连续失败却查无可查，只能靠猜。失败现场是唯一证据，不许清。）
            print(f"[{stem}] 保留现场：{work}", flush=True)
        finally:
            if not a.keep_work and stem not in fail:
                shutil.rmtree(work, ignore_errors=True)

    print(f"[postprocess] 成功 {len(ok)} 跳过 {len(skipped)}（其中重做旧件 {len(rebuilt)}） 失败 {len(fail)}"
          + (f" 失败段={fail}" if fail else ""), flush=True)
    # 机读摘要：Java 侧读它断言"真做了活"，并把 skipped 数记进台账。
    # ★ 2026-10-04：脚本把"交付件已存在，跳过"计入 ok ⇒ exit 0 既可能是真做了 12 段，
    #   也可能是 12 段全跳过（零工作量）。退出码单独一个判据不够，必须有机读计数。
    print("[postprocess] SUMMARY " + json.dumps(
        {"segments": len(raws), "produced": len(ok), "skipped": len(skipped),
         "rebuilt": len(rebuilt), "failed": len(fail)}, ensure_ascii=False), flush=True)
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
