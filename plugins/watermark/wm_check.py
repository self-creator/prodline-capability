"""生成右下角水印自查对照图：把每张图右下角裁出来，纵向拼成一张，一次看完。"""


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
from pathlib import Path

FF = str(_proj_mod().H3_ROOT) + r"\.h3-workbench\bin\ffmpeg.exe"
FP = str(_proj_mod().H3_ROOT) + r"\.h3-workbench\bin\ffprobe.exe"
BASE = Path(str(_proj_mod().PROJ))
TMP = BASE / "产线" / "_wmcheck"
TMP.mkdir(parents=True, exist_ok=True)

IMGS = [
    BASE / "场景库" / "01-饺子馆内景_基准图_竖版.png",
    BASE / "场景库" / "02-雪夜老街外景_基准图_竖版.png",
    BASE / "场景库" / "05-雪后放晴老街_竖版基准图.png",
    BASE / "角色库" / "年糕" / "参考图" / "00-定妆照.png",
    BASE / "角色库" / "年糕" / "参考图" / "06-角部形态特写.png",
    BASE / "角色库" / "年糕" / "参考图" / "07-蔫版情绪（1-10用）.png",
]

crops = []
for i, p in enumerate(IMGS):
    if not p.exists():
        print(f"[MISS] {p.name}")
        continue
    r = subprocess.run([FP, "-v", "error", "-select_streams", "v:0",
                        "-show_entries", "stream=width,height", "-of", "csv=p=0", str(p)],
                       capture_output=True, text=True)
    try:
        w, h = [int(x) for x in r.stdout.strip().split(",")[:2]]
    except Exception:
        print(f"[SKIP] 读尺寸失败 {p.name}: {r.stdout!r}")
        continue
    cw, ch = min(340, w), min(220, h)
    x, y = w - cw, h - ch
    out = TMP / f"c{i:02d}.png"
    subprocess.run([FF, "-y", "-v", "error", "-i", str(p),
                    "-vf", f"crop={cw}:{ch}:{x}:{y},scale=340:220:flags=neighbor",
                    str(out)], check=True)
    crops.append(out)
    print(f"{i:02d}  {p.name:<44} {w}x{h}")

if crops:
    args = []
    for c in crops:
        args += ["-i", str(c)]
    n = len(crops)
    chain = "".join(f"[{k}:v]" for k in range(n)) + f"vstack=inputs={n}[v]"
    sheet = TMP / "_水印自查_场景与角色.png"
    subprocess.run([FF, "-y", "-v", "error", *args, "-filter_complex", chain,
                    "-map", "[v]", str(sheet)], check=True)
    print(f"\n对照图（自上而下按上面顺序）: {sheet}")
