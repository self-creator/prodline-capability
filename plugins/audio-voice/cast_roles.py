"""通用**定角**脚本：从 AISHELL-3（Apache 2.0 可商用）挑参考音，
转 32kHz 单声道落到 `<ref_audio_dir>/<角色>.wav`，并回写 `voice_map.json` 的 `gpt-sovits.cast`。

⭐ 本脚本只有「**怎么定角**」，没有「**给谁定角**」——
   角色↔说话人映射是**内容本体**，外置到 `产线/_project_data/voice_data.json`
   （见 `产线能力/SCOPE.md` §6.4 · B 类内容搬迁）。换剧 = 换数据包，不用改这个脚本。

覆盖率事实（属内容侧判断，故写进数据包的理由字段）：
  能被 AISHELL-3 覆盖 —— 成年角色
  覆盖不了            —— 童声 + 成熟老年男声 → 走 Qwen3-TTS VoiceDesign 造情绪种子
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
import json
import os
import subprocess
import sys
from pathlib import Path

AISHELL = Path(_proj_mod().TOOLS_ROOT.as_posix() + r"/aishell3-refs/wav_and_manifest")
PROJ = Path(_proj_mod().PROJ.as_posix())
FFMPEG = Path(_proj_mod().H3_ROOT.as_posix() + r"/.h3-workbench/bin/ffmpeg.exe")

# ============================ 内容包（项目侧） ============================
DATA = Path(os.environ.get(
    "PRODLINE_VOICE_DATA", str(PROJ / "产线" / "_project_data" / "voice_data.json")))
if not DATA.exists():
    raise SystemExit(
        f"缺配音内容包：{DATA}\n"
        f"  定角脚本本身不知道『给谁定角』—— 那是项目内容，不在能力仓库里。\n"
        f"  用 PRODLINE_VOICE_DATA=<json> 指定，或把数据包放到 产线/_project_data/。")
_D = json.loads(DATA.read_text(encoding="utf-8"))
_P = _D["paths"]
REFDIR = PROJ / _P["ref_audio_dir"]
VOICE_MAP = PROJ / _P["voice_map"]

# 角色, 说话人, 文件, 选它的理由
CAST = [tuple(x) for x in _D["aishell_cast"]]

man = json.loads((AISHELL / "manifest.json").read_text(encoding="utf-8"))
idx = {(r["spk"], Path(r["file"]).name): r for r in man}

REFDIR.mkdir(parents=True, exist_ok=True)
rows = []
for who, spk, fn, why in CAST:
    src = AISHELL / spk / fn
    if not src.exists():
        print(f"✗ 缺文件 {src}")
        continue
    info = idx.get((spk, fn), {})
    text = info.get("text", "")
    if not text:
        print(f"✗ {spk}/{fn} 在 manifest 里没有文本，跳过（prompt_text 必须逐字一致）")
        continue
    dst = REFDIR / f"{who}.wav"
    # SoVITS 参考音口径：32kHz 单声道 16bit
    subprocess.run([str(FFMPEG), "-y", "-v", "error", "-i", str(src),
                    "-ar", "32000", "-ac", "1", "-c:a", "pcm_s16le", str(dst)], check=True)
    rows.append({"who": who, "spk": spk, "src": str(src).replace("\\", "/"),
                 "ref_audio": str(dst).replace("\\", "/"), "prompt_text": text,
                 "dur": info.get("dur"), "why": why})
    print(f"✓ {who:<4} ← {spk}/{fn}  {info.get('dur')}s  「{text}」")

# 定角表落盘路径**取自数据包**：`audition_cast.py` 用同一个键去读 ——
# 产出方与消费方共用一份路径定义，避免"各写各的文件名"导致互相看不见
# （口型链就踩过这个坑：生成 `_sr/x_红果规格_口型.mp4`、核验却找 `_sr/x_口型_红果规格.mp4`）。
CAST_TABLE = PROJ / _P["cast_table"]
CAST_TABLE.parent.mkdir(parents=True, exist_ok=True)
CAST_TABLE.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")

vm = json.loads(VOICE_MAP.read_text(encoding="utf-8"))
cast = vm["engines"]["gpt-sovits"]["cast"]

# ============================ 顺序守卫（fail-closed） ============================
# ⚠ **顺序本身就是契约**：`voice-cast`（定角）必须早于 `voice-seed`（情绪种子）。
#   反过来跑，这里会把已定案的**情绪种子参考音**覆盖回 AISHELL ——
#   一次运行就静默回退了「声线真值表」里的最终决策，且不报错、不留异常。
#   2026-09-30 实测依据：`voice_map.json` 里 5 个角色都是「种子 + _fallback_ref_audio(AISHELL)」，
#   正说明"先定角、后换种子"这条链路**早已走完**；再跑一次就是回退。
#   与"口型链静默未运行"同类：**顺序错了不会报错，只会悄悄把好数据换成旧数据**。
SEED_DIR = PROJ / _P["seed_dir"]
_seed_tag = str(SEED_DIR).replace("\\", "/")
decided = [r["who"] for r in rows
           if r["who"] in cast
           and str(cast[r["who"]].get("ref_audio", "")).replace("\\", "/").startswith(_seed_tag)]
if decided and "--force" not in sys.argv:
    raise SystemExit(
        "拒收：以下角色的参考音**已是情绪种子**（已定案），本命令会把它们覆盖回 AISHELL：\n"
        f"  {'、'.join(decided)}\n"
        "  情绪种子是 2026-09-28 拍板的方案（AISHELL-3 是新闻朗读语料，克隆必带念稿腔）。\n"
        "  若确实要重建 AISHELL 基座（**之后必须再跑一次 `voice-seed` 换回种子**），加 `--force`。")
if decided:
    print(f"⚠ --force：将把 {len(decided)} 个已定案角色覆盖回 AISHELL —— 记得随后重跑 `voice-seed`")

n = 0
for r in rows:
    if r["who"] in cast:
        cast[r["who"]]["ref_audio"] = r["ref_audio"]
        cast[r["who"]]["prompt_text"] = r["prompt_text"]
        cast[r["who"]]["_source"] = f"AISHELL-3 {r['spk']} (Apache 2.0)"
        n += 1
VOICE_MAP.write_text(json.dumps(vm, ensure_ascii=False, indent=2), encoding="utf-8")

print(f"\n已回写 {VOICE_MAP.name}：{n} 个角色改用 AISHELL-3 参考音")
rest = [k for k in cast if k not in {r['who'] for r in rows}]
print("仍走 Qwen3-TTS 造音色的角色:", "、".join(rest))
