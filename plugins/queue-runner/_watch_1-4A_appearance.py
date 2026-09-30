"""等 1-4A 补拍交付版落地 → 自动跑 gate_appearance 外观锚点门禁（8d 关）。

背景：1-4A 在 seed=7103 出片时，顾长守全段戴黑色墨镜（H3 生成端幻觉，
prompt 与参考图均无墨镜）。已二次修订 prompt 压诱因 + 换 seed 7122 重出。
本脚本负责**机器判据**的自动回归；**人眼复核仍需人做**（抽帧看墨镜是否消失）。

判据：目标文件 mtime 晚于本脚本启动时刻（避免拿旧墨镜版误判），
且大小连续 STABLE_SEC 秒不变（避免读到写了一半的文件）。
跑完即退出（QC 若再换 seed 重出属另一轮，需重跑本脚本）。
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
PROJ_LINE = PROJ / "产线"
OUT = PROJ / "成片" / "E1"
TARGET = OUT / "1-4A_红果规格.mp4"
CV_PY = Path(_proj_mod().LATENTSYNC_ROOT.as_posix() + r"/.venv/Scripts/python.exe")
GATE = _proj_mod().plugin_file("gate_appearance.py")   # 跨插件（qc-gate）
WATCH = PROJ_LINE / "queue.log"
SHOT = "1-4A"
POLL = 30
STABLE_SEC = 60
HEARTBEAT_SEC = 1800     # 等待期的日志心跳间隔（避免刷满 queue.log）
MAX_WAIT = 12 * 3600


def log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] [watch-{SHOT}] {msg}"
    print(line, flush=True)
    try:
        with WATCH.open("a", encoding="utf-8", errors="replace") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def main() -> int:
    t_start = time.time()
    log(f"守候 {TARGET.name} 的新版本（mtime > 本次启动）…")
    last_size = -1
    stable_since = None
    last_report = time.time()
    while True:
        if time.time() - t_start > MAX_WAIT:
            log(f"✗ 等待超过 {MAX_WAIT / 3600:.0f}h，仍未见到新交付版 → 放弃")
            return 3
        if TARGET.exists():
            st = TARGET.stat()
            if st.st_mtime > t_start:
                if st.st_size != last_size:
                    last_size = st.st_size
                    stable_since = time.time()
                    log(f"· 发现新版本（{st.st_size / 1e6:.2f} MB），等大小稳定…")
                elif stable_since and time.time() - stable_since >= STABLE_SEC:
                    log(f"✓ 文件稳定（{st.st_size / 1e6:.2f} MB）→ 跑 gate_appearance --shot {SHOT}")
                    p = subprocess.run(
                        [str(CV_PY), str(GATE), "--shot", SHOT],
                        cwd=str(PROJ_LINE), capture_output=True, text=True,
                        encoding="utf-8", errors="replace")
                    for ln in (p.stdout or "").splitlines():
                        if ln.strip():
                            log("    " + ln.rstrip())
                    if p.stderr and p.stderr.strip():
                        log("    [stderr] " + p.stderr.strip()[-400:])
                    rc = p.returncode
                    verdict = {0: "PASS/UNVERIFIED(rc=0)", 2: "FAIL(rc=2)", 3: "WARN/UNVERIFIED(rc=3)"}.get(
                        rc, f"rc={rc}")
                    log(f"✓ gate_appearance 完成：{verdict}")
                    log("→ **提醒：机器判据仅为辅助，务必抽帧人眼复核墨镜是否消失**")
                    return 0
            else:
                # 心跳：每 30 分钟提醒一次即可（每 30s 一条会把 queue.log 刷满，
                # 而 queue.log 是排查的主要依据 —— 别让守卫日志淹没队列日志）。
                if time.time() - last_report >= HEARTBEAT_SEC:
                    log(f"· 目标仍是旧版本（mtime {time.strftime('%m-%d %H:%M', time.localtime(st.st_mtime))}）→ 继续等")
                    last_report = time.time()
                if last_size < 0:
                    last_size = -2
        time.sleep(POLL)


if __name__ == "__main__":
    sys.exit(main())
