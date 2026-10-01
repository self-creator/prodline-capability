# -*- coding: utf-8 -*-
"""gate_style 漏扫 / 真源比对 判据回归 —— 发现 C + 三模型复检第 1 轮（2026-09-30）

背景：
  ① 装配表 T 的「1-5a」槽实际用 `1-5a-ref_红果规格.mp4`，旧段名正则认不出 `-ref`
     → 门禁核了没进成片的 `1-5a`、放过真正进成片的 `1-5a-ref`；且漏扫不影响 rc → 假绿。
  ② 同型问题还有 1-9a：装配用 `1-9a_红果规格_裁尾.mp4`（PREFER），而台账/扫描认的是
     `1-9a_红果规格.mp4`。
  ⇒ 修法：段名正则容纳 `-<word>` 后缀；漏扫进入 rc；并新增 `--slots` **真源比对**
     （门禁校验"装配表 T 引用的文件是否都被本次扫描覆盖"，未覆盖 → UNCOVERED → 阻断）。

用例：
  T1 段名正则（6 条）
  T2 真素材 E1（扫描模式）：MISSED 0、rc 0、1-5a-ref 已受检
  T3 合成 E98：无法归类的红果规格文件 → MISSED≥1、rc=3、--strict rc=2
  T4 --slots 真源比对：
       a) 真素材 E1 的 T 清单 → 1-9a 裁尾版**未被扫描覆盖** → UNCOVERED≥1、rc 2（strict）
       b) 构造"清单全被覆盖"的假清单 → UNCOVERED 0
       c) 坏清单（文件不存在 / JSON 非法）→ rc 1（fail-closed）

用法：CV_PY 跑本脚本
退出码：0 = 全通过 ｜ 2 = 有用例失败
"""
from __future__ import annotations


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

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJ = Path(_proj_mod().PROJ.as_posix())
E = PROJ / "成片"
CV_PY = Path(str(_proj_mod().LATENTSYNC_ROOT) + r"\.venv\Scripts\python.exe")
GATE = _proj_mod().plugin_file("gate_style.py")   # 跨插件（stage-gates）

# 与 gate_style.VID_RE 同源（此处**独立重写**一份，避免"测试跟着实现一起错"）
VID_RE = re.compile(r"^(?P<seg>\d+-\d+[A-Za-z]?(?:-[A-Za-z]+)*)_(?P<var>红果规格|raw|无原声)\.mp4$")

fails: list[str] = []


def ck(name: str, cond: bool, detail: str = "") -> None:
    print(f"  {'✓' if cond else '✗'} {name}" + (f"  —— {detail}" if detail else ""))
    if not cond:
        fails.append(name)


def run_gate(ep: int, strict: bool = False, slots: Path | None = None):
    cmd = [str(CV_PY), str(GATE), "--ep", str(ep), "--no-stats"]
    if strict:
        cmd.append("--strict")
    if slots:
        cmd += ["--slots", str(slots)]
    p = subprocess.run(cmd, cwd=str(HERE), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=1800)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def summary_of(out: str) -> dict:
    m = re.search(r"汇总：PASS (\d+).*?FAIL (\d+).*?SKIP (\d+).*?UNVERIFIED (\d+).*?MISSED (\d+).*?UNCOVERED (\d+)", out, re.S)
    if not m:
        return {}
    return dict(zip(("PASS", "FAIL", "SKIP", "UNVERIFIED", "MISSED", "UNCOVERED"),
                    (int(x) for x in m.groups())))


print("═══ gate_style 漏扫 / 真源比对 判据回归 ═══")

# ---------------- T1 正则 ----------------
print("\nT1 段名正则")
ck("1-5a-ref_红果规格.mp4 命中且 seg=1-5a-ref",
   (lambda m: bool(m) and m.group("seg") == "1-5a-ref")(VID_RE.match("1-5a-ref_红果规格.mp4")),
   "旧正则此处**不匹配** → 假绿根因")
ck("1-5a_红果规格.mp4 命中且 seg=1-5a",
   (lambda m: bool(m) and m.group("seg") == "1-5a")(VID_RE.match("1-5a_红果规格.mp4")))
ck("9-8A_红果规格.mp4 命中且 seg=9-8A（大写后缀）",
   (lambda m: bool(m) and m.group("seg") == "9-8A")(VID_RE.match("9-8A_红果规格.mp4")))
ck("1-4cond_红果规格.mp4 **不**命中（experiment，无 - 分隔）",
   VID_RE.match("1-4cond_红果规格.mp4") is None)
ck("1-9b_红果规格.legacy_realistic.mp4 **不**命中（隔离改名版）",
   VID_RE.match("1-9b_红果规格.legacy_realistic.mp4") is None)
ck("1-9a_红果规格_裁尾.mp4 **不**命中（旧命名，已被 ASCII 后缀取代；此处锁定它仍不可归类）",
   VID_RE.match("1-9a_红果规格_裁尾.mp4") is None)
ck("1-9a-trim_红果规格.mp4 **命中**且 seg=1-9a-trim（新命名：ASCII 后缀在规格之前）",
   (lambda m: bool(m) and m.group("seg") == "1-9a-trim")(VID_RE.match("1-9a-trim_红果规格.mp4")),
   "这正是改名目的：从『需靠 --slots 兜住』变成『可被扫描覆盖』")

# ---------------- T2 真素材 E1（扫描模式）----------------
print("\nT2 真素材 E1（扫描模式，无 --slots）")
rc, out = run_gate(1)
sm = summary_of(out)
print("    " + " ".join(f"{k}={v}" for k, v in sm.items()))
ck("rc == 0", rc == 0, f"实际 rc={rc}")
ck("MISSED == 0（1-5a-ref 已被识别为独立段）", sm.get("MISSED") == 0, f"实际 MISSED={sm.get('MISSED')}")
line_5a_ref = next((l for l in out.splitlines() if l.strip().startswith("1-5a-ref")), "")
ck("1-5a-ref 已进入扫描并 PASS", "PASS" in line_5a_ref, f"该行：{line_5a_ref.strip()[:70] or '(缺失)'}")
ck("PASS ≥ 14（旧版 13 + 1-5a-ref）", (sm.get("PASS") or 0) >= 14, f"实际 PASS={sm.get('PASS')}")

# ---------------- T3 合成 E98：无法归类的文件 ----------------
print("\nT3 合成 E98：制造一个无法归类的红果规格文件")
scratch = E / "E98"
try:
    scratch.mkdir(parents=True, exist_ok=True)
    src = E / "E1" / "1-1_红果规格.mp4"
    shutil.copy2(src, scratch / "1-1_红果规格.mp4")
    shutil.copy2(src, scratch / "1-3_old_红果规格.mp4")      # ← 无法归类 → 漏扫
    rc3, out3 = run_gate(98)
    sm3 = summary_of(out3)
    print("    " + " ".join(f"{k}={v}" for k, v in sm3.items()))
    ck("rc == 3（有盲区 → 不绿）", rc3 == 3, f"实际 rc={rc3}")
    ck("MISSED ≥ 1", (sm3.get("MISSED") or 0) >= 1, f"实际 MISSED={sm3.get('MISSED')}")
    ck("stdout 点名列出了 '1-3_old'", "1-3_old" in out3)
    ck("stdout 明确写了『假绿』", "假绿" in out3)
    rc3s, _ = run_gate(98, strict=True)
    ck("--strict 下 rc == 2（装配前拦截）", rc3s == 2, f"实际 rc={rc3s}")
    jf = scratch / "_qc" / "E98_style.json"
    got = json.loads(jf.read_text(encoding="utf-8")) if jf.exists() else {}
    ck("E98_style.json 的 missed 非空", bool(got.get("missed")), f"missed={got.get('missed')}")
    ck("E98_style.json 有 MISSED 计数字段", got.get("MISSED", 0) >= 1)

    # ---------------- T4 --slots 真源比对 ----------------
    print("\nT4 --slots 真源比对")
    # a) 真素材 E1 的 T 清单。
    #    ⚠ 2026-09-30 起 1-9a 派生物已改名 `1-9a-trim_红果规格.mp4`（ASCII 后缀，置于规格后缀**之前**）
    #      → 它能被 VID_RE 认出、被扫描覆盖，故现状是**全绿（健康态）**。
    #      旧断言针对的 `1-9a_红果规格_裁尾.mp4`（中文后缀）已不存在，属**测试滞后**，非产品回归。
    #      UNCOVERED 分支改由下方的 a2) 合成清单来守。
    sys.path.insert(0, str(HERE))
    import assemble_e1                                            # noqa: E402
    sj = assemble_e1.export_slots(1)
    ck("export_slots 落盘", sj.exists(), str(sj))
    slots_doc = json.loads(sj.read_text(encoding="utf-8"))["slots"]
    flat = [f for s in slots_doc for f in s["files"]]
    ck("真源清单含 1-5a-ref 与 1-9a 取用版（新 ASCII 命名）",
       "1-5a-ref_红果规格.mp4" in flat and "1-9a-trim_红果规格.mp4" in flat,
       f"flat={flat[:4]}…")
    rc_s, out_s = run_gate(1, strict=True, slots=sj)
    sm_s = summary_of(out_s)
    print("    " + " ".join(f"{k}={v}" for k, v in sm_s.items()))
    ck("E1 + --slots --strict → rc 0（清单全被覆盖 → 放行）", rc_s == 0, f"实际 rc={rc_s}")
    ck("UNCOVERED == 0", (sm_s.get("UNCOVERED") or 0) == 0,
       f"UNCOVERED={sm_s.get('UNCOVERED')}")

    # a2) 合成一张**引用未覆盖文件**的清单 → 必须报 UNCOVERED 并拦截（守住该分支，防它被静默关掉）
    unc_slots = scratch / "_slots_uncovered.json"
    unc_slots.write_text(json.dumps(
        {"ep": 98, "slots": [{"seg": "1-3_old", "files": ["1-3_old_红果规格.mp4"]}]},
        ensure_ascii=False), encoding="utf-8")
    rc_u, out_u = run_gate(98, strict=True, slots=unc_slots)
    sm_u = summary_of(out_u)
    print("    " + " ".join(f"{k}={v}" for k, v in sm_u.items()))
    ck("清单引用了未被扫描覆盖的文件 → UNCOVERED ≥ 1",
       (sm_u.get("UNCOVERED") or 0) >= 1, f"UNCOVERED={sm_u.get('UNCOVERED')}")
    ck("点名列出了未被覆盖的文件", "1-3_old_红果规格.mp4" in out_u)
    ck("stdout 明确说明『从未被核验画风』", "从未被核验画风" in out_u)
    ck("rc == 2（strict 下拦截）", rc_u == 2, f"实际 rc={rc_u}")

    # b) 构造"清单全被覆盖"的清单 → UNCOVERED 0
    ok_slots = scratch / "_slots_ok.json"
    ok_slots.write_text(json.dumps(
        {"ep": 98, "slots": [{"seg": "1-1", "files": ["1-1_红果规格.mp4"]}]},
        ensure_ascii=False), encoding="utf-8")
    rc_ok, out_ok = run_gate(98, strict=True, slots=ok_slots)
    sm_ok = summary_of(out_ok)
    ck("清单全被覆盖时 UNCOVERED == 0", sm_ok.get("UNCOVERED") == 0,
       f"UNCOVERED={sm_ok.get('UNCOVERED')}")
    ck("此时 rc 仍为 2（因为 E98 本身有漏扫 1-3_old）", rc_ok == 2, f"实际 rc={rc_ok}")

    # c) 坏清单 → rc 1（fail-closed）
    bad_slots = scratch / "_slots_bad.json"
    bad_slots.write_text("{ this is not json", encoding="utf-8")
    rc_bad, out_bad = run_gate(98, strict=True, slots=bad_slots)
    ck("非法 --slots JSON → rc 1（fail-closed）", rc_bad == 1, f"实际 rc={rc_bad}")
    ck("提示『无法与装配真源比对』", "无法与装配真源比对" in out_bad)

    # ---------------- T5 两份解析实现必须一致（防漂移）----------------
    # 真源清单由 resolve_slot_names（纯解析）生成，而装配实际走 resolve_src —— 两份实现。
    # 二者漂移 ⇒ 覆盖集合错 ⇒ 假绿或假红。此处加对照断言（只对单文件槽，避开拼接写副作用）。
    print("\nT5 真源清单 vs 实际装配解析（防两份实现漂移）")
    drift = []
    for (nm, _kind, _dur, src2, _tag, _note) in assemble_e1.T:
        if not isinstance(src2, str):
            continue                                     # 多段槽跳过（resolve_src 会写 _merge_*）
        real = assemble_e1.resolve_src(nm, src2)
        declared = assemble_e1.resolve_slot_names(nm, src2)
        want = real.name if real is not None else src2
        if declared != [want]:
            drift.append(f"{nm}: declared={declared} actual={want}")
    ck("单文件槽：声明的清单 == 实际装配会用的文件", not drift, "；".join(drift)[:200] or "无漂移")
    ck("真源清单条目数 == 装配表 T 槽位数",
       len(slots_doc) == len(assemble_e1.T),
       f"{len(slots_doc)} vs {len(assemble_e1.T)}")
finally:
    if scratch.exists():
        # ⚠⚠ 清理失败**不许把判据带走**（2026-10-01 实测）：
        #   本机运行环境的删除钩子在同一轮累计删除超阈值后会拦下删除，
        #   而它**抛的是 `SystemExit`** —— `ignore_errors=True` 只接 `OSError`，接不住它，
        #   于是"清理"这个动作会把整个判据变成 rc=1（外部看到的是"判据失败"）。
        #   清理是尽力而为；删不掉就留着，但判据的结论不因此改变。
        try:
            shutil.rmtree(scratch, ignore_errors=True)
        except BaseException:
            pass
    print(f"   · 已清理 {scratch}（存在={scratch.exists()}）")

print()
if fails:
    print(f"✗ 失败 {len(fails)} 项：{fails}")
    sys.exit(2)
print("✓ 全部通过")
