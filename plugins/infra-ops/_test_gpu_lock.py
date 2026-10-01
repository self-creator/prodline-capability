"""GPU 出片互斥锁自测（不占 GPU，纯文件操作）。

验证四件事：
  1) 互斥：A 持锁时 B 必须等待；A 释放后 B 取得
  2) 残留清理：锁文件里的 PID 不存在 → 自动接管（防 SIGKILL 残留永久阻塞）
  3) 可重入：同进程重复 acquire 不死锁
  4) ⭐ **不碰生产锁**（本文件 2026-10-01 修的真缺陷，见下）

⭐⭐ 为什么必须有第 4 条（真缺陷，2026-10-01 自查撞见）：
  原实现直接拿 `m.GPU_LOCK` —— 那是**生产**路径 `<项目>/产线/.gpu_lock`，
  而且开头有一句 `if lock.exists(): lock.unlink()`。
  ⇒ **跑一次回归套件就会删除生产出片锁**。若此刻真有队列在跑，
    守卫被打掉，第二个队列可以起来抢同一张卡（显存直接爆）。
  症状上它还会表现为"套件偶尔红"：本测试与其他用例/真实队列**共享同一文件**。
  治法：把锁**重定向到临时目录**（父进程与子进程都要重定向），
  并用④的**外部事实断言**证明生产文件从头到尾没被动过
  —— 不是"我改了代码所以应该安全了"，而是**看那个文件本身**。
"""
import importlib.util
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

RUNQ = Path(__file__).resolve().parent.parent / "queue-runner" / "run_queue.py"


def load():
    spec = importlib.util.spec_from_file_location("run_queue_t", RUNQ)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def redirect(m, lock: Path) -> Path:
    """把模块的 `GPU_LOCK` 指到 `lock`；返回它**原本**指向的生产路径。

    ⚠ 必须在读 `m.GPU_LOCK` **之前**调用，且要拿回原值用于④的断言。
    """
    real = m.GPU_LOCK
    m.GPU_LOCK = lock
    return real


def assert_isolated(lock: Path, real: Path) -> None:
    """硬守卫：临时锁路径**不得**落在生产锁上。"""
    try:
        if Path(lock).resolve() == Path(real).resolve():
            raise SystemExit(
                f"✗ 拒绝运行：锁路径仍是生产路径 {real} —— 本测试会删掉它，"
                f"绝不能拿真队列的锁做实验。")
    except OSError:
        pass


def child_hold(sec: float, mark: str, lock_path: str):
    """子进程：持锁 sec 秒，打印取得/释放时刻。"""
    m = load()
    redirect(m, Path(lock_path))          # ⚠ 子进程也必须重定向，否则它去动生产锁
    t0 = time.time()
    m.GpuMutex(tag="child", poll=1).acquire()
    print(f"{mark} ACQUIRED t={time.time() - t0:.1f}", flush=True)
    time.sleep(sec)
    m.release_gpu_lock()
    print(f"{mark} RELEASED t={time.time() - t0:.1f}", flush=True)


def main():
    m = load()
    real = Path(m.GPU_LOCK)               # 生产路径，**只读参照物**，绝不触碰
    tmpdir = Path(tempfile.mkdtemp(prefix="_gpu_lock_test_"))
    lock = tmpdir / ".gpu_lock"
    redirect(m, lock)
    assert_isolated(lock, real)
    print("=== 0) 隔离 ===")
    print(f"  生产锁（不得触碰）: {real}")
    print(f"  本次实验用临时锁  : {lock}")
    # ④ 的外部事实基准：生产文件**在不在、什么 mtime**
    prod_before = (real.exists(),
                   real.stat().st_mtime if real.exists() else None)

    try:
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
        p1 = subprocess.Popen([py, __file__, "--child", "6", "A", str(lock)],
                              stdout=subprocess.PIPE,
                              text=True, encoding="utf-8", errors="replace")
        time.sleep(1.5)                       # 确保 A 先拿到
        t0 = time.time()
        p2 = subprocess.Popen([py, __file__, "--child", "1", "B", str(lock)],
                              stdout=subprocess.PIPE,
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

        print("=== 5) ⭐ 生产锁未被触碰（外部事实断言）===")
        prod_after = (real.exists(),
                      real.stat().st_mtime if real.exists() else None)
        assert prod_after == prod_before, (
            f"生产锁被改动了！之前={prod_before} 之后={prod_after}"
            f"（本测试必须完全不碰 {real}）")
        print(f"  ✓ 生产锁原样未动（存在={prod_after[0]}）")

        print("\n全部通过。")
        return 0
    finally:
        try:
            shutil.rmtree(tmpdir, ignore_errors=True)
        except BaseException:
            # ⚠ 运行环境的删除钩子抛 `SystemExit`（`ignore_errors` 只接 OSError）——
            #   清理失败不许把判据带走。详见 tools/preflight.py 的 `_scratch`。
            pass


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--child":
        child_hold(float(sys.argv[2]), sys.argv[3], sys.argv[4])
        sys.exit(0)
    sys.exit(main())
