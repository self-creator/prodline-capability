#!/usr/bin/env python
# -*- coding: utf-8 -*-
# not-a-test: 停线窗口的一次性补丁执行器 —— 落地即完成，无判据语义
"""停线窗口补丁 —— 统一锁判据与格式（第 1+2 项）。

**为什么必须停线**：本脚本改的是 `run_queue.py`（正在跑）与 `_restart_service.py`
（自愈 keeper，被计划任务周期拉起）。改动在**进程已加载代码**期间不生效，
但只要 keeper 触发一次自愈重启，就会加载新代码 —— 半成品代码会直接暴露在生产上。

**改什么**（三方判据收敛到单一真相源 `services/process.py::classify_lock`）：

  ① `run_queue.GpuMutex` 写入格式：`pid\\n人可读时间` → `pid\\n出生指纹\\n人可读时间`
     —— 第二行从"人看的时间"改成"身份指纹"，1+2 行才回答得了"是不是同一个进程"。
  ② `run_queue.GpuMutex` 残留判定：`alive(pid)` → `classify_lock`（含 unknown 保守等待）。
     并去掉"读不到就抢"的 fail-open（读不到 ≠ 没有持有者，抢跑会并发占卡）。
  ③ keeper `queue_alive_by_gpu_lock()`：`alive(pid)` → `classify_lock` 三态映射
     （unknown → 按"可能有生产"处理）。**这是那个 fail-open 隐患的正面修复**。
  ④ keeper `clear_stale_locks()` 的 `.gpu_lock` 段：同样收敛。
  ⑤ keeper 自备的 `proc_start_token` / `_pid_alive_any` 降级为 legacy（判据真源在 services）。

用法
----
    python tools/stopline_patches.py            # dry-run（默认，只报告）
    python tools/stopline_patches.py --apply    # 实际写入
"""
from __future__ import annotations

import argparse
import ast
import sys
from pathlib import Path

CAP = Path(__file__).resolve().parent.parent

CAP_BOOT = '''

def _cap_root() -> Path:
    """定位能力仓库根 —— 兼容「产线/ 下的 runpy 垫片」这种跑法。

    ⚠ 垫片的 __file__ 在 产线/ 下，向上找不到 能力仓库根的 proj.py，故需第二条路径。
    """
    here = Path(__file__).resolve()
    for p in here.parents:                          # 真身在能力仓库下
        if (p / "proj.py").exists():
            return p
    for p in here.parents:                          # 垫片：产线/x.py → 项目根下的能力仓库
        cand = p / "产线能力"
        if (cand / "proj.py").exists():
            return cand
    raise RuntimeError("找不到 能力仓库根的 proj.py —— 路径真相源缺失")


_CAP = _cap_root()
if str(_CAP) not in sys.path:
    sys.path.insert(0, str(_CAP))
from services.process import classify_lock, start_token  # noqa: E402


def _lock_body(pid: int) -> str:
    """锁内容 = pid + **出生指纹** + 人可读时间（第三行仅供人看）。

    第二行必须是出生指纹：只有「号码 + 出生时刻」才能回答"是不是同一个进程"。
    旧格式（第二行是人可读时间）会被 classify_lock 判 unknown → 保守不动（不抢跑）。
    """
    tok = start_token(pid)
    return f"{pid}\\n{tok if tok is not None else '-'}\\n{time.strftime('%Y-%m-%d %H:%M:%S')}\\n"
'''

RUNQ_OLD_WRITE = r'''                os.write(fd, f"{os.getpid()}\n{time.strftime('%Y-%m-%d %H:%M:%S')}\n".encode())'''
RUNQ_NEW_WRITE = r'''                os.write(fd, _lock_body(os.getpid()).encode())'''

RUNQ_OLD_STALE = r'''            holder, age = 0, 0.0
            try:
                txt = GPU_LOCK.read_text(encoding="utf-8", errors="replace").split()
                holder = int(txt[0]) if txt else 0
                age = time.time() - GPU_LOCK.stat().st_mtime
            except Exception:
                age = GPU_LOCK_STALE + 1     # 读不到 → 当残留处理
            if not _pid_alive(holder) or age > GPU_LOCK_STALE:
                log(f"· 清理残留 GPU 锁（pid={holder} 不存活或 age={age / 3600:.1f}h > 24h）")
                try:
                    GPU_LOCK.unlink()
                except OSError:
                    pass
                continue'''

RUNQ_NEW_STALE = r'''            holder, token, age = 0, None, None
            try:
                txt = GPU_LOCK.read_text(encoding="utf-8", errors="replace").split()
                holder = int(txt[0]) if txt else 0
                token = txt[1] if len(txt) > 1 else None
                age = time.time() - GPU_LOCK.stat().st_mtime
            except Exception:  # noqa: BLE001
                pass                    # 读不到 → 判据落 unknown（**不抢**，见下）
            if age is not None and age > GPU_LOCK_STALE:
                state, why = "dead", f"锁龄 {age / 3600:.1f}h > 24h"
            else:
                state, why = classify_lock(holder, token)
            if state in ("dead", "stale"):
                log(f"· 清理残留 GPU 锁（{why}）")
                try:
                    GPU_LOCK.unlink()
                except OSError:
                    pass
                continue
            # same / unknown → 一律等待。
            # ⚠ 原实现把"读不到"当成"残留"直接抢 —— 那是 fail-open：
            #   「读不到」≠「没有持有者」，抢跑会让两个队列同时占卡。'''

RUNQ_OLD_ANCHOR = '''GPU_LOCK = PROJ / "产线" / ".gpu_lock"
GPU_LOCK_STALE = 24 * 3600          # PID 判定失效时的兜底（防 PID 复用导致永久阻塞）
_gpu_hold = 0                        # 同进程可重入计数'''

RUNQ_NEW_ANCHOR = RUNQ_OLD_ANCHOR + CAP_BOOT

# ---------------- keeper ----------------
KEEP_OLD_ANCHOR = '''GPULOCK = LINE / ".gpu_lock"'''
KEEP_NEW_ANCHOR = CAP_BOOT.strip() + '''

GPULOCK = LINE / ".gpu_lock"'''

KEEP_OLD_ALIVE = r'''    pid, _ = read_lock(GPULOCK)
    if pid and _pid_alive_any(pid):
        return True, f".gpu_lock 持有者 pid={pid} 存活"
    return False, f".gpu_lock 残留（pid={pid} 已不存活）"'''

KEEP_NEW_ALIVE = r'''    pid, tok = read_lock(GPULOCK)
    state, why = classify_lock(pid, tok)
    if state == "same":
        return True, f".gpu_lock {why}"
    if state == "unknown":
        # 「判不出身份」**不等于**「没有生产」—— 判据方向刻意保守：
        # 宁可不重启（Keeper 每轮都会再看），也不能在不确定时抢跑。
        return True, f".gpu_lock {why} → 按「可能有生产」保守处理"
    return False, f".gpu_lock 残留（{why}）"'''

KEEP_OLD_CLEAR = r'''    if GPULOCK.exists():
        try:
            pid = int(GPULOCK.read_text(encoding="utf-8", errors="replace").split()[0])
        except Exception:  # noqa: BLE001
            pid = 0
        if pid and mod._pid_alive(pid):
            log(f"· .gpu_lock 持有者 pid={pid} **存活** → 不动（本机可能有别的队列在跑）")
        else:
            log(f"· 清理残留 .gpu_lock（pid={pid} 已不存活）")
            GPULOCK.unlink(missing_ok=True)'''

KEEP_NEW_CLEAR = r'''    if GPULOCK.exists():
        pid, tok = read_lock(GPULOCK)
        state, why = classify_lock(pid, tok)
        if state in ("same", "unknown"):
            log(f"· .gpu_lock {why} → 不动（判不出身份时保守不动）")
        else:
            log(f"· 清理残留 .gpu_lock（{why}）")
            GPULOCK.unlink(missing_ok=True)'''

# 自备判据降级为 legacy（不删，便于回溯；判据真源已是 services.process）
KEEP_LEGACY = [
    ("def proc_start_token(pid: int):", "def _legacy_proc_start_token(pid: int):"),
    ("def _pid_alive_any(pid: int) -> bool:",
     "def _legacy_pid_alive_any(pid: int) -> bool:"),
]

PATCHES: dict[str, list[tuple[str, str, str]]] = {
    "plugins/queue-runner/run_queue.py": [
        (RUNQ_OLD_ANCHOR, RUNQ_NEW_ANCHOR, "注入路径真相源 + 锁正文构造"),
        (RUNQ_OLD_WRITE, RUNQ_NEW_WRITE, "锁写入：第2行改为出生指纹"),
        (RUNQ_OLD_STALE, RUNQ_NEW_STALE, "残留判定：改用 classify_lock（含 fail-closed）"),
    ],
    "plugins/infra-ops/_restart_service.py": [
        (KEEP_OLD_ANCHOR, KEEP_NEW_ANCHOR, "注入路径真相源 + 判据 import"),
        (KEEP_OLD_ALIVE, KEEP_NEW_ALIVE, "生产判据：编号存活 → classify_lock 三态"),
        (KEEP_OLD_CLEAR, KEEP_NEW_CLEAR, "清锁判据：收敛到 classify_lock"),
        (KEEP_LEGACY[0][0], KEEP_LEGACY[0][1], "自备 proc_start_token 降级 legacy"),
        (KEEP_LEGACY[1][0], KEEP_LEGACY[1][1], "自备 _pid_alive_any 降级 legacy"),
    ],
}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    mode = "写入" if args.apply else "DRY-RUN（未改动任何文件）"
    print(f"停线补丁 · 锁判据/格式统一 —— {mode}")
    print("=" * 74)
    bad = 0
    for rel, edits in PATCHES.items():
        fp = CAP / rel
        src = fp.read_text(encoding="utf-8")
        out = src
        print(f"\n{rel}")
        for old, new, why in edits:
            n = out.count(old)
            if n != 1:
                bad += 1
                print(f"  ✗ {why}  —— 锚点出现 {n} 次（应为 1）")
                continue
            out = out.replace(old, new, 1)
            print(f"  ✓ {why}")
        try:
            ast.parse(out)
        except SyntaxError as exc:
            bad += 1
            print(f"  ✗ 补丁后语法错: {exc}")
            continue
        if args.apply and out != src:
            fp.write_text(out, encoding="utf-8")
            print("  → 已写入")
    print("=" * 74)
    if bad:
        print(f"✗ {bad} 处锚点异常 → 未写入（补丁需随代码更新）")
        return 1
    print("✓ 全部锚点匹配，补丁后语法正确")
    if not args.apply:
        print("加 --apply 才会写入。**建议在停线窗口执行**（见 STOPLINE.md）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
