#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""gate_style.py —— 阶段 8c 画风一致性门禁（台账式 / 声明先行）

═══ 为什么不做"画面级自动识别"（实测结论，别再重走） ═══
E1 实测（2026-09-29）：全局图像统计量**无法分离**本项目"3D 卡通段"与"旧半写实段"——
    1-9b(旧写实) hf=0.0136 edge=0.0231   vs   1-6b(卡通) hf=0.0163 edge=0.0335   ← 写实反而更低
    1-9a(卡通)   sat=0.807               vs   1-9b(写实) sat=0.449
  根因：本项目的"写实段"实为 H3 的**半写实渲染**（不是纯真人照片），
  且成片经 3.6× 放大（360x640→1080x1920）+ 编码压缩，纹理统计已被抹平。
  → 画风的**可靠判据是溯源**（用了哪一版参考图 / 是否经过人眼确认），不是画面统计。
    硬用统计量做，会产出**不可信的自动结论**，比没有门禁更糟（假绿）。

═══ 本门禁判什么 ═══
  S1 **台账核验**：每段必须在 `_style_baseline.json` 里有登记
       cartoon          → PASS（人眼确认过是卡通版）
       legacy_realistic → **FAIL**（旧写实版，**不得进入装配**）
       experiment       → SKIP（cond/ref 实验版，不参与装配）
       未登记            → UNVERIFIED（**没验证画风 ≠ 画风没问题**）
  S2 **变更检测**：文件 MD5 与台账记录不符 → UNVERIFIED
       （被重出/替换过 → 必须**重新人眼确认**画风；机器不得沿用旧结论）
  S3 **参考信息**：打印该段 hf/sat 统计，**仅供人工判断参考，不参与判定**

═══ 人的入口（声明先行：机器不得自己宣布"这是卡通"）═══
  "$P" gate_style.py --ep 1 --sheet               # 生成巡检拼图，人眼过一遍
  "$P" gate_style.py --confirm 1-4A cartoon       # **人眼确认后**登记（自动写入当前 md5）
  "$P" gate_style.py --confirm 1-9b legacy_realistic

用法：
    P=_proj_mod().LATENTSYNC_ROOT.as_posix() + r"/.venv/Scripts/python.exe"
    "$P" gate_style.py --ep 1
    "$P" gate_style.py --ep 1 --strict              # UNVERIFIED 也 rc=2（装配前建议开）
    "$P" gate_style.py --ep 1 --sheet               # 额外生成巡检拼图

退出码：0 = 无 FAIL 且无盲区｜1 = 用法/文件错误｜2 = 有 FAIL，或 --strict 下有 UNVERIFIED/漏扫
        3 = 有 UNVERIFIED 或**漏扫**（门禁覆盖不全）
产物：<_qc>/E<ep>_style.json（含 `missed` 字段，供装配侧判"能否放行"）；
      --sheet 时 <_stylecheck>/STYLE_巡检_E<ep>_全段.png

═══ 漏扫自检（2026-09-30 加严，发现 C）═══
  目录里任何 `*_红果规格.mp4` 若**无法被 scan_segments 归类**，即为「漏扫」→
  门禁覆盖不全，报告里的『FAIL 0』**不可信（假绿）**，因此：
    · 汇总单独列出 `MISSED n`，且 rc 至少 3（--strict 下 2）；
    · `assemble_e1.precheck_style` 读 JSON 的 `missed` → **非空即拒绝装配**。
  （旧版漏扫只打印提示、**不影响 rc**，导致"核错文件却判 FAIL 0"的假绿。）

═══ --slots：与装配**真源**比对（2026-09-30 加严，三模型复检第 1 轮要求）═══
  仅靠"命名白名单 + 漏扫"仍有一个盲点：**门禁扫描到的文件，未必是装配表 T 真正引用的那个**
  （发现 C 的 1-5a、以及同型的 1-9a 裁尾版都是如此）。故新增：
      装配侧把 T 的解析结果导出为 slots JSON（`{"ep":1,"slots":[{"seg":"1-5a","files":[..]}]}`），
      门禁用 `--slots <json>` 接收，并校验 **清单里每个文件是否都被本次扫描覆盖**；
      未被覆盖的（T 引了但扫描没认出来 / 文件不存在）→ 计入 `UNCOVERED`，与漏扫同权 → 阻断。
  ⇒ 这样"受检对象"由装配真源决定，而不是由门禁的命名规则猜测。
"""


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
import argparse
import glob
import hashlib
import json
import os
import re
import sys
from pathlib import Path

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
PROJ = Path(_proj_mod().PROJ.as_posix())

LEDGER = PROJ / "产线" / "_style_baseline.json"

# 与 gate_appearance 同款：后缀必须吃大写（1-4A/1-4B 曾因 [a-z] 被静默漏扫）
# 2026-09-30 修正（发现 C）：**必须容纳 `-<word>` 后缀**，如 `1-5a-ref_红果规格.mp4`。
#   装配表 T 的「<槽>」槽实际用的就是 `-ref` 变体，而旧正则认不出它 →
#   门禁**核了没进成片的那个、放过了真正进成片的那个**；且漏扫不影响 rc
#   → 汇总「FAIL 0」是**假绿**。段名取**完整 stem**（含后缀），使 `1-5a` 与 `1-5a-ref`
#   各自独立受检，不再互相遮蔽。
#   注意：`1-4cond`（无 `-` 分隔后缀）仍**不**匹配 → 按台账 experiment 排除，行为不变。
VID_RE = re.compile(r"^(?P<seg>\d+-\d+[A-Za-z]?(?:-[A-Za-z]+)*)_(?P<var>红果规格|raw|无原声)\.mp4$")

def _style_values() -> tuple:
    """合法画风态 —— **项目侧可扩，缺省守恒**。

    优先取项目侧 `<项目根>/产线/_project_data/drama_ext.json` 的 `style_states`；
    读不到就回落到原来的三态。

    ⚠ 为什么不在本文件里直接加一个态：
      画风态是**某一部剧的分类**（"写实比例 3D"是一部的，"皮克斯 3D 卡通"是另一部的），
      是另一部的），写死在能力里 ⇒ 每换一部剧都要改代码。
    ⚠ 缺省值必须**逐字保持原三态**：既有项目不提供配置 ⇒ 拿到与本次改动前完全相同的行为。
    """
    try:
        p = Path(_proj_mod().PROJECT_DATA) / "drama_ext.json"
        if p.exists():
            v = (json.loads(p.read_text(encoding="utf-8")) or {}).get("style_states")
            if isinstance(v, list) and v:
                return tuple(str(x) for x in v)
    except Exception:
        pass
    return ("cartoon", "legacy_realistic", "experiment")


STYLE_VALUES = _style_values()


def _rp(p: str) -> Path:
    q = Path(p)
    if q.is_absolute():
        return q
    return q if q.exists() else PROJ / p


def md5_of(p: Path) -> str:
    h = hashlib.md5()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_ledger(p: Path):
    if not p.exists():
        return {"shots": {}}
    return json.loads(p.read_text(encoding="utf-8"))


def save_ledger(p: Path, d):
    p.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")


def scan_segments(d_ep: Path, ep: int):
    """返回 {段名: 视频路径}（红果规格 > raw > 无原声）。"""
    pri = {"红果规格": 0, "raw": 1, "无原声": 2}
    best = {}
    if not d_ep.exists():
        return {}
    for f in sorted(d_ep.glob("*.mp4")):
        m = VID_RE.match(f.name)
        if not m:
            continue
        seg, var = m.group("seg"), m.group("var")
        if seg not in best or pri[var] < pri[best[seg][0]]:
            best[seg] = (var, f)
    return {k: v[1] for k, v in best.items()}


def load_slots(p: Path):
    """读装配真源清单：{"ep":1, "slots":[{"seg":"1-5a","files":["x.mp4", ...]}, ...]}

    返回 [(seg, [文件名, ...]), ...]；格式不合法则抛异常（调用方负责转成"未验证"）。
    """
    d = json.loads(Path(p).read_text(encoding="utf-8"))
    out = []
    for s in (d.get("slots") or []):
        seg = (s or {}).get("seg")
        files = [f for f in ((s or {}).get("files") or []) if f]
        if seg and files:
            out.append((seg, files))
    if not out:
        raise ValueError("slots JSON 里没有可用的 slots（seq/files 均为空）")
    return out


def style_stats(p: Path, n=5, size=(540, 960)):
    """S3 参考信息：高频能量 / 饱和度。**只打印，不判定**。"""
    cap = cv2.VideoCapture(str(p))
    if not cap.isOpened():
        return None
    tot = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    hfs, sats = [], []
    for i in range(n):
        cap.set(cv2.CAP_PROP_POS_FRAMES, max(0, int(tot * (i + 1) / (n + 1))))
        ok, im = cap.read()
        if not ok:
            continue
        im = cv2.resize(im, size, interpolation=cv2.INTER_AREA)
        g = cv2.cvtColor(im, cv2.COLOR_BGR2GRAY)
        blur = cv2.GaussianBlur(g, (0, 0), 3)
        hfs.append(float(np.abs(g.astype(np.float32) - blur.astype(np.float32)).mean() / 255.0))
        sats.append(float(cv2.cvtColor(im, cv2.COLOR_BGR2HSV)[:, :, 1].mean() / 255.0))
    cap.release()
    if not hfs:
        return None
    return {"hf": round(float(np.median(hfs)), 4), "sat": round(float(np.median(sats)), 4)}


def make_sheet(segs: dict, ep: int, cols: int = 5, cell=(240, 426)) -> Path | None:
    """生成逐段中帧拼图，供**人眼**核画风。"""
    cells = []
    for seg, p in sorted(segs.items()):
        cap = cv2.VideoCapture(str(p))
        tot = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        cap.set(cv2.CAP_PROP_POS_FRAMES, max(0, int(tot * 0.5)))
        ok, im = cap.read()
        cap.release()
        if not ok:
            continue
        im = cv2.resize(im, cell, interpolation=cv2.INTER_AREA)
        cv2.rectangle(im, (0, 0), (cell[0] - 1, 26), (0, 0, 0), -1)
        cv2.putText(im, seg, (6, 19), cv2.FONT_HERSHEY_SIMPLEX, 0.62,
                    (255, 255, 255), 2, cv2.LINE_AA)
        cells.append(im)
    if not cells:
        return None
    rows = []
    for i in range(0, len(cells), cols):
        chunk = cells[i:i + cols]
        while len(chunk) < cols:
            chunk.append(np.zeros((cell[1], cell[0], 3), np.uint8))
        rows.append(np.hstack(chunk))
    grid = np.vstack(rows)
    out = PROJ / "成片" / f"E{ep}" / "_stylecheck" / f"STYLE_巡检_E{ep}_全段.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    ok, buf = cv2.imencode(".png", grid)          # cv2.imwrite 对中文路径静默失败 → imencode
    if ok:
        buf.tofile(str(out))
        return out
    return None


def main():
    ap = argparse.ArgumentParser(description="画风一致性门禁（台账式）")
    ap.add_argument("--ep", type=int, default=1)
    ap.add_argument("--ledger", default=str(LEDGER))
    ap.add_argument("--json-dir", default=None)
    ap.add_argument("--strict", action="store_true", help="UNVERIFIED 也返回 rc=2（装配前建议开）")
    ap.add_argument("--sheet", action="store_true", help="生成逐段中帧拼图供人眼核画风")
    ap.add_argument("--confirm", nargs=2, metavar=("SEG", "STYLE"),
                    help="人眼确认后登记：--confirm 1-4A cartoon")
    ap.add_argument("--slots", default=None,
                    help="装配真源清单 JSON（assemble_e1 导出）；给了它 → 额外校验"
                         "「清单内每个文件都被本次扫描覆盖」，未覆盖的计 UNCOVERED 并阻断")
    ap.add_argument("--no-stats", action="store_true", help="不打印 hf/sat 参考统计")
    a = ap.parse_args()

    lp = Path(a.ledger)
    if not lp.is_absolute():
        lp = HERE / lp
    led = load_ledger(lp)

    d_ep = PROJ / "成片" / f"E{a.ep}"
    segs = scan_segments(d_ep, a.ep)

    # ---------- 人眼确认登记入口 ----------
    if a.confirm:
        seg, style = a.confirm[0], a.confirm[1]
        if style not in STYLE_VALUES:
            print(f"✗ style 必须是 {STYLE_VALUES} 之一")
            return 1
        p = segs.get(seg)
        if p is None:
            # ⚠ **实验版/被 scan 规则排除的段**（如 `1-4cond`）：scan_segments 认不出它们，
            #   而这正是"漏扫自检"要报的 —— 但**偏偏它们最需要登记**：
            #   漏扫自检靠 `exp = {登记为 experiment 的段}` 豁免已知实验版，
            #   若这里拒绝登记，实验版就永远无法豁免 → 漏扫自检**永久红灯**。
            #   （鸡生蛋：要先登记才能不报漏扫；而登记又要求先不报漏扫。）
            #   ⇒ 兜底按 `<seg>_*.mp4` 在目录里直接找。
            cands = sorted(d_ep.glob(f"{seg}_*.mp4"))
            if not cands:
                print(f"✗ 成片目录里没有段 {seg}（E{a.ep}）")
                return 1
            p = cands[0]
        m = md5_of(p)
        ent = led.setdefault("shots", {}).setdefault(seg, {})
        old = ent.get("style")
        ent["style"] = style
        ent["md5"] = m
        ent.pop("pending_regen", None)
        ent["confirmed_at"] = "人眼确认（gate_style --confirm）"
        save_ledger(lp, led)
        print(f"✓ 已登记 {seg} → {style}（md5 {m[:12]}…）" + (f"  [原: {old}]" if old else ""))
        return 0

    if not segs:
        print(f"✗ 成片目录没有可检段：{d_ep}")
        return 1

    out_dir = _rp(a.json_dir) if a.json_dir else (d_ep / "_qc")
    out_dir.mkdir(parents=True, exist_ok=True)

    # ---------- 漏扫自检 ----------
    # 台账里已登记为 experiment 的（1-4cond/1-5a-ref 等）是**按设计排除**的，
    # 不算"漏扫"；否则这条自检会与"实验版不参与装配"的规则自相矛盾。
    exp = {s for s, e in (led.get("shots") or {}).items() if e.get("style") == "experiment"}
    on_disk = {f.name[: -len("_红果规格.mp4")] for f in d_ep.glob("*_红果规格.mp4")}
    missed = sorted(on_disk - set(segs) - exp)
    nmiss = len(missed)          # 门禁**未覆盖**的文件数（盲区，必须让汇总不为绿）

    # ---------- 与装配真源比对（--slots）----------
    # 只有"目录扫描"时，受检对象由**门禁的命名规则**决定；而装配表 T 才是"谁进成片"的真源。
    # 两者一旦不一致（发现 C：1-5a 用 -ref 版；1-9a 用裁尾版），门禁会核错文件却报 FAIL 0。
    # → 由装配侧导出 T 的解析结果，逐个校验"清单里的文件是否被本次扫描覆盖"。
    uncovered, slots_err = [], None
    if a.slots:
        try:
            slots = load_slots(Path(a.slots))
        except Exception as e:                      # noqa: BLE001
            slots, slots_err = [], f"{type(e).__name__}: {e}"
        else:
            scanned = {p.name for p in segs.values()}
            for seg, files in slots:
                for fn in files:
                    if fn not in scanned:
                        uncovered.append(f"{seg}→{fn}")
    nuncovered = len(uncovered)
    if a.slots and slots_err:
        # 给了真源清单却读不动 → 无法证明"受检对象 = 装配对象" → 按失败处理（fail-closed）
        print(f"✗ --slots 清单不可用（{slots_err}）→ 无法与装配真源比对，按失败处理")
        return 1

    print(f"═══ 画风一致性门禁（台账式）· E{a.ep} ═══")
    bl = led.get("baseline", {})
    print(f"目标画风：{bl.get('target_style', '?')}")
    print(f"台账：{lp.name}（巡检于 {led.get('inspected_at', '?')}）")
    print("说明：本门禁做的是**台账核验**，不做画面级识别"
          "（实测全局统计量无法分离本项目卡通/半写实，见文件头）")
    print()

    if a.sheet:
        sh = make_sheet(segs, a.ep)
        print(f"巡检拼图：{sh}\n")

    rows, nfail, nunv, nskip, npass = [], 0, 0, 0, 0
    for seg, p in sorted(segs.items()):
        ent = (led.get("shots") or {}).get(seg)
        cur = md5_of(p)
        st, msg = "PASS", ""
        if not ent:
            st, msg = "UNVERIFIED", "台账未登记 → **该段画风从未经人眼确认**（非通过）"
        elif ent.get("style") == "experiment":
            st, msg = "SKIP", ent.get("note") or "实验版，不参与装配"
        elif ent.get("style") == "legacy_realistic":
            st = "FAIL"
            msg = ent.get("note") or "旧写实版，不得进入装配"
            if ent.get("pending_regen"):
                msg += " ［已排产待重出］"
        elif ent.get("style") == "cartoon":
            if cur != ent.get("md5"):
                st = "UNVERIFIED"
                msg = (f"文件已变更（md5 {cur[:12]}… ≠ 台账 {str(ent.get('md5'))[:12]}…）→ "
                       f"**重出/替换过的段必须重新人眼确认画风**，机器不沿用旧结论")
            else:
                msg = "已确认卡通版"
        else:
            st, msg = "UNVERIFIED", f"台账里的 style 取值非法：{ent.get('style')!r}"

        info = ""
        if not a.no_stats and st in ("PASS", "UNVERIFIED", "FAIL"):
            ss = style_stats(p)
            if ss:
                info = f"  [hf={ss['hf']} sat={ss['sat']}（参考，不判定）]"
        print(f"  {seg:<9}{st:<12}{msg}{info}")
        rows.append({"shot": seg, "status": st, "msg": msg, "md5": cur,
                     "ledger_style": (ent or {}).get("style")})
        npass += st == "PASS"
        nfail += st == "FAIL"
        nunv += st == "UNVERIFIED"
        nskip += st == "SKIP"

    print()
    print(f"汇总：PASS {npass} ｜ FAIL {nfail}（不得装配）｜ SKIP {nskip}（实验版）｜ "
          f"UNVERIFIED {nunv}（未确认画风）｜ MISSED {nmiss}（门禁未覆盖）｜ "
          f"UNCOVERED {nuncovered}（装配引了但没被扫描）｜ 共 {len(segs)} 段")
    if missed:
        print(f"✗ 漏扫自检：目录里还有 {len(missed)} 个「*_红果规格.mp4」**门禁无法归类** → {missed}")
        print("   ⇒ 门禁**覆盖不全**，本报告里的『FAIL 0』**不可信（假绿）**。")
        print("   处置：① 先确认该文件**是否进成片** → 进则修 scan 规则 + 台账登记；")
        print("         ② 若纯属残留 → 移出成片目录（或按 experiment 登记）。")
    else:
        print("✓ 漏扫自检：目录里所有「*_红果规格.mp4」都已进入扫描"
              + (f"（实验版 {sorted(exp)} 按台账登记排除，符合设计）" if exp else ""))
    if uncovered:
        print(f"✗ 真源比对：装配表 T 引用的 {len(uncovered)} 个文件**未被本次扫描覆盖** → {uncovered}")
        print("   ⇒ 这些文件**从未被核验画风**（或根本不存在），而它们才是真正进成片的素材；")
        print("     本报告的『FAIL 0』对它们**无效（假绿）**。")
        print("   处置：① 文件存在但命名认不出 → 修 scan 规则；② 文件不存在 → 等出片/补拍；")
        print("         ③ 确认该槽位应当用哪个版本，必要时同步台账。")
    elif a.slots:
        print("✓ 真源比对：装配表 T 引用的文件已**全部被本次扫描覆盖**（受检对象 = 装配对象）")
    if nfail:
        print("✗ 有 FAIL：旧写实段必须重出为卡通版后才能装配成片")
    if nunv:
        print("⚠ 有 UNVERIFIED：请先跑 --sheet 人眼核画风，再用 --confirm <段> <画风> 登记")

    (out_dir / f"E{a.ep}_style.json").write_text(
        json.dumps({"ep": a.ep, "ledger": str(lp), "PASS": npass, "FAIL": nfail,
                    "SKIP": nskip, "UNVERIFIED": nunv, "MISSED": nmiss,
                    "UNCOVERED": nuncovered, "missed": missed, "uncovered": uncovered,
                    "slots": (a.slots or None), "slots_error": slots_err,
                    "shots": rows}, ensure_ascii=False, indent=2),
        encoding="utf-8")
    print(f"报告：{out_dir / f'E{a.ep}_style.json'}")

    # rc 契约（2026-09-30 更新，发现 C + 三模型复检第 1 轮）：
    #   0 = 无 FAIL、无盲区
    #   1 = 用法/文件错误（含 --slots 清单不可用 → fail-closed）
    #   2 = 有 FAIL（旧写实段），或 --strict 下有 UNVERIFIED / 漏扫 / 未覆盖
    #   3 = 有 UNVERIFIED 或**盲区**（漏扫 / 未覆盖）→ pipeline_gate 记为 UNVERIFIED、不短路；
    #       装配侧一律用 `--strict`，故届时 rc=2 → 直接不放行。
    #   ⇒ 盲区必须让汇总不为绿。否则「FAIL 0」是**假绿**（第 5 条规律的落实）。
    nblind = nmiss + nuncovered
    if a.strict and (nunv or nblind):
        return 2
    if nfail:
        return 2
    if nunv or nblind:
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
