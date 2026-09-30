"""全角色**情绪种子**试听（通用能力）。

背景：AISHELL 是新闻朗读语料，天生「只有念稿、没有情绪」；Qwen3-TTS VoiceDesign
按角色情绪写描述造出来的「情绪种子音频」自带表演感 → 更适合作 GPT-SoVITS 参考音。

本脚本对**全部角色**跑一遍，一次性听全剧音色基准：
  参考音 = `<seed_dir>/<角色>.wav`（已修剪到安全区）
  prompt_text = `音色设计.json` 的 seed_text（与种子音频逐字一致）
  合成台词 = 数据包里的试听台词（`★` = 剧内真实台词，用于验证"音色能否泛化到新文本"）
  参数 = 去 AI 味推荐值（sample_steps 48 / super_sampling / fragment_interval 0.2）
  语速 = **直读 `voice_map.json` 真源**（不在此另存一份，见下 load_speed 说明）

跑法：python audition_cast_v2.py --port 9881        （CPU 实例，约 30s/句）
产出：`<out_seed>/<角色>.wav` + `<角色>.txt`（台词）

⭐ 内容（台词 / 路径）外置到 `产线/_project_data/voice_data.json`（SCOPE.md §6.4）。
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
import os
import time
import urllib.request
from pathlib import Path

PROJ = Path(_proj_mod().PROJ.as_posix())

# ============================ 内容包（项目侧） ============================
DATA = Path(os.environ.get(
    "PRODLINE_VOICE_DATA", str(PROJ / "产线" / "_project_data" / "voice_data.json")))
if not DATA.exists():
    raise SystemExit(f"缺配音内容包：{DATA}\n  用 PRODLINE_VOICE_DATA=<json> 指定。")
_D = json.loads(DATA.read_text(encoding="utf-8"))
_P = _D["paths"]
SEED = PROJ / _P["seed_dir"]
DESIGN = PROJ / _P["design_file"]
VM = PROJ / _P["voice_map"]
OUTDIR = PROJ / _P["out_seed"]

# 去 AI 味参数（与 make_narration.py 的默认值一致）—— 属**参数口径**，随能力走
OPT = {
    "sample_steps": 48,
    "super_sampling": True,
    "temperature": 1.0,
    "top_k": 15,
    "top_p": 1.0,
    "fragment_interval": 0.2,
    "repetition_penalty": 1.35,
    "text_split_method": "cut5",
}

# 角色 → 合成台词。★ 标记 = 剧内真实台词（与种子文本不同，用于验证泛化）
LINES: dict[str, str] = dict(_D["audition_lines"])


def load_speed() -> dict:
    """语速**真源 = `voice_map.json`**，试听也走真源。

    ⚠ 本脚本原先自带一份 `SPEED` 快照（注释写"与 voice_map 对齐"），但**已经漂移了**：
      小兽主角 0.92 vs voice_map 0.88、主角 0.9 vs … —— 两份数据必然漂移，
      故改为**直读真源**，从此不存在第二份。
    """
    try:
        cast = json.loads(VM.read_text(encoding="utf-8"))["engines"]["gpt-sovits"]["cast"]
        return {k: float(v.get("speed", 1.0)) for k, v in cast.items()}
    except Exception as exc:  # noqa: BLE001
        print(f"[warn] 读不到 voice_map 语速（{exc}）→ 全部按 1.0")
        return {}


def synth(text: str, ref: Path, prompt_text: str, speed: float,
          port: int, timeout: float) -> bytes:
    body = {
        "text": text, "text_lang": "zh",
        "ref_audio_path": str(ref).replace("\\", "/"),
        "prompt_text": prompt_text, "prompt_lang": "zh",
        "speed_factor": speed, "media_type": "wav", "streaming_mode": False,
        **OPT,
    }
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/tts",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with op.open(req, timeout=timeout) as resp:
        return resp.read()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=9881)
    ap.add_argument("--timeout", type=float, default=1800.0)
    ap.add_argument("--only", default=None)
    args = ap.parse_args()

    design = {c["who"]: c for c in json.loads(DESIGN.read_text(encoding="utf-8"))["cast"]}
    speed_map = load_speed()
    OUTDIR.mkdir(parents=True, exist_ok=True)
    print(f"全角色情绪种子试听 | 端口 {args.port} | 输出 {OUTDIR}\n")

    ok = 0
    t_all = time.time()
    for who, raw in LINES.items():
        if args.only and args.only not in who:
            continue
        text = raw.lstrip("★")
        is_e1 = raw.startswith("★")
        ref = SEED / f"{who}.wav"
        if not ref.exists():
            print(f"✗ {who:<6} 缺种子音频 {ref.name}")
            continue
        ptext = design[who]["seed_text"]          # 与种子音频逐字一致
        out = OUTDIR / f"{who}.wav"
        t0 = time.time()
        try:
            data = synth(text, ref, ptext, speed_map.get(who, 1.0), args.port, args.timeout)
            out.write_bytes(data)
            (OUTDIR / f"{who}.txt").write_text(text, encoding="utf-8")
            dt = time.time() - t0
            mark = "E1台词" if is_e1 else "种子文本"
            print(f"✓ {who:<6} {dt:6.1f}s  {mark}  台词：{text[:26]}")
            ok += 1
        except Exception as exc:  # noqa: BLE001
            print(f"✗ {who:<6} 失败：{str(exc)[:140]}")
    print(f"\n[DONE] {ok} 条，总耗时 {time.time() - t_all:.0f}s")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
