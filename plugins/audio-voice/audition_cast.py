"""用已定角的 AISHELL-3 参考音，为《<PROJECT>》各角色各合成一句剧内台词做试听。

判据（3D 漫剧音色基准）：闭眼听要像"配音演员在戏里说话"，不像"AI 念稿"。
跑法：先起 SoVITS API（9880），再 python audition_cast.py
产出：配音/试听/<角色>__<说话人>.wav
"""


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
import json
import subprocess
import sys
from pathlib import Path

PROJ = Path(_proj_mod().PROJ.as_posix())
CAST_FILE = PROJ / "配音" / "参考音" / "定角表.json"
OUTDIR = PROJ / "配音" / "试听"
API = "http://127.0.0.1:9880/tts"

# 每个角色挑一句最能体现其性格的剧内台词（真实台词，不是通用测试句）
LINES = {
    "顾小满": "爸！今年咱家挂灯不？我直播间里都说想看你包饺子呢。",
    "旁白":   "这孩子，到底什么来头？老街的年味，又要回来了吗？",
    "顾北":   "这个案子我盯了三年。老街这一片谁在背后动手脚，我心里有数。",
    "医生":   "没病啊。就是……有点缺觉？回去好好睡两天吧。",
    "队长":   "顾哥！亲哥！求您了，车挪一下，就一下，就挪一小下！",
}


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
        print("缺定角表，先跑 产线/cast_roles.py", file=sys.stderr)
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
