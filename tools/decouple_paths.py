#!/usr/bin/env python
# -*- coding: utf-8 -*-
# regression: selftest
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
换机后自动指向新位置（真相源 = 本仓库的 `proj.py`）。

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

CAP = Path(__file__).resolve().parent.parent          # 能力仓库/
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
    #   ⚠ 2026-10-01：该文件已**通用化**（项目根走 project.txt/环境变量，默认参数走
    #     项目侧 boot.json），现在**本来就不含硬编码路径** —— 保留排除是为了**防将来**：
    #     万一有人又往里写死一条本机路径，批量重写会让它**单方面**偏离真身，
    #     而真身不在任何 git 仓库、无法一起重写。排除 = 保住"副本恒等于真身"这条不变量。
    #     （旧理由"真身刻意把中文路径固化在内、故无法解耦"已随通用化失效。）
    "infra-ops/boot_launcher_replica.py",
)


def value_of(expr: str) -> str:
    """求值替换表达式的**本机结果** —— 与原文逐字节比较，证明行为不变。

    ⚠ `__builtins__` 必须**显式置空**（2026-10-03 修）：不置空时 Python 会自动注入
      完整内建命名空间，于是被求值的这段"路径表达式"实际上拥有 `open` / `__import__`
      / `eval` 等全部能力。表达式来自**被扫描文件的字面量内容**（外部输入），
      给它完整内建 = 把一次"取值校验"变成一条任意代码执行通路。
      ⇒ 白名单只留表达式真正需要的两个名字，其余一律不可见。
    """
    # noqa: S307 —— 表达式形态固定（`_proj_mod().X.as_posix()` / `str(...)` + 字面量拼接）
    return eval(expr, {"__builtins__": {},
                       "_proj_mod": lambda: proj, "str": str})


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
def _root_pairs() -> list[tuple[Path, str]]:
    """「根 → 替换表达式」的唯一清单（`_rules()` 与阳性对照共用同一份，避免两处漂移）。"""
    P = proj
    return [
        (P.PROJ, "_proj_mod().PROJ"),
        (P.H3_ROOT, "_proj_mod().H3_ROOT"),
        (P.LATENTSYNC_ROOT, "_proj_mod().LATENTSYNC_ROOT"),
        (P.VSR_ROOT, "_proj_mod().VSR_ROOT"),
        (P.SOFT, "_proj_mod().SOFT"),
        (P.CODE_ROOT, "_proj_mod().CODE_ROOT"),
        (P.TOOLS_ROOT, "_proj_mod().TOOLS_ROOT"),
    ]


def _rules() -> list[tuple[str, str]]:
    """从真相源推导"字面量 → 替换表达式"规则（故仓库里不含任何本机路径）。"""
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for p, expr in _root_pairs():
        for s in (str(p), str(p).replace("\\", "/")):
            if s not in seen:
                seen.add(s)
                out.append((s, expr))
    # 长的在前：更具体的根必须先匹配（否则 SOFT 会把 SOFT\\LatentSync 抢走）
    out.sort(key=lambda t: len(t[0]), reverse=True)
    return out


RULES: list[tuple[str, str]] = _rules()

#: 判据注册表：**每条规则在本次扫描里的命中次数**（全零 = 规则集失效的强信号）
RULE_HITS: dict[str, int] = {prefix: 0 for prefix, _ in RULES}


def selftest_rules() -> list[str]:
    """**阳性对照（canary）**：用合成路径验证规则集真的能命中。返回问题清单（空 = 通过）。

    ⭐⭐ 2026-10-01 V3 复检（DeepSeek / GLM，两家都提到）：
      "给这条守卫本身加反向自检"只证明**这一次**是对的，防不住"下一条规则又被写成
      永不匹配"。通用手段是**每次运行都做阳性对照**：造一批必然命中的样本，
      **任一样本没被命中 ⇒ 规则集已损坏 ⇒ 拒绝继续**（不是打印一句警告）。

    ⚠ 只检查"**规则集整体**"，**不**检查"某条规则有没有被用到" ——
      某个根在本仓库里恰好没人引用是**正常**的，把它判成失效就是**假红灯**。
      真正该报警的是"**整个语料里一条规则都没命中**"（见 `main()` 的结论段）。
    """
    bad: list[str] = []
    if not RULES:
        return ["规则集为空 —— 真相源 proj.py 读不到，或 _rules() 返回空（fail-closed）"]
    for p, expr in _root_pairs():
        s = str(p)
        if not re.match(r"^[A-Za-z]:[\\/]", s):
            # 这正是本轮那个缺陷的形态：输入被换成永远不会匹配的值。
            bad.append(f"根 {expr} 不是绝对路径（{s!r}）"
                       f"→ 永不匹配的输入 = 判据退化成「永远通过」")
            continue
        base = s.rstrip("/\\")
        for sep in ("/", "\\"):
            cand = base.replace("/", sep).replace("\\", sep) + sep + "probe" + sep + "x.py"
            got, why = build_expr(cand, count=False)     # canary 不计入真实命中统计
            if got is None:
                bad.append(f"阳性对照失败：{cand} 未被任何规则命中（{why}）")
                continue
            try:
                if value_of(got) != cand:
                    bad.append(f"阳性对照取值不等：{cand} → {value_of(got)!r}")
            except Exception as exc:                        # noqa: BLE001
                bad.append(f"阳性对照求值异常：{cand} → {type(exc).__name__}: {exc}")
    return bad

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


def build_expr(path: str, *, count: bool = True) -> tuple[str | None, str]:
    """把一个绝对路径字面量内容转成替换表达式。返回 (表达式, 说明)。

    ⚠ 保留原文的**分隔符风格**（`/` vs `\\`）：原样保留才能做到"逐字节等价"。
    ⚠ `count=False` 给**阳性对照（canary）**用：合成样本不能计入真实命中统计，
      否则"整类零命中"这个失效信号会被 canary 自己喂饱、永远不触发。
    """
    if "{" in path or "}" in path:
        return None, "含 f-string 插值 → 交人工"
    for prefix, expr in RULES:
        if path.lower().startswith(prefix.lower()):
            if count:
                RULE_HITS[prefix] = RULE_HITS.get(prefix, 0) + 1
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


def _top_key(p: str) -> str:
    """字面量的"顶层前缀"（盘符 + 第一级目录）—— 用于把未匹配项按类归并。"""
    m = re.match(r"^([A-Za-z]:[\\/][^\\/]*)", p)
    return m.group(1) if m else p[:24]


def suspicious_unmatched(path: str) -> str | None:
    """未匹配字面量里"**看着像某个根的子孙、却没被命中**"的那些 —— 这才是规则失效的信号。

    ⚠ 为什么不能简单用"零命中即失效"（V3 复检最初给的方向）：
      实测**会误报** —— `C:/Windows/Fonts/msyh.ttc` 本来就不属于任何项目根，
      它在语料里、且从未被匹配，但那是**正确**的。把"某条规则没人用/有个未匹配项"
      直接判成失效，就是**假红灯**；而假红灯的下场是"没人再看它"。
    ⚠ 判据取"**与某个根的最长公共前缀 ≥ 该根长度的 80%**"：
      · 规则被改成永不匹配的值时，`<根>/产线/x.py` 仍与本应命中的那个根**同前缀**
        → 报出来（真阳性）；
      · `C:/Windows/...` 与任何根都不同族 → 不报（避免假阳性）。
    """
    lit = path.replace("\\", "/").rstrip("/").lower()
    for p, expr in _root_pairs():
        root = str(p).replace("\\", "/").rstrip("/").lower()
        if len(root) < 8:
            continue
        # ① 主信号：字面量**明明落在某个根之内**，却没有任何规则命中它。
        #    （规则被换成永不匹配的值时，正是这个形态 —— 路径没变，规则失效了。）
        if lit == root or lit.startswith(root + "/"):
            return f"落在根 {expr} 之内、却未被任何规则命中 → 规则失效"
        # ② 次信号：与某个根**高度同前缀但被截断**（规则输入被写坏/写短的情形）。
        n = 0
        for a, b in zip(lit, root):
            if a != b:
                break
            n += 1
        if n >= max(8, int(len(root) * 0.8)) and n < len(root):
            return f"与根 {expr} 高度同前缀却未被命中 → 疑似规则失效"
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="实际写入（默认只报告）")
    ap.add_argument("--scope", default="", help="只处理某插件目录名，如 queue-runner")
    ap.add_argument("--allow-value-change", action="store_true",
                    help="允许替换后取值变化（**仅**用于「换机演练」这类本来就该变的场景）")
    ap.add_argument("--selftest", action="store_true",
                    help="只跑规则集阳性对照（canary），不扫描文件")
    args = ap.parse_args()

    if args.selftest:
        bad = selftest_rules()
        for b in bad:
            print(f"✗ {b}")
        if not bad:
            print(f"✓ 阳性对照通过：{len(_root_pairs())} 个根 × 2 种分隔符，全部命中且取值等价")
        return 3 if bad else 0

    targets = sorted(p for p in PLUGINS.rglob("*.py")
                     if not any(x in p.as_posix() for x in EXCLUDE))
    if args.scope:
        targets = [p for p in targets if args.scope in p.parts]

    # ---- ⓪ 阳性对照（每次运行都做，失败即拒绝继续）----
    # ⭐ 2026-10-01 V3 复检（DeepSeek / GLM）：本轮那个"规则被换成永不匹配的占位符"
    #   的缺陷，靠"给守卫自身加自检"只能防住它自己；通用手段是**运行时阳性对照**。
    print("─" * 74)
    bad_rules = selftest_rules()
    if bad_rules:
        for b in bad_rules:
            print(f"  ✗ {b}")
        print("  ⇒ **规则集已损坏，拒绝继续**（fail-closed）：")
        print("    继续跑只会把本该替换的字面量**静默跳过** —— 迁移看起来成功、实则没接上。")
        return 3
    print(f"  ✓ 阳性对照通过：{len(_root_pairs())} 个根 × 2 种分隔符，全部命中且取值等价")
    print("─" * 74)

    mode = "写入" if args.apply else "DRY-RUN（未改动任何文件）"
    print(f"路径解耦 —— {mode}")
    print(f"扫描 {len(targets)} 个 .py（已排除 {EXCLUDE}）")
    print("=" * 74)

    n_files = n_hits = n_skip = n_err = n_bad = n_warn = n_unmatched = 0
    unmatched_by_top: dict[str, int] = {}
    susp: list[tuple[int, str, str]] = []          # 疑似规则失效的未匹配项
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
            if why == "无匹配规则":
                n_unmatched += 1
                unmatched_by_top[_top_key(path)] = unmatched_by_top.get(_top_key(path), 0) + 1
                sig = suspicious_unmatched(path)
                if sig:
                    susp.append((line, path, sig))
            print(f"[跳过] {fp.relative_to(CAP)}:L{line}  {path}  （{why}）")

    print("=" * 74)
    print(f"结论：{n_files} 个文件 / {n_hits} 处可机械替换；{n_skip} 处需人工；"
          f"{n_err} 个错误；{n_bad} 处不等值；{n_warn} 处分隔符差异")
    # ⭐ 规则命中分布 —— 让"整类失效"一眼可见（而不是淹没在逐行输出里）
    used = {k: v for k, v in RULE_HITS.items() if v}
    print(f"规则命中：{len(used)}/{len(RULE_HITS)} 条规则被用到"
          + ("　" + "，".join(f"{k}×{v}" for k, v in sorted(used.items(), key=lambda kv: -kv[1])[:6])
             if used else ""))
    if unmatched_by_top:
        print(f"未匹配字面量 {n_unmatched} 处，按前缀归类（整类都在这里 = 多半规则失效）：")
        for k, v in sorted(unmatched_by_top.items(), key=lambda kv: -kv[1])[:8]:
            print(f"      {v:>3} 处  {k}")
    if n_bad:
        print("⚠ 不等值 = 替换会改变行为，**不得写入**，需逐个核查。")
    if not args.apply:
        print("加 --apply 才会真正写入（本机解析值与原值相同 → 行为不变）。")

    # ⭐⭐ **结构失效判据**（V3 复检给的方向，取"无误报"的形态）：
    #   只报"**看着像某个根的子孙、却没被命中**"的未匹配项。
    #   **不做**"每条规则都必须有命中"（某个根恰好没人引用是正常的 → 假红灯），
    #   **也不做**"零命中即失效"（`C:/Windows/Fonts` 这类本来就不该匹配 → 假红灯）。
    if susp:
        print(f"✗ **疑似规则失效**：{len(susp)} 处未匹配字面量虽然看着像某个根的子孙、"
              f"却没被任何规则命中 —— 这正是「输入被换成永不匹配的值」的形态：")
        for line, path, why in susp[:8]:
            print(f"      {path}　（{why}）")
        print("    继续跑只会把它们**静默跳过** → 迁移看起来成功、实则没接上。拒绝以 0 退出。")
        return 3
    if n_unmatched:
        print(f"（另 {n_unmatched} 处未匹配项与任何根都不同族 —— 属正常，例如系统字体目录。）")
    return 1 if n_err else 0


if __name__ == "__main__":
    sys.exit(main())
