"""角色参考图「保身份·换画风」v2 扫描器
针对 v1 缺陷：cfg=1.0(Lightning 蒸馏) 导致文本引导失效 -> 模型按先验把老人脸美颜年轻化。

本脚本对比两条路线：
  A/B  路线1：Lightning 8 步 + cfg1.0，靠「低 denoise」硬压结构
  C    路线1b：Lightning 8 步 + 提高 cfg 到 1.6（试蒸馏模型容忍度）
  D    路线2：关闭 Lightning，全步数 20 步 + cfg4.0，让 prompt 真正生效

产出：_卡通版测试/fixv2_<tag>.png
用法：python _ref_fix_v2.py [--views 01-正面特写] [--chars <角色>]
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
import argparse
import json
import shutil
import time
import urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:8188"
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
COMFY = Path(_proj_mod().SOFT.as_posix() + r"/ComfyUI")
INPUT_DIR = COMFY / "input"
OUTPUT_DIR = COMFY / "output"
REFROOT = Path(_proj_mod().PROJ.as_posix() + r"/角色库")

# ============ 风格基准 v2：只改渲染材质，命令模型「不动五官几何」============
# ⚠ 画风串是**内容**：优先取项目侧 `ref_build.json` 的 `style_pos` / `style_neg`；
#   读不到才回落下面的皮克斯串 —— 既有项目不配置 ⇒ 行为与改动前**完全一致**。
_RB_S = _proj_mod().project_data("ref_build") or {}

STYLE_POS = (_RB_S.get("style_pos") or (
    "迪士尼皮克斯风格 3D 卡通渲染动画角色设定图，非真人。"
    "严格保持输入图中人物的面部骨骼结构、五官几何形状与相对比例完全不变，"
    "仅替换渲染方式与材质表现：平滑卡通着色、大块面柔和渐变、"
    "次表面散射的通透皮肤质感、皮肤表面无毛孔、无斑点、无瑕疵颗粒、"
    "材质简化为哑光手办质感、柔和三点光、暖色调、无硬阴影、"
    "纯灰色影棚背景、角色设定图构图、电影级画质、高细节"
))

STYLE_NEG = (_RB_S.get("style_neg") or (
    # ---- 年轻化 / 换脸 ----
    "年轻化，年轻，中年，娃娃脸，少年感，婴儿肥，幼态，美颜，磨皮，"
    "细鼻梁，窄鼻翼，小鼻子，尖鼻子，翘鼻子，鹰钩鼻，高鼻梁，挺鼻，"
    "黑色眉毛，浓黑眉，粗黑眉，一字眉，"
    "白色胡子，白胡须，胡茬，络腮胡，山羊胡，八字胡，髭须，"
    "椭圆脸，鹅蛋脸，尖下巴，瓜子脸，瘦长脸，脸型改变，"
    "抹平皱纹，光滑无纹的年轻皮肤，"
    # ---- 风格污染 ----
    "写实照片，真人实拍，照片写实风格，皮肤毛孔，皮肤瑕疵，老年斑，油亮皮肤，"
    "硬阴影，HDR，3D扫描，摄影棚实拍，动漫赛璐璐2D平涂，低幼Q版，"
    # ---- 解剖 / 质量 ----
    "多余的手指，畸形，毁容，模糊，噪点，JPEG压缩残留，"
    "画面中任何文字、汉字、拼音、字母、数字、符号、水印、logo、签名"
))

# ============ 角色卡 v2：把输入图的五官特征「逐项写死」============
# ⚠ **角色卡 prompt 不在这里** —— 逐项写死五官的正文属**内容本体**，
#   故放项目侧 `产线/_project_data/ref_build.json` 的 `ref_style_chars`。
_RB = _proj_mod().project_data("ref_build")
CHARS: dict[str, str] = dict(_RB.get("ref_style_chars") or {})
VIEW_HINT = {
    "00-定妆照": "全身站姿设定图，正面站立，双臂交叉抱胸，肩部以上为面部特写",
    "01-正面特写": "面部特写设定图，正面朝向镜头，肩部以上",
    "02-45度侧脸": "45 度半侧脸设定图，肩部以上",
    "03-全身站姿": "全身站姿设定图，自然站立，正面",
    "04-情绪照": "面部情绪设定图，正面朝向镜头，肩部以上",
}

# ============ 待扫描配置 ============
CONFIGS = [
    ("A_L8_cfg1.0_d030", dict(use_lora=True, steps=8, cfg=1.0, denoise=0.30)),
    ("B_L8_cfg1.0_d038", dict(use_lora=True, steps=8, cfg=1.0, denoise=0.38)),
    ("C_L8_cfg1.6_d040", dict(use_lora=True, steps=8, cfg=1.6, denoise=0.40)),
    ("D_noL_20_cfg4.0_d045", dict(use_lora=False, steps=20, cfg=4.0, denoise=0.45)),
    # ---- 纯 denoise 精扫（配方与 A/B 完全一致，只动 denoise）----
    ("E_L8_cfg1.0_d042", dict(use_lora=True, steps=8, cfg=1.0, denoise=0.42)),
    ("F_L8_cfg1.0_d045", dict(use_lora=True, steps=8, cfg=1.0, denoise=0.45)),
    ("G_L8_cfg1.0_d050", dict(use_lora=True, steps=8, cfg=1.0, denoise=0.50)),
]


def api(path, body=None, timeout=60):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        BASE + path, data=data,
        headers={"Content-Type": "application/json"} if data else {})
    with OPENER.open(req, timeout=timeout) as r:
        return json.loads(r.read())


def build_graph(img_name, prompt, neg, seed, denoise, steps, cfg, use_lora):
    g = {
        "clip": {"class_type": "CLIPLoader", "inputs": {
            "clip_name": "qwen_2.5_vl_7b_fp8_scaled.safetensors",
            "type": "qwen_image", "device": "default"}},
        "pos": {"class_type": "CLIPTextEncode",
                "inputs": {"clip": ["clip", 0], "text": prompt}},
        "neg": {"class_type": "CLIPTextEncode",
                "inputs": {"clip": ["clip", 0], "text": neg}},
        "unet": {"class_type": "UNETLoader", "inputs": {
            "unet_name": "qwen_image_fp8_e4m3fn.safetensors",
            "weight_dtype": "default"}},
        "load": {"class_type": "LoadImage", "inputs": {"image": img_name, "upload": "image"}},
        "vae": {"class_type": "VAELoader", "inputs": {"vae_name": "qwen_image_vae.safetensors"}},
        "enc": {"class_type": "VAEEncode",
                "inputs": {"pixels": ["load", 0], "vae": ["vae", 0]}},
        "dec": {"class_type": "VAEDecode", "inputs": {"samples": ["ks", 0], "vae": ["vae", 0]}},
        "save": {"class_type": "SaveImage", "inputs": {
            "images": ["dec", 0], "filename_prefix": "reffixv2/out"}},
    }
    if use_lora:
        g["lora"] = {"class_type": "LoraLoaderModelOnly", "inputs": {
            "model": ["unet", 0],
            "lora_name": "Qwen-Image-Lightning-8steps-V1.1-bf16.safetensors",
            "strength_model": 1.0}}
        mid = ["lora", 0]
    else:
        mid = ["unet", 0]
    g["ms"] = {"class_type": "ModelSamplingAuraFlow",
               "inputs": {"model": mid, "shift": 3.5}}
    g["ks"] = {"class_type": "KSampler", "inputs": {
        "model": ["ms", 0], "positive": ["pos", 0], "negative": ["neg", 0],
        "latent_image": ["enc", 0], "seed": seed, "steps": steps, "cfg": cfg,
        "sampler_name": "euler", "scheduler": "simple", "denoise": denoise}}
    return g


def run_one(src: Path, dst: Path, prompt, seed, denoise, steps, cfg, use_lora, timeout=3000):
    INPUT_DIR.mkdir(parents=True, exist_ok=True)
    staged = f"_fixv2_{src.stem}_{abs(hash(prompt)) % 99999}{src.suffix}"
    shutil.copy(src, INPUT_DIR / staged)
    graph = build_graph(staged, prompt, STYLE_NEG, seed, denoise, steps, cfg, use_lora)
    pid = api("/prompt", {"prompt": graph})["prompt_id"]
    t0 = time.time()
    while time.time() - t0 < timeout:
        time.sleep(8)
        try:
            hist = api("/history/" + pid)
        except Exception:
            continue
        if pid in hist:
            st = hist[pid].get("status", {})
            if st.get("status_str") == "error":
                for m in st.get("messages", []):
                    if m[0] == "execution_error":
                        print("  ❌执行错误:", json.dumps(m[1], ensure_ascii=False)[:300], flush=True)
                return None
            if st.get("completed"):
                outs = hist[pid].get("outputs", {})
                files = []
                for n in outs.values():
                    for im in n.get("images", []):
                        sub = (im.get("subfolder") or "").replace("\\", "/")
                        cand = OUTPUT_DIR / sub / im["filename"] if sub else OUTPUT_DIR / im["filename"]
                        if not cand.exists():   # ComfyUI 有时不回 subfolder，暴力回搜
                            hit = list(OUTPUT_DIR.rglob(im["filename"]))
                            if hit:
                                cand = max(hit, key=lambda p: p.stat().st_mtime)
                        if cand.exists():
                            files.append(cand)
                if not files:
                    print("  无输出文件", flush=True)
                    return None
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(files[-1], dst)
                print(f"  ✅ {int(time.time()-t0)}s -> {dst.name}", flush=True)
                return dst
    print("  ⏱ 超时", flush=True)
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--char", default=_proj_mod().cast_default("human"),
                    help="角色名（默认取项目侧 cast.json 的 defaults.human）")
    ap.add_argument("--view", default="01-正面特写")
    ap.add_argument("--outdir", default="_卡通版测试")
    ap.add_argument("--only", default="", help="只跑某个 tag 前缀")
    a = ap.parse_args()

    char = CHARS[a.char]
    src = REFROOT / a.char / "参考图" / f"{a.view}.png"
    out = REFROOT / a.char / "参考图" / a.outdir
    view = VIEW_HINT.get(a.view, "角色设定图")
    prompt = f"{STYLE_POS}。{char}。{view}。"

    print(f"■ {a.char} / {a.view}  源={src.name}", flush=True)
    only = [t for t in (a.only or "").split(",") if t]
    for tag, k in CONFIGS:
        if only and not any(tag.startswith(o) for o in only):
            continue
        print(f"[{tag}] denoise={k['denoise']} cfg={k['cfg']} steps={k['steps']} lora={k['use_lora']}", flush=True)
        run_one(src, out / f"fixv2_{tag}.png", prompt, seed=7101, **k)
    print("完成 ->", out)


if __name__ == "__main__":
    main()
