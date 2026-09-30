"""等 GPU 出片真正空闲后，再启动指定的出片队列（防多队列并发抢卡）。

为什么需要它：
  已在运行的 queue8 / queue9 是**加锁前**启动的旧进程，不认识新加的
  `产线/.gpu_lock` —— 所以 GpuMutex 保护不了它们。对一个仍在跑的旧进程，
  唯一安全的做法是**等它真的闲下来**再起新队列。

判据（双信号，都不依赖进程权限，wmic 在本机被沙箱禁用）：
  ① WebUI 任务队列非空（复用 run_queue.running_jobs）
  ② 任一 `产线/shot_*.out` 在最近 STALE 秒内被写过
     （h3_shot.py 每 20s 追加一行，故 STALE=300s 足够保守）
三重确认（连续 CONFIRM 次空闲，间隔 POLL 秒）才启动，避免卡在两段之间的瞬间空隙。

用法：
  python _start_queue_when_idle.py --queue e1_queue10_补拍1-7a.json
  python _start_queue_when_idle.py --queue e1_queue10_补拍1-7a.json --dry-run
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
import atexit
import importlib.util
import os
import subprocess
import sys
import time
from pathlib import Path

PROJ = Path(str(_proj_mod().PROJ))
PROJ_LINE = PROJ / "产线"
RUNQ = PROJ_LINE / "run_queue.py"
WATCH = PROJ_LINE / "queue.log"
STALE = 300          # shot_*.out 超过 300s 未更新 → 视为不在跑
POLL = 60            # 每次检查间隔
CONFIRM = 5          # 连续 N 次判定空闲才启动（5×60s=5min，足以跨过队列的段间空隙）
HEARTBEAT_SEC = 1800  # 「仍忙」的日志心跳间隔（每 60s 一条会刷满 queue.log，
                      # 而 queue.log 是排查主要依据 —— 不让守卫日志淹没队列日志）
MAX_WAIT = 12 * 3600  # 最长等 12h（超过则放弃并报错，不无限挂着）


def load_runq():
    spec = importlib.util.spec_from_file_location("run_queue_w", RUNQ)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] [守卫] {msg}"
    print(line, flush=True)
    try:
        with WATCH.open("a", encoding="utf-8", errors="replace") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


GUARD_LOCK = PROJ_LINE / ".guard_lock"


def _single_instance(mod) -> bool:
    """守卫单实例保护：已有存活守卫则返回 False。

    为什么需要：重启守卫时旧进程可能成孤儿继续等，两个守卫会**同时**等到空闲、
    **各起一个 queue10**。虽然 queue10 自身有 GpuMutex 兜底（不会真并发），
    但多一个进程无谓地抢锁、也让日志更难读。守卫本身也是"独占角色"——
    按第 7 条规律，独占角色同样要跨进程互斥。
    """
    if GUARD_LOCK.exists():
        try:
            pid = int(GUARD_LOCK.read_text(encoding="utf-8", errors="replace").split()[0])
        except Exception:  # noqa: BLE001
            pid = 0
        if mod._pid_alive(pid):
            log(f"已有守卫在运行（pid={pid}）→ 本次退出，不重复起队列")
            return False
        log(f"· 清理残留守卫锁（pid={pid} 不存活）")
        try:
            GUARD_LOCK.unlink()
        except OSError:
            pass
    fd = os.open(GUARD_LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    os.write(fd, f"{os.getpid()}\n{time.strftime('%Y-%m-%d %H:%M:%S')}\n".encode())
    os.close(fd)
    atexit.register(lambda: GUARD_LOCK.unlink(missing_ok=True))
    return True


def busy(mod) -> str:
    """返回忙碌原因；空闲返回 ''。"""
    try:
        rj = mod.running_jobs()
        if rj:
            j = rj[0]
            return f"WebUI 仍有任务 {j.get('id')} {(float(j.get('progress') or 0) * 100):.1f}%"
    except Exception as exc:  # noqa: BLE001
        return f"WebUI 查询异常（保守视为忙）: {exc}"
    now = time.time()
    for f in PROJ_LINE.glob("shot_*.out"):
        age = now - f.stat().st_mtime
        if age < STALE:
            return f"{f.name} 仍在写（{age:.0f}s 前）"
    return ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--queue", required=True)
    ap.add_argument("--dry-run", action="store_true", help="只观察是否空闲，不启动")
    ap.add_argument("--check-once", action="store_true", help="只查一次忙/闲就退出（诊断用）")
    args = ap.parse_args()

    qf = Path(args.queue)
    if not qf.is_absolute():
        qf = PROJ_LINE / qf
    if not qf.exists():
        log(f"✗ 队列文件不存在：{qf}")
        return 2

    mod = load_runq()
    if args.check_once:
        # 诊断模式：只查一次忙/闲，**不做单实例检查**（否则会被正在跑的守卫挡住）
        why = busy(mod)
        print(f"{'忙：' + why if why else '空闲'}")
        return 0 if not why else 1
    if not _single_instance(mod):
        return 0
    log(f"启动守卫：目标队列 {qf.name}（stale={STALE}s poll={POLL}s confirm={CONFIRM}）")

    t0 = time.time()
    idle_streak = 0
    last_report = 0.0
    while True:
        if time.time() - t0 > MAX_WAIT:
            log(f"✗ 等待超过 {MAX_WAIT / 3600:.0f}h 仍未空闲 → 放弃启动（队列未跑，需人工介入）")
            return 3
        why = busy(mod)
        if why:
            if idle_streak:
                log(f"· 又忙起来了：{why}（空闲计数清零）")
            idle_streak = 0
            if time.time() - last_report >= HEARTBEAT_SEC:
                log(f"GPU 忙：{why} → 继续等待")
                last_report = time.time()
        else:
            idle_streak += 1
            log(f"空闲确认 {idle_streak}/{CONFIRM}")
            if idle_streak >= CONFIRM:
                break
        time.sleep(POLL)

    if args.dry_run:
        log(f"✓ --dry-run：判定 GPU 已空闲，按真实流程这里会启动 {qf.name}（本次不启动）")
        return 0

    log(f"✓ GPU 已空闲 → 启动队列 {qf.name}")
    cmd = [sys.executable, str(RUNQ), "--queue", str(qf)]
    p = subprocess.Popen(cmd, cwd=str(PROJ_LINE),
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=getattr(subprocess, "DETACHED_PROCESS", 0)
                         | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    log(f"✓ 队列已分离启动 pid={p.pid}（守卫退出，不再干预）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
