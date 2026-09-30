# -*- coding: utf-8 -*-
"""角色卡通参考图·批量定稿器（0.45 档 + 面部锁定保身份）

每张视角跑两遍：
  base  = denoise 0.45（强卡通质感：皮肤/头发/衣服/背景）
  face  = denoise 0.42（保身份：五官几何不漂）
再用 insightface 检测人脸 → 椭圆 mask → 面部区域取 face、其余取 base。

输出：`<项目根>/角色库/<角色>/参考图/_卡通版_v045/<视角>.png`
（角色名从项目侧 `产线/_project_data/cast.json` 取，不在本文件里）
"""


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
import sys
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, _proj_mod().LATENTSYNC_ROOT.as_posix())

from _ref_fix_v2 import CHARS, STYLE_POS, VIEW_HINT, run_one  # noqa: E402
from _ref_faceblend import detect, face_mask, imread_u  # noqa: E402

from PIL import Image  # noqa: E402

_PJ = _proj_mod()
_CHAR = _PJ.cast_default("human")
if not _CHAR:
    raise SystemExit("✗ 取不到角色名 —— 请检查 "
                     f"{_PJ.PROJECT_DATA / 'cast.json'} 的 defaults.human")
REF = _PJ.CAST / _CHAR / "参考图"
TMP = REF / "_卡通版测试"
OUT = REF / "_卡通版_v045"
VIEWS = ["00-定妆照", "01-正面特写", "02-45度侧脸", "03-全身站姿", "04-情绪照"]
SEED = 7101


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    char = CHARS[_CHAR]
    for view in VIEWS:
        src = REF / f"{view}.png"
        if not src.exists():
            print("跳过（缺源图）:", view, flush=True)
            continue
        prompt = f"{STYLE_POS}。{char}。{VIEW_HINT[view]}。"
        face_p = TMP / f"_v045_{view}_face042.png"
        base_p = TMP / f"_v045_{view}_base045.png"

        print(f"\n===== {view} =====", flush=True)
        if not face_p.exists():
            run_one(src, face_p, prompt, seed=SEED, denoise=0.42, steps=8, cfg=1.0, use_lora=True)
        if not base_p.exists():
            run_one(src, base_p, prompt, seed=SEED, denoise=0.45, steps=8, cfg=1.0, use_lora=True)
        if not (face_p.exists() and base_p.exists()):
            print("  ⚠ 生成失败，跳过合成", flush=True)
            continue

        bgr = imread_u(src)
        bbox = detect(bgr) if bgr is not None else None
        base = Image.open(base_p).convert("RGB")
        face = Image.open(face_p).convert("RGB").resize(base.size, Image.LANCZOS)

        if bbox:
            # 脸在画面里越小，羽化越窄（避免糊掉大面积）
            fw = bbox[2] - bbox[0]
            rel = fw / base.width
            feather = max(12, int(45 * rel / 0.5))
            m = face_mask(base.size, bbox, feather=feather)
            out = Image.composite(face, base, m)
            print(f"  面部锁定 rel={rel:.2f} feather={feather}", flush=True)
        else:
            out = base
            print("  未检出人脸 → 用纯 0.45 版", flush=True)

        dst = OUT / f"{view}.png"
        out.save(dst)
        print("  ✅", dst.name, flush=True)

    print("\n全部完成 ->", OUT, flush=True)


if __name__ == "__main__":
    main()
