# -*- coding: utf-8 -*-
"""回归测试：七阶段工作流的**放行判据**与**"不静默"**约定。

锁死的是 2026-10-01 V2 三模型交叉复检提出、且**确认为真**的几条：

  T1 **非产物输入变更 → 必须 STALE**。「产物没变」≠「结论仍成立」：
     把接缝类型从 CONT 改成 CUT，产物一字未动而结论已变 —— 旧 PASS 不得沿用。
  T2 台账**损坏** ≠ 台账**不存在**：损坏必须报 CORRUPT（按未验证处理），
     而不是静默当成"没有台账"（那等于把结论悄悄扔掉）。
  T3 台账**分文件**：不同阶段互不覆盖（旧版单文件读-改-写会并发互相覆盖）。
  T4 `_diff` 的三个方向都真的会报（反向自检）：新增 / 改动 / 消失。

运行：python _test_flow_ready.py      （纯 CPU、秒级、不碰生产）
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
# `flow` 是同目录兄弟模块；`proj` 在**能力仓库根**（向上找含 proj.py 的父目录）。
# ⚠ 两者都要入 sys.path：只加插件目录会让 T5 的 `import proj` 找不到模块
#   （能力仓库根不进 sys.path 时，import 只能靠"恰好 cwd 在根"这种偶然条件）。
_ROOT = next((p for p in Path(__file__).resolve().parents if (p / "proj.py").exists()), None)
if _ROOT is not None and str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import flow  # noqa: E402

_ok = _bad = 0


def ck(name: str, cond: bool, extra: str = "") -> None:
    global _ok, _bad
    if cond:
        _ok += 1
        print(f"  ✓ {name}")
    else:
        _bad += 1
        print(f"  ✗ {name}　{extra}")


def main() -> int:
    print("=" * 72)
    print("七阶段工作流 · 放行判据回归")
    print("=" * 72)

    # ---------- T1 / T4：_stale 必须对"产物"与"判据输入"双向敏感 ----------
    print("\nT1/T4 指纹比对：产物与判据输入任一变化都要作废结论")
    entry = {
        "products": {"成片/E1/1-2b_红果规格.mp4": {"mtime": 100.0, "size": 1000}},
        "inputs": {"产线/seam_types.json": {"mtime": 200.0, "size": 500}},
    }
    same = {"成片/E1/1-2b_红果规格.mp4": {"mtime": 100.0, "size": 1000}}
    same_in = {"产线/seam_types.json": {"mtime": 200.0, "size": 500}}
    ck("都未变 → 不报 STALE", flow._stale(entry, same, same_in) == [],
       str(flow._stale(entry, same, same_in)))

    # ⭐ 本测试的核心用例：**产物没变，只有声明表变了**
    changed_in = {"产线/seam_types.json": {"mtime": 999.0, "size": 501}}
    bad = flow._stale(entry, same, changed_in)
    ck("**判据输入变了 → 报 STALE**（产物未变也算）",
       len(bad) == 1 and "判据输入" in bad[0], str(bad))

    # 产物的三个方向
    ck("产物被改动 → 报 STALE",
       bool(flow._stale(entry, {"成片/E1/1-2b_红果规格.mp4": {"mtime": 101.0, "size": 1000}}, same_in)))
    ck("产物新增（验证后才出现）→ 报 STALE",
       bool(flow._stale(entry, {**same, "成片/E1/1-3_红果规格.mp4": {"mtime": 1.0, "size": 1}}, same_in)))
    ck("产物消失 → 报 STALE", bool(flow._stale(entry, {}, same_in)))

    # ---------- T4 反向自检：指纹机制不能是"永远通过" ----------
    print("\nT4 反向自检：确认上面的断言不是因为判据恒真")
    empty = {"products": {}, "inputs": {}}
    ck("空台账 + 有产物 → **必须**报 STALE（否则陈旧的空结论会被当成有效）",
       bool(flow._stale(empty, same, same_in)))

    # ---------- T2：台账损坏 = CORRUPT，不得静默当作"无台账" ----------
    print("\nT2 台账损坏不得静默")
    with tempfile.TemporaryDirectory() as td:
        real_dir = flow.state_dir
        flow.state_dir = lambda: Path(td)          # 只在本用例内重定向
        try:
            p = flow.entry_path(1, "9")
            p.write_text("{ 这不是合法 JSON", encoding="utf-8")
            e = flow.load_entry(1, "9")
            ck("损坏台账 → 返回 status=CORRUPT（不是 None）",
               isinstance(e, dict) and e.get("status") == "CORRUPT", repr(e))
            ck("不存在的台账 → 返回 None（与损坏区分开）", flow.load_entry(1, "8") is None)

            # ---------- T3：分文件 → 不同阶段互不覆盖 ----------
            print("\nT3 台账分文件：不同阶段互不覆盖")
            flow.save_entry(1, "1", {"status": "PASS", "stage": "1"})
            flow.save_entry(1, "2", {"status": "FAIL", "stage": "2"})
            ck("阶段 1 仍是 PASS（没被阶段 2 覆盖）",
               flow.load_entry(1, "1").get("status") == "PASS")
            ck("阶段 2 是 FAIL",
               flow.load_entry(1, "2").get("status") == "FAIL")
            # ⚠ 临时目录里还有上面那个**故意写坏的** E1_9.json ⇒ 断言"包含这两条"，
            #    而不是"恰好两条"（否则断言依赖测试的执行顺序，是脆弱的）。
            ent = flow.all_entries()
            ck("all_entries 含两条新写的阶段",
               {"E1_1", "E1_2"} <= set(ent), str(sorted(ent)))
        finally:
            flow.state_dir = real_dir

    # ---------- 阶段契约自检 ----------
    print("\n阶段契约自检")
    ck("七个阶段", len(flow.STAGES) == 7, str(len(flow.STAGES)))
    ck("每个阶段都有门禁区间",
       all(s.get("gate_from") and s.get("gate_to") for s in flow.STAGES))
    ids = [s["id"] for s in flow.STAGES]
    ck("阶段 id 不重复", len(ids) == len(set(ids)), str(ids))
    got = {s["id"] for s in flow.STAGES if s.get("inputs")}
    ck("**至少接缝阶段声明了判据输入**（否则输入变更不会触发重验）",
       "6" in got, str(got))

    # ---------- T5：fail-closed 入口必须"抛到能变成退出码"，不能被静默升级 ----------
    # 2026-10-01 V2 复检（DeepSeek #1 / GLM 建议 3）：「抛错若无外层兜底映射为
    # UNVERIFIED，会退化为静默崩溃或静默跳过」—— 那条意见成立的前提是
    # **异常类型选错了**：若抛 `Exception`，任何 `except Exception` 都会把它吞成
    # "跳过"；必须抛 `SystemExit`（BaseException 系），才不会被常规兜底吃掉。
    print("\nT5 fail-closed 入口：缺数据要抛，且不能被 except Exception 吞掉")
    import proj as _p
    raised: str = ""
    try:
        _p.require_data("__绝不存在的数据包__")
    except SystemExit:
        raised = "SystemExit"
    except Exception as e:                                    # noqa: BLE001
        raised = type(e).__name__
    ck("缺数据包 → 抛 SystemExit（才能传导成非 0 退出码）", raised == "SystemExit", raised)

    swallowed = False
    try:
        try:
            _p.require_data("__绝不存在的数据包__")
        except Exception:                                     # noqa: BLE001
            swallowed = True                                   # 模拟"上层想兜底"的写法
    except SystemExit:
        pass
    ck("SystemExit **不会**被 `except Exception` 吞掉（否则退化成静默跳过）", not swallowed)

    print("\n" + "─" * 72)
    print(f"通过 {_ok} ／ 失败 {_bad}")
    return 1 if _bad else 0


if __name__ == "__main__":
    sys.exit(main())
