# -*- coding: utf-8 -*-
"""accept_dashboard.py —— 门槛回归看板（W2-3）。

三个核心指标（每个都有明确定义 + 数据源，没有定义的数字不进看板）：

| 指标 | 定义 | 数据源 |
|---|---|---|
| gen 一次通过率 | Σ(首次验收即 pass 的镜) / Σ(被验收镜) | 各项目 **/分镜验收单.json 的 shots[].text/lipsync.verdict |
| 人判翻转率   | Σ(waive+flip_pass) / Σ(FAIL 镜)——人推翻机器判定的比例 | **_flips.jsonl（accept_loop waive 留痕） |
| 门禁误报率   | Σ(waive 且 reason 含「误报」) / Σ(FAIL 镜)；>15% 触发判据降级告警 | 同上 + 验收单 |

辅助：digest 签名 Top、升 [规律] 候选数、草稿区待过目数（回注周期代理）。

用法：
  python accept_dashboard.py [--projects D:/project/novel/ai-drama-projects]
                             [--knowledge <directing_dir>] [--html out.html] [--json]
"""
from __future__ import annotations

import argparse
import html
import json
import sys
from collections import Counter
from pathlib import Path

FALSE_POSITIVE_KEYWORD = "误报"
FP_ALERT_THRESHOLD = 0.15  # 设计方案第四部分：超 15% 触发判据降级告警（误报与没牙一样有害）


def _verdict_of(shot: dict) -> str:
    """镜级总判：任一门 FAIL 即 fail；含 SKIP 即 skip（缺素材未验，不进一次通过率分母）；否则 pass。
    验收单 verdict 是大写（PASS/FAIL/SKIP）——大小写不敏感比较。"""
    t = str((shot.get("text") or {}).get("verdict") or "").upper()
    l = str((shot.get("lipsync") or {}).get("verdict") or "").upper()
    if "FAIL" in (t, l):
        return "fail"
    if "SKIP" in (t, l):
        return "skip"
    return "pass"


def scan(projects: Path, knowledge: Path | None) -> dict:
    sheets = sorted(projects.rglob("分镜验收单.json"))
    flips_files = sorted(projects.rglob("_flips.jsonl"))

    sheets_info = []
    total = Counter()
    for sp in sheets:
        try:
            d = json.loads(sp.read_text(encoding="utf-8"))
        except Exception:
            continue
        n_pass = n_fail = n_skip = 0
        for s in d.get("shots", []):
            v = _verdict_of(s)
            if v == "fail":
                n_fail += 1
            elif v == "skip":
                n_skip += 1
            else:
                n_pass += 1
        sheets_info.append({"file": str(sp), "shots": n_pass + n_fail + n_skip,
                            "pass": n_pass, "fail": n_fail, "skip": n_skip})
        total["shots"] += n_pass + n_fail + n_skip
        total["pass"] += n_pass
        total["fail"] += n_fail
        total["skip"] = total.get("skip", 0) + n_skip

    flips = []
    for fp in flips_files:
        for ln in fp.read_text(encoding="utf-8").splitlines():
            ln = ln.strip()
            if ln:
                try:
                    flips.append(json.loads(ln))
                except Exception:
                    pass
    n_waive = sum(1 for f in flips if f.get("verdict") == "waive")
    n_flip_pass = sum(1 for f in flips if f.get("verdict") == "flip_pass")
    n_regen = sum(1 for f in flips if f.get("verdict") == "regen")
    n_fp = sum(1 for f in flips if f.get("verdict") == "waive"
               and FALSE_POSITIVE_KEYWORD in (f.get("reason") or ""))

    fails = total["fail"]
    metrics = {
        "gen_first_pass_rate": (total["pass"] / total["shots"]) if total["shots"] else None,
        "flip_rate": ((n_waive + n_flip_pass) / fails) if fails else None,
        "false_positive_rate": (n_fp / fails) if fails else None,
        "fp_alert": (fails > 0 and n_fp / fails > FP_ALERT_THRESHOLD),
        "regen_rate": (n_regen / fails) if fails else None,
    }

    digest_top, upgrade_candidates, pending = [], 0, 0
    if knowledge and (knowledge / "_inbox").is_dir():
        stats_p = knowledge / "_inbox" / "stats.json"
        if stats_p.exists():
            stats = json.loads(stats_p.read_text(encoding="utf-8"))
            digest_top = sorted(stats.items(), key=lambda kv: -kv[1]["count"])[:8]
            upgrade_candidates = sum(1 for e in stats.values() if e["count"] >= 2)
        pending = sum(1 for md in (knowledge / "_inbox").glob("*.md")
                      for ln in md.read_text(encoding="utf-8").splitlines()
                      if ln.startswith("- ["))

    return {"sheets": sheets_info, "total": dict(total), "flip_records": flips,
            "flips": {"waive": n_waive, "flip_pass": n_flip_pass, "regen": n_regen,
                      "false_positive": n_fp, "total": len(flips)},
            "metrics": metrics,
            "evolve": {"digest_top": digest_top, "upgrade_candidates": upgrade_candidates,
                       "pending_entries": pending}}


def _pct(x) -> str:
    return f"{x * 100:.1f}%" if x is not None else "—（无样本）"


def render_text(d: dict) -> str:
    m = d["metrics"]
    lines = [
        f"验收单 {len(d['sheets'])} 份 / 镜 {d['total'].get('shots', 0)}"
        f"（pass {d['total'].get('pass', 0)} / fail {d['total'].get('fail', 0)}"
        f" / skip {d['total'].get('skip', 0)}）",
        f"翻转留痕 {d['flips']['total']} 条（waive {d['flips']['waive']} / flip_pass {d['flips']['flip_pass']}"
        f" / regen {d['flips']['regen']}，其中标「误报」{d['flips']['false_positive']}）",
        f"gen 一次通过率 = {_pct(m['gen_first_pass_rate'])}",
        f"人判翻转率     = {_pct(m['flip_rate'])}（waive+flip_pass / FAIL 镜）",
        f"门禁误报率     = {_pct(m['false_positive_rate'])}（waive 且 reason 含「误报」/ FAIL 镜）"
        + ("  ⚠️ 超 15% 阈值——按方案回注判据降级 WARN" if m["fp_alert"] else ""),
        f"regen 判真率   = {_pct(m['regen_rate'])}（regen / FAIL 镜）",
        f"经验库：digest 签名 Top{len(d['evolve']['digest_top'])}，"
        f"升[规律]候选 {d['evolve']['upgrade_candidates']}，草稿区待过目 {d['evolve']['pending_entries']} 条",
    ]
    for s in d["sheets"]:
        lines.append(f"  - {Path(s['file']).parent.parent.name}/{Path(s['file']).name}"
                     f"：{s['shots']} 镜 pass {s['pass']} / fail {s['fail']}")
    return "\n".join(lines)


def render_html(d: dict) -> str:
    m = d["metrics"]
    fp_cls = "bad" if m["fp_alert"] else "ok"
    rows = "".join(
        f"<tr><td>{html.escape(Path(s['file']).parent.parent.name)}</td>"
        f"<td>{s['shots']}</td><td class=ok>{s['pass']}</td><td class={'bad' if s['fail'] else ''}>{s['fail']}</td></tr>"
        for s in d["sheets"])
    top = "".join(f"<tr><td>{html.escape(sig)}</td><td>{e['count']}</td>"
                  f"<td>{html.escape('; '.join(e['sources'][:3]))}</td></tr>"
                  for sig, e in d["evolve"]["digest_top"])
    flips_rows = "".join(
        f"<tr><td>{f.get('at','')}</td><td>{html.escape(str(f.get('shot','')))}</td>"
        f"<td>{f.get('verdict','')}</td><td>{html.escape(str(f.get('reason',''))[:60])}</td></tr>"
        for f in d.get("flip_records", [])[:50])
    return f"""<!doctype html><html lang="zh"><head><meta charset="utf-8">
<title>门槛回归看板</title><style>
body{{font-family:Microsoft YaHei,sans-serif;background:#f6f7f9;color:#222;margin:24px auto;max-width:1000px}}
h1{{font-size:20px}} h2{{font-size:15px;margin-top:28px;color:#444}}
table{{border-collapse:collapse;width:100%;background:#fff}} td,th{{border:1px solid #e2e4e8;padding:6px 10px;font-size:13px;text-align:left}}
th{{background:#f0f2f5}} .ok{{color:#1a7f37}} .bad{{color:#c0392b;font-weight:600}}
.kpi{{display:inline-block;background:#fff;border:1px solid #e2e4e8;border-radius:8px;padding:14px 22px;margin:0 12px 12px 0}}
.kpi .v{{font-size:26px;font-weight:700}} .kpi .k{{font-size:12px;color:#666}}
.note{{font-size:12px;color:#888}}</style></head><body>
<h1>门槛回归看板 <span class=note>（{len(d['sheets'])} 份验收单 / {d['total'].get('shots',0)} 镜 / 翻转 {d['flips']['total']} 条）</span></h1>
<div class=kpi><div class=v>{_pct(m['gen_first_pass_rate'])}</div><div class=k>gen 一次通过率（pass/全镜）</div></div>
<div class=kpi><div class=v>{_pct(m['flip_rate'])}</div><div class=k>人判翻转率（推翻机器/FAIL）</div></div>
<div class=kpi><div class=v style="color:{'#c0392b' if m['fp_alert'] else '#1a7f37'}">{_pct(m['false_positive_rate'])}</div>
<div class=k>门禁误报率（阈值 15%）</div></div>
<div class=kpi><div class=v>{d['evolve']['upgrade_candidates']}</div><div class=k>升[规律]候选（≥2 源）</div></div>
<div class=kpi><div class=v>{d['evolve']['pending_entries']}</div><div class=k>草稿区待过目（回注周期代理）</div></div>
{f'<p class="bad">⚠️ 误报率超 15%——按复盘方案把对应判据降级 WARN 并回注经验库（误报与没牙一样有害）。</p>' if m['fp_alert'] else ''}
<h2>指标口径（没定义的数字不上看板）</h2>
<table><tr><th>指标</th><th>定义</th><th>数据源</th></tr>
<tr><td>gen 一次通过率</td><td>Σ首次验收即 pass 镜 / Σ被验收镜</td><td>各项目 分镜验收单.json</td></tr>
<tr><td>人判翻转率</td><td>Σ(waive+flip_pass) / Σ(FAIL 镜)</td><td>_flips.jsonl</td></tr>
<tr><td>门禁误报率</td><td>Σ(waive 且 reason 含「误报」) / Σ(FAIL 镜)</td><td>_flips.jsonl + 验收单</td></tr>
</table>
<h2>验收单明细</h2>
<table><tr><th>项目</th><th>镜数</th><th>pass</th><th>fail</th></tr>{rows}</table>
<h2>翻转留痕（最近 50 条）</h2>
<table><tr><th>时间</th><th>镜</th><th>判定</th><th>理由</th></tr>{flips_rows}</table>
<h2>digest 签名 Top（自进化进料热度）</h2>
<table><tr><th>签名</th><th>跨源</th><th>来源</th></tr>{top}</table>
<p class=note>生成：accept_dashboard.py · 机器不改动任何数据来源文件</p>
</body></html>"""


def main() -> int:
    ap = argparse.ArgumentParser(description="门槛回归看板（翻转率/误报率/一次通过率）")
    ap.add_argument("--projects", default=r"D:/project/novel/ai-drama-projects")
    ap.add_argument("--knowledge", default="")
    ap.add_argument("--html", help="输出 HTML 看板路径")
    ap.add_argument("--json", action="store_true", help="只输出指标 JSON")
    a = ap.parse_args()
    d = scan(Path(a.projects), Path(a.knowledge) if a.knowledge else None)
    if a.json:
        print(json.dumps(d["metrics"] | {"flips": d["flips"], "evolve": d["evolve"]},
                         ensure_ascii=False, indent=1))
    else:
        print(render_text(d))
    if a.html:
        Path(a.html).write_text(render_html(d), encoding="utf-8")
        print(f"HTML 看板: {a.html}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
