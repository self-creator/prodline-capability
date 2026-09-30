"""Ref2VA 参考图模式验证（自动排队）

流程：等 GPU 空闲 → 用「定妆照 + 角部形态特写」作参考图，出 1 段 5 秒视频
     → 抽帧存证，供人工对比角形态是否被锁定。

背景：纯 prompt 已证伪「锁角形态」；本验证测试 references 硬输入能否压住漂移。
接口约束（app.py InferenceRequest）：temporal_mode=native、conditioning_mode=text、
duration 5-15s、图片≤9 张。h3_shot.py 的 --ref-image 已处理这些。

⚠ 用哪些参考图 / 哪个 prompt 是**项目内容** —— 从项目侧
  `产线/_project_data/cast.json` 的 `probes.ref2va_probe` 读（换项目不改代码）。

用法：python ref_probe.py            # 等空闲后自动跑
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
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:7860"
PROJ = Path(str(_proj_mod().PROJ))
_PKG = Path(__file__).resolve().parent.parent        # plugins/ 目录
PY = sys.executable
LOG = PROJ / "产线" / "ref_probe.log"
FFMPEG = str(_proj_mod().H3_ROOT) + r"\.h3-workbench\bin\ffmpeg.exe"
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

REF_IMAGES = [PROJ / p for p in (_proj_mod().cast_probe("ref2va_probe", {}) or {}).get("refs", [])]


def log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def busy() -> list[dict]:
    try:
        d = json.load(OPENER.open(BASE + "/api/jobs?limit=30", timeout=10))
        js = d if isinstance(d, list) else d.get("jobs", [])
        return [j for j in js if str(j.get("status")) in {"running", "queued", "pending"}]
    except Exception:
        return []


def main() -> int:
    log("=" * 60)
    log("Ref2VA 角形态验证：等待 GPU 空闲 ...")
    while True:
        b = busy()
        if not b:
            break
        j = b[0]
        try:
            pct = float(j.get("progress") or 0) * 100
        except (TypeError, ValueError):
            pct = 0
        log(f"  忙: {j.get('id')} {pct:.1f}% {j.get('message') or ''}")
        time.sleep(30)

    log("GPU 空闲 → 启动 Ref2VA 验证段（5s native，耗时未知，请观察前 3 分钟估算总时长）")
    _prb = _proj_mod().cast_probe("ref2va_probe", {}) or {}
    if not _prb.get("prompt_file") or not REF_IMAGES:
        log("跳过：项目侧 cast.json 缺 probes.ref2va_probe（prompt_file / refs）")
        return 1
    cmd = [PY, str(_PKG / "shot-h3" / "h3_shot.py"),
           "--prompt-file", str(PROJ / _prb["prompt_file"]),
           "--shot", _prb.get("shot", "ref-probe"), "--steps", "4"]
    for r in REF_IMAGES:
        cmd += ["--ref-image", str(r)]

    t0 = time.time()
    p = subprocess.run(cmd, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    for ln in (p.stdout or "").splitlines():
        if ln.strip():
            log("  " + ln.strip())
    log(f"结束 rc={p.returncode} 用时 {int(time.time() - t0)}s")
    if p.stderr:
        log("STDERR: " + p.stderr[-600:])

    src = PROJ / "成片" / "E1" / "1-5a-ref_红果规格.mp4"
    if src.exists():
        subprocess.run([FFMPEG, "-y", "-v", "error", "-i", str(src),
                        "-vf", r"select=eq(n\,30)", "-frames:v", "1",
                        str(PROJ / "成片" / "E1" / "1-5a-ref_质检帧.png")])
        log("已抽帧 → 1-5a-ref_质检帧.png")
    return 0


if __name__ == "__main__":
    sys.exit(main())
