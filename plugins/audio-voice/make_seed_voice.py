"""用 Qwen3-TTS VoiceDesign（Apache 2.0）「按文字描述」生成各角色的种子参考音频。

链路：文字描述 ──[本脚本]──> 种子音频 ──[GPT-SoVITS 零样本克隆]──> 批量配音
      许可证：Apache 2.0                              MIT        → 全链路可商用

为什么不用现成素材（重要）：
  · ChildMandarin 等中文童声数据集 = CC BY-NC-SA，非商用；
  · 社区分享的 SoVITS 音色模型多由动画/主播音源训练，版权不干净，且是二次元调性；
  · 本剧是 3D 漫剧，要的是「动画电影级自然声」，所以要「造」而不是「找」。

产出：
  配音/种子音频/<角色>.wav        4–7 秒干净人声（SoVITS 的 ref_audio）
  并回写 voice_map.json：ref_audio + prompt_text **同步**换成种子（原参考音存为 _fallback_ref_audio）

  生成后**必须**跑 产线/trim_seeds.py 修剪到 ≤9.5s —— Qwen 常带 0.8–1.1s 尾部静音，
  名义 9s 的种子实际可能 10.16s，超过 SoVITS 硬上限 10s 会被 API 判 400。

用法：
  # 全部角色
  <qwen-venv>/python.exe make_seed_voice.py
  # 只做某几个（先试听再铺开）
  <qwen-venv>/python.exe make_seed_voice.py --who 小兽主角 小兽配角
  # 只出音频、不动配置
  <qwen-venv>/python.exe make_seed_voice.py --no-write-map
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
from pathlib import Path

PROJ = Path(str(_proj_mod().PROJ))
DESIGN_FILE = PROJ / "配音" / "音色设计.json"
VOICE_MAP = PROJ / "配音" / "voice_map.json"
SEED_DIR = PROJ / "配音" / "种子音频"
MODEL_DIR = Path(str(_proj_mod().SOFT) + r"\Qwen3-TTS-models\Qwen3-TTS-12Hz-1.7B-VoiceDesign")
TOKENIZER_DIR = Path(str(_proj_mod().SOFT) + r"\Qwen3-TTS-models\Qwen3-TTS-Tokenizer-12Hz")
FFPROBE = Path(str(_proj_mod().H3_ROOT) + r"\.h3-workbench\bin\ffprobe.exe")

# SoVITS 零样本对参考音频的可用区间（太短学不到音色，太长没必要）
MIN_SEC, MAX_SEC = 3.0, 15.0
IDEAL = (5.0, 10.0)


def dur_of(p: Path) -> float:
    if not FFPROBE.exists():
        return 0.0
    r = subprocess.run(
        [str(FFPROBE), "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(p)],
        capture_output=True, text=True,
    )
    try:
        return float((r.stdout or "0").strip())
    except ValueError:
        return 0.0


def load_model():
    try:
        import torch  # noqa: F401
        from qwen_tts import Qwen3TTSModel
    except ImportError as exc:
        print(f"[ERR] 缺少依赖（{exc}）。先装：pip install -U qwen-tts", file=sys.stderr)
        raise SystemExit(2)

    if not MODEL_DIR.exists():
        print(f"[ERR] 找不到模型：{MODEL_DIR}\n      先跑 产线/fetch_tts_models.py", file=sys.stderr)
        raise SystemExit(2)

    import torch
    print(f"加载模型：{MODEL_DIR.name}（bf16）", flush=True)
    kwargs = dict(dtype=torch.bfloat16, device_map="cuda:0")
    # flash-attn 是可选加速；没装就退回默认注意力，不要因此失败
    model = Qwen3TTSModel.from_pretrained(str(MODEL_DIR), **kwargs)
    return model


def main() -> int:
    ap = argparse.ArgumentParser(description="VoiceDesign 生成角色种子音频")
    ap.add_argument("--who", nargs="*", help="只做指定角色（默认全部）")
    ap.add_argument("--no-write-map", action="store_true", help="不回写 voice_map.json")
    ap.add_argument("--dry-run", action="store_true", help="只列出将要生成的角色与描述")
    args = ap.parse_args()

    design = json.loads(DESIGN_FILE.read_text(encoding="utf-8"))
    cast = design["cast"]
    if args.who:
        want = set(args.who)
        cast = [c for c in cast if c["who"] in want]
        missing = want - {c["who"] for c in cast}
        if missing:
            print(f"[WARN] 音色设计表里没有：{'、'.join(missing)}")

    if args.dry_run:
        for c in cast:
            print(f"· {c['who']}: {c['instruct'][:46]}… | 文本 {len(c['seed_text'])} 字")
        return 0

    SEED_DIR.mkdir(parents=True, exist_ok=True)
    import soundfile as sf

    model = load_model()
    results: dict[str, str] = {}

    for c in cast:
        who, instruct, text = c["who"], c["instruct"], c["seed_text"]
        out = SEED_DIR / f"{who}.wav"
        print(f"\n▶ {who}\n  描述: {instruct[:60]}…\n  台词: {text}", flush=True)
        try:
            wavs, sr = model.generate_voice_design(
                text=text, language="Chinese", instruct=instruct,
            )
        except Exception as exc:  # noqa: BLE001
            print(f"  ✗ 生成失败: {exc}", flush=True)
            continue
        sf.write(str(out), wavs[0], sr)
        d = dur_of(out)
        flag = "✅" if IDEAL[0] <= d <= IDEAL[1] else ("⚠" if MIN_SEC <= d <= MAX_SEC else "✗")
        print(f"  {flag} {out.name}  {d:.2f}s  ({out.stat().st_size / 1024:.0f} KB)", flush=True)
        if d and d < MIN_SEC:
            print(f"     [提示] 短于 {MIN_SEC}s，参考音频太短音色学不准，建议加长 seed_text", flush=True)
        results[who] = text

    if results and not args.no_write_map:
        vm = json.loads(VOICE_MAP.read_text(encoding="utf-8"))
        gs = vm["engines"]["gpt-sovits"]["cast"]
        n = 0
        for who, text in results.items():
            if who not in gs:
                continue
            ent = gs[who]
            seed_path = str(SEED_DIR / f"{who}.wav").replace("\\", "/")
            # 2026-09-28 定案：情绪种子 = 首选参考音。
            # 依据：AISHELL-3 是新闻朗读语料，克隆必带"念稿腔"；情绪种子按角色情绪造，天然在戏里。
            # （skill gpt-sovits-voice-cast §3.0 工作流 / §3.6 实证）
            # 回填两条铁律：
            #   ① ref_audio 与 prompt_text 必须同步改 —— 只改其一会让两者内容不一致，克隆跑偏且不报错
            #   ② 原参考音留为 _fallback_ref_audio，可秒回退
            cur = str(ent.get("ref_audio", "")).replace("\\", "/")
            if cur and cur != seed_path and "_fallback_ref_audio" not in ent:
                ent["_fallback_ref_audio"] = cur
                ent["_fallback_prompt_text"] = ent.get("prompt_text", "")
                ent["_fallback_note"] = "情绪种子定案前的原参考音（AISHELL-3 或旧种子），留档备回退"
            ent["ref_audio"] = seed_path
            ent["prompt_text"] = text
            ent["_source"] = "Qwen3-TTS VoiceDesign 情绪种子 (Apache 2.0)"
            n += 1
        VOICE_MAP.write_text(json.dumps(vm, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n✓ 已回写 {VOICE_MAP.name}：{n} 个角色 ref_audio + prompt_text → 情绪种子")
        print("  ⚠ 别忘了跑 产线/trim_seeds.py 修剪到 ≤9.5s（超 10s 会被 SoVITS 判 400）")
        print("  下一步：启动 SoVITS API（<SOFT>\\GPT-SoVITS-v2pro-20250604\\start-api-v2.bat），")
        print("          再用 make_narration.py --engine gpt-sovits 出配音")

    print(f"\n结束：生成 {len(results)}/{len(cast)}")
    return 0 if results else 1


if __name__ == "__main__":
    raise SystemExit(main())
