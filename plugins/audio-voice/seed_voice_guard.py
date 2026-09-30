"""守着 GPU，等 H3 队列空闲时自动生成各角色种子音频（Qwen3-TTS VoiceDesign）。

为什么要守护：GPU 长年被 H3 视频任务占满（单段 10~60 分钟），
而种子音频生成总共只要几分钟 —— 插空跑最划算，不必等人来手动开。

前置条件（会自动等待，不满足就继续等）：
  1) Qwen3-TTS 模型已下完（D:\\soft\\Qwen3-TTS-models\\...）
  2) qwen-tts 环境已装好（D:\\soft\\qwen-tts-venv）

判定 GPU 空闲：连续 3 次（每次间隔 30s）H3 的 /api/jobs 里没有 running/queued 任务。

用法：
  python seed_voice_guard.py [--who 年糕 团子] [--interval 30] [--idle-hits 3]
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
import json
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

PROJ = Path(str(_proj_mod().PROJ))
_HERE = Path(__file__).resolve().parent              # 本插件目录
GUARD_LOG = PROJ / "产线" / "seed_voice_guard.log"
SEED_SCRIPT = _HERE / "make_seed_voice.py"
VENV_PY = Path(str(_proj_mod().SOFT) + r"\qwen-tts-venv\Scripts\python.exe")
MODELS = Path(str(_proj_mod().SOFT) + r"\Qwen3-TTS-models")
API = "http://127.0.0.1:7860"


def log(msg: str) -> None:
    line = f"[{datetime.now():%H:%M:%S}] {msg}"
    print(line, flush=True)
    with GUARD_LOG.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def deps_ready() -> tuple[bool, str]:
    if not VENV_PY.exists():
        return False, "qwen-tts venv 还没建好"
    try:
        r = subprocess.run([str(VENV_PY), "-c", "import qwen_tts, torch, soundfile"],
                           capture_output=True, text=True, timeout=120)
        if r.returncode != 0:
            return False, "qwen-tts 依赖未装完（torch/qwen_tts/soundfile）"
    except Exception as exc:  # noqa: BLE001
        return False, f"依赖自检异常: {exc}"

    vd = MODELS / "Qwen3-TTS-12Hz-1.7B-VoiceDesign"
    tok = MODELS / "Qwen3-TTS-Tokenizer-12Hz"
    for p in (vd, tok):
        if not p.exists():
            return False, f"模型缺失: {p.name}"
    # safetensors 未完成时会有 .tmp / 不完整文件；这里只做体量下限判断
    if sum(f.stat().st_size for f in vd.rglob("*") if f.is_file()) < 1_000_000_000:
        return False, "VoiceDesign 权重还没下完"
    return True, "ok"


def gpu_idle() -> bool:
    try:
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        d = json.load(op.open(f"{API}/api/jobs?limit=20", timeout=8))
        jobs = d if isinstance(d, list) else d.get("jobs", [])
        busy = [j for j in jobs
                if str(j.get("status")) in {"running", "queued", "pending"}]
        if busy:
            j = busy[0]
            log(f"  GPU 忙：{j.get('id')} {float(j.get('progress') or 0) * 100:.1f}% "
                f"{str(j.get('message'))[:40]}")
        return not busy
    except Exception as exc:  # noqa: BLE001
        log(f"  轮询异常（继续等）: {exc}")
        return False


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--who", nargs="*", help="只做指定角色")
    ap.add_argument("--interval", type=int, default=30, help="轮询间隔秒（默认 30）")
    ap.add_argument("--idle-hits", type=int, default=3, help="连续多少次空闲才开跑（默认 3）")
    args = ap.parse_args()

    log("=" * 60)
    log("守护启动：等 GPU 空闲后生成角色种子音频")

    hits = 0
    while True:
        ok, why = deps_ready()
        if not ok:
            log(f"依赖未就绪（{why}），60s 后再看")
            time.sleep(60)
            continue

        if gpu_idle():
            hits += 1
            log(f"  GPU 空闲 {hits}/{args.idle_hits}")
            if hits >= args.idle_hits:
                break
        else:
            hits = 0
        time.sleep(args.interval)

    cmd = [str(VENV_PY), "-u", str(SEED_SCRIPT)]
    if args.who:
        cmd += ["--who", *args.who]
    log(f"▶ 开跑：{' '.join(cmd)}")
    p = subprocess.run(cmd, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    for ln in (p.stdout or "").splitlines():
        if ln.strip():
            log("    " + ln.strip())
    if p.returncode != 0:
        log(f"✗ 生成失败 rc={p.returncode}\n{(p.stderr or '')[-800:]}")
        return 1
    log("✓ 种子音频生成完成（详见 配音/种子音频/）")
    log("  下一步：起 SoVITS API → 把 voice_map.json 的 engine 改 gpt-sovits → 重出对话轨")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
