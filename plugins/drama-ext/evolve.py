# -*- coding: utf-8 -*-
"""evolve.py —— directing 经验库置信度升级与回注 diff 生成器（W2-2）。

闭环位置：
  shotlang_check --store → _inbox/（草稿区）+ stats.json（签名跨源计数）
  evolve status          → 人看哪些判据 ≥2 源命中、该升 [规律]
  evolve propose         → 机器生成回注 diff 预览，人确认后才动手改 gen-*.md

硬纪律（本工具强制执行）：
  · 机器永不直接改 gen-*.md / sbSystem——propose 只出预览，apply 永远是人；
  · 升级候选必须「跨源」≥2（stats.json 里 count 字段），单部片连发不算数；
  · 已回注（absorbed）的条目不进 propose——它已在经验文件里。

用法：
  python evolve.py status --knowledge <directing_dir>
  python evolve.py propose --knowledge <directing_dir> --sig "K5·场景首镜未定场" [--html out.html]
"""
from __future__ import annotations

import argparse
import difflib
import html
import json
import re
import sys
from datetime import date
from pathlib import Path

UPGRADE_THRESHOLD = 2  # 跨源命中 ≥2 → 升 [规律] 候选

_ENTRY = re.compile(r"- \[(FAIL|WARN)·单例\] (\S+?) · (.+?)(?:\s+<!--|$)", re.M)


def _norm_sig(kind: str) -> str:
    return re.sub(r"^([A-K]\d+)-", r"\1·", kind)


def _load(knowledge: Path) -> tuple[dict, dict[str, list[tuple[str, str, str]]]]:
    stats_p = knowledge / "_inbox" / "stats.json"
    stats = json.loads(stats_p.read_text(encoding="utf-8")) if stats_p.exists() else {}
    entries: dict[str, list[tuple[str, str, str]]] = {}  # sig -> [(layer, kind, line)]
    inbox = knowledge / "_inbox"
    if inbox.is_dir():
        for md in sorted(inbox.glob("*.md")):
            layer = md.stem
            for m in _ENTRY.finditer(md.read_text(encoding="utf-8")):
                kind = m.group(2)
                entries.setdefault(_norm_sig(kind), []).append((layer, kind, m.group(0).strip()))
    return stats, entries


def cmd_status(a) -> int:
    knowledge = Path(a.knowledge)
    if not knowledge.is_dir():
        print(f"经验库目录不存在: {knowledge}", file=sys.stderr)
        return 3
    stats, entries = _load(knowledge)
    if not stats:
        print("stats.json 为空——先跑 shotlang_check --store 进料。")
        return 0
    rows = sorted(stats.items(), key=lambda kv: (-kv[1]["count"], kv[0]))
    print(f"{'签名':<28}{'跨源':>4}  {'层':<22}来源")
    print("-" * 90)
    n_cand = 0
    for sig, e in rows:
        flag = "🔺升[规律]" if e["count"] >= UPGRADE_THRESHOLD else "         "
        if e["count"] >= UPGRADE_THRESHOLD:
            n_cand += 1
        layers = ",".join(e["layers"])
        srcs = f"{len(e['sources'])} 个: {'; '.join(e['sources'][:3])}"
        print(f"{sig:<28}{e['count']:>4}  {layers:<22}{srcs}  {flag}")
        print(f"{'':<28}    └ 最近: {e['last'][:70]}")
    print("-" * 90)
    print(f"共 {len(rows)} 个签名，{n_cand} 个达到升级候选（≥{UPGRADE_THRESHOLD} 源）。"
          f"草稿区待过目 {sum(len(v) for v in entries.values())} 条。")
    print("下一步: evolve propose --knowledge <dir> --sig <签名> 生成回注 diff 预览（不落地）。")
    return 0


def cmd_propose(a) -> int:
    knowledge = Path(a.knowledge)
    stats, entries = _load(knowledge)
    sig = a.sig
    e = stats.get(sig)
    if not e:
        print(f"stats.json 里没有签名「{sig}」。先 evolve status 看有哪些。", file=sys.stderr)
        return 3
    if e["count"] < UPGRADE_THRESHOLD:
        print(f"「{sig}」跨源仅 {e['count']} < {UPGRADE_THRESHOLD}，不够升级门槛——留 [单例] 继续观察。",
              file=sys.stderr)
        return 2
    mine = entries.get(sig, [])
    if not mine:
        print(f"「{sig}」没有草稿区条目（可能已回注进 gen-*.md）——无需 propose。", file=sys.stderr)
        return 2
    layer = e["layers"][0]
    target = knowledge / f"{layer}.md"
    base = target.read_text(encoding="utf-8") if target.exists() else ""
    # 提议块：去重（按镜号保留最新一条叙述），升格 [单例]→[规律]
    seen: set[str] = set()
    body = []
    for _l, kind, line in mine:
        sid = line.split(" · ", 2)[1].split("：", 1)[0] if " · " in line else line[:20]
        if sid in seen:
            continue
        seen.add(sid)
        body.append(line.replace("·单例]", "·规律]").split("  <!--")[0])
    block = (f"\n## [规律] {sig}（{e['count']} 源命中，{date.today().isoformat()} 由 evolve.py 提议）\n"
             + "\n".join(body)
             + f"\n- 建议处置：见各条目原始判据；回注后跑 shotlang_check 复查该判据不再批量触发。\n")
    proposed = base.rstrip("\n") + "\n" + block
    diff = "".join(difflib.unified_diff(base.splitlines(keepends=True),
                                        proposed.splitlines(keepends=True),
                                        fromfile=f"a/{layer}.md", tofile=f"b/{layer}.md"))
    print(diff if diff else "（目标文件为空，diff 即全量新增）")
    print(f"\n── 回注人工闸：确认后把上面 [规律] 段粘进 {target}，"
          f"并在 _inbox/{layer}.md 删掉已吸收条目（下次 store 会按 absorbed 自动跳过已回注项）。",
          file=sys.stderr)
    if a.html:
        out = Path(a.html)
        lines = [f"""<!doctype html><html lang="zh"><head><meta charset="utf-8">
<title>回注预览 · {html.escape(sig)}</title>
<style>body{{font-family:Consolas,monospace;background:#1e1e1e;color:#d4d4d4;padding:24px;max-width:1100px;margin:auto}}
.add{{color:#7ec699}} .del{{color:#e06c75}} .meta{{color:#61afef}} pre{{white-space:pre-wrap;line-height:1.5}}
h1{{color:#fff;font-size:18px}} .note{{color:#e5c07b;margin-top:16px;font-family:Microsoft YaHei,sans-serif}}</style>
</head><body><h1>evolve 回注预览（不落盘，人确认后才改 {html.escape(layer)}.md）</h1><pre>"""]
        for ln in (diff or block).splitlines():
            cls = ("add" if ln.startswith("+") else "del" if ln.startswith("-")
                   else "meta" if ln.startswith(("---", "+++", "@@")) else "")
            lines.append(f'<span class="{cls}">{html.escape(ln)}</span>')
        lines.append(f'</pre><p class="note">人工闸：确认 diff 后粘进 {html.escape(str(target))}；'
                     f'升级条件已由 stats.json 的 {e["count"]} 源计数满足。机器未改任何文件。</p></body></html>')
        out.write_text("\n".join(lines), encoding="utf-8")
        print(f"HTML 预览: {out}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="directing 经验库升级与回注 diff 生成器（只预览，不落地）")
    sub = ap.add_subparsers(dest="verb", required=True)
    s = sub.add_parser("status", help="签名计数一览 + 升级候选")
    s.add_argument("--knowledge", required=True)
    p = sub.add_parser("propose", help="生成回注 unified diff 预览（人工闸）")
    p.add_argument("--knowledge", required=True)
    p.add_argument("--sig", required=True)
    p.add_argument("--html", help="同时输出 HTML 预览页")
    a = ap.parse_args()
    return cmd_status(a) if a.verb == "status" else cmd_propose(a)


if __name__ == "__main__":
    sys.exit(main())
