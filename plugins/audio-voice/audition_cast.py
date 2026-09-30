"""用已定角的 AISHELL-3 参考音，为各角色各合成一句剧内台词做试听（**通用能力**）。

判据（3D 漫剧音色基准）：闭眼听要像"配音演员在戏里说话"，不像"AI 念稿"。
跑法：先起 SoVITS API（9880），再 python audition_cast.py
产出：`<out_cast>/<角色>__<说话人>.wav`

⭐ 内容（角色 ↔ 试听台词、定角表/输出目录）外置到
   `产线/_project_data/voice_data.json`（见 SCOPE.md §6.4）。本文件与
   `audition_cast_v2.py` **共用同一份台词表**，避免两处漂移。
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

PROJ = Path(_proj_mod().PROJ.as_posix())

# ============================ 内容包（项目侧） ============================
DATA = Path(os.environ.get(
    "PRODLINE_VOICE_DATA", str(PROJ / "产线" / "_project_data" / "voice_data.json")))
if not DATA.exists():
    raise SystemExit(f"缺配音内容包：{DATA}\n  用 PRODLINE_VOICE_DATA=<json> 指定。")
_D = json.loads(DATA.read_text(encoding="utf-8"))
_P = _D["paths"]
CAST_FILE = PROJ / _P["cast_table"]      # 与 cast_roles.py 输出**同一个键**（产出/消费同名）
OUTDIR = PROJ / _P["out_cast"]
API = "http://127.0.0.1:9880/tts"

# 每个角色挑一句最能体现其性格的剧内台词（真实台词，不是通用测试句）。
# `★` 前缀 = E1 剧内真实台词；本脚本按定角表逐行取用，未给台词的角色自动跳过。
LINES = {k: v.lstrip("★") for k, v in _D["audition_lines"].items()}


def health() -> bool:
    import urllib.request
    try:
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        op.open("http://127.0.0.1:9880/docs", timeout=5)
        return True
    except Exception as e:
        print("SoVITS API 不可用：", e, file=sys.stderr)
        return False


def main() -> int:
    if not CAST_FILE.exists():
        print(f"缺定角表 {CAST_FILE}\n  先跑定角：`capability.py run voice-cast`", file=sys.stderr)
        return 2
    rows = json.loads(CAST_FILE.read_text(encoding="utf-8"))
    OUTDIR.mkdir(parents=True, exist_ok=True)

    if not health():
        return 1

    ok = 0
    for r in rows:
        who = r["who"]
        line = LINES.get(who)
        if not line:
            print(f"跳过 {who}（没给测试台词）")
            continue
        out = OUTDIR / f"{who}__{r['spk']}.wav"
        cmd = [
            "curl", "-s", "--noproxy", "*", "-X", "POST", API,
            "-H", "Content-Type: application/json",
            "-d", json.dumps({
                "text": line, "text_lang": "zh",
                "ref_audio_path": r["ref_audio"],
                "prompt_text": r["prompt_text"], "prompt_lang": "zh",
            }, ensure_ascii=False),
            "-o", str(out),
        ]
        p = subprocess.run(cmd, capture_output=True, text=True)
        size = out.stat().st_size if out.exists() else 0
        if size > 1000:
            print(f"✓ {who:<4} ← {r['spk']}  {size:,}B  「{line[:20]}…」")
            ok += 1
        else:
            print(f"✗ {who:<4} ← {r['spk']}  rc={p.returncode} {p.stderr[:120]}")
    print(f"\n试听完成 {ok}/{len(rows)}，目录：{OUTDIR}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
