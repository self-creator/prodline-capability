"""为本剧《<PROJECT>》定角：从 AISHELL-3（Apache 2.0 可商用）挑参考音，
转 32kHz 单声道落到 配音/参考音/<角色>.wav，并回写 voice_map.json 的 gpt-sovits.cast。

覆盖率说明（AISHELL-3 只有 B组14-25 / C组26-40，无童声、无 41+）：
  能被 AISHELL-3 覆盖 —— 成年角色（本脚本处理）
  覆盖不了            —— 童声(年糕/团子) + 成熟老年男声(顾长守58/钱总45/大爷60) → 走 Qwen3-TTS VoiceDesign 造
"""
import json
import subprocess
from pathlib import Path

AISHELL = Path(r"<TOOLS>/aishell3-refs/wav_and_manifest")
PROJ = Path(r"<PROJECTS>/<PROJECT>")
REFDIR = PROJ / "配音" / "参考音"
VOICE_MAP = PROJ / "配音" / "voice_map.json"
FFMPEG = Path(r"D:/soft/MinimaxH3-ONNX/.h3-workbench/bin/ffmpeg.exe")

# 角色, 说话人, 文件, 选它的理由
CAST = [
    ("顾小满", "SSB0534", "SSB05340007.wav", "C组女(26-40)·口语化句子·语气有起伏 → 26岁爽利女青年"),
    ("旁白",   "SSB0993", "SSB09930010.wav", "C组女(26-40)·另一音色，与顾小满区分 → 温和沉静叙述"),
    ("顾北",   "SSB0273", "SSB02730007.wav", "B组男·平稳长句 → 32岁克制刑警"),
    ("医生",   "SSB1863", "SSB18630001.wav", "B组男·第二个音色 → 35岁温和医生"),
    ("队长",   "SSB1365", "SSB13650004.wav", "B组男·第三个音色·短句 → 40岁拆迁队长"),
]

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

(REFDIR / "定角表.json").write_text(
    json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")

vm = json.loads(VOICE_MAP.read_text(encoding="utf-8"))
cast = vm["engines"]["gpt-sovits"]["cast"]
n = 0
for r in rows:
    if r["who"] in cast:
        cast[r["who"]]["ref_audio"] = r["ref_audio"]
        cast[r["who"]]["prompt_text"] = r["prompt_text"]
        cast[r["who"]]["_source"] = f"AISHELL-3 {r['spk']} (Apache 2.0)"
        n += 1
VOICE_MAP.write_text(json.dumps(vm, ensure_ascii=False, indent=2), encoding="utf-8")

print(f"\n已回写 voice_map.json：{n} 个角色改用 AISHELL-3 参考音")
rest = [k for k in cast if k not in {r['who'] for r in rows}]
print("仍走 Qwen3-TTS 造音色的角色:", "、".join(rest))
