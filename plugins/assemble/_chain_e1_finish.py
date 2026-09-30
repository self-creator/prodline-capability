# -*- coding: utf-8 -*-
"""E1 收尾链·接续守护

职责（GPU 不留空档）：
  1) 等 e1_queue6_顾说话重出.json 的四段全部产出（1-6b / 1-4A / 1-2b / 1-9b）
  2) 自动启动 e1_queue7_第1集收尾.json（12 段：6 segmented + 6 native）
  3) 全程写 产线/_chain_e1.log

为什么用「产物就绪」而不是「进程存在」判据：
  run_queue.py 是独立进程，中途可能被外部回收；而交付版文件一旦生成就不会消失。
  以 4 个交付版文件都在且 mtime 新于本次守护启动时间为准，最可靠。

用法：python _chain_e1_finish.py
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

import subprocess
import sys
import time
from pathlib import Path

PROJ = Path(str(_proj_mod().PROJ))
_PKG = Path(__file__).resolve().parent.parent        # plugins/ 目录
OUT = PROJ / "成片" / "E1"
LOG = PROJ / "产线" / "_chain_e1.log"

Q6_SHOTS = ["1-6b", "1-4A", "1-2b", "1-9b"]          # 正在跑的队列（e1_queue6）
Q7_JSON = "e1_queue7_第1集收尾.json"                  # 本守护要接的队列
POLL = 60
MAX_WAIT_H = 14                                        # 等队列6的上限，防死等
# ⚠ 四段的**旧版（写实版）交付文件本来就存在**，不能只看"文件在不在"，
#   否则守护会立刻误判为"已就绪"。以 mtime 晚于队列6启动时刻为判据。
Q6_STARTED = time.mktime(time.strptime("2026-09-29 07:54:00", "%Y-%m-%d %H:%M:%S"))


def log(msg: str) -> None:
    line = f"[{time.strftime('%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def delivered(shot: str) -> bool:
    """交付版存在 **且** 是队列6重出的新版（mtime 晚于队列6启动时刻）。"""
    p = OUT / f"{shot}_红果规格.mp4"
    try:
        return p.exists() and p.stat().st_mtime > Q6_STARTED
    except OSError:
        return False


def main() -> int:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    t_start = time.time()
    log("=" * 64)
    log("E1 收尾链启动：等待 e1_queue6（顾说话重出）完成…")

    while True:
        done = [s for s in Q6_SHOTS if delivered(s)]
        if len(done) == len(Q6_SHOTS):
            log(f"✓ 队列6 四段全部就绪：{', '.join(Q6_SHOTS)}")
            break
        waited_h = (time.time() - t_start) / 3600
        if waited_h > MAX_WAIT_H:
            log(f"⚠ 等待超 {MAX_WAIT_H}h，仍未齐（已就绪 {len(done)}/{len(Q6_SHOTS)}：{done}）"
                f"—— 仍继续启动队列7，失败项留待人工补出")
            break
        log(f"  队列6 进度 {len(done)}/{len(Q6_SHOTS)} 就绪（{done or '无'}），"
            f"已等 {waited_h:.1f}h")
        time.sleep(POLL)

    # 给队列6的进程一点时间收尾（避免两个 run_queue 同时在跑）
    time.sleep(30)

    log("▶ 启动队列7：第1集收尾（12 段）")
    # 不加 --force：旧的 0.70s 交付文件已移入 _superseded_0.7s/，
    # 用续跑逻辑可在中途中断后接着跑，不白费已出的段。
    rc = subprocess.run(
        [sys.executable, str(_PKG / "queue-runner" / "run_queue.py"), "--queue", Q7_JSON],
        cwd=str(PROJ / "产线"),
    ).returncode

    log(f"队列7 结束 rc={rc}")
    if rc == 0:
        log("✓✓ 第1集全部素材出片完成 —— 下一步：出片质检 → 口型链 → 装配")
    else:
        log("✗ 队列7 有段失败，见 queue.log / shot_*.out，需人工介入")
    return rc


if __name__ == "__main__":
    sys.exit(main())
