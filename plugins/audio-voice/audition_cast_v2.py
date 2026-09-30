"""全角色情绪种子试听（v1）。

背景：用户听完队长 A–F 对比，认可 F —— 即 **用 Qwen3-TTS VoiceDesign 造的『情绪种子音频』
作为 GPT-SoVITS 参考音**。为什么它比 AISHELL-3 真人参考音好：AISHELL 是新闻朗读语料，
天生「只有念稿、没有情绪」；Qwen 种子是按角色情绪写描述造出来的，本身就带表演感。

本脚本把这条路推到**全部 10 个角色**，一次性听全剧音色基准：
  参考音 = 配音/种子音频/<角色>.wav（已修剪到 3–9.5s 安全区）
  prompt_text = 音色设计.json 的 seed_text（与种子音频逐字一致）
  合成台词 = 优先用 E1 剧内真实台词（验证"音色能否泛化到新文本"），无则用 seed_text
  参数 = 去 AI 味推荐值（sample_steps 48 / super_sampling / fragment_interval 0.2）

跑法：python audition_cast_v2.py --port 9881        （CPU 实例，约 30s/句）
产出：配音/试听_情绪种子/<角色>.wav  +  <角色>.txt（台词）
"""
from __future__ import annotations


# --- 路径真相源（由 tools/decouple_paths.py 注入；单一真相源 = 产线能力/proj.py）---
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
    raise RuntimeError("找不到 产线能力/proj.py（路径真相源缺失）")
# --- 注入结束 ---

import argparse
import json
import time
import urllib.request
from pathlib import Path

PROJ = Path(_proj_mod().PROJ.as_posix())
SEED = PROJ / "配音" / "种子音频"
DESIGN = PROJ / "配音" / "音色设计.json"
OUTDIR = PROJ / "配音" / "试听_情绪种子"

# 去 AI 味参数（与 make_narration.py 的默认值一致）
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

# 角色 → 合成台词。★ 标记 = E1 剧内真实台词（与种子文本不同，用于验证泛化）
LINES: dict[str, str] = {
    "大爷":   "★大过年的，谁家孩子扔这儿了？",
    "顾长守": "★……进来，别冻着。",
    "年糕":   "★爷爷，今天吃饺子吗？",
    "钱总":   "★月底前，搬空。",
    "团子":   "灯……灯、灯……奶奶说过，过年要、要点灯的。",
    "医生":   "没病啊。就是……有点缺觉？回去好好睡两天吧。",
    "旁白":   "这孩子，到底什么来头？老街的年味，又要回来了吗？",
    "队长":   "顾哥！亲哥！求您了，车挪一下，就一下，就挪一小下！",
    "顾小满": "爸！今年咱家挂灯不？我直播间里都说想看你包饺子呢。",
    "顾北":   "这个案子我盯了三年。老街这一片谁在背后动手脚，我心里有数。",
}

# 语速（与 voice_map 对齐；仅试听用，正式以 voice_map 为准）
SPEED: dict[str, float] = {
    "年糕": 0.92, "团子": 0.88, "顾长守": 0.9, "大爷": 0.95,
    "钱总": 0.92, "队长": 1.0, "医生": 1.0, "旁白": 0.96, "顾小满": 1.04, "顾北": 0.96,
}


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
            data = synth(text, ref, ptext, SPEED.get(who, 1.0), args.port, args.timeout)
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
