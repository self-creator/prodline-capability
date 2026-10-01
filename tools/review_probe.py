#!/usr/bin/env python
# -*- coding: utf-8 -*-
# regression: selftest
"""评审方**独立复跑入口**：把「验什么」从会话里移进版本库。

由来（第十三轮复检 · GLM-1 高 / 混元-1 高 / DeepSeek-6 中）
----------------------------------------------------------
前几轮的材料里，"跑哪些命令"由发起方在会话里当场挑选，评审方**只能采信**贴出来的
输出。两家把这一点定为**高**：不是输出造假的问题，而是**选择偏差无法被证伪** ——
发起方可以只贴会通过的几条。本工具是把这条边界**收窄**（不是消除）：

  ① 命令清单落在 **`tools/review_probe.json`**，随提交入库 ⇒ 它受版本库约束，
     不能只为某一次材料临时更换；清单改动会在提交历史里留痕。
  ② 清单里的每条命令**引用的脚本必须真实存在**（否则判红）⇒ 清单不会随代码演进
     悄悄腐烂成一堆跑不动的条目。
  ③ `--attest` 把**清单本身的 git blob 指纹**打进回执，且要求工作树里这份清单
     **与 HEAD 里那份一致** —— 不一致即判不定（否则"验什么"在评审方那里读到的
     和发起方实际跑的不是同一份）。
  ④ 评审方 `git clone` → `git checkout <回执里的 commit>` →
     `python tools/review_probe.py --attest`，自己拿一份回执，**无需采信任何贴出来的输出**。

三条判据纪律（与前几轮同）：
  · **空洞守卫**：清单扫到 0 条命令 = 硬失败，不是"没有检查项"。
  · **三态**：`pass` / `unverified` / `fail`；**判不定不得读成通过**。
  · **期望码显式**：每条命令自带 `expect_rc`。把已知非 0 状态（例如备份链路
    "从未成功运行过"）**摆到台面上并写明理由**，而不是让它把整份回执染红、
    也不是偷偷按 0 处理。

第四条（本轮实测补的）：**环境阻断 ≠ 判据判红**。
  本机沙箱的安全删除钩子在**同一轮内累计删除超过阈值**后会拦住后续删除，
  需要清临时文件的判据会被拦在半路 ⇒ 表现成"判据失败"，而**单独跑却是通过的**。
  若不分开，回执会给出**假红**，把人送去追一个不存在的缺陷（本项目已栽过一次）。
  故：这类条目标 `⊘` 并降为**判不定**（仍拒推，但诊断不同）；
  **真判红**（不符且无该标记）仍是 `fail`，且 `fail` 优先 —— 环境不得稀释真缺陷。
  同一条教训的参考实现在 `tools/run_tests.py` 的 `env_blocked` 分档。
  ⚠ 识别能力**有已知局限**（拦截记录不保证落在子进程自己的 stderr 里）——
    见 `env_block_reason()` 的说明；正确的处置仍是"在不受限的环境里复跑"。

⚠ 本工具**不消除**"整份材料的构成仍由发起方决定"这一结构性事实 ——
  清单是发起方写的，只是现在它入库、可被逐提交核对、且可被评审方独立触发。
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLAN_REL = "tools/review_probe.json"
PLAN_FILE = ROOT / PLAN_REL
VERDICT_MARK = "REVIEW-PROBE-VERDICT"


class PlanError(Exception):
    """清单不合法。**一律硬失败** —— 不合法的清单不能被读成"没有检查项"。"""


# ---------------------------------------------------------------------------
# 清单：加载与合法性（空洞守卫）
# ---------------------------------------------------------------------------

def load_plan(text: str) -> list[dict]:
    """解析并校验清单正文。**任何一条不合法就抛错**，不做"跳过坏条目"。"""
    try:
        doc = json.loads(text)
    except json.JSONDecodeError as exc:
        raise PlanError(f"清单不是合法 JSON：{exc}") from exc
    if not isinstance(doc, dict):
        raise PlanError("清单根必须是对象（含 `commands` 字段）")
    cmds = doc.get("commands")
    if not isinstance(cmds, list):
        raise PlanError("清单缺少 `commands` 数组")
    # ⭐ 空洞守卫：0 条命令不可能是"没有检查项"，只可能是清单坏了。
    if not cmds:
        raise PlanError("清单里 **0 条命令** ⇒ 硬失败"
                        "（空清单会让「全部通过」恒真 —— 那是把「没验」读成「验过了」）")

    seen: set[str] = set()
    out: list[dict] = []
    for i, raw in enumerate(cmds, 1):
        if not isinstance(raw, dict):
            raise PlanError(f"第 {i} 条不是对象")
        cid = raw.get("id")
        if not isinstance(cid, str) or not cid.strip():
            raise PlanError(f"第 {i} 条缺 `id`（回执里要靠它点名，不能匿名）")
        if cid in seen:
            raise PlanError(f"`id` 重复：{cid}（回执里两条同名 ⇒ 分不清是哪条在报）")
        seen.add(cid)
        argv = raw.get("argv")
        if not isinstance(argv, list) or not argv or not all(
                isinstance(a, str) and a for a in argv):
            raise PlanError(f"`{cid}` 的 `argv` 必须是非空字符串数组")
        exp = raw.get("expect_rc")
        if not isinstance(exp, list) or not exp or not all(
                isinstance(e, int) and not isinstance(e, bool) for e in exp):
            raise PlanError(f"`{cid}` 的 `expect_rc` 必须是**非空整数数组**"
                            f"（默认 0 会让「期望码」失义；空数组则这条命令永远判红）")
        keep = raw.get("keep", [])
        if not isinstance(keep, list) or not all(isinstance(k, str) for k in keep):
            raise PlanError(f"`{cid}` 的 `keep` 必须是字符串数组")
        opt = raw.get("optional", False)
        if not isinstance(opt, bool):
            raise PlanError(f"`{cid}` 的 `optional` 必须是布尔值")
        out.append({
            "id": cid,
            "why": str(raw.get("why", "")),
            "argv": list(argv),
            "expect_rc": [int(e) for e in exp],
            "keep": list(keep),
            "optional": opt,
        })
    return out


def missing_scripts(plan: list[dict], root: Path) -> list[str]:
    """清单里以仓库相对路径出现的 `.py`，必须在仓库里真实存在。

    只认"长得像本仓脚本"的实参：以 `.py` 结尾、不含盘符/前导 `-`。
    目的：清单不会随代码演进腐烂（改名/删文件后仍"看起来有这一条"）。
    """
    miss: list[str] = []
    for c in plan:
        for a in c["argv"]:
            if not a.endswith(".py"):
                continue
            if a.startswith("-") or ":" in a or a.startswith("/"):
                continue
            if not (root / a).is_file():
                miss.append(f"{c['id']} → {a}")
    return sorted(set(miss))


# ---------------------------------------------------------------------------
# 纯函数：绑定与判决（可自检）
# ---------------------------------------------------------------------------

def plan_binding(disk_sha: str, committed_sha: str | None) -> tuple[bool, str]:
    """工作树里的清单是否**就是** HEAD 里那份。

    返回 (ok, note)。拿不到 HEAD 里的那份（未跟踪 / 无提交）⇒ 不 ok。
    理由：清单若在会话里被临时改过，"验什么"在评审方那里读到的与发起方实际跑的
    就不是同一份 —— 那正是这条意见要堵的洞。
    """
    if committed_sha is None:
        return False, "取不到 HEAD 里的清单（文件未跟踪 / 无提交）⇒ 无法证明工作树这份=入库那份"
    if disk_sha != committed_sha:
        return False, (f"工作树清单指纹 {disk_sha[:12]}… ≠ HEAD 里 {committed_sha[:12]}…"
                       f" ⇒ 跑的不是入库那份（拒推方向）")
    return True, f"清单指纹与 HEAD 一致（{disk_sha[:12]}…）"


_ENV_MARKS = (
    "[safe-delete]",       # 安全删除钩子：同一轮累计删除超阈值后拦截后续删除（本机阈值 50/轮）
    "[sandbox]",           # 沙箱拦截（本机实测：`~/.ssh/config` 被拒读）
    "命令被沙箱拦截",
    "[env-blocked]",       # `tools/run_tests.py` 自己的**机器可读**标记（它把子判据的
                           #   环境阻断汇总后打出；那是散文之外的一层，专供机器分类）
)


def env_block_reason(text: str) -> str | None:
    """本例是否被**运行环境**拦住；拦住则回传那一行原文。

    两类已知的**环境阻断**（都不是判据的结论）：
      · 本机沙箱的**安全删除钩子**：同一轮内累计删除超过阈值后会拦截后续删除，
        判据若需要清临时文件就会被拦在半路 ⇒ 表现成"判据失败"。
      · 沙箱的**文件/网络拒绝**：本机实测 `C:\\Users\\<用户>\\.ssh\\config` 被拒绝读取，
        于是任何要访问远端的命令（`git ls-remote`）直接 rc=128 失败。
    两者共同点：**单独跑通过、连着跑失败**，症状极具误导性 —— 对回执的后果是**假红**，
    评审方会去追一个不存在的缺陷（本项目已栽过一次，同一个教训也写在
    `tools/run_tests.py` 的 `env_blocked` 分档里）。

    故：把这一类**单独点名并附原文**，判决降为判不定（仍拒推，但诊断不同）。
    ⚠ 这里只做"降级到判不定"，**永不**把任何情形升级成通过 —— 宁可判不定。

    ⚠⚠ **识别能力的已知局限**（2026-10-01 实测，不夸大）：拦截记录**不保证**出现在
      **被跑进程自己的 stderr** 里 —— 本机实测两种情形都出现过：
      ① 记录由**外层包装**打出，子进程 stderr 是空的（那次 `push.py --selftest` 就是空 stderr + rc=1）；
      ② 记录被**更内层**的子判据吃掉，只有外层子工具自己的汇总里还剩一句
         （`tools/run_tests.py` 把它做成了 `[env-blocked]` 标记）。
      故本函数读**合并流**并认三类标记，覆盖上述两种；但**仍不保证穷尽** ——
      标记落不到任何被捕获的输出里时，回执仍会照它看到的报（可能表现为判红）。
      ⇒ 本函数**不是**"环境问题的通用消解"，正确的处置仍是**在不受限的环境里复跑**；
      "回执判红"与"环境受限"之间的最终区分，仍要由人来判断。
    """
    for ln in (text or "").splitlines():
        if any(m in ln for m in _ENV_MARKS):
            return ln.strip()[:180]
    return None


def compute_verdict(results: list[dict]) -> str:
    """`fail` > `unverified` > `pass`。

    · 必需项期望码不符、且**不是**环境阻断 ⇒ **fail**（判据的结论）；
    · 期望码不符但被环境拦住 ⇒ **unverified** ——
      "环境不让干活"不是"判据判红了"，报 fail 会把人送去追假缺陷；
      报 pass 更糟。判不定同样**拒推**，只是诊断不同。
    · 可选项期望码不符（例如需要网络却拿不到）⇒ **unverified**；
    · 全符 ⇒ pass。

    ⚠ `fail` 优先：只要有一条是**真判红**，整体就是 fail ——
      环境阻断不得把真缺陷稀释掉。
    """
    def mismatch(r):
        return r["rc"] not in r["expect_rc"]

    hard = [r for r in results
            if mismatch(r) and not r["optional"] and not r.get("env_blocked", False)]
    if hard:
        return "fail"
    soft = [r for r in results
            if mismatch(r) and (r["optional"] or r.get("env_blocked", False))]
    return "unverified" if soft else "pass"


# ---------------------------------------------------------------------------
# 执行
# ---------------------------------------------------------------------------

def _keep_lines(out: str, pats: list[str], n: int = 8) -> str:
    lines = out.strip().splitlines()
    if not lines:
        return "(无输出)"
    if pats:
        hit = [ln for ln in lines if any(p in ln for p in pats)]
        lines = hit if hit else lines
    return "\n".join(lines[-n:])


def _run(argv: list[str], py: str) -> tuple[int, str, str]:
    """返回 (退出码, stdout+stderr, stderr)。

    ⭐ 三样都回传，各有用途：**合并流**给人看（关键行过滤），
      **stderr** 单独留作环境标记的原始出处（`[sandbox]` 那类只出现在 stderr）。
      ⚠ 但环境标记**不只在 stderr** —— `tools/run_tests.py` 的汇总标记走 stdout，
        故分类时读的是**合并流**（见 `cmd_attest`），stderr 只作补充。
    """
    real = [py if a == "{PY}" else a for a in argv]
    try:
        r = subprocess.run(real, cwd=str(ROOT), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=900)
    except (OSError, subprocess.SubprocessError) as exc:
        return 127, f"(跑不动：{exc})", str(exc)
    err = r.stderr or ""
    return r.returncode, (r.stdout or "") + err, err


def _git(args: list[str]) -> tuple[int, str]:
    try:
        r = subprocess.run(["git"] + args, cwd=str(ROOT), capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        return 127, str(exc)
    return r.returncode, (r.stdout or "").strip()


def disk_blob_sha(rel: str) -> str:
    """工作树文件在 git 眼里的 blob 指纹（走 .gitattributes 过滤，不受 CRLF 干扰）。"""
    rc, out = _git(["hash-object", rel])
    return out if rc == 0 else ""


def committed_blob_sha(rel: str) -> str | None:
    rc, out = _git(["rev-parse", f"HEAD:{rel}"])
    return out if rc == 0 and out else None


def cmd_attest(py: str, quiet: bool) -> int:
    text = PLAN_FILE.read_text(encoding="utf-8")
    plan = load_plan(text)

    miss = missing_scripts(plan, ROOT)
    if miss:
        print("✗ 清单引用的脚本在仓库里不存在 ⇒ **硬失败**（清单已腐烂）：")
        for m in miss:
            print(f"    · {m}")
        print(f"\n{VERDICT_MARK} fail")
        return 1

    disk = disk_blob_sha(PLAN_REL)
    bound, bind_note = plan_binding(disk, committed_blob_sha(PLAN_REL))

    results: list[dict] = []
    for c in plan:
        rc, out, err = _run(c["argv"], py)
        # ⭐ 在**合并流**上找标记（run_tests 的汇总标记走 stdout），stderr 作补充。
        reasons = [x for x in (env_block_reason(out), env_block_reason(err)) if x]
        results.append({**c, "rc": rc, "out": out,
                        "env_reason": reasons[0] if reasons else None})
        results[-1]["env_blocked"] = results[-1]["env_reason"] is not None

    inner = compute_verdict(results)
    verdict = inner
    if not bound:
        # 判不定是**下界**：绑不上就不得报 pass（哪怕每条命令都符）。
        verdict = "fail" if inner == "fail" else "unverified"

    if not quiet:
        print("═══ 评审复跑回执（每条：命令 / 退出码 / 关键行）═══")
        for r in results:
            shown = " ".join(r["argv"])
            blocked = r["env_blocked"] and r["rc"] not in r["expect_rc"]
            if r["rc"] in r["expect_rc"]:
                mark = "✓"
            elif blocked:
                mark = "⊘"
            else:
                mark = "△" if r["optional"] else "✗"
            exp = "/".join(str(e) for e in r["expect_rc"])
            print(f"\n{mark} [{r['id']}] 期望码 {exp} · 实得 {r['rc']}"
                  f"{'（可选项）' if r['optional'] else ''}")
            print(f"    {r['why']}")
            print(f"    命令：`{shown}`")
            for ln in _keep_lines(r["out"], r["keep"]).splitlines():
                print(f"      {ln}")
            if blocked:
                print(f"    ⊘ **环境阻断**（不是判据的结论）—— 处置：单独重跑本条")
                print(f"      拦截原文：{r.get('env_reason')}")

    print("\n─── 回执锚点 ───")
    rc_c, commit = _git(["rev-parse", "HEAD"])
    rc_t, tree = _git(["rev-parse", "HEAD^{tree}"])
    print(f"  commit       : {commit if rc_c == 0 else '(取不到)'}")
    print(f"  tree sha     : {tree if rc_t == 0 else '(取不到)'}")
    print(f"  清单 blob 指纹: {disk or '(取不到)'}")
    print(f"  清单绑定      : {'一致' if bound else '不一致'}")
    print(f"                {bind_note}")
    print(f"  条目数        : {len(results)}（必需 "
          f"{sum(1 for r in results if not r['optional'])} / 可选 "
          f"{sum(1 for r in results if r['optional'])}）")
    # ⭐ 把"相符 / 不符"直接给出来：只报条目总数的话，读者无法一眼看出
    #   12 条里有几条真的过了 —— 而这恰恰是回执最该回答的问题。
    _ok_n = sum(1 for r in results if r["rc"] in r["expect_rc"])
    print(f"  期望码相符    : {_ok_n} / {len(results)}"
          f"（不符 {len(results) - _ok_n}）")

    print("\n─── 判决 ───")
    n_hard = 0
    for r in results:
        if r["rc"] in r["expect_rc"]:
            continue
        if r["optional"]:
            print(f"  · {r['id']}：期望 {r['expect_rc']}，实得 {r['rc']}"
                  f" —— 可选项未跑成 ⇒ 判不定")
        elif r["env_blocked"]:
            print(f"  · {r['id']}：期望 {r['expect_rc']}，实得 {r['rc']}"
                  f" —— **环境阻断**（非判据结论）⇒ 判不定；处置：单独重跑本条")
            print(f"      拦截原文：{r.get('env_reason')}")
        else:
            n_hard += 1
            print(f"  · {r['id']}：期望 {r['expect_rc']}，实得 {r['rc']} —— 期望码不符 ⇒ 判红")
    if bound and all(r["rc"] in r["expect_rc"] for r in results):
        print("  · 全部条目期望码相符，且清单与 HEAD 一致")
    if not bound:
        print("  · 清单绑定不成立 ⇒ 判决以下界为准（不得报 pass）")
    if n_hard:
        print(f"  · 其中 {n_hard} 条为**真判红**（未被环境阻断遮掉）")
    print(f"\n{VERDICT_MARK} {verdict}")
    return {"pass": 0, "unverified": 3, "fail": 1}[verdict]


# ---------------------------------------------------------------------------
# 自检
# ---------------------------------------------------------------------------

def selftest() -> int:
    print("═══ review_probe 自检 ═══")
    ok = fail = 0

    def ck(name: str, cond: bool, extra: str = "") -> None:
        nonlocal ok, fail
        if cond:
            ok += 1
            print(f"  ✓ {name}")
        else:
            fail += 1
            print(f"  ✗ {name}{('  ← ' + extra) if extra else ''}")

    def mk(cmds, **top):
        doc = {"commands": cmds}
        doc.update(top)
        return json.dumps(doc, ensure_ascii=False)

    def C(**kw):
        base = {"id": "a", "why": "w", "argv": ["git", "rev-parse", "HEAD"],
                "expect_rc": [0], "keep": []}
        base.update(kw)
        return base

    # ---- 1) 空洞守卫 ----
    try:
        load_plan(mk([]))
        ck("空洞守卫：0 条命令必须硬失败", False, "居然通过了")
    except PlanError as exc:
        ck("空洞守卫：0 条命令 ⇒ 硬失败", "0 条命令" in str(exc))

    # ---- 2) 形状类校验（各配反例）----
    for label, bad, needle in [
        ("非 JSON", "{不是 json", "合法 JSON"),
        ("根不是对象", "[]", "必须是对象"),
        ("缺 commands", '{"x":1}', "commands"),
        ("commands 不是数组", '{"commands":{}}', "commands"),
    ]:
        try:
            load_plan(bad)
            ck(f"形状：{label} ⇒ 报错", False, "没报")
        except PlanError as exc:
            ck(f"形状：{label} ⇒ 报错", needle in str(exc), str(exc)[:60])

    cases = [
        ("缺 id", C(id=""), "缺 `id`"),
        ("id 非字符串", C(id=7), "缺 `id`"),
        ("argv 空", C(argv=[]), "argv"),
        ("argv 含非字符串", C(argv=[1]), "argv"),
        ("expect_rc 空", C(expect_rc=[]), "expect_rc"),
        ("expect_rc 含字符串", C(expect_rc=["0"]), "expect_rc"),
        ("expect_rc 含布尔", C(expect_rc=[True]), "expect_rc"),
        ("keep 非数组", C(keep="x"), "keep"),
        ("optional 非布尔", C(optional=1), "optional"),
    ]
    for label, entry, needle in cases:
        try:
            load_plan(mk([entry]))
            ck(f"形状：{label} ⇒ 报错", False, "没报")
        except PlanError as exc:
            ck(f"形状：{label} ⇒ 报错", needle.replace("`", "") in str(exc).replace("`", ""),
               str(exc)[:60])

    ck("反例配对：合法条目 ⇒ 正常解析（1 条）", len(load_plan(mk([C()]))) == 1)

    try:
        load_plan(mk([C(id="dup"), C(id="dup")]))
        ck("id 重复 ⇒ 报错", False, "没报")
    except PlanError as exc:
        ck("id 重复 ⇒ 报错", "重复" in str(exc))
    ck("反例配对：两个不同 id ⇒ 正常解析（2 条）",
       len(load_plan(mk([C(id="p"), C(id="q")]))) == 2)

    # ---- 3) 引用脚本存在性 ----
    plan_ok = load_plan(mk([C(argv=["{PY}", "tools/preflight.py"])]))
    ck("存在性：真实存在的脚本 ⇒ 无缺失", missing_scripts(plan_ok, ROOT) == [])
    plan_bad = load_plan(mk([C(id="ghost", argv=["{PY}", "tools/_no_such_thing.py"])]))
    m = missing_scripts(plan_bad, ROOT)
    ck("存在性：不存在的脚本 ⇒ 被点出来", len(m) == 1 and "_no_such_thing.py" in m[0])
    plan_dot = load_plan(mk([C(argv=["git", "--foo.py"])]))
    ck("存在性：以 `-` 开头的实参不算脚本路径（反例配对）",
       missing_scripts(plan_dot, ROOT) == [])

    # ---- 4) 清单绑定（纯函数）----
    b, note = plan_binding("abc", "abc")
    ck("绑定：两侧相同 ⇒ ok", b and "一致" in note)
    b, note = plan_binding("abc", "def")
    ck("绑定：两侧不同 ⇒ 不 ok（且说明里给出两个指纹）",
       (not b) and "abc" in note and "def" in note)
    b, note = plan_binding("abc", None)
    ck("绑定：取不到 HEAD 里那份 ⇒ 不 ok（不得读成通过）", (not b) and "取不到" in note)

    # ---- 5) 判决（含反例配对）----
    def R(rc, exp, opt=False, env=False):
        return {"id": "x", "rc": rc, "expect_rc": exp, "optional": opt,
                "env_blocked": env}

    ck("判决：全符 ⇒ pass", compute_verdict([R(0, [0]), R(0, [0])]) == "pass")
    ck("判决：必需项不符 ⇒ fail", compute_verdict([R(0, [0]), R(2, [0])]) == "fail")
    ck("判决：可选项不符 ⇒ unverified（不是 pass）",
       compute_verdict([R(0, [0]), R(128, [0], opt=True)]) == "unverified")
    ck("判决：fail 优先于 unverified（不是被判成判不定）",
       compute_verdict([R(2, [0]), R(128, [0], opt=True)]) == "fail")
    ck("反例配对：期望码写 1 而实得 1 ⇒ **不算不符**（已知非 0 状态须能表达）",
       compute_verdict([R(1, [1])]) == "pass")
    ck("反例配对：期望码写 1 而实得 0 ⇒ 不符（「期望」不是「容忍范围」）",
       compute_verdict([R(0, [1])]) == "fail")

    # ---- 5b) 环境阻断 ≠ 判据判红（本轮实测补的一条）----
    r = env_block_reason("... [safe-delete][SAFE_DELETE_BULK_CONFIRM_REQUIRED] ...")
    ck("环境标记：安全删除钩子 ⇒ 识别为环境阻断", r is not None and "safe-delete" in r)
    r = env_block_reason("[sandbox] 命令被沙箱拦截，以下操作被拒绝：\n"
                         "  - C:\\Users\\x\\.ssh\\config (file-read)")
    ck("环境标记：沙箱拒读 `~/.ssh/config` ⇒ 识别为环境阻断（本轮实测的那一类）",
       r is not None and "sandbox" in r)
    r = env_block_reason("⚠ 其中 2 条是**环境阻断**（沙箱 safe-delete 批量阈值），"
                         "**不是判据结论**：[env-blocked]\n      tools/a.py")
    ck("环境标记：子工具自己汇总的 `[env-blocked]` 标记 ⇒ 也认（标记走 stdout 的情形）",
       r is not None and "env-blocked" in r, str(r))
    r = env_block_reason("  - C:\\Users\\x\\.ssh\\config (file-read)")
    ck("环境标记：只有被拒条目、没有标记行 ⇒ **不**误判（反例配对：形状像不等于有标记）",
       r is None)
    ck("环境标记：stderr 不含标记 ⇒ 不误判（反例配对）",
       env_block_reason("Traceback ... 真错误 ...") is None)
    ck("环境标记：stderr 为空 ⇒ 不误判", env_block_reason("") is None)
    ck("环境标记：回传的是**那一行原文**（回执要能自解释，不能只说「环境问题」）",
       "safe-delete" in (env_block_reason("x [safe-delete] y") or ""))
    ck("判决：不符**且**环境阻断 ⇒ unverified（不是 fail —— 报 fail 会把人送去追假缺陷）",
       compute_verdict([R(1, [0], env=True)]) == "unverified")
    ck("反例配对：不符但**没有**环境标记 ⇒ 仍是 fail（不得拿环境当挡箭牌）",
       compute_verdict([R(1, [0], env=False)]) == "fail")
    ck("反例配对：**期望码相符**且带环境标记 ⇒ pass（进程成功即成功，标记不该反过来染红）",
       compute_verdict([R(0, [0], env=True)]) == "pass")
    ck("fail 优先：一条真判红 + 一条环境阻断 ⇒ fail（环境不得稀释真缺陷）",
       compute_verdict([R(2, [0]), R(1, [0], env=True)]) == "fail")
    ck("环境阻断**永不**升级成通过：全部条目都环境阻断 ⇒ 也只是 unverified",
       compute_verdict([R(1, [0], env=True), R(1, [0], env=True)]) == "unverified")

    # ---- 6) 本条规则自身：真实清单必须合法且脚本齐全 ----
    try:
        real = load_plan(PLAN_FILE.read_text(encoding="utf-8"))
        ck(f"真实清单：合法（{len(real)} 条）", len(real) > 0)
        ck("真实清单：引用的脚本全部存在", missing_scripts(real, ROOT) == [],
           str(missing_scripts(real, ROOT)))
        ck("真实清单：至少一条可选（网络项不得冒充必需项）",
           any(c["optional"] for c in real))
        ck("真实清单：每条都写了 `why`（回执要能自解释）",
           all(c["why"].strip() for c in real))
    except PlanError as exc:
        ck("真实清单：合法", False, str(exc))

    print(f"\n通过 {ok} ／ 失败 {fail}")
    return 0 if fail == 0 else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="评审方独立复跑入口（固定清单 + 回执）")
    ap.add_argument("--attest", action="store_true", help="按清单复跑并打出回执")
    ap.add_argument("--plan-sha", action="store_true", help="只打清单指纹与绑定状态")
    ap.add_argument("--py", default=sys.executable, help="清单里 `{PY}` 的位置用哪个解释器")
    ap.add_argument("--quiet", action="store_true", help="只打回执锚点与判决")
    ap.add_argument("--selftest", action="store_true", help="给本工具自己体检")
    args = ap.parse_args()

    if args.selftest:
        return selftest()

    if args.plan_sha:
        disk = disk_blob_sha(PLAN_REL)
        bound, note = plan_binding(disk, committed_blob_sha(PLAN_REL))
        print(f"清单 blob 指纹: {disk or '(取不到)'}")
        print(f"绑定: {'一致' if bound else '不一致'} —— {note}")
        return 0 if bound else 3

    if args.attest:
        return cmd_attest(args.py, args.quiet)

    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
