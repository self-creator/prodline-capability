"""**A/B 音色对比试听**（通用能力）。

用途：定位"AI 味到底来自哪一环"—— 用**同一句台词**横跨多种配置合成，供盲听对比。

对照组设计（典型用法）：
  A_基线 = 旧配置（复现问题）
  B..E   = 换参考音 + 音质参数优化
  F      = 情绪种子音色
关键变量控制：同一台词、同一模型（服务端决定），只变参考音与参数。

跑法：先起服务（GPU 主实例 9880，或 CPU 实例 9881），再
      python audition_captain.py --port 9881
产出：`<out_captain>/<case>.wav`

⭐ 台词与对照组（含角色名/参考音文件名）是**内容本体**，外置到
   `产线/_project_data/voice_data.json`（SCOPE.md §6.4）。参考音路径在数据包里是
   **项目相对**，换机不用改。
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
OUTDIR = PROJ / _D["paths"]["out_captain"]

# 固定台词（控制变量；出自 分镜/黄金三集分镜脚本.md）
LINE = _D["captain"]["line"]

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

# case 名 → (参考音(绝对), prompt_text, speed, 是否套用 OPT)
CASES: list[tuple[str, str, str, float, bool]] = [
    (name, str(PROJ / ref), ptext, float(speed), bool(opt))
    for name, ref, ptext, speed, opt in _D["captain"]["cases"]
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
    print(f"A/B 音色对比 | 端口 {args.port} | 输出 {OUTDIR}")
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
