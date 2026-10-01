# -*- coding: utf-8 -*-
"""配音插件**内容解耦 + 顺序守卫**回归测试。

覆盖两件事：

① 内容外置（SCOPE.md §6.4 B 类）
   角色↔说话人、试听台词、A/B 用例原本硬编码在 `cast_roles.py` / `audition_*.py` 里
   —— 那是「某部剧的私有数据」，让能力仓库退化成私有脚本。
   现在一律外置到 `<项目根>/产线/_project_data/voice_data.json`；数据包必须落在**项目侧**。

② **顺序守卫**（fail-closed）
   `voice-cast`（定角）必须早于 `voice-seed`（情绪种子）。反着跑会把已定案的
   情绪种子参考音覆盖回 AISHELL —— 静默回退一个拍过板的决策。
   本测试**实跑** `cast_roles.py`，断言：① 被拦下（rc≠0）② `voice_map.json` 字节未变。

⚠ 本文件**自己也不得出现内容串**（剧名/角色名/台词）。判据的"指纹"全部从
   **项目侧数据**现推（项目根目录名 + `cast.json` 角色名 + `voice_data.json` 的字符串 +
   AISHELL 说话人号**形状**），换剧不用改这里。
   反面教材见 T1 旧实现：它把**仓库名**写进了判据，仓库一改名判据就**恒真**
   （fail-open，形同没有）。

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


def _capability_root() -> Path:
    for p in HERE.parents:
        if (p / "proj.py").exists():
            return p
    raise SystemExit("✗ 找不到 proj.py（能力仓库根）")


sys.path.insert(0, str(_capability_root()))
import proj as _PJ   # noqa: E402  —— 路径真相源（单一来源）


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
# ⚠ 判据用**路径归属**，不用字符串。旧实现写的是 「旧仓库名 not in 数据路径」 ——
#    仓库一改名这个条件恒为真，"数据包还在能力仓库里"也会判通过。
print("\nT1 数据包归属（结构化判定，不靠字符串里的仓库名）")
ac = load("audition_cast")          # 只 import 常量，无副作用（main 有 __main__ 守卫）
DATA = ac.DATA.resolve()
ck("数据包存在", DATA.exists(), str(DATA))
ck("数据包父目录 = 项目侧 `_project_data/`",
   DATA.parent == _PJ.PROJECT_DATA.resolve(), str(DATA.parent))
ck("数据包**不在**能力仓库内",
   _PJ.CAPABILITY_ROOT.resolve() not in DATA.parents, f"仓库根={_PJ.CAPABILITY_ROOT}")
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
print("\nT3 语速真源（消除重复数据）：逐角色与 voice_map 对齐")
speed = ac2.load_speed()
vm = json.loads((Path(ac2.PROJ) / _D["paths"]["voice_map"]).read_text(encoding="utf-8"))
vm_cast = vm["engines"]["gpt-sovits"]["cast"]
_common = sorted(set(speed) & set(vm_cast))
_diff = [c for c in _common if float(speed[c]) != float(vm_cast[c]["speed"])]
ck("load_speed() 覆盖 voice_map 全部角色", set(speed) == set(vm_cast), f"{len(speed)} 角色")
# ⭐ 逐角色比"值是否相等"，而不是拿某个角色的**具体数值**当基准 ——
#    写死数值 = 把内容（角色名 + 拍过板的参数）搬进了守卫。
ck("逐角色取值与 voice_map 完全一致（证明不是旧快照）", _common and not _diff, _diff)

# ---------------- T4 代码内无内容字面量 ----------------
print("\nT4 代码内无内容字面量（AST 扫字符串常量，排除文档字符串）")
_CJK = re.compile(r"[\u4e00-\u9fff]")
# AISHELL-3 说话人号是**语料格式**（任何用该语料的人都长这样），属形状不属内容
_SPK_ID = re.compile(r"SS[ABC]\d{4}")
# ⚠ 只从**内容字段**取指纹。`paths`（路径配置）与 `_*_doc`（说明文字）是数据包**格式**，
#   从中取指纹会得到 `参考音` / `种子音频` / `定角表` / `voice_map.json` 这类**通用词汇**，
#   它们在正常代码/日志里到处都是 → 一堆假红（假红比不报更糟：会被直接无视）。
CONTENT_KEYS = ("audition_lines", "captain", "aishell_cast")


def _values(o):
    if isinstance(o, str):
        yield o
    elif isinstance(o, dict):
        for v in o.values():
            yield from _values(v)
    elif isinstance(o, list):
        for v in o:
            yield from _values(v)


def _fingerprints() -> set:
    """内容指纹 —— 全部现推自项目侧数据，本文件里一个内容串都没有。"""
    fp = {_PJ.PROJ.name}
    for kind in ("human", "beast"):
        fp |= set(_PJ.cast_names(kind))
    for k in CONTENT_KEYS:
        fp |= {s for s in _values(_D.get(k)) if _CJK.search(s) or _SPK_ID.search(s)}
    return {s for s in fp if len(s) >= 3}


FP = _fingerprints()


def _scan(path: Path):
    consts, docs = strings_of(path)
    hits = []
    for ln, v in consts:
        if v in docs:
            continue
        for s in FP:
            if s in v:
                hits.append((ln, v[:50]))
                break
        else:
            if _SPK_ID.search(v):
                hits.append((ln, "说话人号(形状)", v[:50]))
    return hits


print(f"     指纹来源：项目根名 1 + 角色名 "
      f"{len(_PJ.cast_names('human')) + len(_PJ.cast_names('beast'))} + 数据包字符串"
      f"（合计 {len(FP)} 条）")
for f in ["cast_roles.py", "audition_cast.py", "audition_cast_v2.py", "audition_captain.py",
          Path(__file__).name]:
    ck(f"{f} 无内容字面量", not _scan(HERE / f), _scan(HERE / f))

# 反向自检：**指纹必须真的是"内容"且扫描器真的会报**，否则上面的「✓」毫无意义。
# ⚠ 不要写成"拿剧名当探针"—— 那等于把剧名又搬回本文件（守卫自己先违规）。
ck("指纹非空（空集 = T4 恒真）", len(FP) >= 3, f"{len(FP)} 条")
import tempfile as _tf  # noqa: E402

_sample = sorted(FP, key=len, reverse=True)[0]
_tmp = Path(_tf.mkdtemp(prefix="vox_probe_")) / "synthetic.py"
_tmp.write_text(f'X = "{_sample}"\n', encoding="utf-8")
ck("反向自检：扫描器对含指纹的源码**会报**（证明 T4 非恒真）",
   _scan(_tmp) != [], _scan(_tmp))

# ---------------- T5 顺序守卫（实跑，核心用例） ----------------
print("\nT5 顺序守卫：`voice-cast` 不得静默覆盖已定案的情绪种子")
proj = Path(ac.PROJ)
voice_map = proj / _D["paths"]["voice_map"]
refdir = proj / _D["paths"]["ref_audio_dir"]
seed_dir = proj / _D["paths"]["seed_dir"]


def _is_seed(entry: dict) -> bool:
    return str(entry.get("ref_audio", "")).replace("\\", "/").startswith(
        str(seed_dir).replace("\\", "/"))


# 守卫只会点名"**本命令真会覆盖**的角色" = 定角表角色 ∩ 当前已是种子。
# 反向也要验：**不在定角表里**的种子角色**一个都不能被点名**（否则是误报，同样不可用）。
aishell_roles = [r[0] for r in _D["aishell_cast"]]
expect_named = [w for w in aishell_roles if _is_seed(vm_cast.get(w, {}))]
expect_quiet = [c for c, v in vm_cast.items() if _is_seed(v) and c not in set(aishell_roles)]
ck("前置：定角表角色中确有已用情绪种子者（用例成立）", len(expect_named) > 0,
   f"{len(expect_named)} 个")
ck("前置：存在'不在定角表里的种子角色'（反向断言成立）", len(expect_quiet) > 0,
   f"{len(expect_quiet)} 个")

vm_before = md5(voice_map)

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
    ck("点名**真会被覆盖**的角色",
       all(w in out for w in expect_named), f"{len(expect_named)} 个")
    ck("**不多报**不在定角表里的种子角色",
       not any(w in out for w in expect_quiet), f"不该出现：{len(expect_quiet)} 个")
    ck("提示这是覆盖情绪种子的回退", "情绪种子" in out)
    ck("给出 `--force` 出口与后续动作", "--force" in out and "voice-seed" in out)
    ck("**voice_map.json 字节未变**（守卫真的挡住了写）", md5(voice_map) == vm_before)
finally:
    for p in touched:
        b = backup / p.name
        if b.exists():
            shutil.copy2(b, p)
    try:
        shutil.rmtree(backup, ignore_errors=True)
    except BaseException:
        # ⚠ 运行环境的删除钩子抛 `SystemExit`（`ignore_errors` 只接 OSError）——
        #   清理失败不许把判据带走。详见 tools/preflight.py 的 `_scratch`。
        pass
    print(f"   · 已还原 {len(touched)} 个被重写的参考音/定角表文件")

print("\n" + ("全部通过 ✅" if _ok else "有失败 ❌"))
sys.exit(0 if _ok else 1)
