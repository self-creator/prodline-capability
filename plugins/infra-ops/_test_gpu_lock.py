"""GPU 出片互斥锁自测（不占 GPU，纯文件操作）。

验证三件事：
  1) 互斥：A 持锁时 B 必须等待；A 释放后 B 取得
  2) 残留清理：锁文件里的 PID 不存在 → 自动接管（防 SIGKILL 残留永久阻塞）
  3) 可重入：同进程重复 acquire 不死锁
"""
import importlib.util
import os
import subprocess
import sys
import time
from pathlib import Path

RUNQ = Path(__file__).resolve().parent.parent / "queue-runner" / "run_queue.py"


def load():
    spec = importlib.util.spec_from_file_location("run_queue_t", RUNQ)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def child_hold(sec: float, mark: str):
    """子进程：持锁 sec 秒，打印取得/释放时刻。"""
    m = load()
    t0 = time.time()
    m.GpuMutex(tag="child", poll=1).acquire()
    print(f"{mark} ACQUIRED t={time.time() - t0:.1f}", flush=True)
    time.sleep(sec)
    m.release_gpu_lock()
    print(f"{mark} RELEASED t={time.time() - t0:.1f}", flush=True)


def main():
    m = load()
    lock = m.GPU_LOCK
    if lock.exists():
        lock.unlink()
    print("=== 1) 语法/导入 ===")
    print(f"  模块加载 OK；锁路径 {lock}")

    print("=== 2) 可重入 ===")
    g = m.GpuMutex(tag="reent")
    g.acquire(); g.acquire()
    assert m._gpu_hold == 2, m._gpu_hold
    g.release(); assert m._gpu_hold == 1, m._gpu_hold
    g.release(); assert m._gpu_hold == 0, m._gpu_hold
    assert not lock.exists(), "释放后锁文件应被删除"
    print("  ✓ acquire×2 → hold=2；release×2 → hold=0 且锁文件已删")

    print("=== 3) 残留锁清理（PID 不存在）===")
    lock.write_text("999999\n2020-01-01 00:00:00\n", encoding="utf-8")
    t0 = time.time()
    m.GpuMutex(tag="stale", poll=1).acquire()
    dt = time.time() - t0
    assert dt < 5, f"残留锁应被立即清理，实际等了 {dt:.1f}s"
    m.release_gpu_lock()
    print(f"  ✓ 假 PID=999999 的残留锁 {dt:.1f}s 内被接管")

    print("=== 4) 跨进程互斥 ===")
    py = sys.executable
    p1 = subprocess.Popen([py, __file__, "--child", "6", "A"], stdout=subprocess.PIPE,
                          text=True, encoding="utf-8", errors="replace")
    time.sleep(1.5)                       # 确保 A 先拿到
    t0 = time.time()
    p2 = subprocess.Popen([py, __file__, "--child", "1", "B"], stdout=subprocess.PIPE,
                          text=True, encoding="utf-8", errors="replace")
    o1 = p1.communicate(timeout=60)[0]
    o2 = p2.communicate(timeout=60)[0]
    print("  A:", o1.strip().replace("\n", " | "))
    print("  B:", o2.strip().replace("\n", " | "))
    a_acq = float(o1.split("ACQUIRED t=")[1].split()[0])
    b_acq = float(o2.split("ACQUIRED t=")[1].split()[0])
    assert b_acq >= 5.0, f"B 应在 A 释放后才取得锁，实际 t={b_acq:.1f}（A 持锁 6s）"
    assert b_acq - a_acq >= 4.0, "两进程取得时刻必须间隔 ≥ A 的持锁时长"
    print(f"  ✓ B 在 {b_acq:.1f}s 才取得（A 于 ~6s 释放）→ 互斥成立")
    assert not lock.exists(), "全部结束后锁文件应已删除"
    print("\n全部通过。")
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--child":
        child_hold(float(sys.argv[2]), sys.argv[3])
        sys.exit(0)
    sys.exit(main())
