#!/usr/bin/env python
# -*- coding: utf-8 -*-
# regression: direct
"""跨插件引用断链检查 —— **重组目录之后必须跑**。

为什么需要它（2026-09-30 实测教训）
-----------------------------------
把脚本拆进不同插件目录时，**「同目录假设」会全部失效** ——
形如 `HERE / "gate_style.py"` 的引用当场变断链。这类断链有三个恶劣特征：

  ① **静默**：`HERE` 是变量，grep 硬编码路径 / `D:` 抓不到；
  ② **伪装成正常**：调用处多是 fail-closed / SKIP 分支，
     看起来像"条件不满足"，不像报错；
  ③ **只在真实业务路径暴露**：`--help` / `doctor` / `import` **全都发现不了**。

本项目实测：装配跑到画风门禁被 fail-closed 拒收，才顺藤摸出 **5 处**
（画风门禁 / 擦字调用 / UAT 前置质检 / 观感门禁 watcher / 自测脚本）。

⚠ **实现上必须用 AST，不能用正则**（2026-09-30 教训）：
  第一版用正则扫原文，结果把**注释里写的示范文本** `HERE / "gate_style.py"`
  也当成真实引用 → **假红**。「以文本匹配代替语法分析」是扫描型判据的高频错误，
  且两个方向都会犯：
    · 扫漏 → **假绿**（如段名正则漏 `A` 后缀 → 整段不进扫描，报告却显示"WARN 0"）
    · 扫到注释/docstring → **假红**（本例）
  两者都会让门禁失去可信度。⇒ 一律走 AST，只认真实代码。

判据
----
真实代码里的 `<表达式> / "<name.ext>"`，且
  · 目标**不在**该文件同目录
  · 但**能在** `plugins/` 下找到同名文件
  ⇒ 即"搬走了却还按老位置找" = 断链。
（目标在别处也找不到的 → 指项目侧/外部资源，不属本检查范围，不报。）

用法
----
    python tools/check_refs.py            # 报告 + 退出码
    python tools/check_refs.py --quiet    # 只回结论行（供体检串联）
"""
from __future__ import annotations

import argparse
import ast
import re
import sys
from pathlib import Path

CAP = Path(__file__).resolve().parent.parent
PLUGINS = CAP / "plugins"

# 只认"带扩展名的单段文件名"（多段的如 "a/b.py" 说明作者已明确相对路径，不属同目录假设）
EXT_RE = re.compile(r'^[^"/\\]+\.(?:py|json|md|toml|txt|ttf|ass|srt)$')

# assets/ 下是第三方与重建脚本（有自己的仓库与语义），不属本仓库的引用契约
SKIP_PARTS = {".git", "__pycache__", "assets"}


class _DivStringFinder(ast.NodeVisitor):
    """收集真实代码中的 `<expr> / "<name.ext>"` 节点（注释/docstring 天然不参与）。"""

    def __init__(self) -> None:
        self.hits: list[tuple[int, str, str]] = []

    def visit_BinOp(self, node: ast.BinOp) -> None:
        # ⚠ 只查**单段**写法 `HERE / "x.py"` —— 只有它隐含"同目录"假设。
        #   链式多段 `_PKG / "queue-runner" / "x.py"` 是作者**显式指定子目录**，
        #   明确可靠，**不是断链**。（第一版判据太宽，把这 9 处显式路径误报成
        #   断链 = 假红；判据必须精确对应"要防的那个错误"，宽了窄了都失效。）
        if (isinstance(node.op, ast.Div)
                and not isinstance(node.left, ast.BinOp)
                and isinstance(node.right, ast.Constant)
                and isinstance(node.right.value, str)
                and EXT_RE.match(node.right.value)):
            try:
                base = ast.unparse(node.left)
            except Exception:  # noqa: BLE001
                base = "<expr>"
            self.hits.append((node.lineno, base, node.right.value))
        self.generic_visit(node)


def scan() -> list[tuple[str, int, str, str, list[str]]]:
    findings: list[tuple[str, int, str, str, list[str]]] = []
    for fp in sorted(PLUGINS.rglob("*.py")):
        if SKIP_PARTS & set(fp.parts):
            continue
        try:
            src = fp.read_text(encoding="utf-8", errors="replace")
            tree = ast.parse(src)
        except (OSError, SyntaxError):
            continue
        f = _DivStringFinder()
        f.visit(tree)
        for line, base, name in f.hits:
            if (fp.parent / name).exists():
                continue                                   # 同目录确实有 → 正常
            hits = [p for p in PLUGINS.rglob(name)
                    if not (SKIP_PARTS & set(p.parts)) and p.name == name]
            if not hits:
                continue                                   # 别处也没有 → 不属本检查
            findings.append((str(fp.relative_to(CAP)), line, base, name,
                             sorted(str(p.relative_to(CAP)) for p in hits)))
    return findings


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--quiet", action="store_true", help="只回结论行")
    args = ap.parse_args()

    findings = scan()
    if not args.quiet:
        print("跨插件引用断链检查（重组目录后必跑 · AST 判定）")
        print("=" * 74)
    if findings:
        for f, l, b, n, hits in findings:
            print(f"✗ {f}:{l}   {b} / \"{n}\"")
            print(f"      → 实际在 {hits}")
        if not args.quiet:
            print("=" * 74)
        print(f"✗ 发现 {len(findings)} 处断链 —— 改用 proj.plugin_file(<名>) 定位，"
              f"不要写同目录拼接（下次重组还会断）。")
        return 1
    print("✓ 未发现跨插件引用断链")
    return 0


if __name__ == "__main__":
    sys.exit(main())
