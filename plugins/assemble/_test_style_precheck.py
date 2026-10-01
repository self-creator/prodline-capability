# -*- coding: utf-8 -*-
"""装配侧 precheck_style 放行判据回归 —— 发现 C + 三模型复检第 1 轮（2026-09-30）

改前：门禁跑不成 / 有 UNVERIFIED → **放行**（假绿通道）；JSON 路径写死 E1。
改后：一律 `--strict --slots` 跑；**rc != 0 一律不放行**；依赖缺失/清单导不出/跑不成 → 不放行。

用例（rc 语义用桩替换 subprocess，避免依赖真实素材状态）：
  T1 真素材 E1：因素材不全 + 真源未覆盖 → **拒绝放行**，理由含"真源比对"。
  T2 桩 rc=0 → 放行；rc=2 → 拒绝；rc=1 → 拒绝；抛异常 → 拒绝（fail-closed）。
  T3 缺 gate_style.py → 拒绝（fail-closed）。

用法：CV_PY 跑
退出码：0 = 通过 ｜ 2 = 失败
"""
from __future__ import annotations

import sys
import types
from pathlib import Path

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

HERE = Path(__file__).resolve().parent
PROJ = Path(_proj_mod().PROJ.as_posix())
E1 = PROJ / "成片" / "E1"

sys.path.insert(0, str(HERE))
import assemble_e1  # noqa: E402

fails: list[str] = []


def ck(name: str, cond: bool, detail: str = "") -> None:
    print(f"  {'✓' if cond else '✗'} {name}" + (f"  —— {detail}" if detail else ""))
    if not cond:
        fails.append(name)


class _P:
    def __init__(self, rc: int, out: str = ""):
        self.returncode, self.stdout, self.stderr = rc, out, ""


# ⭐ 替身调用台账：给 T2 的**元断言**用。
#   由来（第十四轮复检 · 智谱GLM-1）：本文件有替身（桩），却没有任何一条断言去证明
#   "上一条用例**真的走过了替身**"。若替身因改名/被绕过而失效，用例会静默测到别的通道
#   而照样"通过" —— 与 3.2 记下的同型缺陷（判据测的不是它声称的那条）。
_STUB_CALLS: list[str] = []


def stub(rc: int, out: str = "", boom: bool = False):
    """替换 `subprocess` 的替身；**每次被调用都记一笔**（供元断言核对）。"""
    def _run(*a, **k):
        _STUB_CALLS.append(rc if not boom else "boom")
        if boom:
            raise TimeoutError("simulated")
        return _P(rc, out)
    return types.SimpleNamespace(run=_run)


print("═══ 装配侧 precheck_style 放行判据 ═══")
print("\nT1 真素材 E1（现状：素材齐 + 全部段可被扫描覆盖 → **放行**）")
# ⚠ 2026-09-30 修正：本用例原断言『拒绝放行』，前提是 `1-9a_红果规格_裁尾.mp4`（旧中文后缀）
#   无法被段名正则归类 → UNCOVERED。该派生物已改名 `1-9a-trim_红果规格.mp4`（ASCII 后缀），
#   现在**可被覆盖** ⇒ 真素材 E1 是**健康态**（rc 0）。属**测试滞后于命名改造**，非产品回归。
#   "拒绝"分支仍由 T2（桩 rc 语义）守住；UNCOVERED 分支由 `_test_style_missed.py` T4a2 守住。
ok1, why1 = assemble_e1.precheck_style(1)
ck("放行（健康态）", ok1 is True, f"why={why1[:120]}")
ck("无遗留警告", why1 == "", f"why={why1[:120]}")
ck("同时会导出真源清单 slots_E1.json", (E1 / "_qc" / "slots_E1.json").exists())

print("\nT2 rc 语义（桩替换 subprocess）")
orig = assemble_e1.subprocess
try:
    assemble_e1.subprocess = stub(0, "汇总：PASS 14 …")
    ok, why = assemble_e1.precheck_style(1)
    ck("rc=0 → **放行**", ok is True, f"why={why[:80]}")

    assemble_e1.subprocess = stub(
        2, "  1-9b      FAIL        旧写实版，不得进入装配\n"
           "✗ 真源比对：装配表 T 引用的 2 个文件未被本次扫描覆盖 → ['1-9a→x.mp4']\n")
    ok, why = assemble_e1.precheck_style(1)
    ck("rc=2 → **拒绝**", ok is False)
    ck("摘要同时含 FAIL 行与盲区行", "1-9b FAIL" in why and "真源比对" in why, f"why={why[:140]}")

    assemble_e1.subprocess = stub(1, "✗ --slots 清单不可用（ValueError: x）→ 无法与装配真源比对，按失败处理\n")
    ok, why = assemble_e1.precheck_style(1)
    ck("rc=1（用法/文件错误）→ **拒绝**", ok is False)
    ck("摘要带出 --slots 失败原因", "无法与装配真源比对" in why)

    assemble_e1.subprocess = stub(3, "⚠ 有 UNVERIFIED")
    ok, why = assemble_e1.precheck_style(1)
    ck("rc=3 → **拒绝**（不再像旧版一样放行）", ok is False, f"why={why[:90]}")

    assemble_e1.subprocess = stub(0, boom=True)
    ok, why = assemble_e1.precheck_style(1)
    ck("跑不成（异常/超时）→ **拒绝**（fail-closed）", ok is False and "fail-closed" in why)

    # ⭐ 元断言（第十四轮复检 · 智谱GLM-1）：证"上面每一条**都真的经过了替身**"。
    #   缺这一条，替身一旦失效（改名/被绕过），用例会静默走真 subprocess 或别的分支而照样判过。
    ck("元断言：T2 的五条用例**确实各走过一次替身**（否则测的是别的通道）",
       _STUB_CALLS == [0, 2, 1, 3, "boom"], f"替身被调用 {_STUB_CALLS}")
finally:
    assemble_e1.subprocess = orig

print("\nT3 依赖缺失（fail-closed）")
orig_here = assemble_e1.HERE
try:
    assemble_e1.HERE = Path(r"__不存在的目录__")
    ok, why = assemble_e1.precheck_style(1)
    ck("缺 gate_style.py → **拒绝**", ok is False and "fail-closed" in why, f"why={why[:90]}")
    # ⭐ 元断言（第十四轮复检 · 智谱GLM-1）：本用例把 `HERE` 换成不存在的目录，
    #   但要证的是"**拒收确实是这次替换造成的**"，而不是撞上了别的分支（例如依赖本来就缺）。
    ck("元断言：拒收走的是「门禁未跑成（cwd 不存在）」那条分支",
       "未跑成" in why, f"why={why[:120]}")
    ck("反例配对：真实的 gate_style.py **存在**（⇒ 本条不是被『缺依赖』那条拦下的）",
       _proj_mod().plugin_file("gate_style.py").exists())
finally:
    assemble_e1.HERE = orig_here

print()
if fails:
    print(f"✗ 失败 {len(fails)} 项：{fails}")
    sys.exit(2)
print("✓ 全部通过")
