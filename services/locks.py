# -*- coding: utf-8 -*-
"""服务：locks —— 生产占用的**可判定**互斥。

本项目的三类锁，语义完全不同，混用会出人命，所以在这里写死：

  `.gpu_lock`    **真相源**：谁是当前真正在跑生产的队列。自愈流程先查它，
                 持有者活着就一律不动 —— 本机 GPU 与这些服务**多项目共用**，
                 我看到的只是其中一个作业，擅自重启会打断别的项目的生产。
  `.guard_lock`  前置守卫（防两个队列同时过门禁）。
  `.keeper_lock` 自愈守护实例互斥。持有者是**长驻**的（前台监督跑队列，可能数小时），
                 所以**不能用"锁龄"判残留**，只能用进程身份。

锁定格式 = `pid\\n出生时刻`。第二行的存在理由就是上面那条 pid 复用问题；
旧格式（只有 pid）读回来 token 为 None，判身份时按"判不出"处理（→ 不认）。
"""
from __future__ import annotations

from pathlib import Path


class LockFile:
    def __init__(self, path: Path, process) -> None:
        self.path = Path(path)
        self._process = process

    def read(self) -> tuple[int, str | None]:
        try:
            parts = self.path.read_text(encoding="utf-8", errors="replace").split()
        except OSError:
            return 0, None
        if not parts:
            return 0, None
        try:
            pid = int(parts[0])
        except ValueError:
            return 0, None
        return pid, (parts[1] if len(parts) > 1 else None)

    def write(self, pid: int) -> None:
        token = self._process.token(pid)
        self.path.write_text(f"{pid}\n{token if token is not None else '-'}\n", encoding="utf-8")

    def release(self) -> None:
        self.path.unlink(missing_ok=True)

    def holder_is_same(self) -> tuple[bool, str]:
        pid, token = self.read()
        return self._process.same(pid, token)

    def holder_alive(self) -> bool:
        pid, _ = self.read()
        return bool(pid) and self._process.alive(pid)

    def exists(self) -> bool:
        return self.path.exists()

    def describe(self) -> str:
        if not self.exists():
            return "(不存在)"
        pid, token = self.read()
        alive = self._process.alive(pid) if pid else False
        return f"pid={pid} token={token} alive={alive}"


class Locks:
    """工作区三类锁的门面。"""

    def __init__(self, workspace: Path, process) -> None:
        self.workspace = Path(workspace)
        self._process = process          # 直接持有进程服务（原先靠 self.gpu._process 绕道取）
        self.gpu = LockFile(self.workspace / ".gpu_lock", process)
        self.guard = LockFile(self.workspace / ".guard_lock", process)
        self.keeper = LockFile(self.workspace / ".keeper_lock", process)

    def classify(self, lock: LockFile) -> tuple[str, str]:
        """锁持有者**四态**分类 —— 返回 (状态, 人话说明)。

        状态：`dead` 持有者已不存在 ｜ `same` 是原来那个进程 ｜
              `stale` 编号被别的进程复用（是残留）｜ `unknown` 判不出身份

        ⚠ 为什么必须有这一层（2026-09-30 三模型复检指出）：
        本服务原先只判 **"编号存活"**（`alive(pid)`），而 `services/process.py`
        的文档明确写了"只判存活会让'另一实例在运行'恒为真 → 自愈**永久静默停摆、
        而外表毫无异常**"。**那条防护没有在本文件落地** —— `holder_is_same()`
        定义了却无人调用。这里补上，并把"训不出身份"与"确认不是同一进程"**分开**：
        前者保守不动，后者才是可安全清理的残留。
        """
        pid, token = lock.read()
        if not pid:
            # ⚠ **fail-closed**（V2 复检指出）：锁文件"存在但读不出内容"可能是
            #   ①写入被打断（半截文件）②瞬时 IO 失败/被占用 —— 都不等于"没有持有者"。
            #   原先这里判 `dead` 会**去清理**，等于把"读不到"当成"没有"，
            #   极端情况下会误清一把活锁 → 自愈抢跑生产。故一律判 `unknown`（保守不动）。
            return "unknown", "锁文件存在但内容为空/不可解析 → 判不出持有者，保守不动"
        if not self._process.alive(pid):
            return "dead", f"pid={pid} 已不存活"
        if token in (None, "", "-"):
            return "unknown", f"pid={pid} 存活，但锁内无身份指纹（旧格式）→ 判不出身份"
        if not str(token).isdigit():
            # ⚠ 实测发现（2026-09-30）：生产中的 `.gpu_lock` 第二行是**人可读本地时间**
            #   （形如 `2026-09-30 09:10:00`），而本服务 `LockFile.write()` 写的是 **FILETIME 整数**
            #   —— **两套格式并存**，本服务无法据此确认身份。
            #   ⇒ 一律按「判不出身份」保守处理：**判不出 ≠ 可以清**。
            #   （把服务与实际写锁者统一到一种格式，是需要拍板的事项，不在此处擅自决定。）
            return "unknown", (f"pid={pid} 存活，但锁内身份指纹是人可读时间格式（{token!r}），"
                               f"本服务无法据此确认身份 → 保守不动")
        current = self._process.token(pid)
        if current is None:
            return "unknown", f"pid={pid} 存活，但读不到其身份指纹 → 判不出身份"
        if str(current) == str(token):
            return "same", f"pid={pid} 存活且身份指纹一致"
        return "stale", f"pid={pid} 存活但身份指纹不符（编号已被复用）→ 是残留"

    def clear_if_dead(self, lock: LockFile, log=print) -> bool:
        """只有**确认持有者已不存在**才清；活着的、以及判不出身份的一律不动。

        返回是否清理过。判据方向是刻意保守的：**判不出 ≠ 可以清** ——
        宁可多跑一次恢复流程（它自己会先查 `.gpu_lock`，不会真抢跑），
        也不能在不确定时把别的作业的锁抹掉。
        """
        if not lock.exists():
            return False
        state, why = self.classify(lock)
        if state == "same":
            log(f"· {lock.path.name} 持有者**存活且身份一致** → 不动")
            return False
        if state == "unknown":
            log(f"· {lock.path.name} {why} → **保守不动**（判不出 ≠ 可以清）")
            return False
        log(f"· 清理残留 {lock.path.name}（{why}）")
        lock.release()
        return True

    def production_running(self) -> tuple[bool, str]:
        """当前是否真有生产在跑 —— 以 `.gpu_lock` 为准，供自愈流程做"该不该动手"的判据。

        三态映射：`same`→有生产；`stale`/`dead`→残留，无生产；
        `unknown`（判不出身份）→ **按"可能有生产"处理**（宁不动手，也不抢跑）。
        """
        if not self.gpu.exists():
            return False, ".gpu_lock 不存在"
        state, why = self.classify(self.gpu)
        if state == "same":
            return True, f".gpu_lock {why}"
        if state == "unknown":
            return True, f".gpu_lock {why} → 按「可能有生产」保守处理"
        return False, f".gpu_lock 残留（{why}）"


def apply(ctx, config):
    paths = ctx.get("paths")
    process = ctx.get("process")
    ctx.provide("locks", Locks(paths.workspace, process))
