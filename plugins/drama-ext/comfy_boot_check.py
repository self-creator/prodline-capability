# -*- coding: utf-8 -*-
"""ComfyUI 启动参数必选项门禁（drama.comfyBootCheck 的判据脚本）。

背景（2026-10-09，15 秒验证片实跑 + 用户指令「minimax 没有把内存最大化利用，做成必选项」）：
  64GB 内存机的 H3 正解 = 不带 --lowvram（NORMAL_VRAM + async weight offloading +
  pinned memory，见 D:/soft/ComfyUI/_comfy_boot_64g.log 实测基准：256MB 分块换载 vs 全量
  常驻）；--lowvram 强制低显存分块流式换载，H3 单镜慢数倍。靠「启动的人记得」不可靠
  → 标准流 gen 前必过这道门禁，把启动配置变成机判项。

判据（全 fail-closed，判不出来 = 不通过）：
  1. 端口必须有人监听，且监听进程命令行可读；
  2. 命令行参数列表不得含 --forbid-flags 任一 token（默认 --lowvram,--novram,--cpu）；
  3. 命令行参数列表必须含 --require-flags 全部 token
     （默认 --disable-mmap,--disable-fast-disk,--high-ram —— README §大内存杠杆三件套：
      缺后两者时 ops.py 跳过 pin_memory 分支、权重走 disk-backed offload，
      实测 2026-10-09 验证片 25.45GB（错误）vs 2026-10-06 天师预告片 42.9GB（正确，≈80% RAM），
      速度差距同量级——「三参数必须同时给」）。

用法：python comfy_boot_check.py --port 8188 [--forbid-flags a,b] [--require-flags a,b]
匹配语义：按进程参数列表的**精确元素**匹配（"--cpu" 不会误命中 "--cuda-device"）。
退出码：0 合规｜1 参数不合规（点名 token）｜2 端口无人监听/进程不可读｜3 用法/依赖错
"""
from __future__ import annotations

import argparse
import sys


def _tokens(raw: str) -> list[str]:
    return [t for t in (x.strip() for x in raw.split(",")) if t]


def main() -> int:
    ap = argparse.ArgumentParser(description="ComfyUI 启动参数必选项门禁")
    ap.add_argument("--port", type=int, default=8188)
    ap.add_argument("--forbid-flags", default="--lowvram,--novram,--cpu")
    ap.add_argument("--require-flags", default="--disable-mmap,--disable-fast-disk,--high-ram")
    args = ap.parse_args()

    try:
        import psutil
    except ImportError:
        print("[ERR] 缺 psutil（ComfyUI venv 自带；本脚本应跑在 ComfyUI 的 venv 解释器上）", file=sys.stderr)
        return 3

    forbid = _tokens(args.forbid_flags)
    require = _tokens(args.require_flags)

    # ① 找监听进程（别的进程 socket 可能 AccessDenied，逐条容忍）
    pids: list[int] = []
    for c in psutil.net_connections(kind="inet"):
        try:
            if c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.port == args.port and c.pid:
                pids.append(c.pid)
        except Exception:
            continue
    pids = sorted(set(pids))
    if not pids:
        print(f"[ERR] 端口 {args.port} 无人监听——ComfyUI 没在跑（或监听在别的端口）", file=sys.stderr)
        return 2
    pid = pids[0]

    # ② 读命令行（参数列表精确匹配，不做子串猜测）
    try:
        proc = psutil.Process(pid)
        argv = proc.cmdline()
    except Exception as e:
        print(f"[ERR] PID {pid} 命令行不可读：{e}", file=sys.stderr)
        return 2
    print(f"[check] pid={pid}")
    print(f"[check] argv={argv}")

    hit_forbid = [t for t in forbid if t in argv]
    if hit_forbid:
        print(f"[FAIL] 禁用参数在列（低配保守模式，H3 单镜慢数倍）：{hit_forbid}", file=sys.stderr)
        return 1
    miss_require = [t for t in require if t not in argv]
    if miss_require:
        print(f"[FAIL] 必选参数缺失：{miss_require}", file=sys.stderr)
        return 1
    print("[PASS] 启动参数满足内存最大化配置（必选项）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
