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
import json
import re
import subprocess
import sys
import tokenize
from pathlib import Path

HERE = Path(__file__).resolve().parent
# 同目录的 `_walk` 是本仓库**唯一**的源码枚举入口（排除只看 ROOT 的相对路径）。
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from _walk import iter_py  # noqa: E402  （必须在 sys.path 调整之后）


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

# ⭐ **机器可读**的「环境阻断」标记（2026-10-01 补）。
#   `env_blocked` 那段提示是**散文**，只负责给人看；下游（例如 `tools/review_probe.py`
#   的评审复跑回执）**不该靠匹配散文**来分类"环境不让干活"还是"判据判红了" ——
#   散文改一个字就会静默失配（本项目在别处栽过这种"靠措辞对齐"的坑）。
#   ⇒ 两者配对：这个稳定 token 给机器，散文给人。
#   ⚠ 语义边界：它**只**表示"这一类失败不是判据结论"，**不**表示通过 ——
#     退出码仍是 1（fail-closed），下游据此最多降到"判不定"。
ENV_BLOCKED_MARK = "[env-blocked]"


def env_blocked_report(names: list[str]) -> str:
    """把"环境阻断"汇成一段可打印文本。

    ⭐ 抽成函数是为了**能被自检直接断言** —— 直接写在 `main()` 里就只能靠读源码相信它，
      而"源码里写了"和"实际跑出来是那样"是本项目反复栽过的两回事。
    """
    lines = [f"⚠ 其中 {len(names)} 条是**环境阻断**（沙箱 safe-delete 批量阈值），"
             f"**不是判据结论**：{ENV_BLOCKED_MARK}"]
    lines += [f"      {r}" for r in names]
    lines.append("  处置：**逐条单独重跑**（同一轮累计删除数回落即可）；"
                 "若单独重跑仍失败，那才是真缺陷。")
    return "\n".join(lines)

# ⭐ 发现面的**强制声明域**：`tools/` 的**顶层** .py 必须二选一 ——
#   要么是判据（自声明或命名约定），要么显式写 `# not-a-test: 理由`。
#   由来（第七轮复检 · DeepSeek #4 / GLM 建议 3）：改成自动发现之后，
#   发现面自检只覆盖"套件为空 / 关键判据缺席"，**证明不了"新增判据必然被发现"** ——
#   一个没写声明、名字也不合约定的新判据，会**静默缺席**，而漏跑一个判据的输出
#   与"全部通过"逐字相同。
#   ⚠ 边界（如实）：只管 `tools/` 顶层。
_ENFORCE_TOP = ("tools",)

# ⭐⭐ **判据形状**的文件名 —— 即使在 `plugins/` 深处，也**必须表态**。
#   由来（第八轮复检 · 混元#3 / DeepSeek#5，两家）：上面那条只管 `tools/` 顶层，
#   `plugins/` 下只"披露计数" ⇒ 新加一个 `gate_*/check_*/audit_*/verify_*/guard_*`
#   形状的判据、却既没声明也没进套件时，它会**静默缺席**
#   —— 而漏跑一个判据的输出与"全部通过"逐字相同。
#   ⚠ 为什么不给那二十余个门禁本体**逐个加** `# not-a-test:` 注释：
#     它们是**产线门禁本体**，改源码会动到门禁指纹与派生新鲜度 ——
#     那属于**停线窗口**的事，不该夹在一次推送里做（本项目反复警惕"顺手改生产件"）。
#   ⇒ **零改动**方案：一份清单 `tools/test_manifest.json`，逐条登记
#     "为什么这个判据形状的文件不在回归套件里"（理由不得为空）。
#     · 判据形状、未进套件、又没登记 ⇒ **拒判**（rc=3）
#     · 登记了但理由是空的 ⇒ **拒判**（空理由 = 静默豁免）
#     · 条目指向不存在的文件 ⇒ **拒判**（清单漂了）
_JUDGE_SHAPE = re.compile(
    r"(?:^_test_|^selftest_|_test\.py$|^gate_|_gate\.py$|^check_|_check\.py$"
    r"|^audit|_audit\.py$|^verify|_verify\.py$|^guard|_guard\.py$)", re.I)
MANIFEST_REL = "tools/test_manifest.json"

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
        for p in iter_py(root, (base_name,)):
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


def judge_shape_gaps(base: Path | None = None
                     ) -> tuple[list[str], list[str], list[str]]:
    """判据形状、但**没进套件**的脚本 → `(未登记, 理由为空, 清单孤儿)`。

    三类都按**错误**处理（rc=3），不是披露 —— 前两类是"有人没表态"，
    第三类是"清单指着不存在的文件"（清单已漂移，与没有清单等价）。
    """
    root = base or ROOT
    in_suite = {j.rel for j in discover(root)[0]}
    entries: dict[str, str] = {}
    try:
        raw = json.loads((root / MANIFEST_REL).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = None
    if isinstance(raw, list):
        for e in raw:
            if isinstance(e, dict) and set(e) == {"path", "why"}:
                entries[str(e["path"])] = str(e["why"])
    undisclosed: list[str] = []
    empty: list[str] = []
    present: set[str] = set()
    for base_name in ("tools", "plugins"):
        d = root / base_name
        if not d.is_dir():
            continue
        for p in iter_py(root, (base_name,)):
            rel = p.relative_to(root).as_posix()
            present.add(rel)
            if rel in in_suite or not _JUDGE_SHAPE.search(p.name):
                continue
            if rel not in entries:
                undisclosed.append(rel)
            elif not entries[rel].strip():
                empty.append(rel)
    orphans = sorted(e for e in entries if e not in present)
    return undisclosed, empty, orphans


# ---------------------------------------------------------------------------
# ⭐⭐ 元断言普查（第十四轮复检 · 智谱GLM-1 / 建议2）：**可重复判据**，非一次性动作
# ---------------------------------------------------------------------------
# 由来：用例若用**替身/桩**替换真实依赖，就必须有一条断言去证"上一条用例**真的走过了
#   替身**"。缺了它，替身一旦失效（改名、被绕过、条件不成立），用例会静默测到**别的通道**
#   而照样判过 —— 与 3.2 记下的同型缺陷（判据测的不是它声称的那条）完全同型。
#   上一轮只对**一条**补了元断言，其余用例是否同型**未逐一复核** ⇒ 本轮改为普查。
#
# ⚠⚠ **旁观者效应（如实登记，不靠"看起来没命中"自证）**：本函数所在的
#   `tools/run_tests.py` **自身必然**含有 `_STUB_MARK` 的字面样本（就是下面这条正则）
#   以及 `元断言` 字样 ⇒ 它会被本判据判为**合规**，而不是被漏掉。这不是豁免：
#   该文件确实也有元断言用例（⑲ 族）。把它写在这里，是为了让"实现者出现在自己的样本里"
#   这件事是**公开的**，而不是一个没人知道的盲点。
_STUB_MARK = re.compile(
    r"globals\(\)\s*\[|monkeypatch|\.subprocess\s*=|SimpleNamespace|_stub\b")
_META_MARK = re.compile(r"元断言")


def meta_assertion_gaps(base: Path | None = None) -> list[str]:
    """返回「用了替身、却一条元断言都没有」的判据文件（相对路径，已排序）。

    受检面 = `discover()` 发现到的**判据**（与套件同源，避免"扫了一套、跑的是另一套"）。
    """
    root = base or ROOT
    gaps: list[str] = []
    for j in discover(root)[0]:
        p = root / j.rel
        try:
            text = p.read_text(encoding="utf-8")
        except OSError:
            gaps.append(j.rel)          # 读不到 ⇒ 判不了 ⇒ 按缺口计（fail-closed）
            continue
        if _STUB_MARK.search(text) and not _META_MARK.search(text):
            gaps.append(j.rel)
    return sorted(gaps)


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
    lines = (r.stdout or "").strip().splitlines()
    errs = (r.stderr or "").strip().splitlines()
    # ⭐⭐ **环境阻断 ≠ 判据结论**（2026-10-01 实测，一次排查耗时很长的假红）：
    #   本机沙箱的删除钩子在**同一轮内累计删除超过阈值**（`scope:"turn"`，本机 50）
    #   之后会拦截后续删除，报 `[safe-delete][SAFE_DELETE_BULK_CONFIRM_REQUIRED]`。
    #   判据若需要清临时文件 / 清产出的目录，就会被**拦在半路** ⇒ 表现成"判据失败"。
    #   ⚠ 症状极具误导性：**单独跑通过、连着跑失败，且每次挂的判据还不一样**
    #     （取决于谁先撞上阈值）⇒ 极易被当成"代码有并发缺陷"去查，查不到。
    #   ⭐ 处理：**标注出来**，但仍计为失败（fail-closed）——
    #     "被环境阻断"与"判不定"一样，**绝不许读成通过**。处置是"单独重跑"。
    if any("[safe-delete]" in ln for ln in errs):
        detail = next((ln for ln in errs if "[safe-delete]" in ln), "")
        return r.returncode, ("⚠ **环境阻断**（非判据结论，勿据此改代码）："
                              "沙箱 safe-delete 批量删除阈值拦住了本判据的清理动作"
                              "　｜ 处置：**单独重跑本条**；仍失败才是真缺陷"
                              f"　｜ {detail[:110]}")
    tail = [ln for ln in lines
            if re.search(r"通过|失败|PASS|FAIL|rc=|✗|错误|Error|Traceback|超时", ln)]
    if r.returncode == 0:
        return r.returncode, " ｜ ".join(tail[-2:])[:160]
    # ⭐ 失败时必须给**原因**，不是给"最后两条含'失败'字样的行"：
    #   旧实现只取 `tail[-2:]`，而**通过的**用例名字里也常含「失败」二字
    #   （如「探不到 ⇒ 硬失败」），于是失败摘要会显示两条**绿**用例 ——
    #   排查时被它带偏过。⇒ 优先给**第一条 ✗**（那才是原因），再补末行。
    # ⚠⚠ 且**崩掉的判据根本没有 ✗ 行** —— traceback 走 **stderr**。
    #   只看 stdout 会再次显示绿行（我在同一处连续栽了两次）⇒ 两侧都扫。
    bad = [ln for ln in lines + errs if "✗" in ln or "Traceback" in ln]
    if bad:
        head = bad[0]
        last = bad[-1] if len(bad) > 1 else (tail[-1:] or [""])[0]
        return r.returncode, " ｜ ".join([head, last] if last != head else [head])[:200]
    if tail:
        return r.returncode, " ｜ ".join(tail[-2:])[:200]
    # ⭐⭐ 连一行摘要都摘不出来 ⇒ **明说这件事**。
    #   否则失败行显示为空，看起来像「没有原因」—— 读者会以为判据没说话。
    note = f"⚠ 判据 rc={r.returncode} 但无摘要行（stdout {len(lines)} 行 / stderr {len(errs)} 行）"
    if errs:
        note += "：" + errs[-1][:120]
    elif lines:
        note += "：末行 " + lines[-1][:100]
    return r.returncode, note[:200]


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
        ck("⑧ 边界如实：`plugins/` 下的**非判据形状**实现脚本不强制声明（只披露）",
           "plugins/whatever.py" in others and "plugins/whatever.py" not in undeclared)
        # 反向自检的**反向**：以上每条都依赖 discover 真的在分类，而不是恒定返回同一组
        ck("⑨ 反向自检：分类结果**非空且分得开**（不是「什么都判成判据」）",
           len(judges) >= 4 and len(undeclared) == 2 and len(empty_reason) == 1,
           f"判据 {len(judges)} / 未声明 {len(undeclared)} / 空理由 {len(empty_reason)}")

        # ---- 判据形状（不论在哪个目录）必须表态：清单机制 ----
        w("plugins/some-plugin/gate_thing.py", [])            # 判据形状、未登记 ⇒ 必须报
        w("plugins/some-plugin/check_other.py",
          ["# not-a-test: 产线内联检查，需素材路径才能跑"])     # 形状 + 注释 ⇒ discover 归 others，
        #  但**清单机制**看的是"进没进套件"，注释不解决问题 ⇒ 仍需登记
        (root / MANIFEST_REL).parent.mkdir(parents=True, exist_ok=True)
        (root / MANIFEST_REL).write_text(json.dumps([
            {"path": "plugins/some-plugin/check_other.py", "why": "由流程内联调用"},
            {"path": "plugins/some-plugin/gone.py", "why": "已删除的文件（孤儿条目）"},
        ], ensure_ascii=False), encoding="utf-8")
        gaps, gap_empty, orphans = judge_shape_gaps(base=root)
        ck("⑩ 反向自检：**判据形状**（gate_*）却未进套件也没登记 ⇒ 报出来",
           "plugins/some-plugin/gate_thing.py" in gaps, str(gaps))
        ck("⑪ 清单已登记 ⇒ 不再报（证明 ⑩ 不是「凡是 gate 都报」的恒真判据）",
           "plugins/some-plugin/check_other.py" not in gaps, str(gaps))
        ck("⑫ 反向自检：清单条目指向**不存在的文件** ⇒ 报出来（清单漂了）",
           "plugins/some-plugin/gone.py" in orphans, str(orphans))
        # 空理由：把 ⑪ 那条的理由清空，必须立刻从"已登记"翻成"违规"
        (root / MANIFEST_REL).write_text(json.dumps([
            {"path": "plugins/some-plugin/check_other.py", "why": "  "},
        ], ensure_ascii=False), encoding="utf-8")
        _g2, _ge2, _o2 = judge_shape_gaps(base=root)
        ck("⑬ 反向自检：清单里的理由为**空** ⇒ 报出来（空理由 = 静默豁免）",
           "plugins/some-plugin/check_other.py" in _ge2, str(_ge2))

    # ---- 真实仓库上的两条：套件非空 + 上线路径判据在册 ----
    real, r_und, r_empty, _ = discover()
    ck("真实仓库：发现到的判据非空（空套件会让「全绿」变成空话）", len(real) > 0, str(len(real)))
    ck("真实仓库：上线路径判据全部在册（缺席必须响）",
       not [r for r in REQUIRED if r not in {j.rel for j in real}],
       str([r for r in REQUIRED if r not in {j.rel for j in real}]))
    ck("真实仓库：没有未表态的 tools 顶层脚本", not r_und and not r_empty,
       "未声明 " + str(r_und) + " / 空理由 " + str(r_empty))
    r_gaps = judge_shape_gaps()
    ck("真实仓库：判据形状的脚本**全部已表态**（漏登记 / 空理由 / 孤儿条目 均为 0）",
       not any(r_gaps), f"未登记 {len(r_gaps[0])} / 空理由 {len(r_gaps[1])} / 孤儿 {len(r_gaps[2])}")

    # ---- ⭐ 枚举口径：ROOT 落在名为 `.git` 的目录下时**不得被滤空** ----
    #   2026-10-01 真缺陷：两处扫描原用**绝对** path parts 排除 `.git`；而权威口径用的
    #   临时工作树就在 `<仓库>/.git/<名字>` ⇒ 整棵树被滤掉 ⇒ 旧输出「通过 0 ／ 失败 0」，
    #   与"全部通过"逐字同形。这里造同构样本，并配**反例配对**（证明旧判法确实会滤空）。
    with tempfile.TemporaryDirectory() as td2:
        g = Path(td2) / ".git" / "wt"
        (g / "tools").mkdir(parents=True)
        (g / "plugins").mkdir()
        (g / "tools" / "_test_inside.py").write_text("print('hi')\n", encoding="utf-8")
        (g / "plugins" / "gate_inside.py").write_text("print('hi')\n", encoding="utf-8")
        j2, _u2, _e2, _o2 = discover(base=g)
        ck("⑭ 反向自检：ROOT 落在 `<…>/.git/<名字>` 下时**仍然枚举得到**"
           "（旧实现整棵树被滤空 ⇒「通过 0 ／ 失败 0」）",
           "tools/_test_inside.py" in {j.rel for j in j2}, f"发现 {[j.rel for j in j2]}")
        _naive_kept = [p for p in (g / "tools").rglob("*.py") if ".git" not in p.parts]
        ck("⑮ 反例配对：同一棵树用**绝对路径**判排除，**留下**的是 0 个"
           "（旧判法 ⇒ 整棵树被滤空，证明 ⑭ 不是恒真）",
           _naive_kept == [], str([p.name for p in _naive_kept]))
        # 反向的另一半：仓库**内部**的 `.git/` 子树仍要被排除（修一条不得放开另一条）
        (g / ".git" / "hooks").mkdir(parents=True, exist_ok=True)
        (g / ".git" / "hooks" / "sneaky.py").write_text("print('hi')\n", encoding="utf-8")
        _got = {p.relative_to(g).as_posix() for p in iter_py(g)}
        ck("⑯ 反向自检：仓库**内部**的 `.git/` 子树仍被排除（不得为了修 ⑭ 而放开）",
           ".git/hooks/sneaky.py" not in _got and "tools/_test_inside.py" in _got,
           str(sorted(_got)))

    # ---- ⭐ 空洞守卫的**端到端**验证（走真子进程，不只看谓词）----
    #   旧行为：枚举被滤空 ⇒「通过 0 ／ 失败 0」，与"全部通过"逐字同形。
    #   这里造一棵"有根标记、但 `tools/` 与 `plugins/` 全空"的树，把运行器（连同它的
    #   枚举模块）拷进去跑 —— 断言 rc=3，而不是静默成功。
    with tempfile.TemporaryDirectory() as td4:
        r4 = Path(td4)
        (r4 / "proj.py").write_text("x = 1\n", encoding="utf-8")
        (r4 / "cordis.toml").write_text("", encoding="utf-8")
        (r4 / "tools").mkdir()
        (r4 / "plugins").mkdir()
        # ⚠ 拷贝件必须放在根的**子目录**里：`capability_root()` 从 `HERE.parents` 向上找，
        #   而 `Path.parents` **不含自身** ⇒ 摆在根目录下的脚本会"找不到仓库根"。
        #   这个子目录本身不在 `tools/`/`plugins/` 下，故不会被发现面枚举到。
        sub = r4 / "_runner"
        sub.mkdir()
        for name in ("run_tests.py", "_walk.py"):
            # `_walk.py` 必须用**原名**（它被 `from _walk import iter_py` 按名字导入）；
            # 运行器本身可以改名（没人按名字导入它）。
            dst = "_walk.py" if name == "_walk.py" else "_copy_run_tests.py"
            (sub / dst).write_text((HERE / name).read_text(encoding="utf-8"), encoding="utf-8")
        _pr = subprocess.run([sys.executable, str(sub / "_copy_run_tests.py")],
                             capture_output=True, text=True,
                             encoding="utf-8", errors="replace")
        ck("⑰ 空洞守卫**端到端**：`tools/`+`plugins/` 一个 .py 都没有 ⇒ rc=3"
           "（旧行为是静默打印「通过 0 ／ 失败 0」）",
           _pr.returncode == 3,
           f"rc={_pr.returncode} / {((_pr.stdout or '') + (_pr.stderr or '')).strip()[-90:]}")

    # ---- ⑱ 环境阻断报告：**机器人可读标记**必须真的出现在那段文本里 ----
    #   由来（2026-10-01 实测）：下游（评审复跑回执）要区分"环境不让干活"与"判据判红"，
    #   若靠匹配那句**散文**，改一个字就静默失配。故给一个稳定 token，并在此断言它真在。
    _rep = env_blocked_report(["tools/x.py", "plugins/y.py"])
    ck("⑱ 环境阻断报告里带**机器可读标记**（下游不得靠匹配散文分类）",
       ENV_BLOCKED_MARK in _rep, _rep[:90])
    ck("⑱ 反例配对：报告里同时**逐条列出**被阻断的判据（点名，不是只说「有 N 条」）",
       "tools/x.py" in _rep and "plugins/y.py" in _rep, _rep[:120])
    ck("⑱ 反例配对：报告里写明**处置**（逐条单独重跑），否则读的人无从下手",
       "单独重跑" in _rep, _rep[-90:])
    ck("⑱ 反例配对：报告**不得**把这一类说成通过（标记只表示「不是判据结论」）",
       "通过" not in _rep, _rep[:90])

    # ---- ⑲ ⭐ 元断言普查：把它做成**可重复判据**，而不是一次性动作 ----
    #   由来（第十四轮复检 · 智谱GLM-1 / 建议2）：上一轮只对**一条**补了元断言，
    #   其余用例是否同型**未逐一复核**。这里改为"凡用替身者必带元断言"的常驻判据。
    with tempfile.TemporaryDirectory() as td5:
        r5 = Path(td5)
        (r5 / "tools").mkdir()
        (r5 / "plugins").mkdir()
        _j5 = r5 / "tools" / "_test_stub_sample.py"
        _j5.write_text("# regression: selftest\n"
                       "import types\n"
                       "mod.subprocess = types.SimpleNamespace(run=lambda *a, **k: None)\n",
                       encoding="utf-8")
        ck("⑲ 反向自检：有替身、无元断言 ⇒ **报出来**"
           "（替身一失效，用例会静默测到别的通道而照样判过）",
           "tools/_test_stub_sample.py" in meta_assertion_gaps(base=r5),
           str(meta_assertion_gaps(base=r5)))
        _j5.write_text("# regression: selftest\n"
                       "import types\n"
                       "mod.subprocess = types.SimpleNamespace(run=lambda *a, **k: None)\n"
                       "ck('元断言：上一条确实走过替身', True)\n",
                       encoding="utf-8")
        ck("⑲ 反例配对：同一文件补上元断言 ⇒ **不再**报（证明上一条不是恒真）",
           "tools/_test_stub_sample.py" not in meta_assertion_gaps(base=r5),
           str(meta_assertion_gaps(base=r5)))

    # ⭐ 元断言（旁观者效应如实化）：本普查的实现者**确实**命中替身标记 ⇒ 它在受检面内，
    #   「无缺口」不是靠"跳过实现者自己"得来的。若标记正则哪天失效，这里会**先响**。
    ck("⑲ 元断言：本普查文件**确实命中替身标记**（证明受检面真的覆盖到实现者，"
       "「无缺口」不是靠跳过它得来的）",
       bool(_STUB_MARK.search((HERE / "run_tests.py").read_text(encoding="utf-8"))),
       "对照：本文件正文里就写着 _STUB_MARK 的正则样本")
    _rjudges = [j.rel for j in discover()[0]]
    ck("⑲ 真实仓库：元断言普查覆盖到判据面（受检 > 0，否则「无缺口」是空话）",
       len(_rjudges) > 0, f"受检 {len(_rjudges)} 个判据")
    ck("⑲ 真实仓库：**用了替身的判据全部带元断言**",
       not meta_assertion_gaps(), str(meta_assertion_gaps()))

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
    # ⭐ **空洞守卫**：一个 `.py` 都没枚举到，不是"没有判据"，是**发现面失效**。
    #   2026-10-01 真缺陷：枚举原用**绝对** path parts 排除 `.git`；而权威口径用的
    #   临时工作树就在 `<仓库>/.git/<名字>` ⇒ 整棵树被滤空 ⇒ 旧输出为
    #   「通过 0 ／ 失败 0」，与"全部通过"逐字同形。⇒ 扫到 0 个必须响。
    if not (judges or undeclared or empty_reason or others):
        print("✗ 发现面**一个 .py 都没枚举到** ⇒ 枚举口径失效"
              "（ROOT 是否落在被排除的目录名下？）")
        print("  ⇒ 拒判（rc=3）：『扫到 0 个』与『没有判据』必须分得开")
        return 3
    if args.filter:
        judges = [j for j in judges if args.filter in j.rel]
    if args.list:
        for j in judges:
            how = "selftest" if j.selftest else "direct"
            print(f"  {j.rel}  [{how}{' / ' + j.interp if j.interp else ''}]"
                  f"{'（按文件名约定）' if j.by_name else ''}")
        gaps, gap_empty, orphans = judge_shape_gaps()
        print(f"\n共 {len(judges)} 个判据；未纳入回归 {len(others)} 个 .py"
              f"；未表态 {len(undeclared)} 个"
              f"；判据形状但未进套件 {len(gaps) + len(gap_empty)} 个"
              f"（清单 `{MANIFEST_REL}` 漏登记 {len(gaps)} / 空理由 {len(gap_empty)}"
              f" / 孤儿条目 {len(orphans)}）"
              f"；有替身但无元断言 {len(meta_assertion_gaps())} 个")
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

    # ---- 发现面的自检一之二：**判据形状**的脚本，即使没进套件也必须表态 ----
    # ⚠ 与上一条的区别：上一条管 `tools/` 顶层；这一条管"名字看起来就是判据"的
    #   那批（`gate_*` / `check_*` / `audit_*` / `verify_*` / `guard_*`），
    #   不论它在 `tools/` 还是 `plugins/`。见 `_JUDGE_SHAPE` 处的由来。
    gaps, gap_empty, orphans = judge_shape_gaps()
    if gaps or gap_empty or orphans:  # noqa: SIM102 —— 三类分开打印，见下
        print("✗ 判据形状的脚本**没表态 / 清单漂了**：")
        for r in gaps:
            print(f"    {r}   ← 未进套件也未登记 ⇒ 补 `{MANIFEST_REL}` 条目")
        for r in gap_empty:
            print(f"    {r}   ← 清单里的理由是**空的**（空理由 = 静默豁免）")
        for r in orphans:
            print(f"    {r}   ← 清单条目指向**不存在的文件**（清单漂了，删掉它）")
        print("  ⇒ 拒判：无法区分「它确实不是判据」与「我忘了登记」")
        return 3

    # ---- 发现面的自检一之三：**替身必有元断言**（普查，非常驻则不成判据）----
    # ⚠ 由来（第十四轮复检 · 智谱GLM-1 / 建议2）：有替身的用例若不断言"上一条真的走过
    #   替身"，替身一失效就会**静默测到别的通道而照样判过** —— 与 3.2 同型。
    #   上一轮只对一条补了元断言 ⇒ 本轮改为**普查**（受检面 = 套件本身，与发现同源）。
    mgaps = meta_assertion_gaps()
    if mgaps:
        print("✗ 有判据用了**替身/桩**，却一条**元断言**都没有：")
        for r in mgaps:
            print(f"    {r}   ← 补一条断言去证「上一条用例真的走过了替身」")
        print("  ⇒ 拒判：替身一失效，用例会静默测到别的通道而照样判过（与 3.2 同型）")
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
    env_blocked: list[str] = []       # ⚠ 环境阻断的（安全删除钩子）—— 与真失败分开数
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
            if "环境阻断" in tail:
                env_blocked.append(j.rel)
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
    print(f"· 判据形状但未进套件的 {len(gaps) + len(gap_empty)} 个：**全部已在** "
          f"`{MANIFEST_REL}` 登记理由"
          f"（漏登记 {len(gaps)} / 空理由 {len(gap_empty)} / 孤儿条目 {len(orphans)}）")

    print("\n" + "─" * 78)
    print(f"通过 {n_pass} ／ 失败 {n_fail} ／ 跳过 {n_skip}　（共 {len(judges)} 个判据）")
    if env_blocked:
        # ⭐ 必须把这一类**单独点名**：它是"环境不让干活"，不是"判据判红了"。
        #   混在失败里报，会让排查方向整体走偏（本项目真栽过这一次）。
        print(env_blocked_report(env_blocked))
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
