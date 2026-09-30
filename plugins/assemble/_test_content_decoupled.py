# -*- coding: utf-8 -*-
"""装配器**内容解耦守卫** —— 防止"剧集内容"重新渗回能力仓库。

由来（SCOPE.md §6.4 B 类）：`assemble_e1.py` 原本把**内容本体**（槽位时间轴 / 台词 /
角色名 / 派生物 / 输出文件名）内嵌在代码里 —— 那让"能力仓库"退化成"某部剧的私有脚本"：
换剧、换机、给别人复用都要改代码。
现在这些一律外置到 `产线/_project_data/<集>_assemble.json`。

⭐ 本测试锁两条：
  ① **数据确实来自数据包**（不是内嵌常量换了件马甲）；
  ② **代码里不再出现内容字面量** —— 用 AST 只扫**字符串常量**（排除文档字符串/注释），
     这样"解释为什么这么做"的历史说明可以保留，但"内容"不能藏进代码。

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

# ---- T1 数据包位置：内容必须留在**项目侧**，不在能力仓库内 ----
print("\nT1 数据包归属")
ck("数据包存在", A.EP_DATA.exists(), str(A.EP_DATA))
ck("数据包在项目侧 `产线/_project_data/`（不在 `产线能力/` 内）",
   "_project_data" in str(A.EP_DATA).replace("\\", "/") and "产线能力" not in str(A.EP_DATA),
   str(A.EP_DATA))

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
print("\nT3 代码内无内容字面量（AST 扫字符串常量）")
tree = ast.parse(SRC_PATH.read_text(encoding="utf-8"))
docstrings = set()
for node in ast.walk(tree):
    if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        ds = ast.get_docstring(node, clean=False)
        if ds is not None:
            docstrings.add(ds)

CONTENT_PATS = {
    "剧名": re.compile(r"<剧名>|<剧名>"),
    "角色名": re.compile(r"顾长守|年糕|钱总"),
    "台词原文": re.compile(r"大过年的|再吃一碗|吃完就走|别冻着|搬空"),
    "镜号素材名": re.compile(r"^\d+-\d+[A-Za-z]?.*\.mp4$"),
}
hits = []
for node in ast.walk(tree):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        if node.value in docstrings:
            continue
        for tag, pat in CONTENT_PATS.items():
            if pat.search(node.value):
                hits.append((node.lineno, tag, node.value[:60]))
ck("无内容字面量（注释/文档字符串里的历史说明不算）", hits == [], hits)

# ---- T4 命名约定常量仍在能力侧（这是"规则"，不是"内容"） ----
print("\nT4 命名约定属能力侧（应保留）")
ck("SPEC_SUFFIX 存在且为 `_红果规格`", A.SPEC_SUFFIX == "_红果规格", A.SPEC_SUFFIX)
ck("sr_variant 是纯函数（生成/核验共用同一命名源）", callable(A.sr_variant))

print("\n" + ("全部通过 ✅" if _ok else "有失败 ❌"))
sys.exit(0 if _ok else 1)
