#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""accept_loop —— 半人工验收回环（复盘方案 Wave 1，2026-10-11）。

把 shotAccept 的验收单 FAIL 按「修复参数可执行性」分三档，机器干 A 档、
给人出 B 档决策包、C 档豁免留痕：

  A 自动修    口型 offset 超限但人脸占比健康且台词没 FAIL
              → ffmpeg 帧移秒级修复（零 GPU），产物 -shifted.mp4，不动原片
  B 选择性重出 根因在生成期（台词漂移 / 脸帧占比低=糊片无脸）→ 人勾选后出重出工单
  C 豁免      机器不预填；人把 A/B 项移进 C 并写理由，进翻转归档喂门槛校准

动词：
  classify  验收单 → 三档分类 JSON（含每镜量化指标与修法建议）
  pack      分类 → 一页 HTML 决策包（分档清单/指标/成本/经验引用）
  fix       A 档帧移（默认 dry-run 打印命令；--apply 才执行）
  order     人勾选 B 档镜号 → 重出工单 JSON（gen.only 补丁 + 重跑命令）
  waive     人判豁免/翻转 → 追加进 _flips.jsonl（门槛校准进料）

纪律（与全仓一致）：
  - 显式失败优于静默降级：判不出来的条目进 B 并标注「需人看」，绝不自动放行。
  - 不烧卡的不动成片：fix 只产 -shifted.mp4 新文件，原片一字节不改。
  - 全部取值走 argv/文件，不拼 -c。
"""

import argparse
import datetime as _dt
import json
import shutil
import subprocess
import sys
from pathlib import Path

FPS_FALLBACK = 24
REGEN_MIN_PER_SHOT = 38           # 实测 H3 单镜出片约 38 分钟（15s 验证片口径，仅估算）
EXPERIENCE_REFS = [               # 决策包里引用的经验文件（directing 经验库）
    "knowledge/directing/accept-lipsync.md",
    "knowledge/directing/accept-asr.md",
    "knowledge/directing/gen-h3.md",
]


# ── 三档分类 ─────────────────────────────────────────────────────────────

def classify(accept_path: Path) -> dict:
    data = json.loads(accept_path.read_text(encoding="utf-8"))
    tiers = {"A": [], "B": [], "C": [], "pass": [], "skip": []}
    for s in data.get("shots", []):
        shot = str(s.get("shot", "?"))
        t = s.get("text") or {}
        l = s.get("lipsync") or {}
        tv, lv = t.get("verdict"), l.get("verdict")
        entry = {
            "shot": shot,
            "clip": s.get("clip", ""),
            "text_verdict": tv,
            "similarity": t.get("similarity"),
            "lip_verdict": lv,
            "offset_frames": l.get("offset_frames"),
            "face_rate": l.get("face_rate"),
            "why": (t.get("why") or "") + (" | " if t.get("why") and l.get("why") else "") + (l.get("why") or ""),
        }
        if tv == "SKIP" and lv == "SKIP":
            tiers["skip"].append(entry)                       # 无台词镜：设计豁免，只记账
            continue
        if tv == "FAIL":
            entry["reason"] = "台词门 FAIL（根因在生成期：漂移/即兴发声），帧移救不了 → 重出"
            tiers["B"].append(entry)
            continue
        if lv == "FAIL":
            face = l.get("face_rate")
            off = l.get("offset_frames") or 0.0
            if face is not None and face < 0.6:
                entry["reason"] = f"脸帧占比 {face:.2f} < 0.6（糊片/裁脸/无脸），offset 不可信 → 重出"
                tiers["B"].append(entry)
            elif abs(off) > 1:
                # 2026-10-11 实测证伪（禁忌之夏 zd-01，offset +11）：对同一镜做三种
                # 物理正确的帧移（视频前移/后移/音轨延迟），gate 的 offset 只变动 2~4 帧
                # 或顶到 ±15 边界——SyncNet 在 3 秒短镜 + 冻结帧污染下不是线性位移计。
                # ⇒ 帧移救不回该 gate 的 offset FAIL；A 档降级为实验档，默认按 B 重出。
                entry["shift_frames"] = int(round(off))
                entry["experimental"] = True
                entry["reason"] = (f"offset {off:+.0f} 帧超限、脸帧健康；但帧移修法已被实测证伪"
                                   f"（gate 不线性响应）→ 默认按 B 重出；帧移仅 --experimental 下可试")
                tiers["A"].append(entry)
            else:
                entry["reason"] = "口型 FAIL 但 offset/face 口径对不上，判不出来 → 人看"
                tiers["B"].append(entry)
            continue
        tiers["pass"].append(entry)
    out = {
        "accept": str(accept_path),
        "overall": data.get("overall"),
        "generated_at": _dt.datetime.now().isoformat(timespec="seconds"),
        "tiers": tiers,
        "summary": {k: len(v) for k, v in tiers.items()},
    }
    return out


def _shift_plan(shift: int, fps: int) -> str:
    """帧移的 ffmpeg 策略（人读版）。正=画面前移（裁头补尾），负=画面后移（补头裁尾）。"""
    n = abs(shift)
    if shift > 0:
        return f"裁掉视频头 {n} 帧 + 尾帧冻结补 {n} 帧（音轨不动）"
    return f"首帧冻结补 {n} 帧到视频头 + 尾部裁 {n} 帧（音轨不动）"


# ── A 档帧移 ─────────────────────────────────────────────────────────────

def probe_fps(clip: Path, ffmpeg: str) -> int:
    exe = ffmpeg if ffmpeg else "ffprobe"
    try:
        r = subprocess.run(
            [exe, "-v", "error", "-select_streams", "v:0", "-show_entries",
             "stream=r_frame_rate", "-of", "csv=p=0", str(clip)],
            capture_output=True, text=True, timeout=30)
        num, _, den = r.stdout.strip().partition("/")
        f = int(num) / (int(den) if den else 1)
        return round(f) if f > 1 else FPS_FALLBACK
    except Exception:
        return FPS_FALLBACK


def fix_tier_a(cls: dict, apply_: bool, experimental: bool, ffmpeg: str, out_dir: Path | None) -> int:
    if apply_ and not experimental:
        print("[ERR] A 档帧移已被实测证伪（gate 不线性响应）：--apply 必须同时加 --experimental",
              file=sys.stderr)
        return 2
    ff = ffmpeg or "ffmpeg"
    for e in cls["tiers"]["A"]:
        clip = Path(e["clip"])
        shift = e["shift_frames"]
        if not clip.is_file():
            print(f"[ERR] {e['shot']}: 成片不存在 {clip}", file=sys.stderr)
            return 2
        fps = probe_fps(clip, ffmpeg)
        n = abs(shift)
        target = (out_dir or clip.parent) / (clip.stem + f"_shifted{shift:+d}f.mp4")
        if shift > 0:   # 画面前移：裁头 + 尾帧冻结补齐（总长不变，音轨不动）
            # trim 只认小数秒不认分数表达式（11/24 会报 Invalid argument，实测 2026-10-11）
            sec = f"{n / fps:.6f}".rstrip("0").rstrip(".")
            vf = f"trim=start={sec},setpts=PTS-STARTPTS,tpad=stop_mode=clone:stop={n}"
        else:           # 画面后移：首帧冻结补头（总长多 n 帧，下游 g1 按实测时长对账时发现并裁剪）
            vf = f"tpad=start_mode=clone:start={n},setpts=PTS-STARTPTS"
        cmd = [ff, "-y", "-i", str(clip), "-filter_complex",
               f"[0:v]{vf}[v]", "-map", "[v]", "-map", "0:a?",
               "-c:v", "libx264", "-crf", "16", "-c:a", "copy", str(target)]
        print(f"[{'APPLY' if apply_ else 'DRY '}] {e['shot']} shift={shift:+.0f}f fps={fps} "
              f"({_shift_plan(shift, fps)}) -> {target.name}")
        if apply_:
            r = subprocess.run(cmd, capture_output=True, text=True)
            if r.returncode != 0:
                print(f"[ERR] {e['shot']}: ffmpeg 失败：{r.stderr[-300:]}", file=sys.stderr)
                return 2
    if not apply_:
        print("（dry-run：加 --apply 才真正执行；产物为 *_shifted±Nf.mp4，原片不动）")
    return 0


# ── 决策包 ───────────────────────────────────────────────────────────────

def pack_html(cls: dict, out: Path) -> None:
    t = cls["tiers"]
    rows = []
    for tier, title, color in [("A", "A · 自动修（ffmpeg 帧移，秒级零 GPU）", "#0F6E56"),
                               ("B", "B · 选择性重出（人勾选；根因在生成期）", "#993C1D"),
                               ("C", "C · 豁免（人拍板留痕，机器不预填）", "#854F0B")]:
        items = t[tier]
        rows.append(f"<h2 style='color:{color}'>{title} — {len(items)} 镜</h2>")
        if not items:
            rows.append("<p>（空）</p>")
            continue
        rows.append("<table border=1 cellspacing=0 cellpadding=4>"
                    "<tr><th>镜号</th><th>台词门</th><th>相似度</th><th>口型门</th>"
                    "<th>offset(帧)</th><th>脸帧占比</th><th>判定与建议</th></tr>")
        for e in items:
            rows.append(
                "<tr>"
                f"<td>{e['shot']}</td><td>{e.get('text_verdict')}</td>"
                f"<td>{e.get('similarity')}</td><td>{e.get('lip_verdict')}</td>"
                f"<td>{e.get('offset_frames')}</td><td>{e.get('face_rate')}</td>"
                f"<td>{e.get('reason') or e.get('why') or ''}</td></tr>")
        rows.append("</table>")
    cost = len(t["B"]) * REGEN_MIN_PER_SHOT
    html = f"""<!doctype html><html lang=zh><head><meta charset=utf-8>
<title>验收决策包</title></head><body style="font-family:sans-serif;max-width:960px;margin:24px">
<h1>验收决策包</h1>
<p>来源：{cls['accept']} ｜ 生成：{cls['generated_at']} ｜ 总判：{cls['overall']}</p>
<p>汇总：A {len(t['A'])} ｜ B {len(t['B'])}（重出估算 ≈{cost} 分钟 GPU，按 {REGEN_MIN_PER_SHOT} 分/镜）｜
豁免 {len(t['C'])} ｜ 通过 {len(t['pass'])} ｜ 无台词 SKIP {len(t['skip'])}</p>
<p>经验引用：{' / '.join(EXPERIENCE_REFS)}（处理对应 FAIL 前先读）</p>
{''.join(rows)}
<h2>人判操作</h2>
<ol>
<li>A 档确认后跑：<code>python accept_loop.py fix --class 分类.json --apply</code></li>
<li>B 档勾选后出工单：<code>python accept_loop.py order --class 分类.json --shots zd-08,zd-10</code></li>
<li>豁免/翻转留痕：<code>python accept_loop.py waive --class 分类.json --shot zd-14 --verdict waive --reason "…"</code></li>
</ol>
</body></html>"""
    out.write_text(html, encoding="utf-8")


# ── 回环工单 / 翻转归档 ──────────────────────────────────────────────────

def order(cls: dict, shots: list[str], out: Path | None) -> int:
    b_map = {e["shot"]: e for e in cls["tiers"]["B"]}
    unknown = [s for s in shots if s not in b_map]
    if unknown:
        print(f"[ERR] 这些镜号不在 B 档，不能进重出工单：{unknown}（先 waive 或检查分类）",
              file=sys.stderr)
        return 2
    order_doc = {
        "created_at": _dt.datetime.now().isoformat(timespec="seconds"),
        "source_accept": cls["accept"],
        "regen_shots": shots,
        "detail": [b_map[s] for s in shots],
        "profile_patch": {"flow": {"args": {"gen": {
            "only": [int("".join(c for c in s if c.isdigit())) for s in shots],
            "skipExisting": False,
            "seedBase": int(_dt.datetime.now().timestamp()) % 100_000_000,
        }}}},
        "run_hint": "改 seedBase 是为了不让 H3 复现同一抽卡结果；重跑：prodline run --profile <profile> --only gen",
    }
    dst = out or Path(cls["accept"]).parent / "重出工单.json"
    dst.write_text(json.dumps(order_doc, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"工单已写 {dst}：重出 {len(shots)} 镜 "
          f"（约 {len(shots) * REGEN_MIN_PER_SHOT} 分钟 GPU）")
    return 0


def waive(cls_path: Path, shot: str, verdict: str, reason: str,
          flips: Path | None) -> int:
    if verdict not in ("waive", "regen", "flip_pass"):
        print("[ERR] verdict 只接受 waive/regen/flip_pass", file=sys.stderr)
        return 2
    rec = {
        "at": _dt.datetime.now().isoformat(timespec="seconds"),
        "accept": str(cls_path),
        "shot": shot, "verdict": verdict, "reason": reason,
    }
    dst = flips or cls_path.parent / "_flips.jsonl"
    with dst.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    print(f"已留痕 {dst}：{shot} -> {verdict}")
    return 0


# ── CLI ──────────────────────────────────────────────────────────────────

def main() -> int:
    ap = argparse.ArgumentParser(description="半人工验收回环（A 自动修 / B 重出 / C 豁免）")
    sub = ap.add_subparsers(dest="verb", required=True)

    c = sub.add_parser("classify", help="验收单 → 三档分类 JSON")
    c.add_argument("--accept", required=True)
    c.add_argument("--out")

    p = sub.add_parser("pack", help="分类 → HTML 决策包")
    p.add_argument("--class", dest="cls", required=True)
    p.add_argument("--out", required=True)

    f = sub.add_parser("fix", help="A 档 ffmpeg 帧移（默认 dry-run；--apply 需同时 --experimental）")
    f.add_argument("--class", dest="cls", required=True)
    f.add_argument("--apply", action="store_true")
    f.add_argument("--experimental", action="store_true",
                   help="实测已知 gate 对帧移不线性响应（2026-10-11）；不加此旗 --apply 拒执行")
    f.add_argument("--ffmpeg", default="")
    f.add_argument("--out-dir")

    o = sub.add_parser("order", help="B 档勾选 → 重出工单")
    o.add_argument("--class", dest="cls", required=True)
    o.add_argument("--shots", required=True, help="逗号分隔镜号，必须在 B 档")
    o.add_argument("--out")

    w = sub.add_parser("waive", help="人判豁免/翻转留痕（喂门槛校准）")
    w.add_argument("--class", dest="cls", required=True)
    w.add_argument("--shot", required=True)
    w.add_argument("--verdict", required=True)
    w.add_argument("--reason", required=True)
    w.add_argument("--flips")

    a = ap.parse_args()
    if a.verb == "classify":
        cls = classify(Path(a.accept))
        dst = Path(a.out) if a.out else Path(a.accept).parent / "验收分类.json"
        dst.write_text(json.dumps(cls, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"分类已写 {dst}：{cls['summary']}")
        return 0
    if a.verb == "pack":
        cls = json.loads(Path(a.cls).read_text(encoding="utf-8"))
        pack_html(cls, Path(a.out))
        print(f"决策包已写 {a.out}")
        return 0
    if a.verb == "fix":
        cls = json.loads(Path(a.cls).read_text(encoding="utf-8"))
        return fix_tier_a(cls, a.apply, a.experimental, a.ffmpeg,
                          Path(a.out_dir) if a.out_dir else None)
    if a.verb == "order":
        cls = json.loads(Path(a.cls).read_text(encoding="utf-8"))
        return order(cls, [s.strip() for s in a.shots.split(",") if s.strip()],
                     Path(a.out) if a.out else None)
    if a.verb == "waive":
        return waive(Path(a.cls), a.shot, a.verdict, a.reason,
                     Path(a.flips) if a.flips else None)
    return 2


if __name__ == "__main__":
    sys.exit(main())
