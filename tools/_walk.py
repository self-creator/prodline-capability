#!/usr/bin/env python
# -*- coding: utf-8 -*-
# not-a-test: 纯路径枚举工具，本身没有判据语义；它的正确性由 preflight / run_tests 各自的
#             自检用例覆盖（两边都有一条「ROOT 落在 .git/ 下仍要枚举得到」的反例）。
"""源码枚举的**唯一入口**：排除 `.git` / `__pycache__` 时**只看 ROOT 的相对路径**。

为什么单独成文件（2026-10-01 实踩，真缺陷）
------------------------------------------
`preflight.py` 与 `run_tests.py` 原先各自写过同一句排除：

    for p in <某目录>.rglob("*.py"):
        if ".git" in p.parts or "__pycache__" in p.parts:   # ← p 是**绝对**路径
            continue

在主仓库里它**看起来是对的**。但当 `ROOT` **自身就落在名为 `.git` 的目录之下**时
（权威口径要的临时工作树正是 `<仓库>/.git/<名字>`），树里**每一个**文件的绝对路径
都含 `.git` 成分 ⇒ **全部被跳过** ⇒ 枚举结果为空。

而"枚举为空"在两个调用点上都读起来像**好消息**：
  · `preflight` P1 打印「**0 个 .py** 全部可解析」—— 空集使"全部可解析"恒真；
  · `run_tests` 发现到 0 个判据 —— 打印「通过 0 ／ 失败 0」。
两者都是"**看着扫了、其实没扫**"：判通过的那次，恰好是权威口径（决定推不推）那次。

⇒ 两条纪律：
  1. 排除**以 ROOT 的相对路径为准**（本模块负责）；
  2. 调用方各自补一条"**扫到 0 个即报错**"的空洞守卫 —— 本模块只管枚举，不管判定，
     因为两边的失败语义与退出码不同（preflight 是拒推，run_tests 是 rc=3）。
"""
from __future__ import annotations

from pathlib import Path

# 排除的目录名。**按相对路径判定**，见模块文档。
SKIP_DIRS = frozenset({".git", "__pycache__"})


def iter_py(root: Path, bases: tuple[str, ...] | None = None) -> list[Path]:
    """返回 `root` 下的 `.py` 清单（已按相对路径排除 `.git` / `__pycache__`）。

    `bases=None`  → 整棵树（`preflight` P1 用）；
    `bases=(...)` → 只扫这些子目录（`run_tests` 用 `("tools", "plugins")`）。

    ⚠ `root` **必须是绝对路径**：相对路径会让结果随 cwd 漂移，而"结果随 cwd 变"
      正是假绿/假红的温床（第十轮复检 · DeepSeek-4）。相对路径直接抛 `ValueError`。

    ⚠ 不存在的子目录直接跳过（不是错误）：`run_tests` 在临时样本树里可能只有其中一个。
      但"**一个都没扫到**"是不是错误，由调用方判 —— 本函数不做这个判断，
      否则会把"空仓库"和"枚举坏了"混成同一件事。
    """
    root = Path(root)
    if not root.is_absolute():
        raise ValueError(
            "iter_py 需要一个**绝对** root —— 相对路径会让枚举结果随 cwd 漂移"
            f"（收到：{root}）。调用方请先 resolve。")
    out: list[Path] = []
    dirs = [root] if bases is None else [root / b for b in bases]
    for d in dirs:
        if not d.is_dir():
            continue
        for p in sorted(d.rglob("*.py")):
            rel = p.relative_to(root)
            if any(part in SKIP_DIRS for part in rel.parts[:-1]):
                continue
            out.append(p)
    return out
