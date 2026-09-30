"""拉取配音链所需的开源模型（ModelScope 直链，国内速度快）。

链路设计（全链路许可干净，可商用）：
  文字描述 ──[Qwen3-TTS VoiceDesign]──> 种子参考音频 ──[GPT-SoVITS 零样本克隆]──> 成片配音
            Apache 2.0                        (干净可商用)         MIT

为什么这样搭：
  · 中文儿童语音数据集（ChildMandarin 等）多为 CC BY-NC-SA「非商用」，红果上线用不了；
  · 开源 TTS 自带的童声素材也大多来自动画/主播，版权链不干净；
  · Qwen3-TTS 的 VoiceDesign 分支能**按文字描述凭空生成音色**，产出物许可干净且可控，
    正好解决「参考音频从哪来」这个卡点。

用法：用 GPT-SoVITS 的 runtime python 跑（它已带 modelscope）：
  D:\\soft\\GPT-SoVITS-v2pro-20250604\\runtime\\python.exe fetch_tts_models.py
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

import sys
from pathlib import Path

ROOT = Path(str(_proj_mod().SOFT) + r"\Qwen3-TTS-models")

# (ModelScope 模型 id, 本地目录名, 用途)
TARGETS: list[tuple[str, str, str]] = [
    ("Qwen/Qwen3-TTS-Tokenizer-12Hz", "Qwen3-TTS-Tokenizer-12Hz",
     "声码器/编解码器 —— 其它两个模型都依赖它，必需"),
    ("Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign", "Qwen3-TTS-12Hz-1.7B-VoiceDesign",
     "文字造音色：按描述生成音色 → 产出种子参考音频（本链路的关键件）"),
    ("Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice", "Qwen3-TTS-12Hz-1.7B-CustomVoice",
     "9 种预置音色（含不同性别/年龄/方言）：可作快速备选或对照试听"),
]


def main() -> int:
    try:
        from modelscope import snapshot_download
    except ImportError:
        print("[ERR] 当前 python 没有 modelscope。用 GPT-SoVITS 的 runtime python 跑本脚本。",
              file=sys.stderr)
        return 2

    ROOT.mkdir(parents=True, exist_ok=True)
    print(f"目标目录: {ROOT}\n", flush=True)

    ok = 0
    for mid, name, why in TARGETS:
        dst = ROOT / name
        print(f"── {name}\n   用途: {why}\n   来源: {mid}", flush=True)
        if (dst / ".msc_done").exists():
            print("   ↷ 已完成，跳过\n", flush=True)
            ok += 1
            continue
        try:
            snapshot_download(mid, local_dir=str(dst))
            (dst / ".msc_done").write_text("ok", encoding="utf-8")
            print("   ✓ 完成\n", flush=True)
            ok += 1
        except Exception as exc:  # noqa: BLE001
            print(f"   ✗ 失败: {exc}\n", flush=True)

    print(f"结束：成功 {ok}/{len(TARGETS)}")
    return 0 if ok == len(TARGETS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
