# -*- coding: utf-8 -*-
"""装配器**内容解耦守卫** —— 防止"剧集内容"重新渗回能力仓库。

由来（SCOPE.md §6.4 B 类）：`assemble_e1.py` 原本把**内容本体**（槽位时间轴 / 台词 /
角色名 / 派生物 / 输出文件名）内嵌在代码里 —— 那让"能力仓库"退化成"某部剧的私有脚本"：
换剧、换机、给别人复用都要改代码。
现在这些一律外置到 `<项目根>/产线/_project_data/<集>_assemble.json`。

⭐ 本测试锁三条：
  ① **数据确实来自数据包**（不是内嵌常量换了件马甲）；
  ② **数据包在项目侧、且不在能力仓库内**（**结构化判定**，不靠"路径串里有没有仓库名"）；
  ③ **代码里不再出现内容字面量** —— 用 AST 只扫**字符串常量**（排除文档字符串/注释），
     这样"解释为什么这么做"的历史说明可以保留，但"内容"不能藏进代码。

⚠ 本文件**自己也不得出现内容串**（剧名/角色名/台词/镜号）。判据的"指纹"全部从
   **项目侧数据**现推（项目根目录名 + `cast.json` 的角色名 + 装配数据包里的所有字符串），
   所以换一部剧不用改这里 —— 这也正是下面 T1 旧实现的反面教材：
   它把仓库名 `产线能力` 写进了判据，仓库一改名，判据就**恒真**（fail-open，形同没有）。

用法：python _test_content_decoupled.py
退出码：0 = 通过 ｜ 1 = 失败
"""
import ast
import importlib.util
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _capability_root() -> Path:
    for p in HERE.parents:
        if (p / "proj.py").exists():
            return p
    raise SystemExit("✗ 找不到 proj.py（能力仓库根）")


sys.path.insert(0, str(_capability_root()))
import proj as _PJ   # noqa: E402  —— 路径真相源（单一来源）

SRC_PATH = HERE / "assemble_e1.py"
spec = importlib.util.spec_from_file_location("A", SRC_PATH)
A = importlib.util.module_from_spec(spec)
spec.loader.exec_module(A)

_ok = True


def ck(name, cond, extra=""):
    global _ok
    print(("  ✓ " if cond else "  ✗ ") + name + (f"   {extra}" if extra else ""))
    _ok = _ok and bool(cond)


print("═══ 装配器内容解耦守卫 ═══")

# ---- T1 数据包归属：内容必须留在**项目侧**，不在能力仓库内 ----
# ⚠ 判据用**路径归属**，不用字符串。
#    旧实现写的是 `"产线能力" not in str(A.EP_DATA)` —— 仓库改名后这个条件**恒为真**，
#    于是"数据包还在能力仓库里"也会判通过（fail-open）。仓库名会变，归属关系不会。
print("\nT1 数据包归属（结构化判定，不靠字符串里的仓库名）")
ck("数据包存在", A.EP_DATA.exists(), str(A.EP_DATA))
_dp = A.EP_DATA.resolve()
ck("数据包父目录 = 项目侧 `_project_data/`",
   _dp.parent == _PJ.PROJECT_DATA.resolve(),
   f"{_dp.parent}")
ck("数据包**不在**能力仓库内",
   _PJ.CAPABILITY_ROOT.resolve() not in _dp.parents,
   f"仓库根={_PJ.CAPABILITY_ROOT}")

_D = json.loads(A.EP_DATA.read_text(encoding="utf-8"))

# ---- T2 运行时值确实来自数据包 ----
print("\nT2 运行时值 = 数据包内容")
ck("T（槽位时间轴）= 数据包 slots",
   [list(x) for x in A.T] == _D["slots"], f"{len(A.T)} 槽")
ck("PREFER = 数据包 prefer", A.PREFER == {k: list(v) for k, v in _D.get("prefer", {}).items()})
ck("DERIVED = 数据包 derived", A.DERIVED == _D.get("derived", {}))
ck("DIALOGUE_SUBS = 数据包 subs",
   [list(x) for x in A.DIALOGUE_SUBS] == _D.get("subs", []))
ck("OUT_NAMES = 数据包 outputs", A.OUT_NAMES == _D["outputs"])
ck("LABEL / DESIGN_DUR 来自数据包",
   A.LABEL == _D.get("label", "") and A.DESIGN_DUR == _D.get("design_duration_s"))


# ---- T3 代码里不得有内容字面量（AST 扫字符串常量，排除文档字符串） ----
def _strings(o):
    """递归取出 JSON 里的**字符串值**。

    键不算（键是数据包格式，不是内容）；`_` 开头的键（`_doc` / `_slots_doc` …）也不算 ——
    那是**说明文字**，从中取指纹会得到一堆通用词汇，把正常代码判成内容泄漏（假红）。
    """
    if isinstance(o, str):
        yield o
    elif isinstance(o, dict):
        for k, v in o.items():
            if isinstance(k, str) and k.startswith("_"):
                continue
            yield from _strings(v)
    elif isinstance(o, list):
        for v in o:
            yield from _strings(v)


_CJK = re.compile(r"[\u4e00-\u9fff]")
_MEDIA_EXT = re.compile(r"\.(mp4|png|wav|jpg|mp3|ass|md|json)$", re.I)
_SHOT_ID = re.compile(r"^\d+-\d+[A-Za-z]?$")


def _content_shaped(s: str) -> bool:
    """是不是"内容形状"的串？

    只有三种算内容：**含中文** / **带媒体后缀** / **长得像镜号**。
    这一条是为了把数据包的**格式词汇**（`video` / `slots` / `out` / `prefer` …）
    排除掉 —— 那些是 schema，代码里本来就会出现（`if typ == "video"`），
    判它们是"内容字面量"只会让守卫边报边被无视（假红比不报更糟）。
    """
    return bool(_CJK.search(s) or _MEDIA_EXT.search(s) or _SHOT_ID.match(s))


def _fingerprints() -> set:
    """内容指纹 —— **全部现推自项目侧数据**，本文件里一个内容串都没有。

    ① 项目根目录名 = 剧名（换剧自动跟着变）
    ② `cast.json` 里的角色名（换角自动跟着变）
    ③ 数据包里的**内容形状字符串**：台词 / 镜号 / 素材名 / 集标签 / 标题 …
    ④ 带路径分隔符的串，再拆出末级文件名
    """
    fp = {_PJ.PROJ.name}
    for kind in ("human", "beast"):
        fp |= set(_PJ.cast_names(kind))
    fp.add(str(_D.get("label") or ""))          # 集标签（如 E1）：schema 字段，短，单独收
    src = {s for s in _strings(_D) if _content_shaped(s)}
    fp |= src
    fp |= {re.split(r"[\\/]", s)[-1] for s in src if "/" in s or "\\" in s}
    return {s for s in fp if len(s) >= 3}


FP = _fingerprints()
# 素材名"形状"（不是内容）：镜号 + 规格后缀。形状属约定，可以留在能力侧。
SHAPE_PATS = {
    "镜号素材名": re.compile(r"^\d+-\d+[A-Za-z]?.*\.(mp4|png|wav|jpg)$"),
}


def scan(path: Path) -> list:
    """AST 扫字符串常量（排除文档字符串/注释），返回 (行号, 命中串) 列表。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            ds = ast.get_docstring(node, clean=False)
            if ds is not None:
                docstrings.add(ds)
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            v = node.value
            if v in docstrings:
                continue
            for s in FP:
                if s in v:
                    found.append((node.lineno, s, v[:60]))
                    break
            else:
                for pat in SHAPE_PATS.values():
                    if pat.search(v):
                        found.append((node.lineno, "镜号素材名(形状)", v[:60]))
                        break
    return found


print("\nT3 代码内无内容字面量（AST 扫字符串常量；注释/文档字符串不算）")
print(f"     指纹来源：项目根名 1 + 角色名 {len(_PJ.cast_names('human')) + len(_PJ.cast_names('beast'))}"
      f" + 数据包字符串（合计 {len(FP)} 条）")
for tag, p in (("装配器 assemble_e1.py", SRC_PATH),
               ("本守卫自身 _test_content_decoupled.py", Path(__file__).resolve())):
    hits = scan(p)
    ck(f"{tag}：无内容字面量", hits == [], hits)

# 反向自检：**指纹必须真的是"内容"且扫描器真的会报**，否则上面的「✓」毫无意义。
# ⚠ 不要写成"拿剧名当探针"—— 那等于把剧名又搬回本文件（守卫自己先违规）。
#   改成两步实证：① 指纹非空（指纹是从项目数据现推的，空集 = 判据恒真）
#                ② 真造一个含指纹的假源码，确认扫描器**会**命中。
ck("指纹非空（空集 = T3 恒真）", len(FP) >= 3, f"{len(FP)} 条")
import tempfile as _tf  # noqa: E402

_sample = sorted(FP, key=len, reverse=True)[0]
_tmpdir = Path(_tf.mkdtemp(prefix="decoupled_probe_"))
_synth = _tmpdir / "synthetic.py"
_synth.write_text(f'X = "{_sample}"\n', encoding="utf-8")
ck("反向自检：扫描器对含指纹的源码**会报**（证明 T3 非恒真）",
   scan(_synth) != [], scan(_synth))

# ---- T4 命名约定常量仍在能力侧（这是"规则"，不是"内容"） ----
print("\nT4 命名约定属能力侧（应保留）")
ck("SPEC_SUFFIX 存在且为 `_红果规格`", A.SPEC_SUFFIX == "_红果规格", A.SPEC_SUFFIX)
ck("sr_variant 是纯函数（生成/核验共用同一命名源）", callable(A.sr_variant))

print("\n" + ("全部通过 ✅" if _ok else "有失败 ❌"))
sys.exit(0 if _ok else 1)
