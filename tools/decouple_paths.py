#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""路径解耦 —— 把写死的 `D:\\...` 字面量换成对「路径真相源」的引用。

背景（2026-09-30 实测）
----------------------
`plugins/` 下 **42 个脚本**把**项目根**的绝对路径写死在文件头。
后果是**装机能力被架空**：`bootstrap` 能把 22 项外部依赖装回来，但换一台机器后
这些脚本仍指向旧路径 —— **软件装回来了，队列却跑不动**。

做法（**字符串拼接，不做路径段拆解** —— 保证语义逐字节等价）
----------------------------------------------------------
    Path(r"D:/soft/LatentSync/checkpoints/auxiliary")
  → Path(str(_proj_mod().LATENTSYNC_ROOT) + r"/checkpoints/auxiliary")

本机解析值与原值**完全相同**（所以不改变任何现有行为）；
换机后自动指向新位置（真相源 = `产线能力/proj.py`）。

不做的事
--------
- **不改** `assets/host-tools/` 下的第三方工具（它们有自己的语义与仓库）。
- **不猜**：字面量含 `{`/`}`（f-string 插值）→ 跳过并报告，交人工。
- **不擅自"修正"死路径**：如 `D:/soft/ffmpeg/ffprobe.exe` 实测不存在，但仍照原样映射
  （改动会改变候选列表行为；那是另一个课题）。

用法
----
    python tools/decouple_paths.py                # dry-run（默认，只报告不改）
    python tools/decouple_paths.py --apply        # 实际写入
    python tools/decouple_paths.py --scope queue-runner
"""
from __future__ import annotations

import argparse
import ast
import re
import sys
from pathlib import Path

CAP = Path(__file__).resolve().parent.parent          # 产线能力/
sys.path.insert(0, str(CAP))
import proj  # noqa: E402  —— 供"替换后取值校验"用（证明行为等价）

PLUGINS = CAP / "plugins"
EXCLUDE = (
    "assets/host-tools", "assets/rebuild", "__pycache__",
    # ⚠ bootstrap/probe.py 的 remap() 表**本身就是重映射规则**，字面量必须原样保留 ——
    #   替换它 = 规则引用自己（自噬）。这里整体排除。
    "bootstrap/probe.py",
    # ⚠ infra-ops/boot_launcher_replica.py 是 launcher 单点的**字节级副本**
    #   （唯一异地恢复凭据）—— 它必须与真身 boot.py **逐字节相同**才有意义，
    #   一旦内容分叉，副本就失去恢复价值（`--status` 会报"已漂移"）。
    #   而真身**刻意**把中文路径固化在文件内（schtasks /TR 只吃 ASCII），本就不该解耦。
    #   ⇒ 副本跟随真身，一起排除。**真身自身的路径解耦是独立课题（需拍板）**。
    "infra-ops/boot_launcher_replica.py",
)


def value_of(expr: str) -> str:
    """求值替换表达式的**本机结果** —— 与原文逐字节比较，证明行为不变。"""
    return eval(expr, {"_proj_mod": lambda: proj, "str": str})  # noqa: S307


def check_value(expr: str, original: str) -> tuple[bool, str]:
    """三级校验：字符串全等 = 安全；仅分隔符差异 = 警告；Path 不等 = 错误。

    ⚠ 为什么要抓分隔符差异：路径若被当**字符串**用（`in` / `==` / 拼 key），
      风格从 `/` 变 `\\` 就会改变行为 —— Path 等值**不等于**行为等值。
    """
    try:
        new = value_of(expr)
    except Exception as exc:  # noqa: BLE001
        return False, f"求值失败: {exc}"
    if new == original:
        return True, ""
    try:
        if Path(new) == Path(original):
            return True, "分隔符差异（Path 等值，但字符串不等）"
    except Exception:  # noqa: BLE001
        pass
    return False, "Path 不等值"

# 前缀规则：**长的在前**（先匹配更具体的根，再落到 SOFT / 代码根兜底）。
# ⭐ **不在这里写任何本机绝对路径**：规则一律**从路径真相源 proj.py 推导**。
#
#   ⚠ 2026-10-01 修一处**我上一轮自己改出来的静默故障**：为了去项目化，这两条
#     项目根规则曾被替换成占位符 `<项目根>`；而 `build_expr` 是按
#     `path.startswith(prefix)` 匹配的 —— 占位符**永远匹配不上任何真实路径**，
#     于是项目根本下的字面量会落到 `return None, "无匹配规则"`，
#     被当作"需人工"**静默跳过**。那正好是本工具要防的那个故障：
#     **迁移跑完了，项目路径却还硬编码着 → 换机后"软件装回来了、队列跑不动"。**
#     教训：**"抹掉字符串" ≠ "抹掉耦合"** —— 把判据的输入换成永不匹配的值，
#     判据会从"报错"退化成"永远通过"，比不改更危险。
def _rules() -> list[tuple[str, str]]:
    """从真相源推导"字面量 → 替换表达式"规则（故仓库里不含任何本机路径）。"""
    P = proj
    pairs = [
        (P.PROJ, "_proj_mod().PROJ"),
        (P.H3_ROOT, "_proj_mod().H3_ROOT"),
        (P.LATENTSYNC_ROOT, "_proj_mod().LATENTSYNC_ROOT"),
        (P.VSR_ROOT, "_proj_mod().VSR_ROOT"),
        (P.SOFT, "_proj_mod().SOFT"),
        (P.CODE_ROOT, "_proj_mod().CODE_ROOT"),
        (P.TOOLS_ROOT, "_proj_mod().TOOLS_ROOT"),
    ]
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for p, expr in pairs:
        for s in (str(p), str(p).replace("\\", "/")):
            if s not in seen:
                seen.add(s)
                out.append((s, expr))
    # 长的在前：更具体的根必须先匹配（否则 SOFT 会把 SOFT\\LatentSync 抢走）
    out.sort(key=lambda t: len(t[0]), reverse=True)
    return out


RULES: list[tuple[str, str]] = _rules()

# 认**任意盘符**的绝对路径字面量（原写死 `D:` —— 换机/换盘符后会整片漏扫）
LIT_RE = re.compile(r'(?P<pre>[rRbB]{0,2})(?P<q>["\'])(?P<path>[A-Za-z]:[\\/][^"\'\n]*)(?P=q)')

INJECT_CODE = '''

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
'''


def inject_point(src: str) -> int | None:
    """注入位置：docstring 之后、且在所有 `from __future__` 之后（否则语法错）。"""
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return None
    if not tree.body:
        return 0
    at = 0
    first = tree.body[0]
    if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) \
            and isinstance(first.value.value, str):
        at = first.end_lineno or 0
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module == "__future__":
            at = max(at, node.end_lineno or 0)
    return at


def build_expr(path: str) -> tuple[str | None, str]:
    """把一个 D: 字面量内容转成替换表达式。返回 (表达式, 说明)。

    ⚠ 保留原文的**分隔符风格**（`/` vs `\\`）：原样保留才能做到"逐字节等价"。
    """
    if "{" in path or "}" in path:
        return None, "含 f-string 插值 → 交人工"
    for prefix, expr in RULES:
        if path.lower().startswith(prefix.lower()):
            rest = path[len(prefix):]
            posix = ("\\" not in rest) if rest else ("\\" not in prefix)
            base = f"{expr}.as_posix()" if posix else f"str({expr})"
            if not rest:
                return base, f"根匹配 {prefix}"
            q = '"' if '"' not in rest else "'"
            return f"{base} + r{q}{rest}{q}", f"根匹配 {prefix}"
    return None, "无匹配规则"


def scan_file(fp: Path, apply: bool, allow_change: bool = False) -> dict:
    src = fp.read_text(encoding="utf-8")
    hits, skipped = [], []
    spans: list[tuple[int, int, str]] = []
    for m in LIT_RE.finditer(src):
        path = m.group("path")
        expr, why = build_expr(path)
        line = src[:m.start()].count("\n") + 1
        if expr is None:
            skipped.append((line, path, why))
            continue
        ok, note = check_value(expr, path)
        hits.append((line, path, expr, ok, note))
        spans.append((m.start(), m.end(), expr))

    if not hits:
        return {"file": fp, "hits": hits, "skipped": skipped, "written": False}

    # 从后往前替换（span 不失效）
    out = src
    for start, end, expr in sorted(spans, reverse=True):
        out = out[:start] + expr + out[end:]

    if "_proj_mod" in out and "def _proj_mod(" not in out:
        at = inject_point(out)
        if at is None:
            return {"file": fp, "hits": hits, "skipped": skipped, "written": False,
                    "error": "替换后语法已坏（注入点找不到）"}
        lines = out.splitlines(keepends=True)
        lines.insert(at, INJECT_CODE)
        out = "".join(lines)

    # 语法必须仍然正确，否则绝不落盘
    try:
        ast.parse(out)
    except SyntaxError as exc:
        return {"file": fp, "hits": hits, "skipped": skipped, "written": False,
                "error": f"替换后语法错: {exc}"}

    if apply and out != src:
        if not allow_change and not all(h[3] for h in hits):
            return {"file": fp, "hits": hits, "skipped": skipped, "written": False,
                    "error": "存在取值不一致的替换 → 拒绝写入"}
        fp.write_text(out, encoding="utf-8")
        return {"file": fp, "hits": hits, "skipped": skipped, "written": True}
    return {"file": fp, "hits": hits, "skipped": skipped, "written": False}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="实际写入（默认只报告）")
    ap.add_argument("--scope", default="", help="只处理某插件目录名，如 queue-runner")
    ap.add_argument("--allow-value-change", action="store_true",
                    help="允许替换后取值变化（**仅**用于「换机演练」这类本来就该变的场景）")
    args = ap.parse_args()

    targets = sorted(p for p in PLUGINS.rglob("*.py")
                     if not any(x in p.as_posix() for x in EXCLUDE))
    if args.scope:
        targets = [p for p in targets if args.scope in p.parts]

    mode = "写入" if args.apply else "DRY-RUN（未改动任何文件）"
    print(f"路径解耦 —— {mode}")
    print(f"扫描 {len(targets)} 个 .py（已排除 {EXCLUDE}）")
    print("=" * 74)

    n_files = n_hits = n_skip = n_err = n_bad = n_warn = 0
    for fp in targets:
        r = scan_file(fp, args.apply, args.allow_value_change)
        if r.get("error"):
            n_err += 1
            print(f"✗ {fp.relative_to(CAP)}  {r['error']}")
        if r["hits"]:
            n_files += 1
            n_hits += len(r["hits"])
            n_bad += sum(1 for h in r["hits"] if not h[3])
            n_warn += sum(1 for h in r["hits"] if h[3] and h[4])
            flag = "已写" if r["written"] else "待写"
            print(f"[{flag}] {fp.relative_to(CAP)}  ({len(r['hits'])} 处)")
            for line, path, expr, ok, note in r["hits"]:
                tail = "" if (ok and not note) else f"   {'⚠取值不一致' if not ok else '△' + note}"
                print(f"    L{line:<4} {path}{tail}")
                print(f"          → {expr}")
        for line, path, why in r["skipped"]:
            n_skip += 1
            print(f"[跳过] {fp.relative_to(CAP)}:L{line}  {path}  （{why}）")

    print("=" * 74)
    print(f"结论：{n_files} 个文件 / {n_hits} 处可机械替换；{n_skip} 处需人工；"
          f"{n_err} 个错误；{n_bad} 处不等值；{n_warn} 处分隔符差异")
    if n_bad:
        print("⚠ 不等值 = 替换会改变行为，**不得写入**，需逐个核查。")
    if not args.apply:
        print("加 --apply 才会真正写入（本机解析值与原值相同 → 行为不变）。")
    return 1 if n_err else 0


if __name__ == "__main__":
    sys.exit(main())
