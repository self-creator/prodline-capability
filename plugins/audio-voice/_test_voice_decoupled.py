# -*- coding: utf-8 -*-
"""配音插件**内容解耦 + 顺序守卫**回归测试。

覆盖两件事：

① 内容外置（SCOPE.md §6.4 B 类）
   角色↔说话人、试听台词、A/B 用例原本硬编码在 `cast_roles.py` / `audition_*.py` 里
   —— 那是「某部剧的私有数据」，让能力仓库退化成私有脚本。
   现在一律外置到 `产线/_project_data/voice_data.json`；数据包必须落在**项目侧**。

② **顺序守卫**（本次新增，fail-closed）
   `voice-cast`（定角）必须早于 `voice-seed`（情绪种子）。反着跑会把已定案的
   情绪种子参考音覆盖回 AISHELL —— 静默回退一个拍过板的决策。
   本测试**实跑** `cast_roles.py`，断言：① 被拦下（rc≠0）② `voice_map.json` 字节未变。

用法：python _test_voice_decoupled.py
退出码：0 = 通过 ｜ 1 = 失败
"""
import ast
import hashlib
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
_ok = True


def ck(name, cond, extra=""):
    global _ok
    print(("  ✓ " if cond else "  ✗ ") + name + (f"   {extra}" if extra else ""))
    _ok = _ok and bool(cond)


def md5(p: Path) -> str:
    return hashlib.md5(p.read_bytes()).hexdigest()


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def strings_of(path: Path):
    """AST 遍历，返回 (字符串常量, 文档字符串集合)。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docs = set()
    for n in ast.walk(tree):
        if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            ds = ast.get_docstring(n, clean=False)
            if ds is not None:
                docs.add(ds)
    consts = [(n.lineno, n.value) for n in ast.walk(tree)
              if isinstance(n, ast.Constant) and isinstance(n.value, str)]
    return consts, docs


print("═══ 配音插件内容解耦 + 顺序守卫 ═══")

# ---------------- T1 数据包归属 ----------------
print("\nT1 数据包归属")
ac = load("audition_cast")          # 只 import 常量，无副作用（main 有 __main__ 守卫）
DATA = ac.DATA
ck("数据包存在", DATA.exists(), str(DATA))
ck("在项目侧 `产线/_project_data/`（不在 `产线能力/` 内）",
   "_project_data" in str(DATA).replace("\\", "/") and "产线能力" not in str(DATA), str(DATA))
_D = json.loads(DATA.read_text(encoding="utf-8"))

# ---------------- T2 运行时值 = 数据包 ----------------
print("\nT2 运行时值 = 数据包内容")
ck("audition_cast.LINES = 数据包台词（★ 已剥）",
   ac.LINES == {k: v.lstrip("★") for k, v in _D["audition_lines"].items()},
   f"{len(ac.LINES)} 条")
ck("audition_cast 与 cast_roles 共用同一 `cast_table` 路径键",
   ac.CAST_FILE == Path(ac.PROJ) / _D["paths"]["cast_table"], str(ac.CAST_FILE))

ac2 = load("audition_cast_v2")
ck("audition_cast_v2.LINES = 数据包台词（保留 ★ 语义）",
   ac2.LINES == dict(_D["audition_lines"]), f"{len(ac2.LINES)} 条")
ck("audition_cast_v2 输出目录 = 数据包 out_seed",
   ac2.OUTDIR == Path(ac2.PROJ) / _D["paths"]["out_seed"])

cp = load("audition_captain")
ck("audition_captain.LINE = 数据包 captain.line", cp.LINE == _D["captain"]["line"])
ck("audition_captain.CASES 条数 = 数据包", len(cp.CASES) == len(_D["captain"]["cases"]),
   f"{len(cp.CASES)}")
ck("CASES 参考音已解析为**项目内绝对路径**（数据包里是相对路径）",
   all(Path(c[1]).is_absolute() and str(c[1]).startswith(str(cp.PROJ)) for c in cp.CASES))

# ---------------- T3 语速真源 = voice_map（不另存第二份） ----------------
print("\nT3 语速真源（消除重复数据）")
speed = ac2.load_speed()
vm = json.loads((Path(ac2.PROJ) / _D["paths"]["voice_map"]).read_text(encoding="utf-8"))
vm_cast = vm["engines"]["gpt-sovits"]["cast"]
ck("load_speed() 覆盖 voice_map 全部角色", set(speed) == set(vm_cast), f"{len(speed)} 角色")
ck("取值与 voice_map 一致（年糕 0.88，非旧快照的 0.92）",
   speed.get("年糕") == float(vm_cast["年糕"]["speed"]) == 0.88,
   f"年糕={speed.get('年糕')}")

# ---------------- T4 代码内无内容字面量 ----------------
print("\nT4 代码内无内容字面量（AST 扫字符串常量，排除文档字符串）")
PATS = {
    "剧名": re.compile(r"<剧名>|<剧名>"),
    "角色名": re.compile(r"顾长守|年糕|团子|钱总|大爷|顾小满|顾北|医生|队长|旁白|路人"),
    "AISHELL说话人": re.compile(r"SS[ABC]\d{4}"),
    "台词原文": re.compile(r"大过年的|再吃一碗|吃完就走|别冻着|搬空|挂灯不"),
}
for f in ["cast_roles.py", "audition_cast.py", "audition_cast_v2.py", "audition_captain.py"]:
    consts, docs = strings_of(HERE / f)
    hits = [(ln, tag, v[:50]) for ln, v in consts if v not in docs
            for tag, p in PATS.items() if p.search(v)]
    ck(f"{f} 无内容字面量", not hits, hits)

# ---------------- T5 顺序守卫（实跑，核心用例） ----------------
print("\nT5 顺序守卫：`voice-cast` 不得静默覆盖已定案的情绪种子")
proj = Path(ac.PROJ)
voice_map = proj / _D["paths"]["voice_map"]
refdir = proj / _D["paths"]["ref_audio_dir"]
seed_dir = proj / _D["paths"]["seed_dir"]

vm_before = md5(voice_map)

# 守卫只会点名"**本命令真会覆盖**的角色" = 定角表角色 ∩ 当前已是种子。
# （voice_map 里 年糕/团子/顾长守 等本来就不在定角表里，本命令不会碰它们 ——
#   所以不能拿 voice_map 全量去比，那是把断言写错，不是守卫漏报。）
aishell_roles = [r[0] for r in _D["aishell_cast"]]
expect_named = [w for w in aishell_roles
                if str(vm_cast.get(w, {}).get("ref_audio", "")).replace("\\", "/")
                .startswith(str(seed_dir).replace("\\", "/"))]
ck("前置：定角表角色中确有已用情绪种子者（用例成立）", len(expect_named) > 0,
   f"{len(expect_named)} 个：{'、'.join(expect_named)}")

# cast_roles.py 会在守卫**之前**重写参考音 wav 与定角表 → 备份后还原，避免测试污染生产资产
touched = list(refdir.glob("*.wav")) + [proj / _D["paths"]["cast_table"]]
backup = Path(tempfile.mkdtemp(prefix="vox_bak_"))
for p in touched:
    if p.exists():
        shutil.copy2(p, backup / p.name)
try:
    r = subprocess.run([sys.executable, str(HERE / "cast_roles.py")],
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=600, cwd=str(HERE))
    out = (r.stdout or "") + (r.stderr or "")
    ck("被拦下（rc≠0）", r.returncode != 0, f"rc={r.returncode}")
    ck("报明『拒收』", "拒收" in out)
    ck("点名**真会被覆盖**的角色（且不多报 voice_map 里其它种子角色）",
       all(w in out for w in expect_named)
       and not any(w in out for w in ("年糕", "团子", "顾长守")),
       f"应点名：{'、'.join(expect_named)}")
    ck("提示这是覆盖情绪种子的回退", "情绪种子" in out)
    ck("给出 `--force` 出口与后续动作", "--force" in out and "voice-seed" in out)
    ck("**voice_map.json 字节未变**（守卫真的挡住了写）", md5(voice_map) == vm_before)
finally:
    for p in touched:
        b = backup / p.name
        if b.exists():
            shutil.copy2(b, p)
    shutil.rmtree(backup, ignore_errors=True)
    print(f"   · 已还原 {len(touched)} 个被重写的参考音/定角表文件")

print("\n" + ("全部通过 ✅" if _ok else "有失败 ❌"))
sys.exit(0 if _ok else 1)
