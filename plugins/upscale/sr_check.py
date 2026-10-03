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
    python sr_check.py --raw <原始片> --delivered <超分中间态> --no-spec

⚠ `--no-spec`（**后处理链的中间态必须加**）：只判"有没有补出细节"，跳过 1080x1920 交付规格体检。
  超分出来是整数倍尺寸（x4 ⇒ 1440x2560），此刻查规格**必然 FAIL**并把成功的段判死
  （2026-10-03 事故：21 段超分逐个作废，GPU 空烧约 75 分钟）。交付规格由规整后最终验收负责。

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
import math
import os
import shutil
import subprocess
import sys
import traceback
from pathlib import Path

import cv2
import numpy as np

PSNR_EMPTY = 35.0        # 绝对兜底阈值（与 baseline 取 max，见模块 docstring）
DELTA_DB = 3.0           # 真超分相对「纯插值对照」至少要低这么多 dB
SHARP_GAIN_MIN = 1.05    # 回缩后清晰度相对原始至少提升 5% 才算"补出东西"
SHARP_FLOOR = 1e-6       # 原片清晰度近零时比值失稳 ⇒ 该判据旁路并明示
FRAME_WARN_RATIO = 0.8   # 实际比对帧数 < 预期的 80% ⇒ 警告
DURATION_WARN_SEC = 0.1  # 两片时长差 > 此值 ⇒ 警告（尾部可能错配）
DURATION_FAIL_SEC = 0.5  # 两片时长差 > 此值 ⇒ UNVERIFIED（大概率丢帧/音画错位，第 i 帧已不是同一帧）
FRAME_FAIL_RATIO = 0.5   # < 50% ⇒ **UNVERIFIED（退出码 4）**：没比对够，不能算通过
BASELINE_EPS_DB = 0.5    # 复核 r6（DeepSeek）：相对臂对阈值的贡献低于此值 ⇒ 判据失去语义 ⇒ UNVERIFIED
# 复核 r7（DeepSeek）：入口 catch-all 报告所处阶段，让"基线挂了 / 主比对崩了 / 判定段出错"
# 在同一条退出码 4 里也能被运维区分（不用翻栈帧）
_PHASE = "初始化"

# 红果交付硬规范（**缺省值**，可用 --spec-* 覆盖；交付规格与出片尺寸是两件事）
# ── 交付规格：唯一来源是 ../spec.py，禁止在此重定义（2026-10-03 UAT 裁定）──
# ⚠ 本文件原先硬编码 `SPEC_FPS_MIN = 25`，而 postprocess.py 用 30 ——
#   同一条"交付帧率下限"两个门禁开口不一（连同一段自觉稿核出来的静默事故）。
#   现已统一为 30fps（红果交付口径）；改口径只改 spec.py 一处。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parent))
# SPEC_VERSION：本轮把帧率下限从 25 收紧到 30 ⇒ **存量产物重跑会翻红**，
# 验收记录必须能追溯"当时用的是哪套阈值"，否则翻红无法归因。见 spec.py 头注。
from spec import (SPEC_W, SPEC_H, SPEC_FPS_MIN, SPEC_KBPS_MIN,  # noqa: E402
                  SPEC_VERSION)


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


def _reap(p):
    """收割 ffmpeg 子进程：close → terminate → wait(5) → kill → wait(5)。
    r9（GLM）：主比对与基线两处清理逻辑近乎重复 ⇒ 抽公共函数，语义只此一份。
    失败 = 留痕后继续（帧已采齐、判定不受影响），**不上抛**——异常不会到入口
    catch-all（r8b 三家一致的更正：此前分流表声称"上抛→退出4"是失实的）。
    """
    try:
        p.stdout.close()
        p.terminate()
        # 复核 r5（DeepSeek）：terminate 后不 wait 会留僵尸进程（Windows 上句柄
        # 要等 GC 才回收）⇒ 显式收割；超时兜底 kill，绝不在这里卡死主流程
        try:
            p.wait(timeout=5)
        except Exception:
            p.kill()
            p.wait(timeout=5)   # 复核 r6（GLM）：kill 后补收割
    except Exception as exc:
        print(f"[WARN] 子进程清理异常（{type(exc).__name__}: {exc}）"
              f"（进程可能未完全收割，不影响已采帧与判定）", file=sys.stderr)


def _dump_json(args, obj):
    """--json 落盘（r9：UNVERIFIED 路径也要落，让"退出码 4 同码不同因"可机读）。
    临时文件带 pid（r9 GLM：并发运行不互踩）+ 原子替换（r8b GLM；临时文件与目标
    同目录同卷，replace 保持原子语义）。
    写失败会抛 ⇒ 入口 catch-all ⇒ 退出 4：对只采 JSON 的上游等于"没判定"，
    对读 stdout 的上游判定结果仍在——两者都不放行，无安全回归。
    """
    if not getattr(args, "json", None):
        return
    # ⭐ 每一份 JSON 都带 `spec_version`（含 UNVERIFIED 路径）—— 验收记录要能
    #   追溯"当时用的是哪套阈值"，否则存量产物重跑翻红时无法归因。
    #   写在这里而不是逐个调用点，是为了让"漏带版本号"这件事**不可能发生**。
    obj = {"spec_version": SPEC_VERSION, **obj}
    _jtmp = Path(f"{args.json}.{os.getpid()}.tmp")
    _jtmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    _jtmp.replace(args.json)
    print(f"  JSON: {args.json}")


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
    global _PHASE  # 阶段标记要写回模块级，入口 catch-all 才读得到
    ap = argparse.ArgumentParser(description="空放大检测：放大到底有没有补出细节")
    ap.add_argument("--raw", required=True, help="原始片（未放大的那一版）")
    ap.add_argument("--delivered", required=True, help="交付片（放大/超分后的那一版）")
    ap.add_argument("--max-psnr", type=float, default=PSNR_EMPTY,
                    help=f"绝对兜底阈值：与「基线-{DELTA_DB}dB」取 max（默认 {PSNR_EMPTY}）")
    ap.add_argument("--delta-db", type=float, default=DELTA_DB,
                    help=f"真超分相对插值基线至少要低多少 dB（默认 {DELTA_DB}）")
    ap.add_argument("--baseline", choices=["auto", "none"], default="auto",
                    help="插值对照基线：auto=脚本自己造一条纯插值对照（默认，推荐）；"
                         "none=只用绝对阈值（**不推荐**：原片糊时会误判）")
    ap.add_argument("--allow-weak-judgement", action="store_true",
                    help="与 --baseline none 搭配：显式接受弱判据（r9 混元：none 会把"
                         "空放大误放行，缺省此参数时 fail-closed ⇒ UNVERIFIED）")
    ap.add_argument("--max-frames", type=int, default=300, help="最多比对帧数（默认 300）")
    ap.add_argument("--spec-w", type=int, default=SPEC_W, help="交付宽（缺省红果 1080）")
    ap.add_argument("--spec-h", type=int, default=SPEC_H, help="交付高（缺省红果 1920）")
    ap.add_argument("--spec-fps-min", type=float, default=SPEC_FPS_MIN)
    ap.add_argument("--spec-kbps-min", type=float, default=SPEC_KBPS_MIN)
    ap.add_argument("--no-spec", action="store_true",
                    help="**跳过交付规格体检**，只回答「放大有没有补出细节」。"
                         "用于标准后处理链的**中间态**：超分刚出来是整数倍尺寸"
                         "（x4 ⇒ 如 1440x2560），交付规格要到规整落地后才定，"
                         "中间态查规格必然 FAIL —— 见下方『为什么要有 --no-spec』。")
    ap.add_argument("--json", default=None, help="机器可读结果落盘路径")
    args = ap.parse_args()
    _PHASE = "参数与规格校验"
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
    # 复核 r4（DeepSeek）：只有下界没有上界，极大值照样穿透（100 万帧 = 内存/时间耗尽；
    # PSNR 上限 60 dB：8-bit 视频物理上到不了，delta 上限 30 dB 同理——上界是护栏不是业务约束）
    if args.max_frames > 100_000:
        print(f"[ERR] --max-frames 上界 100000（当前 {args.max_frames}）", file=sys.stderr)
        return 2
    if args.max_psnr > 60.0 or args.delta_db > 30.0:
        print(f"[ERR] --max-psnr 上界 60 dB / --delta-db 上界 30 dB（当前 "
              f"{args.max_psnr} / {args.delta_db}）", file=sys.stderr)
        return 2

    # r9（混元 中危）：--baseline none 把基线门与 ε 门双双旁路，判据弱化为纯绝对阈值，
    # 原片糊时空放大会被**误放行**。默认 fail-closed：none 且未显式授权 ⇒ UNVERIFIED
    if args.baseline == "none" and not args.allow_weak_judgement:
        print("[ERR][UNVERIFIED:baseline] --baseline none 会把判据弱化为纯绝对阈值"
              "（无对照，原片糊时空放大会被误放行）⇒ UNVERIFIED；"
              "确要弱判据请显式加 --allow-weak-judgement", file=sys.stderr)
        _dump_json(args, {"verdict": "UNVERIFIED",
                          "unverified_reason": "--baseline none 未显式授权弱判据",
                          "phase": _PHASE})
        return 4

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
    _PHASE = "主比对（raw vs 交付）"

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
            _reap(p)

    if n < 3:
        # r8b（混元）：与下方 50% 门统一语义——"没比对够"是没判定（4），不是参数错误（2）；
        # 基线帧数 <3 走的也是 4，两条同一失败类别不应分叉
        print(f"[ERR][UNVERIFIED:frames] 只比对到 {n} 帧（<3）：素材损坏 / 帧率异常 / 两片无法对齐",
              file=sys.stderr)
        _dump_json(args, {"verdict": "UNVERIFIED",
                          "unverified_reason": f"比对帧数 {n} < 3", "phase": _PHASE})
        return 4
    durs = [d for d in (ri["duration"], di["duration"]) if d > 0]
    # r9（GLM）：durs 为空 ⇒ expect=0 ⇒ 50%/80% 门静默旁路，只剩 n<3 把关——
    # 与"证据不足 ⇒ UNVERIFIED"的取向相悖 ⇒ 明示不判定
    if not durs:
        print("[ERR][UNVERIFIED:frames] 两片时长均不可得（ffprobe 失败）⇒ "
              "帧数门无法校验，不判定", file=sys.stderr)
        _dump_json(args, {"verdict": "UNVERIFIED",
                          "unverified_reason": "两片时长均不可得，帧数门无法校验",
                          "phase": _PHASE})
        return 4
    # 复核 r6（DeepSeek）：浮点帧率（29.97）下 int() 截断会与真实帧数差一帧，
    # 50% 门在临界帧数上抖动 ⇒ round 更贴近 ffmpeg fps 滤镜的实际产出帧数
    expect = round(min(durs) * fps) if durs else 0
    # 与 flicker 的 UNVERIFIED 保持一致：比对帧数严重不足 ⇒ **没判定**，不是通过
    if expect and n < expect * FRAME_FAIL_RATIO:
        print(f"[ERR][UNVERIFIED:frames] 实际只比对 {n} 帧，不足预期 {expect} 帧的 "
              f"{FRAME_FAIL_RATIO:.0%} ⇒ UNVERIFIED（有一路提前结束，结论不可信）",
              file=sys.stderr)
        _dump_json(args, {"verdict": "UNVERIFIED",
                          "unverified_reason": f"比对帧数 {n} < 预期 {expect} 的 "
                                               f"{FRAME_FAIL_RATIO:.0%}", "phase": _PHASE})
        return 4
    if expect and n < expect * FRAME_WARN_RATIO:
        print(f"[WARN] 实际比对 {n} 帧，少于预期 {expect} 帧的 "
              f"{FRAME_WARN_RATIO:.0%}（有一路提前结束）", file=sys.stderr)

    psnr = float(np.mean(psnrs))
    sr, sb = float(np.mean(sharp_raw)), float(np.mean(sharp_back))
    gain = (sb / sr) if sr > SHARP_FLOOR else 0.0

    # ---- 插值对照基线 ----
    _PHASE = "插值对照基线"
    # 三家复核一致指出：绝对阈值在原片糊 / 优质超分两种情况下都会误判。
    # 这里**自己造一条纯插值对照**（原片 lanczos 放大到交付尺寸 → 再缩回），
    # 它的 PSNR 就是"什么都不补"应有的样子；真超分必须明显低于它。
    baseline = None
    if args.baseline == "auto" and di["w"] and di["h"]:
        ps2: list = []   # r8b（GLM）：第二个 open_frames 抛异常时，第一个进程也要有人收
        try:
            pr2, _, _ = open_frames(raw_p, ffmpeg, ri["w"], ri["h"], fps)
            ps2.append(pr2)
            pb, _, _ = open_frames(raw_p, ffmpeg, ri["w"], ri["h"], fps,
                                   pre_vf=[f"scale={di['w']}:{di['h']}:flags=lanczos"])
            ps2.append(pb)
            bs: list[float] = []
            try:
                for _ in range(n):
                    a = read_frame(pr2, ri["w"], ri["h"])
                    b = read_frame(pb, ri["w"], ri["h"])
                    if a is None or b is None:
                        break
                    bs.append(float(cv2.PSNR(a, b)))
            finally:
                for p in ps2:
                    _reap(p)
            if len(bs) >= 3:
                baseline = float(np.mean(bs))
        except (OSError, ValueError, RuntimeError, cv2.error) as exc:
            # 复核 r3：except **收窄**到「解码/管道/数值」类，其余异常让它炸（fail-fast），
            # 不把权限错误、逻辑错误伪装成"基线算不出来"静默吞掉。
            # r8b（GLM）：兜底收割——open_frames 中途失败时，已开出的进程不能裸弃；
            # r9（GLM）：兜底也补 wait，与正常路径收割语义一致
            for p in ps2:
                try:
                    p.kill()
                    p.wait(timeout=5)
                except Exception:
                    pass
            print(f"[ERR] 插值对照基线算不出来（{type(exc).__name__}: {exc}）", file=sys.stderr)
        # 复核 r3（混元 + DeepSeek 一致命中）：基线不可用时**退回绝对阈值 = 把阈值放宽**
        #   （43 dB → 35 dB），是**放行倾向**，与 fail-closed 冲突 ⇒ 一律 UNVERIFIED。
        if baseline is None and args.baseline == "auto":
            print("[ERR][UNVERIFIED:baseline] 插值对照基线不可用 ⇒ UNVERIFIED："
                  "没有对照就没有判据，此时出 PASS/FAIL 都是猜", file=sys.stderr)
            _dump_json(args, {"verdict": "UNVERIFIED",
                              "unverified_reason": "插值对照基线不可用", "phase": _PHASE})
            return 4

    # r8b（GLM）：--baseline none 时上面两道门都被旁路，判据悄悄退化成纯绝对阈值——
    # r9 起缺省直接 UNVERIFIED（见参数校验区），走到这里说明已显式 --allow-weak-judgement
    if args.baseline == "none":
        print(f"[WARN] --baseline none + --allow-weak-judgement：判据弱化为纯绝对阈值 "
              f"{args.max_psnr} dB（原片糊时会误判）", file=sys.stderr)
    # r8b（DeepSeek）：baseline 为 0.0 时 `if baseline` 为假——物理上不可能，但边界要写对
    threshold = (max(args.max_psnr, baseline - args.delta_db)
                 if baseline is not None else args.max_psnr)
    # 复核 r3（DeepSeek 情形③）：原片极糊时 baseline 本身就低，max() 会退化为绝对阈值 35，
    #   此时「>=35」已不代表"像原片"，绝对下限与基线语义脱钩 ⇒ 判据失效，UNVERIFIED。
    #   复核 r6（DeepSeek 窄带意见，并入本出口）：相对臂对阈值的贡献 =
    #   baseline - delta_db - max_psnr；贡献 < EPS_DB（0.5dB）时 max() 实际取的就是绝对下限，
    #   "两条都满足"退化成"只看绝对值" ⇒ 与"基线过低"同一失败语义，一并 UNVERIFIED。
    #   本条件**包含** r5 的等号情形（baseline == 下限+δ ⇒ 贡献 = 0 < 0.5）。
    if baseline is not None and (baseline - args.delta_db - args.max_psnr) < BASELINE_EPS_DB:
        print(f"[ERR][UNVERIFIED:epsilon] 纯插值对照基线对阈值的贡献不足 {BASELINE_EPS_DB} dB "
              f"（基线 {baseline:.2f}，阈值将退化为绝对下限 {args.max_psnr}）⇒ "
              f"UNVERIFIED：判据已失去语义，此时出 PASS/FAIL 都是猜", file=sys.stderr)
        _dump_json(args, {"verdict": "UNVERIFIED",
                          "unverified_reason": "基线对阈值贡献不足 ε，判据失去语义",
                          "phase": _PHASE})
        return 4
    _PHASE = "判定输出"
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
    # ⚠ 为什么要有 --no-spec（2026-10-03 事故固化）：
    #   本脚本同时承担「画质判定」与「规格体检」两种语义。标准后处理链把它用在
    #   **超分之后、规整之前**——此刻是 x4 中间尺寸（1440x2560），规格体检**必然 FAIL**，
    #   退出码 3 让上游把「超分其实成功了」的段落判死：21 段逐个超分再逐个作废，
    #   GPU 白烧约 75 分钟、零交付。教训是**别让一个判定同时管两个层级的检查**：
    #   中间态只查画质（--no-spec），交付规格留给规整之后的最终校验。
    print(f"  规格口径版本: {SPEC_VERSION}（{args.spec_w}x{args.spec_h} / ≥"
          f"{args.spec_fps_min}fps / ≥{args.spec_kbps_min}kbps）")
    spec = []
    if not args.no_spec:
        if (di["w"], di["h"]) != (args.spec_w, args.spec_h):
            spec.append(f"分辨率 {di['w']}x{di['h']} ≠ {args.spec_w}x{args.spec_h}")
        # ⭐ 与 postprocess.verify_report 同一口径：**nan / inf 一律不得放行**。
        #   旧写法 `0 < fps < 下限` 是纯否定式判据，nan/inf 两侧比较都是 False ⇒ 静默放行。
        if not math.isfinite(di["fps"]):
            spec.append(f"帧率 {di['fps']}fps 非有限数值（nan/inf）⇒ 不得放行")
        elif 0 < di["fps"] < args.spec_fps_min:
            spec.append(f"帧率 {di['fps']}fps < {args.spec_fps_min}fps")
        if 0 < di["kbps"] < args.spec_kbps_min:
            spec.append(f"码率 {di['kbps']}kbps < {args.spec_kbps_min}kbps")

    ok = not reasons and not spec
    print("\n— 判定 —")
    if args.no_spec:
        print("  规格：跳过（--no-spec：中间态尚未落交付规格，由规整后的最终验收负责）")
    elif spec:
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
           "verdict": "PASS" if ok else "FAIL",
           "spec_skipped": bool(args.no_spec),
           # V3 复核（DeepSeek）：只记 spec_version 会在"就地改值忘改版本号"时追溯失真
           # ⇒ 阈值数值本身随 JSON 落盘，验收记录可精确复现"当时按哪套数值判的"。
           "spec_version": SPEC_VERSION,
           "spec_applied": {"w": SPEC_W, "h": SPEC_H,
                            "fps_min": SPEC_FPS_MIN, "kbps_min": SPEC_KBPS_MIN},
           # r9（DeepSeek）：同码不同因要可机读——阶段与 UNVERIFIED 原因随 JSON 走
           "phase": _PHASE, "unverified_reason": None}
    _dump_json(args, out)
    return 0 if ok else 3


if __name__ == "__main__":
    # 复核 r6（DeepSeek + GLM 一致）：白名单外的意外异常（OOM/逻辑错误/浮点异常…）
    # 直接裸抛会绕过退出码契约（非 0/2/3/4 的解释器退出码）。改为：
    # traceback 照打（不静默）+ 退出码 4（UNVERIFIED——"没判定成"的诚实语义），
    # 上游"非零或无结果一律不得当通过"的 fail-closed 语义因此完整覆盖所有异常路径。
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        print(f"[ERR] 未预期异常 ⇒ UNVERIFIED（退出码 4）：没有产出判定结果，不得当通过"
              f"（阶段={_PHASE}）",   # 复核 r7（DeepSeek）：报出阶段，基线/主比对可区分
              file=sys.stderr)
        sys.exit(4)
