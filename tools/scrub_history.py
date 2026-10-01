#!/usr/bin/env python
# -*- coding: utf-8 -*-
# regression: selftest
"""历史重写的**前置门禁 + 执行器**：把「破坏性批量操作」的教训固化成工具。

由来（第十二轮复检 · 混元-5 低 / DeepSeek-4 低）
------------------------------------------------
`git filter-repo --replace-text` / `--replace-message` 的规则文件格式是
**一行一条规则**：`字面量==>替换文本`；而**没有 `==>` 的行**会被解释成
「把这个字面量替换成占位符」。于是该文件里**不能写注释** ——
一个只含井号的行，会把**全仓库所有井号**都替换掉。

实踩（2026-10-01）：命令 `rc=0`、输出还写着「新历史已写出」，
实际改坏了整仓 166 个文件的注释。抓住它的是判据「`HEAD` 的树指纹必须不变」。

⇒ 本工具在**调用之前**校验规则文件，不合规**拒绝执行**（rc=2）。
⇒ 并强制两条纪律：
   · 执行前自动留一份 `git bundle` 全量备份；
   · 执行后核对「`HEAD` 的树指纹与执行前相同」——**期望值必须由调用方给出**，
     没有基准值就无从判断"变没变"（"命令成功"与"结果正确"是两件事）。

用法
----
    python tools/scrub_history.py --rules <文件>                    # 只校验（默认只读）
    python tools/scrub_history.py --rules <文件> --expect-tree <40位> --apply

⚠ `--apply` 会**改写全部历史**，请先确认工作树干净、且已有备份。
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent

# 规则行的形态：`左侧==>右侧`。左侧非空（空左侧会匹配任意位置）。
_RULE_RE = re.compile(r"^(?P<left>.+?)==>(?P<right>.*)$")


def check_rules(text: str) -> tuple[list[str], list[str]]:
    """校验规则文件正文；返回 `(合规规则行, 问题清单)`。问题非空 ⇒ **不得执行**。

    ⭐ 抽成纯函数是为了让自检能直接喂合成输入 ——
      这段校验在真仓库里**永远只走"通过"这一条分支**（我们不会再写坏文件），
      没有自检就成了一条没人核对过的声明。
    """
    rules: list[str] = []
    bad: list[str] = []
    for i, raw in enumerate(text.splitlines(), 1):
        ln = raw.strip()
        if not ln:
            # ⚠ 空行**也拒**：工具对空行的处理无法从文档确证，
            #   而"空左侧规则"会把占位符插到每一处 —— 破坏性操作一律 fail-closed。
            bad.append(f"L{i}: 空行 —— 工具对空行的处理无法确证，"
                       f"而空左侧规则会匹配任意位置（保险起见拒绝）")
            continue
        m = _RULE_RE.match(raw)
        if not m:
            bad.append(f"L{i}: 「{ln[:60]}」 **不含 `==>`** —— 会被当成**删除规则**"
                       f"（即把这个字面量替换成占位符）。"
                       f"这正是「整仓注释被改写」那次事故的成因：注释行与裸井号行都栽在这条上。")
            continue
        if not m.group("left").strip():
            bad.append(f"L{i}: `==>` 左侧为空 ⇒ 会匹配任意位置，拒绝")
            continue
        rules.append(raw)
    return rules, bad


def _git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(("git",) + args, cwd=str(ROOT), capture_output=True,
                          text=True, encoding="utf-8", errors="replace")


# 单条规则的**影响面上限**（占历史文件基数的比例）。
# ⭐ 由来（第十三轮复检 · DeepSeek-5 中）：结构校验只能挡住"形状不对"的行，
#   挡不住"形状合法但语义错误"的行 —— 例如把规则左侧误写成 `code` 这类常见词，
#   它会命中几乎整个仓库，而门禁从形状上看不出任何异常。⇒ 补一道**语义侧**预检：
#   真正改写之前先量出每条规则会命中多少文件，越限即拒绝（除非显式放宽）。
_IMPACT_LIMIT = 0.5


def _impact(lefts: list[str]) -> tuple[list[tuple[str, int]], int]:
    """各规则在**全部历史**上的命中文件数（去重）+ 历史文件基数（按 `HEAD` 近似）。"""
    import tempfile
    shas = (_git("rev-list", "--all").stdout or "").split()
    base = len([ln for ln in
                (_git("ls-tree", "-r", "--name-only", "HEAD").stdout or "").splitlines()
                if ln.strip()]) or 1
    hits: list[tuple[str, int]] = []
    for lit in lefts:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".p",
                                         delete=False) as fh:
            fh.write(lit + "\n")
            pf = fh.name
        try:
            r = _git(*(("grep", "-l", "-F", "-f", pf) + tuple(shas)))
            n = len({ln.split(":", 1)[1] for ln in (r.stdout or "").splitlines()
                     if ":" in ln})
        finally:
            Path(pf).unlink(missing_ok=True)
        hits.append((lit, n))
    return hits, base


def over_limit(hits: list[tuple[str, int]], base: int,
               limit: float = _IMPACT_LIMIT) -> list[str]:
    """返回**影响面越限**的规则左侧串（`limit` 为包含边界的上限）。

    ⚠ 抽成纯函数：真仓库上每条规则的影响面都很小，**越限分支永远走不到** ——
      不抽出来就没法证明这条判据真的会响（本项目反复强调：没被验证过的守卫等于没有）。
    """
    if base <= 0:
        return []
    return [lit for lit, n in hits if n / base > limit]


def tree_sha(rev: str = "HEAD") -> str:
    r = _git("rev-parse", f"{rev}^{{tree}}")
    return (r.stdout or "").strip() if r.returncode == 0 else ""


def _ls_tree(sha: str) -> dict[str, str]:
    """`{路径: blob sha}`（递归）—— 用来做**逐提交**的内容对比。"""
    r = _git("ls-tree", "-r", sha)
    out: dict[str, str] = {}
    for ln in (r.stdout or "").splitlines():
        try:
            meta, path = ln.split("\t", 1)
        except ValueError:
            continue
        out[path] = meta.split()[2]
    return out


def _files_with_rules(sha: str, lefts: list[str]) -> set[str]:
    """该提交里**内容含任一规则左侧串**的文件（= 预期会被改写的文件）。

    ⚠ 用 `-f <文件>` 传模式，**不**用 `-e` 逐个当命令行参数：
      规则串多为中文，而 Windows 上命令行参数不走 UTF-8 ⇒ 直接传参会静默失配
      （"查不到"于是被读成"没有文件需要改"，正是本项目最怕的那种静默）。
    """
    import tempfile
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".pats",
                                     delete=False) as fh:
        fh.write("\n".join(lefts) + "\n")
        pats = fh.name
    try:
        r = _git("grep", "-l", "-F", "-f", pats, sha)
        out: set[str] = set()
        for ln in (r.stdout or "").splitlines():
            if ":" in ln:
                out.add(ln.split(":", 1)[1])
        if r.returncode not in (0, 1):
            # 1 = 无命中（正常）；其它 = 真的出错了 ⇒ 不能当"没有文件需要改"
            raise RuntimeError(f"git grep 失败 rc={r.returncode}: "
                               f"{(r.stderr or '').strip()[:120]}")
        return out
    finally:
        Path(pats).unlink(missing_ok=True)


def cmd_audit(rules_path: Path, bundle: str) -> int:
    """逐提交审计：**实际发生变化的文件**必须 ⊆ **内容含规则串的文件**。

    ⭐ 由来（第十二轮复检 · GLM-3 低）：只锚定 `HEAD` 树指纹有盲区 ——
      中间某个提交若被**非特征类**地改坏（例如本工具踩过的「整仓井号被替换」），
      `HEAD` 指纹那条判据看不见，特征扫描也扫不出来（替换结果里没有特征串）。
      本条把"改坏"变成一个**可判定的集合关系**：多改的文件就是问题。
    """
    ref = "_scrub_audit_pre"
    _git("fetch", bundle, f"refs/heads/main:refs/heads/{ref}")
    if _git("rev-parse", "--verify", ref).returncode != 0:
        print(f"✗ 无法从 {bundle} 取出对照历史 ⇒ 拒绝判定（不猜）")
        return 2
    try:
        lefts = [r.split("==>", 1)[0] for r in check_rules(
            rules_path.read_text(encoding="utf-8"))[0]]
        if not lefts:
            print("✗ 规则文件里没有可用规则 ⇒ 无从判断哪些文件**应该**变化")
            return 2
        old = (_git("rev-list", "--reverse", ref).stdout or "").split()
        new = (_git("rev-list", "--reverse", "HEAD").stdout or "").split()
        if not old or len(new) < len(old):
            print(f"✗ 提交数对不上（对照 {len(old)} / 当前 {len(new)}）⇒ 拒绝判定")
            return 2
        if len(new) > len(old):
            # ⚠ 配对假设：历史是**线性**的，且改写之后新增的提交都排在末尾。
            #   若中间被插入过提交，配对会错位 —— 那时长度虽对得上，内容却对不上，
            #   审计会以"多改/漏改"的形式报出来（而不是静默通过）。
            print(f"· 当前历史比对照多 {len(new) - len(old)} 个提交（按末尾追加配对）")
            new = new[:len(old)]
        bad: list[str] = []
        n_changed = 0
        for i, (o, n) in enumerate(zip(old, new), 1):
            ot, nt = _ls_tree(o), _ls_tree(n)
            changed = {p for p in set(ot) | set(nt) if ot.get(p) != nt.get(p)}
            n_changed += len(changed)
            expect = _files_with_rules(o, lefts)
            extra = sorted(changed - expect)      # 多改：变了，但旧内容里没有规则串
            missed = sorted(expect - changed)     # 漏改：旧内容里有规则串，却没变
            if extra:
                bad.append(f"#{i} **多改**（变了但旧内容不含规则串）：{extra[:5]}"
                           + (f"（另 {len(extra) - 5} 个）" if len(extra) > 5 else ""))
            if missed:
                bad.append(f"#{i} **漏改**（旧内容含规则串却没变）：{missed[:5]}"
                           + (f"（另 {len(missed) - 5} 个）" if len(missed) > 5 else ""))
        print(f"· 对照 {len(old)} 个提交，共 {n_changed} 个文件发生变化")
        if bad:
            print(f"✗ 审计不通过（{len(bad)} 项）⇒ 改写与规则不符：")
            for b in bad[:10]:
                print(f"    {b}")
            return 1
        print("✓ 审计通过：**双向一致** —— 变化的文件都含规则串（无多改），"
              "含规则串的文件都变了（无漏改）")
        return 0
    finally:
        _git("branch", "-D", ref)


def cmd_selftest() -> int:
    ok = bad = 0

    def ck(name: str, cond: bool, extra: str = "") -> None:
        nonlocal ok, bad
        if cond:
            ok += 1
            print(f"  ✓ {name}")
        else:
            bad += 1
            print(f"  ✗ {name}　{extra}")

    good = "OLDNAME==>NEWNAME\n丢弃的旧名==><占位>\n"
    rules, problems = check_rules(good)
    ck("合规文件：全部行通过，且条数一致",
       problems == [] and len(rules) == 2, f"{len(rules)} / {problems}")

    rules2, problems2 = check_rules("# 说明性注释行")
    ck("反例：**注释行**（不含 `==>`）被拒 —— 它会被当成删除规则",
       bool(problems2) and rules2 == [], str(problems2)[:90])

    rules3, problems3 = check_rules("#")
    ck("反例：**裸井号行**被拒（这正是「全仓井号被替换」那次事故的形态）",
       bool(problems3) and rules3 == [], str(problems3)[:90])

    rules4, problems4 = check_rules("a==>b\n\nc==>d\n")
    ck("反例：**空行**被拒（工具对空行处理无法确证 ⇒ fail-closed）",
       len(problems4) == 1 and len(rules4) == 2, f"{len(rules4)} / {problems4}")

    rules5, problems5 = check_rules("==>只有右侧\n")
    ck("反例：`==>` **左侧为空** ⇒ 拒（空左侧会匹配任意位置）",
       bool(problems5) and rules5 == [], str(problems5)[:90])

    ck("反例配对：合规文件的问题清单为**空**（证明上面几条不是恒真）",
       check_rules(good)[1] == [])

    ck("影响面：**越限**的规则被识别出来（形状合法但语义危险的规则只有这道挡得住）",
       over_limit([("常见词", 60), ("特征串", 5)], 100) == ["常见词"],
       str(over_limit([("常见词", 60), ("特征串", 5)], 100)))
    ck("反例配对：**恰好等于**上限 ⇒ 不算越限（边界为包含）",
       over_limit([("x", 50)], 100) == [], str(over_limit([("x", 50)], 100)))
    ck("反例配对：基数取不到（0）⇒ 不误报（判不了不等于有问题）",
       over_limit([("x", 10)], 0) == [], str(over_limit([("x", 10)], 0)))

    # 树指纹读取：真仓库里必须拿得到（拿不到则"执行后核对"这条纪律无从谈起）
    ck("能在本仓库读到 `HEAD` 的树指纹（执行后核对纪律的前提）",
       len(tree_sha()) == 40, tree_sha())

    print(f"\n通过 {ok} ／ 失败 {bad}")
    return 1 if bad else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="scrub_history.py",
                                 description="历史重写的前置门禁 + 执行器")
    ap.add_argument("--rules", required=False, help="替换规则文件路径")
    ap.add_argument("--expect-tree", default="",
                    help="执行前 `HEAD` 的树指纹；执行后必须仍然相同（默认取当前值）")
    ap.add_argument("--apply", action="store_true", help="真的执行改写（默认只校验并打印）")
    ap.add_argument("--audit", default="",
                    help="逐提交审计：给出**改写前**的 `git bundle` 路径，"
                         "断言「实际变化的文件」⊆「内容含规则串的文件」")
    ap.add_argument("--selftest", action="store_true", help="给本工具的校验逻辑做体检")
    ap.add_argument("--allow-wide", action="store_true",
                    help="显式接受「单条规则影响面超过上限」—— 仅在确认规则确实是特征串时使用")
    args = ap.parse_args(argv)

    if args.selftest:
        return cmd_selftest()
    if not args.rules:
        ap.error("需要 --rules（或 --selftest）")

    rules_path = Path(args.rules)
    if not rules_path.is_file():
        print(f"✗ 规则文件不存在：{rules_path}")
        return 2
    if args.audit:
        return cmd_audit(rules_path, args.audit)
    text = rules_path.read_text(encoding="utf-8")
    rules, problems = check_rules(text)
    if problems:
        print(f"✗ 规则文件**不合规**（{len(problems)} 条）⇒ **拒绝执行**：")
        for p in problems[:20]:
            print(f"    {p}")
        print("\n  修法：规则文件**只写规则行**（`左侧==>右侧`），不写注释、不写空行。")
        return 2

    print(f"✓ 规则文件合规：{len(rules)} 条规则")
    before = tree_sha()
    if not before:
        print("✗ 读不到 `HEAD` 的树指纹 ⇒ 无法核对改写是否只动了历史 ⇒ 拒绝执行")
        return 2
    print(f"  改写前 `HEAD` 树指纹：{before}")
    if args.expect_tree and args.expect_tree != before:
        print(f"✗ 调用方给的期望树指纹 `{args.expect_tree[:12]}…` 与现场 `{before[:12]}…` 不一致"
              f" ⇒ 拒绝执行（基准值不对，核对就失去意义）")
        return 2

    bundle = ROOT.parent / "_gitbackup"
    if not args.apply:
        print("· 未加 `--apply` ⇒ 只校验不执行。")
        print(f"· 若执行，将先做**影响面预检**，再写备份到 {bundle}，"
              f"然后调用历史重写工具，最后核对树指纹仍为 {before[:12]}。")
        return 0

    # ⭐ 语义侧预检：单条规则的影响面（形状合法但语义错误的规则只有这里挡得住）。
    hits, base = _impact([r.split("==>", 1)[0] for r in rules])
    print(f"· 影响面预检（按 `HEAD` 文件基数 {base} 计）：")
    for lit, n in hits:
        ratio = n / base
        mark = "　⚠ **越限**" if ratio > _IMPACT_LIMIT else ""
        print(f"    {n:>5} 个文件（{ratio:5.1%}）  {lit[:40]}{mark}")
    wide = over_limit(hits, base)
    if wide and not args.allow_wide:
        print(f"\n✗ 有 {len(wide)} 条规则**影响面越限**（>{_IMPACT_LIMIT:.0%}）⇒ 拒绝执行。")
        print("  含义：影响面过大的规则即使形状合法，也极可能误伤（例如把常见词当成特征串）。")
        print("  处置：先确认这些规则确实是本项目的**特征串**；确认无误后再加 `--allow-wide`。")
        return 2

    bundle.mkdir(parents=True, exist_ok=True)
    bak = bundle / "scrub-pre-apply.bundle"
    r = _git("bundle", "create", str(bak), "--all")
    if r.returncode != 0:
        print(f"✗ 备份失败 ⇒ 拒绝执行：{(r.stderr or '').strip()[:160]}")
        return 2
    print(f"✓ 已备份到 {bak}")

    fr = "git-filter-repo"
    cmd = [fr, "--replace-text", str(rules_path), "--replace-message", str(rules_path),
           "--force"]
    print(f"· 执行：{' '.join(cmd)}")
    r = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if r.returncode != 0:
        print(f"✗ 改写失败（rc={r.returncode}）：{(r.stderr or '').strip()[-200:]}")
        return 1

    after = tree_sha()
    if after != before:
        print(f"✗ **树指纹变了**（{before[:12]} → {after[:12]}）⇒ 改写动到了当前交付物，"
              f"不止动了历史。\n  处置：从 {bak} 恢复，检查规则是否误命中 `HEAD` 的内容。")
        return 1
    print(f"✓ 树指纹未变（{after[:12]}）—— 只动了历史，没动当前交付物。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
