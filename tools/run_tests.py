#!/usr/bin/env python
# -*- coding: utf-8 -*-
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
_NAME_CONV = re.compile(r"^(?:_test_.+|selftest_.+)\.py$")

# 上线路径上的判据**必须**真的在跑：它们缺席要**响**，不能静默从套件里消失。
# （这是"下限"不是"定义"——新增判据靠发现，不靠往这里加行。）
REQUIRED = (
    "tools/preflight.py",
    "tools/check_refs.py",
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


def discover() -> tuple[list[Judge], list[str]]:
    judges: list[Judge] = []
    others: list[str] = []
    for base in ("tools", "plugins"):
        for p in sorted((ROOT / base).rglob("*.py")):
            if "__pycache__" in p.parts or ".git" in p.parts:
                continue
            rel = p.relative_to(ROOT).as_posix()
            comments = _head_comments(p)
            mark = interp = None
            for c in comments:
                if (m := _MARK.match(c)):
                    mark = m.group(1)
                if (mi := _INTERP_MARK.match(c)):
                    interp = mi.group(1)
            if mark:
                judges.append(Judge(rel, mark == "selftest", interp, False))
            elif _NAME_CONV.match(p.name):
                judges.append(Judge(rel, False, interp, True))
            else:
                others.append(rel)
    return judges, others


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


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="run_tests.py", description="全量回归（自动发现判据）")
    ap.add_argument("--list", action="store_true", help="只列出发现的判据，不运行")
    ap.add_argument("--timeout", type=int, default=900, help="单条判据超时秒数（默认 900）")
    ap.add_argument("--filter", default="", help="只跑路径含该子串的判据（排查用）")
    args = ap.parse_args(argv)

    judges, others = discover()
    if args.filter:
        judges = [j for j in judges if args.filter in j.rel]
    if args.list:
        for j in judges:
            how = "selftest" if j.selftest else "direct"
            print(f"  {j.rel}  [{how}{' / ' + j.interp if j.interp else ''}]"
                  f"{'（按文件名约定）' if j.by_name else ''}")
        print(f"\n共 {len(judges)} 个判据；未纳入回归 {len(others)} 个 .py")
        return 0

    print("=" * 78)
    print("全量回归（判据由仓库自动发现）")
    print("=" * 78)
    proj, proj_err = _load_proj()

    # ---- 发现面的自检：套件为空 / 必需判据缺席，都必须**响** ----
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
