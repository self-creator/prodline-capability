# -*- coding: utf-8 -*-
"""回归测试：**路径规则有效性** + **仓库不得携带本机/项目特征**。

锁死 2026-10-01 实测发现、且**确认为真**的两类缺陷：

  T1 **判据输入被抹成"永不匹配"**（我上一轮自己改出来的静默故障）
     `tools/decouple_paths.py` 的 RULES 为了去项目化，把两条项目根规则换成了
     占位符 `<项目根>`；而匹配是 `path.startswith(prefix)` → 占位符**永不匹配**，
     项目根字面量于是落到 "无匹配规则" 被**静默跳过**。
     ⇒ 迁移跑完，项目路径仍硬编码 → 换机后"软件装回来了、队列跑不动"。
     **"抹掉字符串" ≠ "抹掉耦合"**：把判据输入换成永不匹配的值，判据会从
     "报错"退化成"永远通过"，比不改更危险。
     本条即反向自检：**规则必须能匹配它声称支持的那些根**。

  T2 **仓库携带本机/项目特征**（一次 `git add -A` 就会上公开仓库）
     剧名、本机盘符 + 项目路径、旧仓库拼音名、个人目录名。

运行：python tools/_test_decouple_paths.py      （纯 CPU、秒级、只读）
"""
from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

CAP = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CAP))

_ok = _bad = 0


def ck(name: str, cond: bool, extra: str = "") -> None:
    global _ok, _bad
    if cond:
        _ok += 1
        print(f"  ✓ {name}")
    else:
        _bad += 1
        print(f"  ✗ {name}　{extra}")


def _load_dp():
    spec = importlib.util.spec_from_file_location(
        "_dp_under_test", CAP / "tools" / "decouple_paths.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# --------------------------------------------------------------------------
# T1 路径规则有效性
# --------------------------------------------------------------------------
def t1_rules(dp) -> None:
    print("T1 路径规则必须真的能匹配（不是占位符、不是死规则）")
    roots = {
        "PROJ": dp.proj.PROJ,
        "SOFT": dp.proj.SOFT,
        "CODE_ROOT": dp.proj.CODE_ROOT,
        "TOOLS_ROOT": dp.proj.TOOLS_ROOT,
        "H3_ROOT": dp.proj.H3_ROOT,
        "LATENTSYNC_ROOT": dp.proj.LATENTSYNC_ROOT,
        "VSR_ROOT": dp.proj.VSR_ROOT,
    }
    prefixes = [p for p, _ in dp.RULES]

    ck("规则非空", bool(prefixes), str(prefixes))
    # 每条规则的前缀必须是**真实存在的绝对路径**——这直接排除占位符/手写死串
    bogus = [p for p in prefixes if not Path(p).is_absolute()]
    ck("每条前缀都是绝对路径（占位符在这里会被抓出）", not bogus, str(bogus))

    # ⭐ 反向自检：每个"根"下的字面量都必须**能**得到替换表达式
    missed: list[str] = []
    for name, root in roots.items():
        for sep in ("\\", "/"):
            sample = str(root).replace("\\", "/") if sep == "/" else str(root)
            sample = sample + sep + "子目录" + sep + "文件.py"
            expr, why = dp.build_expr(sample)
            if expr is None:
                missed.append(f"{name}:{sep} {sample} （{why}）")
            elif dp.value_of(expr) != sample:
                missed.append(f"{name}:{sep} 取值不等价 {sample}")
    ck("七个根 × 两种分隔符，全部可替换且取值等价", not missed, "\n      ".join(missed))

    # 长的在前：SOFT 不得抢走 H3_ROOT / LATENTSYNC_ROOT / VSR_ROOT
    order_ok = True
    for sub in ("H3_ROOT", "LATENTSYNC_ROOT", "VSR_ROOT"):
        child = str(roots[sub])
        idx = [i for i, (p, _) in enumerate(dp.RULES) if p == child or p == child.replace("\\", "/")]
        idx_soft = [i for i, (p, _) in enumerate(dp.RULES) if p == str(roots["SOFT"])]
        if idx and idx_soft and min(idx) > min(idx_soft):
            order_ok = False
    ck("更具体的根排在 SOFT 之前（否则会被父根抢走）", order_ok)

    # 盘符不可写死：换盘符后必须仍能扫到
    ck("字面量正则认任意盘符（不是只认某个盘符）",
       dp.LIT_RE.search('x = r"C:/whatever/y.py"') is not None, dp.LIT_RE.pattern)


# --------------------------------------------------------------------------
# T2 仓库不得携带本机/项目特征
# --------------------------------------------------------------------------
# ⚠ 特征串**用拼接构造**：否则本文件自身会命中，就只能靠"排除自己"来消音 ——
#   而"排除自己"正是一个盲区（守卫看不见自己，正是它最该看的地方）。
_DRAMA = "捡个" + "年兽"
_OLDREPO = "nian" + "shou"
_PATTERNS = [
    ("本机盘符 + 项目路径", re.compile("[A-Za-z]:[\\\\/]{1,2}" + "pro" + "ject")),
    ("剧名", re.compile(_DRAMA)),
    ("旧仓库拼音名", re.compile(_OLDREPO, re.I)),
    ("个人目录名", re.compile("Administrator" + "[\\\\/]\\." + "workbuddy", re.I)),
]
_BIN_EXT = {".png", ".jpg", ".jpeg", ".mp4", ".wav", ".mp3", ".pyc", ".zip",
            ".7z", ".ico", ".woff", ".woff2", ".ttf", ".ttc", ".pyo"}

# 已知并**刻意保留**的命中：必须写明理由，且**照样打印出来**（不允许静默豁免）。
# ⚠ 2026-10-01：原本这里挂着 launcher 副本的豁免；该文件**已通用化**
#   （项目根走 project.txt/环境变量、默认参数走项目侧 boot.json），不再携带任何特征
#   ⇒ 豁免被删掉。留着的代价不是"多一条注释"，而是**将来同一特征回归时被静默放过**。
_ALLOW: dict[str, str] = {}


def _repo_files() -> list[Path]:
    """仓库**真正会包含**的文件：已跟踪 + 未跟踪但**未被忽略**的。

    ⚠ 不能用"`git add -A` 会变的文件"——那只覆盖**改动过的**文件，
      已跟踪但本次未改的文件会整片漏扫（2026-10-01 实测踩到：
      `.gitattributes` 里的旧目录名就是这样漏掉的）。
    """
    import subprocess
    r = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=str(CAP), capture_output=True, text=True, encoding="utf-8",
    )
    return [CAP / ln for ln in (r.stdout or "").splitlines() if ln.strip()]


def _scan_repo(allow: dict[str, str]) -> tuple[list, list[str], list[str]]:
    """扫全部入库文件。返回 `(文件清单, 未豁免命中, 已被豁免的命中)`。

    ⚠ 抽成函数是为了让"豁免用没用上"这条判据**能被反向自检**（见下）——
      判据本身没被验证过，就等于没有。
    """
    files = _repo_files()
    hits: list[str] = []
    allowed: list[str] = []
    for p in files:
        if not p.is_file() or p.suffix.lower() in _BIN_EXT:
            continue
        try:
            text = p.read_text(encoding="utf-8")
        except Exception:  # noqa: BLE001  （二进制/非 UTF-8 → 跳过）
            continue
        rel = p.relative_to(CAP).as_posix()
        for label, pat in _PATTERNS:
            m = pat.search(text)
            if m:
                ln = text[: m.start()].count("\n") + 1
                frag = text.splitlines()[ln - 1].strip()[:100]
                row = f"{rel}:{ln} [{label}] {frag}"
                (allowed if rel in allow else hits).append(row)
    return files, hits, allowed


def _stale_allow(allow: dict[str, str], allowed: list[str]) -> list[str]:
    """**没被用上**的豁免项。豁免按文件粒度生效，故只看路径。"""
    used = {row.split(":", 1)[0] for row in allowed}
    return [rel for rel in allow if rel not in used]


# --------------------------------------------------------------------------
# T3 全历史扫描
# --------------------------------------------------------------------------
# 历史里**刻意保留**的命中：每条必须写明理由；**未列出的命中一律判红**。
# ⚠ 与工作树的 `_ALLOW` 分开维护：工作树豁免会随内容改动失效，
#   历史记账则是**永久**的（历史一旦确定就不再变），两者混在一起会互相干扰。
# key = `[label] 片段`（按**形态**豁免，而不是按 sha —— 否则 32 个提交要抄 32 行）。
_HISTORY_ALLOW: dict[str, str] = {}


def _history_allowed(row: str) -> bool:
    """这条历史命中是否在**已记账**的形态里（按 `[label]` + 形态片段判定）。"""
    for key in _HISTORY_ALLOW:
        if key in row:
            return True
    return False


def _history_shas() -> list[str]:
    """**所有 ref** 可达的提交（不只是 HEAD 祖先）—— 漏掉 ref = 漏掉一整条历史线。"""
    import subprocess
    r = subprocess.run(["git", "rev-list", "--all"], cwd=str(CAP),
                       capture_output=True, text=True, encoding="utf-8")
    return [ln for ln in (r.stdout or "").splitlines() if ln.strip()]


def _history_hits() -> tuple[list[str], int]:
    """扫**全部提交的树内容**（一次 `git grep` 跑全部 rev）。

    返回 `(命中行, 提交数)`。命中行形如 `<sha>:<path>:<lineno>:<内容>`。
    """
    import subprocess
    shas = _history_shas()
    if not shas:
        return [], 0
    args = ["git", "grep", "-I", "-i", "-n", "-E"]
    for _, pat in _PATTERNS:
        args += ["-e", pat.pattern]
    args += shas          # 多个 rev ⇒ 输出自带 `<sha>:` 前缀
    r = subprocess.run(args, cwd=str(CAP), capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if r.returncode not in (0, 1):      # 0=有命中 / 1=无命中；其它 = 真的出错了
        return [f"⚠ 历史扫描**没能跑成**（git grep rc={r.returncode}）："
                f"{(r.stderr or '').strip()[:160]}"], len(shas)
    return [ln.strip() for ln in (r.stdout or "").splitlines() if ln.strip()], len(shas)


def t2_hygiene() -> None:
    print("\nT2 仓库不得携带本机/项目特征（覆盖**全部**入库文件，含未跟踪）")
    files, hits, allowed = _scan_repo(_ALLOW)

    ck(f"入库的 {len(files)} 个文件里没有本机/项目特征", not hits,
       "\n      ".join(hits[:12]))

    # 豁免项**必须可见**，并且必须**仍然用得上**。
    # ⚠ 2026-10-01 收紧：旧版只判"文件还存在"—— 那个判据太弱，抓不到真正的过期形态：
    #   文件在、但**它已经不携带那个特征了**，豁免就成了**一张用不上的免罪符**。
    #   后果很具体：将来同一特征**回归**（有人又把本机路径写回去），它会被**静默豁免**。
    #   ⇒ 判据改成"这条豁免本次**到底用没用上**"。
    if _ALLOW:
        print(f"  · 已豁免 {len(_ALLOW)} 项（可见、非静默）：")
        for rel, why in _ALLOW.items():
            print(f"      {rel} —— {why}")
        if allowed:
            for row in allowed:
                print(f"      命中：{row}")
        gone = [rel for rel in _ALLOW if not (CAP / rel).exists()]
        ck("豁免清单没有**指向已删文件**的项", not gone, str(gone))
        ck("豁免清单没有**没被用上**的项（过期豁免 = 一张用不上的免罪符："
           "将来同一特征回归会被静默放过）",
           not _stale_allow(_ALLOW, allowed), str(_stale_allow(_ALLOW, allowed)))
    else:
        print("  · 豁免清单为空（没有任何例外）")

    # ⭐ 反向自检：证明"过期豁免"这条判据**真的会响**。
    #   没有它，上面那条在 `_ALLOW` 为空时**一次都没被执行过** ——
    #   那就成了本项目反复警惕的「检查项本身没人检查」。
    _bogus = {"tools/__never_exists__.py": "演练：必然用不上"}
    _files_b, _hits_b, _allowed_b = _scan_repo(_bogus)
    ck("反向自检：**必然用不上**的豁免被判为过期（判据不是恒空）",
       _stale_allow(_bogus, _allowed_b) == ["tools/__never_exists__.py"],
       str(_stale_allow(_bogus, _allowed_b)))


def t3_history() -> None:
    """T3 **全历史扫描**：特征不得只在"最新提交"里被清理。

    ⭐ 由来（第十一轮复检 · 智谱GLM / 混元 / DeepSeek 三家共同标高）：
      上面 T2 只看**工作树**（= 将要推上去的当前内容）。而"历史里有没有残留"
      是**另一件事** —— 旧实现把它当成一次性动作（跑一次 `filter-repo` 就完了），
      **没有回归判据**：谁在将来某个提交里把本机路径写回去、之后再删掉，
      工作树是干净的，历史里却永久留着。⇒ 本条把它变成**可重复判据**。
    """
    print("\nT3 全历史扫描（含所有 ref）：特征不得只在新提交里被清理")
    hits, n_commit = _history_hits()
    if not hits:
        ck(f"全部 {n_commit} 个提交的树里都没有本机/项目特征", True)
        return
    unallowed = [h for h in hits if not _history_allowed(h)]
    ck(f"{n_commit} 个提交的历史里，命中项**逐条**都有据可查"
       f"（{len(hits)} 命中 / {len(unallowed)} 条无据）",
       not unallowed, "\n      ".join(unallowed[:12]))


def main() -> int:
    print("=" * 72)
    print("路径规则有效性 + 仓库耦合守卫（工作树 + 全历史）")
    print("=" * 72)
    dp = _load_dp()
    t1_rules(dp)
    t2_hygiene()
    t3_history()
    print("\n" + "─" * 72)
    print(f"通过 {_ok} ／ 失败 {_bad}")
    return 1 if _bad else 0


if __name__ == "__main__":
    sys.exit(main())
