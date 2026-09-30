# -*- coding: utf-8 -*-
"""服务：process —— 进程存活、**进程身份**、GPU 概况。

两个本机踩出来的硬约束，都写在这里而不是散在调用方：

 ① **不能用 `os.kill(pid, 0)` 判存活**：Windows 上 Python 会把它走成
    TerminateProcess —— 判活变成杀进程。必须走 `OpenProcess`。
 ② **"pid 存活" ≠ "还是原来那个进程"**：Windows 会复用 PID。只判存活会让
    "另一实例在跑"恒为真 → 自愈**永久静默停摆而外表毫无异常**。
    正解是校验**进程身份** = 号码 + 出生时刻（`GetProcessTimes`，纯 ctypes，不依赖
    被封禁的 wmic）。
"""
from __future__ import annotations

import os
import subprocess

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def pid_alive(pid: int) -> bool:
    """这个**号码**有没有被占用。不回答"是不是原来那个进程"（见 `same_process`）。"""
    if pid is None or pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    import ctypes

    k32 = ctypes.windll.kernel32
    handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return False
    k32.CloseHandle(handle)
    return True


def start_token(pid: int) -> int | None:
    """进程出生时刻（Windows FILETIME 整数）。取不到返回 None。

    拿它当"身份指纹"：号码相同 + 出生时刻相同，才认定为**同一个**进程。
    """
    if os.name != "nt" or pid <= 0:
        return None
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.windll.kernel32
    handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        created, exited, kern, user = (wintypes.FILETIME() for _ in range(4))
        ok = k32.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited),
                                 ctypes.byref(kern), ctypes.byref(user))
        if not ok:
            return None
        return (created.dwHighDateTime << 32) | created.dwLowDateTime
    except Exception:  # noqa: BLE001
        return None
    finally:
        k32.CloseHandle(handle)


def same_process(pid: int, token: int | str | None) -> tuple[bool, str]:
    """锁的持有者是不是**原来那个**进程。

    返回 (是否同一进程, 人话说明)。**判不出身份时返回 False** ——
    宁可多跑一次恢复流程（它自己会先查 .gpu_lock，不会真抢跑），
    也不能把陌生进程当成自己人而永久停摆。
    """
    if not pid:
        return False, "锁内容为空或不可解析"
    if not pid_alive(pid):
        return False, f"pid={pid} 已不存活"
    if token in (None, "", "-"):
        return False, f"pid={pid} 存活但锁内无出生时刻（旧格式）→ 无法确认身份"
    current = start_token(pid)
    if current is None:
        return False, f"pid={pid} 存活但读不到其出生时刻 → 无法确认身份"
    if str(current) == str(token):
        return True, f"pid={pid} 存活且出生时刻一致"
    return False, f"pid={pid} 存活但出生时刻不符（PID 已被复用，锁是残留）"


def classify_lock(pid: int | None, token: int | str | None, *,
                  alive=pid_alive, start=start_token) -> tuple[str, str]:
    """锁持有者**四态**分类 —— 返回 (状态, 人话说明)。

    状态：`same` 是原来那个进程 ｜ `stale` 编号被复用（是残留、可清）｜
          `dead` 持有者已不存在（可清）｜ `unknown` 判不出身份（**保守不动**）

    ⭐ **这是本项目唯一的锁身份判据** —— `services/locks.py` 与自愈 keeper
    （`plugins/infra-ops/_restart_service.py`）都调它。2026-09-30 复检发现：
    两处各写一份，且**实际生效的那份只判"编号存活"**（`alive(pid)`），
    而本文件开头就写着"只判存活会让'另一实例在运行'恒为真 → 自愈永久静默停摆"。
    判据不统一 = 安全边界取决于"哪个先跑"。收敛到此处即消除该隐患。

    ⚠ `unknown` 与 `dead` **必须分开**：「读不到」≠「没有持有者」。
      锁文件可能写入被打断、或瞬时 IO 失败；把这种情况判成 dead 会去清理，
      极端情况下误清一把活锁 → 自愈抢跑生产。所以一律 fail-closed。
    """
    if not pid:
        return "unknown", "锁内容为空或不可解析 → 判不出持有者，保守不动"
    if not alive(pid):
        return "dead", f"pid={pid} 已不存活"
    if token in (None, "", "-"):
        return "unknown", f"pid={pid} 存活，但锁内无身份指纹（旧格式）→ 判不出身份"
    if not str(token).isdigit():
        # 实测（2026-09-30）：生产里的 `.gpu_lock` 第二行是**人可读本地时间**
        #（形如 `2026-09-30 09:10:00`），与出生时刻（FILETIME 整数）不是一回事。
        # 非数字一律按"判不出身份"处理 —— 正是它让旧判据悄悄退化成"只判编号存活"。
        return "unknown", (f"pid={pid} 存活，但锁内指纹不是出生时刻（{token!r}）"
                           f" → 判不出身份，保守不动")
    current = start(pid)
    if current is None:
        return "unknown", f"pid={pid} 存活，但读不到其出生时刻 → 判不出身份"
    if str(current) == str(token):
        return "same", f"pid={pid} 存活且出生时刻一致"
    return "stale", f"pid={pid} 存活但出生时刻不符（编号已被复用）→ 是残留"


def python_procs() -> list[str]:
    """列出 python 进程行（tasklist 在本机可用；wmic 被沙箱禁用）。"""
    try:
        r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq python.exe", "/FO", "CSV", "/NH"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        return [ln for ln in (r.stdout or "").splitlines() if "python" in ln.lower()]
    except Exception:  # noqa: BLE001
        return []


def gpu_brief() -> str:
    """GPU 显存/利用率一行摘要。**NVML 在本机常误报，读不到不算致命**，照实报。"""
    try:
        r = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used,memory.total,utilization.gpu",
             "--format=csv,noheader"],
            capture_output=True, text=True, timeout=15)
        return (r.stdout or "").strip() or "nvidia-smi 无输出"
    except Exception as exc:  # noqa: BLE001
        return f"nvidia-smi 不可用（本机 NVML 常误报，非致命）: {exc}"


class Process:
    alive = staticmethod(pid_alive)
    token = staticmethod(start_token)
    same = staticmethod(same_process)
    classify = staticmethod(classify_lock)      # 锁状态四态（单一真相源）
    python_procs = staticmethod(python_procs)
    gpu_brief = staticmethod(gpu_brief)

    def describe(self, pid: int) -> dict:
        return {"pid": pid, "alive": pid_alive(pid), "start_token": start_token(pid)}


def apply(ctx, config):
    ctx.provide("process", Process())
