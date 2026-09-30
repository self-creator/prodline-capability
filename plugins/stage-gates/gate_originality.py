#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
gate_originality.py —— 「原创性与来源台账」门禁（阶段 0 出口 / 阶段 8 复核）

**它解决什么**：红果要求「改编须授权，且**≤原著 10%**」，但我们此前**没有任何机制能证明"这是原创"**。
本门禁把「不抄袭」从一句口号变成**可审计的证据链**：每个创作要素在 `provenance.json` 里都有
来源、许可、用途、证据；高风险项被机械标出。

**它不做什么**：不做全库查重（那需要外部服务）。它保证的是
**"如果查重，我们拿得出材料自证"** —— 以及"不该进成片的东西确实没进去"。

判据（遵守铁律：判不定的事不报 FAIL）：

  FAIL —— 客观缺陷
      O1 台账 id 重复
      O2 **实体未登记**：角色库 / 场景库 / 题材 下的实体在台账里查不到记录
      O3 **改编占比超线**：source_kind=adapted 且 adapted_ratio > 0.10（红果硬线）
      O4 非原创条目**说不出出处**（source_ref 缺失或写着"未记录/待补"）
      O5 非原创条目**没有许可**（license 缺失或写着"未记录/待核实"）
      O6 **参考素材越界**：usage=concept（仅取认知）的条目，证据竟指向成片目录
      O7 台账里 type=reference 却标 usage=in_film（参考素材不得进成片）
  WARN —— 留痕不足
      W1 条目无 evidence（无留痕）
      W2 台账 updated 距今过久（成片已更新但台账没跟）
  INFO —— 统计（原创占比 / 改编总量 / 风险条目清单）

纯规则、纯 CPU、零 API、不占 GPU，<1 秒，可与出片队列并行。

用法：
    P="<python>"
    "$P" gate_originality.py                       # 用默认 provenance.json
    "$P" gate_originality.py --provenance <路径> --root <项目根>

退出码：0 = 无 FAIL | 1 = 用法/文件错误 | 2 = 存在 FAIL
产物：<产线>/_orig_gate/originality.json
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date, datetime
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
DEFAULT_ROOT = Path(_proj_mod().PROJ.as_posix())
MAX_ADAPTED = 0.10                      # 红果硬线：改编 ≤ 原著 10%
BAD_SOURCE = ("未记录", "待补", "待核实", "未知", "待确认", "tbd", "unknown")
REF_KINDS = {"reference", "adapted", "licensed"}
IMG_EXT = {".png", ".jpg", ".jpeg", ".webp"}
VID_EXT = {".mp4", ".mov", ".mkv", ".webm"}


def norm(s: str) -> str:
    return re.sub(r"[\s_\-（）()【】\[\]·、,，。.]+", "", s or "").lower()


def is_bad(v) -> bool:
    if v is None:
        return True
    s = str(v).strip()
    if not s:
        return True
    low = s.lower()
    return any(b in low for b in BAD_SOURCE)


def collect_entities(root: Path) -> dict[str, list[str]]:
    """从项目目录自动收集"必须有来源记录"的实体。"""
    ent: dict[str, list[str]] = {"character": [], "scene": [], "reference": [], "music": []}

    d = root / "角色库"
    if d.is_dir():
        ent["character"] = [p.name for p in sorted(d.iterdir()) if p.is_dir()]

    d = root / "场景库"
    if d.is_dir():
        ent["scene"] = [p.stem.replace(".orig", "")
                        for p in sorted(d.iterdir())
                        if p.suffix.lower() in IMG_EXT and not p.stem.endswith(".orig")
                        and not p.name.startswith("_")]      # _thumb_* / _废弃_* 等非正式资产排除

    # 题材/ 下的他人素材 = 参考素材（必须登记，否则"用了别人的东西没留痕"）
    for d in (root / "题材", root.parent / "题材"):
        if d.is_dir():
            ent["reference"] = [p.name for p in sorted(d.iterdir()) if p.is_file()]
            break

    for cand in (root / "配音" / "BGM", root / "配音" / "bgm"):
        if cand.is_dir():
            ent["music"] = [p.name for p in sorted(cand.iterdir())
                            if p.suffix.lower() in (IMG_EXT | VID_EXT | {".mp3", ".wav", ".flac", ".m4a"})]
            break
    return ent


def check(ledger: dict, root: Path) -> list[dict]:
    R: list[dict] = []

    def add(level, rid, msg, ev=""):
        R.append({"level": level, "rule": rid, "msg": msg, "evidence": ev})

    entries = ledger.get("entries") or []
    if not entries:
        add("FAIL", "O0", "来源台账为空 —— 无记录 = 无法自证原创")
        return R

    blob_of = {}   # id -> 可检索文本（name + source_ref + evidence + note）

    # ── O1 id 重复 ────────────────────────────────────────────────────────
    seen, dup = set(), []
    for e in entries:
        i = e.get("id")
        if i in seen:
            dup.append(str(i))
        seen.add(i)
        blob_of[i] = " ".join(str(e.get(k) or "") for k in ("name", "source_ref", "evidence", "note"))
    if dup:
        add("FAIL", "O1", f"台账 id 重复：{len(dup)} 处", "、".join(dup))
    else:
        add("PASS", "O1", f"台账 id 唯一（{len(entries)} 条）")

    # ── O2 实体覆盖率 ─────────────────────────────────────────────────────
    ent = collect_entities(root)
    missing = []
    for kind in ("character", "scene", "reference", "music"):
        allowed = {kind} | ({"design"} if kind in ("character", "scene") else set())
        for name in ent[kind]:
            key = norm(name)
            hit = any(e.get("type") in allowed and (key in norm(blob_of.get(e.get("id"), "")) or
                                                    any(norm(name) in norm(str(e.get(k) or ""))
                                                        for k in ("name", "evidence", "source_ref")))
                      for e in entries)
            if not hit:
                missing.append(f"{kind}:{name}")
    if missing:
        add("FAIL", "O2", f"{len(missing)} 个实体在来源台账里没有记录",
            "；".join(missing) + "　→ 补 provenance.json（有实体无记录 = 无法自证来源）")
    else:
        tot = sum(len(ent[k]) for k in ent)
        add("PASS", "O2", f"实体覆盖完整：角色 {len(ent['character'])} / 场景 {len(ent['scene'])} "
                          f"/ 参考素材 {len(ent['reference'])} / 音乐 {len(ent['music'])}，共 {tot} 个全有记录")

    # ── O3 改编占比 ───────────────────────────────────────────────────────
    over = [e for e in entries
            if e.get("source_kind") == "adapted" and float(e.get("adapted_ratio") or 0) > MAX_ADAPTED]
    if over:
        add("FAIL", "O3", f"{len(over)} 条改编占比 > {MAX_ADAPTED:.0%}（红果硬线）",
            "；".join(f"{e.get('id')}「{e.get('name')}」{float(e.get('adapted_ratio') or 0):.0%}" for e in over))
    else:
        ad = [float(e.get("adapted_ratio") or 0) for e in entries if e.get("source_kind") == "adapted"]
        add("PASS", "O3", f"改编占比合规（改编条目 {len(ad)} 条，最高 {max(ad):.0%}）" if ad
                          else "改编占比合规（**无改编条目**，全为原创/公有领域/已授权）")

    # ── O4 / O5 出处与许可 ────────────────────────────────────────────────
    no_src = [e for e in entries if e.get("source_kind") in REF_KINDS and is_bad(e.get("source_ref"))]
    if no_src:
        add("FAIL", "O4", f"{len(no_src)} 条非原创条目**说不出出处**",
            "；".join(f"{e.get('id')}「{e.get('name')}」→ {e.get('source_ref')}" for e in no_src))
    else:
        add("PASS", "O4", "所有非原创条目都有出处")

    no_lic = [e for e in entries if e.get("source_kind") in REF_KINDS and is_bad(e.get("license"))]
    if no_lic:
        add("FAIL", "O5", f"{len(no_lic)} 条非原创条目**没有可用许可**",
            "；".join(f"{e.get('id')}「{e.get('name')}」→ {e.get('license')}" for e in no_lic))
    else:
        add("PASS", "O5", "所有非原创条目都有许可记录")

    # ── O6 / O7 参考素材越界 ──────────────────────────────────────────────
    leaked = []
    for e in entries:
        ev = str(e.get("evidence") or "")
        if e.get("type") == "reference" and e.get("usage") == "in_film":
            leaked.append(f"{e.get('id')}「{e.get('name')}」标了 usage=in_film")
        elif e.get("usage") == "concept" and re.search(r"成片|final|output", ev, re.I):
            leaked.append(f"{e.get('id')}「{e.get('name')}」usage=concept 但证据指向成片：{ev}")
    if leaked:
        add("FAIL", "O6/O7", f"{len(leaked)} 处**参考素材越界**（仅取认知的素材进了成片）",
            "；".join(leaked) + "　→ 参考只准提取结构/节奏，禁止任何像素或台词迁移")
    else:
        n_ref = len([e for e in entries if e.get("usage") == "concept"])
        add("PASS", "O6/O7", f"无参考素材越界（{n_ref} 条 usage=concept 均未进入成片）")

    # ── W1 无证据 ─────────────────────────────────────────────────────────
    no_ev = [e for e in entries if not str(e.get("evidence") or "").strip()]
    if no_ev:
        add("WARN", "W1", f"{len(no_ev)} 条记录没有 evidence（无留痕，事后不可查）",
            "、".join(str(e.get("id")) for e in no_ev))
    else:
        add("PASS", "W1", "所有条目都有 evidence 留痕")

    # ── W2 台账过期 ───────────────────────────────────────────────────────
    upd = str(ledger.get("updated") or "").strip()
    try:
        days = (date.today() - datetime.strptime(upd[:10], "%Y-%m-%d").date()).days
        if days > 14:
            add("WARN", "W2", f"台账已 {days} 天未更新（更新于 {upd}）", "成片推进后台账要跟着走")
        else:
            add("PASS", "W2", f"台账 {days} 天前更新（{upd}）")
    except Exception:
        add("WARN", "W2", f"台账 updated 字段无法解析：{upd!r}（应写 YYYY-MM-DD）")

    # ── INFO 统计 ─────────────────────────────────────────────────────────
    from collections import Counter
    kinds = Counter(str(e.get("source_kind")) for e in entries)
    orig = kinds.get("original", 0)
    add("INFO", "I1", f"来源构成：原创 {orig} / 公有领域 {kinds.get('public_domain', 0)} / "
                      f"已授权 {kinds.get('licensed', 0)} / 参考 {kinds.get('reference', 0)} / "
                      f"改编 {kinds.get('adapted', 0)}（共 {len(entries)} 条）",
        f"原创占比 {orig / len(entries):.0%}")
    risk = [str(e.get("id")) for e in entries if is_bad(e.get("license")) or is_bad(e.get("source_ref"))]
    if risk:
        add("INFO", "I2", f"待补材料的条目 {len(risk)} 条", "、".join(risk))
    return R


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--provenance", default=str(DEFAULT_ROOT / "provenance.json"))
    ap.add_argument("--root", default=str(DEFAULT_ROOT))
    ap.add_argument("--outdir")
    a = ap.parse_args()

    pp, root = Path(a.provenance), Path(a.root)
    if not pp.exists():
        print(f"来源台账不存在：{pp}\n→ 先按 创意与来源台账模板.md 建一份。", file=sys.stderr)
        return 1
    try:
        ledger = json.loads(pp.read_text(encoding="utf-8"))
    except json.JSONDecodeError as ex:
        print(f"来源台账 JSON 解析失败：{ex}", file=sys.stderr)
        return 1

    res = check(ledger, root)

    icon = {"FAIL": "✗", "WARN": "⚠", "PASS": "✓", "INFO": "·"}
    print("═" * 68)
    print(f"原创性与来源台账门禁 ｜ {ledger.get('project', '?')} ｜ {pp.name}")
    print("  ※ 本门禁保证「若被查重，拿得出材料自证」；不等于已做全库查重。")
    print("═" * 68)
    for r in res:
        print(f"  {icon[r['level']]}  [{r['rule']}] {r['msg']}")
        if r["evidence"]:
            print(f"           ↳ {r['evidence']}")

    fails = [r for r in res if r["level"] == "FAIL"]
    warns = [r for r in res if r["level"] == "WARN"]
    print("─" * 68)
    print(f"FAIL {len(fails)} ｜ WARN {len(warns)} ｜ PASS {len([r for r in res if r['level'] == 'PASS'])}")
    if fails:
        print("→ 拒收：先补齐台账，**不要**带着说不清来源的素材进成片。")

    # 输出**固定 ASCII 名**，且落在**项目侧**运行态目录。
    # ⚠ 两处修正（2026-10-01，端到端实测暴露）：
    #   ① 旧版用 `ledger["project"]`（= 剧名）当文件名 → **内容回流进能力仓库的输出**，
    #      换剧就变名、且剧名进了能力侧的产物路径；
    #   ② 旧版默认目录是 `HERE / "_orig_gate"`（**能力仓库内**）→ 运行态落在产品仓库里，
    #      与"能力仓库不装运行态"的边界冲突。改到项目侧 `<产线>/_orig_gate/`。
    out = Path(a.outdir) if a.outdir else (_proj_mod().WORKSPACE / "_orig_gate")
    out.mkdir(parents=True, exist_ok=True)
    jf = out / "originality.json"
    jf.write_text(json.dumps(
        {"provenance": str(pp), "root": str(root), "results": res,
         "summary": {"FAIL": len(fails), "WARN": len(warns)}}, ensure_ascii=False, indent=2),
        encoding="utf-8")
    print(f"结构化结论：{jf}")
    return 2 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
