"""队长音色对比试听（v2）。

用途：用户反馈"队长声音有点 AI 味"。本脚本用**同一句剧内台词**横跨多种配置合成，
      供盲听对比，定位 AI 味到底来自"参考音 / 模型 / 参数"哪一环。

对照组设计：
  A_基线      = 旧配置（单句机构名参考音 + speed 1.1 + 全默认参数）← 复现问题
  B..E        = 换用多句拼接参考音（不同说话人）+ speed 1.0 + 音质参数优化
关键变量控制：同一台词、同一模型（服务端决定），只变参考音与参数。

跑法：先起服务（GPU 主实例 9880，或 CPU 实例 9881），再
      python audition_captain.py --port 9881
产出：配音/试听_队长v2/<case>.wav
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
REFV2 = PROJ / "配音" / "参考音_v2"
OUTDIR = PROJ / "配音" / "试听_队长v2"

# 队长的剧内代表台词（出自 分镜/黄金三集分镜脚本.md 2-6 场）
LINE = "顾哥！亲哥！求您了，车挪一下，就一下，就挪一小下！"

# 音质参数（此前脚本只传 speed_factor，其余全用服务端默认 —— AI 味的成因之一）
OPT = {
    "sample_steps": 48,        # v2Pro 系列扩散步数，默认 32 → 48 提升细节
    "super_sampling": True,    # 超采样，明显减少"糊"感（CPU 上更慢）
    "temperature": 1.0,
    "top_k": 15,
    "top_p": 1.0,
    "fragment_interval": 0.2,  # 句间停顿，默认 0.3 偏生硬
    "repetition_penalty": 1.35,
    "text_split_method": "cut5",
}

# case 名 → (参考音, prompt_text, speed, 是否套用 OPT)
CASES: list[tuple[str, str, str, float, bool]] = [
    ("A_基线_旧参考音_SSB1365单句",
     _proj_mod().PROJ.as_posix() + r"/配音/参考音/队长.wav",
     "中国移动临汝镇营业厅", 1.1, False),
    ("B_c1_SSB1216_口语拼接",
     str(REFV2 / "队长_c1_SSB1216.wav"), "", 1.0, True),
    ("C_c2_SSB0578_拼接",
     str(REFV2 / "队长_c2_SSB0578.wav"), "", 1.0, True),
    ("D_c3_SSB1837_拼接",
     str(REFV2 / "队长_c3_SSB1837.wav"), "", 1.0, True),
    ("E_c4_SSB1365_拼接",
     str(REFV2 / "队长_c4_SSB1365.wav"), "", 1.0, True),
    # Qwen3-TTS 造的情绪音色：种子文本就是"慌张求人"这句，天然带表演感
    #（补 AISHELL-3 朗读语料"只有念稿、没有情绪"的短板）
    ("F_种子_Qwen情绪音色",
     str(PROJ / "配音" / "种子音频" / "队长.wav"),
     "顾哥！亲哥！求您了，车挪一下，就一下，就挪一小下！", 1.0, True),
]


def synth(text: str, ref: str, prompt_text: str, speed: float, opt: bool,
          port: int, timeout: float) -> bytes:
    body: dict = {
        "text": text, "text_lang": "zh",
        "ref_audio_path": ref, "prompt_text": prompt_text, "prompt_lang": "zh",
        "speed_factor": speed, "media_type": "wav", "streaming_mode": False,
    }
    if opt:
        body.update(OPT)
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
    ap.add_argument("--port", type=int, default=9880)
    ap.add_argument("--timeout", type=float, default=1800.0, help="单条超时秒（CPU 上很慢）")
    ap.add_argument("--only", default=None, help="只跑 case 名含该串的")
    args = ap.parse_args()

    OUTDIR.mkdir(parents=True, exist_ok=True)
    print(f"队长音色对比 | 端口 {args.port} | 输出 {OUTDIR}")
    print(f"台词：{LINE}\n")

    ok = 0
    t_all = time.time()
    for name, ref, ptext, speed, opt in CASES:
        if args.only and args.only not in name:
            continue
        # 参考音自带 .txt 时自动读 prompt_text（保证与音频逐字一致）
        if not ptext:
            t = Path(ref).with_suffix(".txt")
            if t.exists():
                ptext = t.read_text(encoding="utf-8").strip()
        out = OUTDIR / f"{name}.wav"
        t0 = time.time()
        try:
            data = synth(LINE, ref, ptext, speed, opt, args.port, args.timeout)
            out.write_bytes(data)
            dt = time.time() - t0
            print(f"✓ {name:<32} {dt:7.1f}s  {len(data):,}B  → {out.name}")
            ok += 1
        except Exception as exc:  # noqa: BLE001
            print(f"✗ {name:<32} 失败：{exc}")
    print(f"\n[DONE] {ok} 条，总耗时 {time.time() - t_all:.0f}s")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
