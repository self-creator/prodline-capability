# -*- coding: utf-8 -*-
"""探查音频：台词轨电平/时长、BGM 候选时长，为粗剪混音定参数。"""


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
import subprocess, glob, os, json

FF = str(_proj_mod().H3_ROOT) + r"\.h3-workbench\bin\ffmpeg.exe"
FFP = str(_proj_mod().H3_ROOT) + r"\.h3-workbench\bin\ffprobe.exe"


def dur(p):
    r = subprocess.run([FFP, "-v", "error", "-show_entries", "format=duration",
                        "-of", "csv=p=0", p], capture_output=True, text=True)
    return (r.stdout or "").strip()


def vol(p):
    r = subprocess.run([FF, "-hide_banner", "-i", p, "-af", "volumedetect",
                        "-f", "null", "-"], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    out = {}
    for line in (r.stderr or "").splitlines():
        if "mean_volume" in line or "max_volume" in line:
            k, v = line.split(":")
            out[k.strip()] = v.strip()
    return out


BASE = str(_proj_mod().PROJ) + r"\配音"
print("=== 台词轨 ===")
for p in [os.path.join(BASE, "E1_gptsovits", "dialogue_full.wav"),
          os.path.join(BASE, "E1", "dialogue_full.wav")]:
    if os.path.exists(p):
        print(os.path.basename(os.path.dirname(p)), "dur=", dur(p), vol(p))

print()
print("=== BGM 候选 ===")
for p in sorted(glob.glob(os.path.join(BASE, "BGM", "候选", "*"))):
    if os.path.splitext(p)[1].lower() in (".mp3", ".wav", ".m4a", ".ogg"):
        print(f'{os.path.basename(p):34s} {dur(p):>9s}s  {vol(p).get("mean_volume","?")}')
