"""音频链路统一守护：等 GPU 空闲 → 起 SoVITS → 试听定角音色 → 停 SoVITS → 造 Qwen3-TTS 种子音频。

为什么合并成一个守护：GPU 被 H3 视频任务长期占满，而音频活总共几分钟。
多个守护各自"等空就抢"会互相打架（谁先检测到空闲谁抢），所以串成一条流水线，
按顺序一次做完，做完就还 GPU 给 H3。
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

import json
import os
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

PROJ = Path(_proj_mod().PROJ.as_posix())
_HERE = Path(__file__).resolve().parent              # 本插件目录
LOG = PROJ / "产线" / "audio_guard.log"
SOVITS_DIR = Path(_proj_mod().SOFT.as_posix() + r"/GPT-SoVITS-v2pro-20250604")
SOVITS_BAT = SOVITS_DIR / "start-api-v2.bat"
SOVITS_URL = "http://127.0.0.1:9880"
H3_API = "http://127.0.0.1:7860"
QWEN_PY = Path(_proj_mod().SOFT.as_posix() + r"/qwen-tts-venv/Scripts/python.exe")
CAST_SCRIPT = _HERE / "audition_cast.py"
SEED_SCRIPT = _HERE / "make_seed_voice.py"


def log(msg: str) -> None:
    line = f"[{datetime.now():%H:%M:%S}] {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def _opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def h3_busy():
    """返回忙任务数；None 表示查询失败（未知，按忙处理）。"""
    try:
        d = json.load(_opener().open(f"{H3_API}/api/jobs?limit=20", timeout=8))
        js = d if isinstance(d, list) else d.get("jobs", [])
        return [j for j in js if str(j.get("status")) in {"running", "queued", "pending"}]
    except Exception as exc:  # noqa: BLE001
        log(f"  H3 轮询异常: {exc}")
        return None


def port_pid(port: int):
    r = subprocess.run(["netstat", "-ano"], capture_output=True, text=True)
    for ln in (r.stdout or "").splitlines():
        if f":{port}" in ln and "LISTEN" in ln.upper():
            try:
                return int(ln.split()[-1])
            except ValueError:
                pass
    return None


def wait_gpu_idle(idle_hits: int = 3, interval: int = 30, tag: str = "") -> None:
    hits = 0
    while True:
        busy = h3_busy()
        if busy is not None and not busy:
            hits += 1
            log(f"  {tag} GPU 空闲 {hits}/{idle_hits}")
            if hits >= idle_hits:
                return
        else:
            if busy:
                j = busy[0]
                log(f"  {tag} GPU 忙：{j.get('id')} "
                    f"{float(j.get('progress') or 0) * 100:.1f}% {str(j.get('message'))[:40]}")
            hits = 0
        time.sleep(interval)


def start_sovits(timeout_s: int = 240) -> bool:
    if port_pid(9880):
        log("SoVITS 已在运行")
        return True
    log("▶ 启动 SoVITS API（9880）…")
    subprocess.Popen(["cmd", "/c", str(SOVITS_BAT)], cwd=str(SOVITS_DIR),
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    for i in range(max(1, timeout_s // 6)):
        time.sleep(6)
        try:
            _opener().open(f"{SOVITS_URL}/docs", timeout=5)
            log(f"✓ SoVITS 就绪（{i * 6 + 6}s）")
            return True
        except Exception:  # noqa: BLE001
            pass
    log("✗ SoVITS 启动失败")
    return False


def stop_sovits() -> None:
    pid = port_pid(9880)
    if not pid:
        return
    subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True, text=True)
    log(f"■ 已停 SoVITS（pid={pid}），GPU 还给 H3")


def qwen_ready() -> bool:
    if not QWEN_PY.exists():
        return False
    r = subprocess.run([str(QWEN_PY), "-c", "import qwen_tts, torch, soundfile, transformers"],
                       capture_output=True, text=True, timeout=180)
    return r.returncode == 0


def main() -> int:
    log("=" * 64)
    log("音频链路守护启动")

    # 1) 试听定角音色
    wait_gpu_idle(tag="[试听]")
    if start_sovits():
        p = subprocess.run([sys.executable, str(CAST_SCRIPT)],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        for ln in (p.stdout or "").splitlines():
            if ln.strip():
                log("    " + ln.strip())
        if p.returncode != 0:
            log(f"✗ 试听失败 rc={p.returncode} {(p.stderr or '')[-400:]}")
        stop_sovits()
    else:
        log("试听跳过（SoVITS 起不来）")

    # 2) Qwen3-TTS 造种子音频（依赖装好了才做）
    if not qwen_ready():
        log("Qwen3-TTS 依赖未就绪，跳过造种子（装好后手动跑 make_seed_voice.py）")
        log("音频守护结束")
        return 0
    wait_gpu_idle(tag="[造种子]")
    log("▶ 造种子音频（Qwen3-TTS VoiceDesign）…")
    p = subprocess.run([str(QWEN_PY), "-u", str(SEED_SCRIPT)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    for ln in (p.stdout or "").splitlines():
        if ln.strip():
            log("    " + ln.strip())
    log(f"造种子结束 rc={p.returncode}")
    log("音频守护结束")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
