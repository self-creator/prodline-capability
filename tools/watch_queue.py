# -*- coding: utf-8 -*-
# not-a-test: 长跑观察器 —— 输出给人看（盯着队列跑完），结论由人下，自身无判据语义
"""盯在役队列，直到**跑完**或**异常中断** —— 全程只读，不碰生产。

── 为什么要它 ──────────────────────────────────────────────────
"等队列跑完再动手"是停线窗口的前置条件。靠人盯有两个问题：
  ① 人不在场就漏掉窗口；② 凭感觉估时间会误判（本项目已踩过：
     用"绝对耗时"判卡死，杀掉了一个正常推进到 82% 的段，白烧 2h GPU）。
所以判据一律取自**日志里的真实事件**，不猜耗时。

── 判据 ────────────────────────────────────────────────────────
  跑完   = 在役队列启动那一行**之后**出现 `队列结束：`
  异常   = `run_queue` 进程消失，但该次启动之后**没有**结束标记
  停滞(仅告警) = 进度百分比在两次采样间未变且已超过阈值
                  ⚠ 只报 WARN，**绝不据此退出/杀进程**（判"卡死"必须
                    用"同一进度值两次采样做差"，且核不核由人定）

⚠ 只认**最后一次**启动行：`queue.log` 是单向追加的，里面留着历史队列的
  "队列结束"记录，不定位启动行就会把旧结果当成新结果（假完成）。

用法：
    python tools/watch_queue.py            # 盯到跑完/中断，退出码即结论
    python tools/watch_queue.py --once     # 只报一次快照
退出码：0 正常跑完 ｜ 2 队列进程消失但无结束标记 ｜ 3 未找到在役队列
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import proj  # noqa: E402

WS = proj.WORKSPACE
LOG = WS / "queue.log"

LAUNCH_RE = re.compile(r"运行 run_queue（([^）]+)）")
DONE_RE = re.compile(r"队列结束：")
TS_RE = re.compile(r"^\[(\d{2}:\d{2}:\d{2})\]")
SHOT_DONE_RE = re.compile(r"✓ (\S+) 完成")
PROGRESS_RE = re.compile(r"\[生成\]\s+\d+s\s+([\d.]+)%")


def read_lines() -> list[str]:
    if not LOG.is_file():
        return []
    return LOG.read_text(encoding="utf-8", errors="replace").splitlines()


def snapshot() -> dict:
    """取一次只读快照。**完成判据只看最后一次启动之后的行**。"""
    lines = read_lines()
    idx, name = -1, None
    for i, l in enumerate(lines):
        m = LAUNCH_RE.search(l)
        if m:
            idx, name = i, m.group(1).strip()
    tail = lines[idx:] if idx >= 0 else []
    return {
        "queue": name,
        "done": any(DONE_RE.search(l) for l in tail),
        "shots_done": [SHOT_DONE_RE.search(l).group(1) for l in tail if SHOT_DONE_RE.search(l)],
        "progress": (PROGRESS_RE.search(tail[-1]).group(1) if tail and PROGRESS_RE.search(tail[-1]) else None),
        "last_line": lines[-1] if lines else "",
        "last_ts": (TS_RE.match(lines[-1]).group(1) if lines and TS_RE.match(lines[-1]) else None),
    }


def queue_pids() -> list[str]:
    """在跑的 run_queue 进程号。取命令行而非仅进程名 —— 本机同名的 python 很多。"""
    ps = ('Get-CimInstance Win32_Process -Filter "Name=\'python.exe\'" | '
          "Where-Object { $_.CommandLine -like '*run_queue*' } | "
          "ForEach-Object { $_.ProcessId }")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                           capture_output=True, text=True, timeout=90)
        return [t for t in r.stdout.split() if t.strip().isdigit()]
    except Exception:  # noqa: BLE001
        return []


def age_seconds(ts: str | None) -> float | None:
    """日志行时间戳距现在的秒数。日志只有时分秒，按"同一天"折算，跨零点做补偿。"""
    if not ts:
        return None
    try:
        h, m, s = (int(x) for x in ts.split(":"))
    except ValueError:
        return None
    now = datetime.now()
    t = now.replace(hour=h, minute=m, second=s, microsecond=0)
    d = (now - t).total_seconds()
    return d + 86400 if d < -3600 else d


def stamp() -> str:
    return datetime.now().strftime("%H:%M:%S")


def main() -> int:
    ap = argparse.ArgumentParser(description="盯在役队列直到跑完（只读）")
    ap.add_argument("--once", action="store_true", help="只报一次快照")
    ap.add_argument("--poll", type=int, default=60, help="轮询间隔秒（默认 60）")
    ap.add_argument("--stale", type=int, default=1800, help="停滞告警阈值秒（默认 1800，仅告警）")
    args = ap.parse_args()

    s = snapshot()
    if not s["queue"]:
        print("✗ 日志里找不到「运行 run_queue（…）」启动行 → 无法确定在役队列")
        return 3
    print(f"[{stamp()}] 在役队列：{s['queue']}｜已完成 {len(s['shots_done'])} 段"
          f"｜当前进度 {s['progress'] or '—'}%")

    if args.once:
        print(f"  完成标记：{'有' if s['done'] else '无'}｜末行：{s['last_line'][:90]}")
        return 0

    last_prog, last_change = s["progress"], time.time()
    while True:
        time.sleep(args.poll)
        s = snapshot()
        if s["done"]:
            print(f"[{stamp()}] ✓ 队列跑完（{len(s['shots_done'])} 段）：{s['last_line'][:100]}")
            return 0
        if s["progress"] != last_prog:
            last_prog, last_change = s["progress"], time.time()
        pids = queue_pids()
        if not pids:
            print(f"[{stamp()}] ✗ 队列进程已消失，但日志**没有**结束标记 → 疑似异常中断")
            print(f"  末行：{s['last_line'][:120]}")
            return 2
        idle = time.time() - last_change
        age = age_seconds(s["last_ts"])
        warn = "  ⚠ 进度停滞" if idle > args.stale else ""
        print(f"[{stamp()}] 进度 {s['progress'] or '—'}%｜pid={','.join(pids)}"
              f"｜日志距现在 {int(age) if age is not None else '?'}s｜停滞 {int(idle)}s{warn}")
        if idle > args.stale:
            print("    （仅告警：判「卡死」须人核，脚本绝不据此退出或杀进程）")


if __name__ == "__main__":
    sys.exit(main())
