#!/usr/bin/env python
# -*- coding: utf-8 -*-
# regression: selftest
"""全量回归的**唯一入口** —— 判据由仓库自己发现自己，不靠人手维护清单。

为什么要它（2026-10-01 实测踩到）
---------------------------------
此前"全量回归"依赖一份**手工清单**（散在会话里、skill 里、记忆里）。当天实测
就漏了 3 个（`_test_gpu_lock` / `_test_stall` / `_test_L3_swap`）—— 而**漏跑一个
测试，输出与"全部通过"逐字相同**，人看不出来。手工清单必然漂移，漂移的清单与
没有清单等价。⇒ **清单必须由仓库生成**。

发现规则（三条，都不需要人工列表）
----------------------------------
  1. 文件**真实注释**里声明 `regression: direct` / `regression: selftest`
     → 判据，按声明的方式跑（`selftest` = 追加 `--selftest` 参数）；
  2. 文件名合约定（`_test_*.py` / `selftest_*.py`）→ 判据，直接跑；
  3. 都不满足 → **不是判据**，但会进"未纳入回归"披露清单（**缺席要看得见**）。

解释器
------
· 默认用**托管 python**（零第三方依赖的判据都能跑）；
· 少数判据依赖产线 venv 的库（如 `cv2`）→ 由**文件自己声明** `interpreter: qc`，
  运行器经 `proj.py`（路径唯一真相源）解析解释器 —— 不把机器路径写进仓库；
· 解析不到 → **跳过 + 声明 + rc=3**（环境不符不是"通过"，也不是"失败"）。

退出码：`0` 全绿 ｜ `1` 有判据失败 ｜ `3` 有跳过/判不定（**同样不放行**）
"""
from __future__ import annotations

import argparse
import importlib.util
import re
import subprocess
import sys
import tokenize
from pathlib import Path

HERE = Path(__file__).resolve().parent


def capability_root() -> Path:
    for p in HERE.parents:
        if (p / "proj.py").exists() and (p / "cordis.toml").exists():
            return p
    raise SystemExit("✗ 找不到能力仓库根（需同时有 proj.py 与 cordis.toml）")


ROOT = capability_root()

# 标记只认**文件头**：文档里举例提到标记不算声明（用 tokenize 取真注释，不扫原文）。
HEAD_LINES = 25
_MARK = re.compile(r"^#\s*regression:\s*(direct|selftest)\s*$")
_INTERP_MARK = re.compile(r"^#\s*interpreter:\s*([A-Za-z_][A-Za-z0-9_]*)\s*$")
# `# not-a-test: <理由>` —— 显式声明"这不是判据"。**理由不能为空**：
# 空的理由就是静默豁免（"我说它不是判据"这句话本身没有任何可核对的内容）。
_NOT_A_TEST = re.compile(r"^#\s*not-a-test:\s*(.*)$")
_NAME_CONV = re.compile(r"^(?:_test_.+|selftest_.+)\.py$")

# ⭐ 发现面的**强制声明域**：`tools/` 的**顶层** .py 必须二选一 ——
#   要么是判据（自声明或命名约定），要么显式写 `# not-a-test: 理由`。
#   由来（第七轮复检 · DeepSeek #4 / GLM 建议 3）：改成自动发现之后，
#   发现面自检只覆盖"套件为空 / 关键判据缺席"，**证明不了"新增判据必然被发现"** ——
#   一个没写声明、名字也不合约定的新判据，会**静默缺席**，而漏跑一个判据的输出
#   与"全部通过"逐字相同。
#   ⚠ 边界（如实）：只管 `tools/` 顶层。`plugins/` 下八十余个实现脚本（索引/库/门禁本体）
#     逐个声明不现实，那里仍只**披露计数**。这是覆盖面与可维护性的取舍，不是"已完备"。
_ENFORCE_TOP = ("tools",)

# 上线路径上的判据**必须**真的在跑：它们缺席要**响**，不能静默从套件里消失。
# （这是"下限"不是"定义"——新增判据靠发现，不靠往这里加行。）
REQUIRED = (
    "tools/preflight.py",
    "tools/check_refs.py",
    "tools/run_tests.py",
    "plugins/bootstrap/assets/host-tools/repo-backup/push.py",
)

# `interpreter:` 标记的可选值 → proj.py 里的路径键（解析不出即跳过 + 声明）
_INTERP_KEYS = {"qc": "PYTHON_QC", "vsr": "PYTHON_VSR"}


def _head_comments(p: Path) -> list[str]:
    """文件头 `HEAD_LINES` 行里的**真注释**。

    ⚠ 必须用 `tokenize` 取注释记号，**不能在原文上跑正则**：本文件的文档字符串
      就要举例说明标记长什么样，用正则会把"文档里的示例"读成"真的声明"。
      这与本项目"用 AST 扫字符串常量、不用正则扫原文"是同一条纪律。
    """
    out: list[str] = []
    try:
        with p.open("rb") as fh:
            for tok in tokenize.tokenize(fh.readline):
                if tok.start[0] > HEAD_LINES:
                    break
                if tok.type == tokenize.COMMENT:
                    out.append(tok.string)
    except (tokenize.TokenError, SyntaxError, OSError, UnicodeDecodeError):
        return []
    return out


class Judge:
    __slots__ = ("rel", "selftest", "interp", "by_name")

    def __init__(self, rel: str, selftest: bool, interp: str | None, by_name: bool) -> None:
        self.rel = rel
        self.selftest = selftest
        self.interp = interp
        self.by_name = by_name


def discover(base: Path | None = None) -> tuple[list[Judge], list[str], list[str], list[str]]:
    """扫仓库发现判据。

    返回 `(判据, 未声明为判据也未声明为非判据的, 声明了非判据但**理由为空**的, 其余非判据)`。
    后两项都由调用方**当成错误**处理 —— 它们代表"有人没表态"，而不是"我们已确认它不是判据"。
    """
    root = base or ROOT
    judges: list[Judge] = []
    undeclared: list[str] = []
    empty_reason: list[str] = []
    others: list[str] = []
    for base_name in ("tools", "plugins"):
        d = root / base_name
        if not d.is_dir():
            continue
        for p in sorted(d.rglob("*.py")):
            if "__pycache__" in p.parts or ".git" in p.parts:
                continue
            rel = p.relative_to(root).as_posix()
            comments = _head_comments(p)
            mark = interp = None
            none_reason: str | None = None
            for c in comments:
                if (m := _MARK.match(c)):
                    mark = m.group(1)
                if (mi := _INTERP_MARK.match(c)):
                    interp = mi.group(1)
                if (mn := _NOT_A_TEST.match(c)):
                    none_reason = mn.group(1)
            if mark:
                judges.append(Judge(rel, mark == "selftest", interp, False))
            elif _NAME_CONV.match(p.name):
                judges.append(Judge(rel, False, interp, True))
            elif none_reason is not None:
                # 声明了"非判据"却没写理由 ⇒ 静默豁免，与没声明同样报错
                (empty_reason if not none_reason.strip() else others).append(rel)
            else:
                parts = Path(rel).parts
                (undeclared if (len(parts) == 2 and parts[0] in _ENFORCE_TOP)
                 else others).append(rel)
    return judges, undeclared, empty_reason, others


def _load_proj() -> tuple[object | None, str]:
    """路径真相源 `proj.py` → (模块 或 None, 失败说明)。

    ⚠ 两点都不是可选的：
      ① **异常不许吞**：解析失败时"为什么"必须打出来，否则"跳过"就变成一个
         没有任何信息的黑洞（本项目把「静默」列为反复踩的同一类坑）。
      ② **仓库根要进 `sys.path`**：`proj.py` 会 import 同仓库的模块，而以脚本方式
         运行时 `sys.path[0]` 是 `tools/` 而不是仓库根 —— 只有 `python -c` / REPL
         才恰好等于 cwd（所以"手动试一次是好的"并不能证明它在运行器里也好）。
    """
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    spec = importlib.util.spec_from_file_location("_proj_for_tests", ROOT / "proj.py")
    if spec is None or spec.loader is None:
        return None, "proj.py 无法构造 loader"
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
    except BaseException as exc:  # noqa: BLE001 —— 项目不在时 proj.py 按设计会退出
        return None, f"{type(exc).__name__}: {exc}"
    return mod, ""


def resolve_interp(name: str | None, proj, proj_err: str) -> tuple[str | None, str]:
    """→ (解释器路径 或 None, 说明)。None 表示**判不定**，调用方须跳过并声明。"""
    if not name:
        return sys.executable, "托管 python"
    key = _INTERP_KEYS.get(name)
    if key is None:
        return None, f"未知的解释器标记 `{name}`（可选：{'/'.join(_INTERP_KEYS)}）"
    if proj is None:
        return None, f"需要 `{name}` 解释器，但 proj.py 解析不了（{proj_err}）"
    exe = getattr(proj, key, None)
    if not exe:
        return None, f"proj.py 里没有 {key}"
    if not Path(str(exe)).exists():
        return None, f"{key} 指向的解释器不存在：{exe}"
    return str(exe), f"proj.{key}"


def run_one(j: Judge, py: str, timeout: int) -> tuple[int, str]:
    cmd = [py, str(ROOT / j.rel)] + (["--selftest"] if j.selftest else [])
    try:
        # ⚠ 进程内取 returncode，不经过 shell/管道：
        #   用 `cmd | head; $?` 量到的是 head 的退出码（恒 0）—— 本项目真踩过。
        r = subprocess.run(cmd, cwd=str(ROOT), capture_output=True,
                           text=True, encoding="utf-8", errors="replace",
                           timeout=timeout)
    except subprocess.TimeoutExpired:
        return 1, f"超时（>{timeout}s）"
    tail = [ln for ln in (r.stdout or "").strip().splitlines()
            if re.search(r"通过|失败|PASS|FAIL|rc=|✗|错误|Error|Traceback", ln)]
    return r.returncode, " ｜ ".join(tail[-2:])[:160]


def cmd_selftest() -> int:
    """给**发现面**自己做体检 —— 四条分类规则每条都要能证明它会判对，也会判错。

    ⭐ 为什么必须有（第七轮复检 · DeepSeek #4 / GLM 建议 3）：
      "判据改为自动发现"本身也是一个判据。它若只认自声明，那么**忘了声明**的新判据
      会静默缺席 —— 而漏跑一个判据的输出与"全部通过"**逐字相同**。
      ⇒ 这里在**临时目录**里造出四种样本（不碰真实仓库），逐条断言分类结果。
    """
    import tempfile

    ok = bad = 0

    def ck(name: str, cond: bool, extra: str = "") -> None:
        nonlocal ok, bad
        if cond:
            ok += 1
            print(f"  ✓ {name}")
        else:
            bad += 1
            print(f"  ✗ {name}　{extra}")

    print("═══ run_tests 发现面自检 ═══")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "tools").mkdir()
        (root / "plugins").mkdir()

        def w(rel: str, header_lines: list[str], body: str = "print('hi')\n") -> None:
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("# -*- coding: utf-8 -*-\n" + "".join(
                ln + "\n" for ln in header_lines) + body, encoding="utf-8")

        w("tools/self_declared.py", ["# regression: direct"])
        w("tools/self_selftest.py", ["# regression: selftest"])
        w("tools/_test_by_name.py", [])                       # 命名约定
        w("tools/selftest_named.py", [])                      # 命名约定
        w("tools/declared_not.py", ["# not-a-test: 一次性迁移脚本，无判据语义"])
        w("tools/declared_not_empty.py", ["# not-a-test:"])   # 空理由 ⇒ 必须报
        w("tools/never_said_anything.py", [])                 # 无声明 ⇒ 必须报
        w("tools/doc_only.py", [])                            # 只在**文档字符串**里提标记
        (root / "tools" / "doc_only.py").write_text(
            '"""示例：本文件如果写 regression: direct 会怎样（这里只是**举例**）。"""\n'
            "print('hi')\n", encoding="utf-8")
        w("plugins/whatever.py", [])                          # plugins 下不强制

        judges, undeclared, empty_reason, others = discover(base=root)
        rels = {j.rel for j in judges}

        ck("① 自声明 direct → 判据、且不走 selftest 模式",
           "tools/self_declared.py" in rels
           and not next(j for j in judges if j.rel == "tools/self_declared.py").selftest)
        ck("② 自声明 selftest → 判据、走 --selftest 模式",
           next((j for j in judges if j.rel == "tools/self_selftest.py"), None) is not None
           and next(j for j in judges if j.rel == "tools/self_selftest.py").selftest)
        ck("③ 命名约定（_test_ / selftest_）→ 判据、并标记为「靠约定进来」",
           {"tools/_test_by_name.py", "tools/selftest_named.py"} <= rels
           and all(next(j for j in judges if j.rel == r).by_name
                   for r in ("tools/_test_by_name.py", "tools/selftest_named.py")))
        ck("④ `# not-a-test: 理由` → **不是**判据，也不报错",
           "tools/declared_not.py" in others
           and "tools/declared_not.py" not in undeclared)
        ck("⑤ 反向自检：**没声明**的 tools 顶层脚本必须被报出来（否则漏跑无声）",
           "tools/never_said_anything.py" in undeclared)
        ck("⑥ 反向自检：`# not-a-test:` **理由为空**必须被报出来（空理由 = 静默豁免）",
           "tools/declared_not_empty.py" in empty_reason)
        ck("⑦ 反向自检：**文档字符串里**提标记不算声明"
           "（用词法记号取真注释，不扫原文）",
           "tools/doc_only.py" in undeclared)
        ck("⑧ 边界如实：`plugins/` 下的实现脚本不强制声明（只披露）",
           "plugins/whatever.py" in others and "plugins/whatever.py" not in undeclared)

        # 反向自检的**反向**：以上每条都依赖 discover 真的在分类，而不是恒定返回同一组
        ck("⑨ 反向自检：分类结果**非空且分得开**（不是「什么都判成判据」）",
           len(judges) >= 4 and len(undeclared) == 2 and len(empty_reason) == 1,
           f"判据 {len(judges)} / 未声明 {len(undeclared)} / 空理由 {len(empty_reason)}")

    # ---- 真实仓库上的两条：套件非空 + 上线路径判据在册 ----
    real, r_und, r_empty, _ = discover()
    ck("真实仓库：发现到的判据非空（空套件会让「全绿」变成空话）", len(real) > 0, str(len(real)))
    ck("真实仓库：上线路径判据全部在册（缺席必须响）",
       not [r for r in REQUIRED if r not in {j.rel for j in real}],
       str([r for r in REQUIRED if r not in {j.rel for j in real}]))
    ck("真实仓库：没有未表态的 tools 顶层脚本", not r_und and not r_empty,
       "未声明 " + str(r_und) + " / 空理由 " + str(r_empty))

    print(f"\n通过 {ok} ／ 失败 {bad}")
    return 1 if bad else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="run_tests.py", description="全量回归（自动发现判据）")
    ap.add_argument("--list", action="store_true", help="只列出发现的判据，不运行")
    ap.add_argument("--timeout", type=int, default=900, help="单条判据超时秒数（默认 900）")
    ap.add_argument("--filter", default="", help="只跑路径含该子串的判据（排查用）")
    ap.add_argument("--selftest", action="store_true",
                    help="给**发现面**自己做体检（自声明/命名约定/未声明/空理由 是否真的判得对）")
    args = ap.parse_args(argv)

    if args.selftest:
        return cmd_selftest()

    judges, undeclared, empty_reason, others = discover()
    if args.filter:
        judges = [j for j in judges if args.filter in j.rel]
    if args.list:
        for j in judges:
            how = "selftest" if j.selftest else "direct"
            print(f"  {j.rel}  [{how}{' / ' + j.interp if j.interp else ''}]"
                  f"{'（按文件名约定）' if j.by_name else ''}")
        print(f"\n共 {len(judges)} 个判据；未纳入回归 {len(others)} 个 .py"
              f"；**未表态** {len(undeclared)} 个")
        return 0

    print("=" * 78)
    print("全量回归（判据由仓库自动发现）")
    print("=" * 78)
    proj, proj_err = _load_proj()

    # ---- 发现面的自检一：没人表过态的脚本，必须**响** ----
    # ⚠ 这是第七轮复检（DeepSeek #4 / GLM 建议 3）指出的漏跑面：
    #   "自动发现"若只认自声明，那么**忘了声明**的新判据会静默缺席 ——
    #   而漏跑一个判据的输出与"全部通过"逐字相同。
    #   ⇒ `tools/` 顶层强制二选一：判据，或 `# not-a-test: <理由>`（理由不得为空）。
    if undeclared or empty_reason:
        print("✗ 有脚本**没表态**（既不是判据、也没声明不是判据）：")
        for r in undeclared:
            print(f"    {r}   ← 补 `# regression: direct|selftest` 或 `# not-a-test: <理由>`")
        for r in empty_reason:
            print(f"    {r}   ← `# not-a-test:` 的理由是**空的**（空理由 = 静默豁免）")
        print("  ⇒ 拒判：不表态就无法区分「它不是判据」与「我忘了声明」")
        return 3

    # ---- 发现面的自检二：套件为空 / 必需判据缺席 ----
    if not judges:
        print("✗ 发现到 0 个判据 —— 这不是通过，是发现规则坏了（拒判）")
        return 3
    missing = [r for r in REQUIRED if r not in {j.rel for j in judges}]
    if missing:
        print("✗ 上线路径上的判据**不在套件里**（不许静默缺席）：")
        for r in missing:
            print(f"    {r}")
        return 3

    n_pass = n_fail = n_skip = 0
    for j in judges:
        py, why = resolve_interp(j.interp, proj, proj_err)
        if py is None:
            n_skip += 1
            print(f"  ⊘ {j.rel:<58} 跳过：{why}")
            continue
        rc, tail = run_one(j, py, args.timeout)
        if rc == 0:
            n_pass += 1
        else:
            n_fail += 1
        print(f"  {'✓' if rc == 0 else '✗'} {j.rel:<58} rc={rc}  {tail}")
        if j.interp:
            print(f"      （解释器 {why}）")

    # ---- 披露：靠"文件名约定"进来的，要说出来 ----
    by_name = [j.rel for j in judges if j.by_name]
    if by_name:
        print(f"\n· 以下 {len(by_name)} 个判据靠**文件名约定**进入套件（未写 regression 标记）：")
        for r in by_name:
            print(f"      {r}")
    # ---- 披露：没进套件的脚本（缺席要看得见，但不刷屏）----
    top_others = [r for r in others if r.startswith("tools/")]
    print(f"\n· 未纳入回归：`tools/` 下 {len(top_others)} 个 / `plugins/` 下 "
          f"{len(others) - len(top_others)} 个 .py（非判据脚本，如索引/库/工具）")
    if top_others:
        print("      " + "、".join(top_others))

    print("\n" + "─" * 78)
    print(f"通过 {n_pass} ／ 失败 {n_fail} ／ 跳过 {n_skip}　（共 {len(judges)} 个判据）")
    if n_fail:
        print("→ rc=1：有判据失败，**不放行**")
        return 1
    if n_skip:
        print("→ rc=3：有判据被跳过（环境不符）—— **同样不当作通过**")
        return 3
    print("→ rc=0：全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
