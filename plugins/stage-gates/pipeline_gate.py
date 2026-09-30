# -*- coding: utf-8 -*-
"""pipeline_gate.py —— 门禁**统一入口**：按序跑，**前一关 FAIL 即停**。

为什么要它：各关各自可用，但"什么时候该跑哪一关、跑完该看什么"全靠人记。
本脚本把《七阶段工作流门禁.md》执行序列变成**一条命令**，并统一三件事：
  ① **顺序**：阶段 0 → 2 → 2.5 → 4 → 5 → 5.5 → 6 → 8a → 8 → 8b，**不可乱序**；
  ② **短路**：「第 N 关 FAIL 不进第 N+1 关」——避免在上游缺陷上白烧下游成本
     （剧本改字 = 秒，视频重出 = 1.8–2.5h GPU，代价阶梯是本项目一切门禁的出发点）；
  ③ **诚实**：缺产物（如成片还没装配）**不报 FAIL，报 UNVERIFIED** —— 「没检查」≠「通过」。

用法：
  python pipeline_gate.py --ep 1                      # 剧本侧全跑（0→6，跳过分镜/成片关）
  python pipeline_gate.py --ep 1 --with-film          # 含阶段 8 成片质检（需已成片，~1–3 分钟）
  python pipeline_gate.py --ep 1 --from 5.5 --to 6    # 只跑指定区间
  python pipeline_gate.py --ep 1 --list               # 只列出各关与依赖状态
环境：文本关用系统 python；图像/成片关自动切到 LatentSync venv（有 cv2/onnxruntime）。

退出码：0 = 全过（含 UNVERIFIED）；2 = 有 FAIL；1 = 用法/环境错误。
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

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
_PKG = HERE.parent                                   # plugins/ 目录（跨插件引用用）
PROJ = Path(_proj_mod().PROJ.as_posix())
SYS_PY = sys.executable
CV_PY = Path(_proj_mod().LATENTSYNC_ROOT.as_posix() + r"/.venv/Scripts/python.exe")

SCR = PROJ / (_proj_mod().project_data("pipeline").get("script_dir") or "编剧/分集剧本")
BOARDS = PROJ / (_proj_mod().project_data("pipeline").get("boards")
                 or "分镜/黄金三集分镜脚本.md")

# ⭐ 各集剧本 / 配音清单 / 在役队列**都不在本文件里** —— 属项目内容，
#    从 `<项目根>/产线/_project_data/pipeline.json` 读（换剧 = 换数据包，不改代码）。
_PIPE = _proj_mod().project_data("pipeline")
EP_SCRIPT = {int(k): SCR / v for k, v in (_PIPE.get("episode_script") or {}).items()}
EP_DIALOGUE = {int(k): PROJ / v for k, v in (_PIPE.get("episode_dialogue") or {}).items()}
# 取不到就指向一个**显然不存在**的文件名：让第 5.5 关的 req 检查**响一声**（fail-closed），
# 而不是静默跳过 —— 静默跳过会让"没配"看起来像"配了且过了"。
_AQ = _PIPE.get("active_queue") or "<未配置 pipeline.json 的 active_queue>.json"
QUEUE = PROJ / "产线" / _AQ


def stage_defs(ep: int) -> list[dict]:
    """返回本集的关卡定义（顺序即执行顺序）。"""
    sc = EP_SCRIPT.get(ep)
    dlg = EP_DIALOGUE.get(ep)
    film = PROJ / "成片" / f"E{ep}" / f"E{ep}_字幕预览.mp4"
    subs = PROJ / "成片" / f"E{ep}" / "_subs" / f"E{ep}_dialogue.ass"
    pack = PROJ / "成片" / f"E{ep}" / "交付包"
    return [
        {"id": "0", "name": "创意孵化 · 原创性与来源台账",
         "cmd": [SYS_PY, "gate_originality.py"], "py": "sys",
         "req": [PROJ / "provenance.json"]},
        {"id": "2", "name": "剧本 · 语义体检（A3b 静帧运动 / A4 人数 / A5 高危动作）",
         "cmd": [SYS_PY, "gate_editing.py", "--script", str(sc), "--ep", str(ep)], "py": "sys",
         "req": [sc]},
        {"id": "2.5", "name": "文本 · 结构对账（T1–T10：槽镜/时长/配音/道具台账）",
         "cmd": [SYS_PY, "gate_text.py", "--script", str(sc), "--boards", str(BOARDS),
                 "--dialogue", str(dlg), "--ep", str(ep)], "py": "sys",
         "req": [sc, BOARDS]},
        {"id": "4", "name": "角色图片生成 · 参考图集体检（R1–R6）",
         "cmd": [str(CV_PY), "gate_refset.py"], "py": "cv",
         "req": [PROJ / "角色库"]},
        {"id": "5", "name": "编辑实现 · 剧本↔分镜语义对撞（A1–A5 带分镜）",
         "cmd": [SYS_PY, "gate_editing.py", "--script", str(sc), "--boards", str(BOARDS),
                 "--ep", str(ep)], "py": "sys",
         "req": [sc, BOARDS]},
        {"id": "5.5", "name": "出片输入 · 队列/prompt 前置门禁（F1–F9）",
         "cmd": [SYS_PY, "gate_prompt.py", "--queue", str(QUEUE),
                 "--script", str(sc)], "py": "sys",
         "req": [QUEUE, sc]},
        {"id": "6", "name": "图片场景生成 · 场景一致性（S1–S5）",
         "cmd": [str(CV_PY), "gate_scene.py", "--boards", str(BOARDS), "--ep", str(ep),
                 "--shots-dir", str(PROJ / "成片" / f"E{ep}")], "py": "cv",
         "req": [BOARDS]},
        {"id": "8a", "name": "成片交付 · 拆段接缝一致性（同镜拆段 CUT/CONT）",
         "cmd": [str(CV_PY), "gate_seam.py", "--ep", str(ep)], "py": "cv",
         "req": [PROJ / "成片" / f"E{ep}"], "film": True},
        {"id": "8c", "name": "成片交付 · 画风一致性（台账核验；旧写实段不得装配）",
         "cmd": [str(CV_PY), "gate_style.py", "--ep", str(ep)], "py": "cv",
         "req": [PROJ / "成片" / f"E{ep}", PROJ / "产线" / "_style_baseline.json"], "film": True},
        {"id": "8d", "name": "成片交付 · 角色外观锚点漂移（眼部遮挡/锚点外配件）",
         "cmd": [str(CV_PY), str(_PKG / "qc-gate" / "gate_appearance.py"), "--ep", str(ep)], "py": "cv",
         "req": [PROJ / "成片" / f"E{ep}"], "film": True},
        {"id": "8", "name": "成片交付 · 整片质检（L0–L7）",
         "cmd": [SYS_PY, "gate_film.py", "--film", str(film), "--subs", str(subs),
                 "--dialogue", str(dlg), "--script", str(sc), "--expect-dur", "86",
                 "--ep", str(ep)], "py": "sys",
         "req": [film], "film": True},
        {"id": "8b", "name": "成片交付 · 发布物料门禁（D 系列）",
         "cmd": [SYS_PY, "gate_delivery.py", "--pack", str(pack), "--ep", str(ep)], "py": "sys",
         "req": [pack], "film": True},
    ]


def run_stage(st: dict, ep: int, only_show: bool) -> tuple[str, str, float]:
    """跑一关。返回 (状态, 摘要, 秒)。状态 ∈ PASS/FAIL/UNVERIFIED/ERROR。"""
    missing = [str(p.relative_to(PROJ)) if str(p).startswith(str(PROJ)) else str(p)
               for p in st["req"] if not p.exists()]
    if missing:
        return "UNVERIFIED", f"缺输入：{'、'.join(missing)}", 0.0
    if st["py"] == "cv" and not CV_PY.exists():
        return "UNVERIFIED", f"缺 {CV_PY}（图像关用 venv）", 0.0
    if only_show:
        return "READY", "", 0.0

    t0 = time.time()
    try:
        p = subprocess.run(st["cmd"], cwd=str(HERE), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=3600)
        out = (p.stdout or "") + (p.stderr or "")
        tail = [x for x in out.splitlines() if x.strip()][-3:]
        last = " ｜ ".join(x.strip() for x in tail)[:220]
        if p.returncode == 3:
            return "UNVERIFIED", f"存在未验证项　｜ {last}", time.time() - t0
        if p.returncode == 2:
            return "FAIL", last, time.time() - t0
        if p.returncode == 0:
            return "PASS", last, time.time() - t0
        return "ERROR", f"rc={p.returncode}　｜ {last}", time.time() - t0
    except subprocess.TimeoutExpired:
        return "ERROR", "超时（>1h）", time.time() - t0
    except Exception as ex:  # noqa: BLE001
        return "ERROR", f"{type(ex).__name__}: {ex}", time.time() - t0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ep", type=int, default=1)
    ap.add_argument("--from", dest="frm", default=None, help="起始关 id（如 2.5）")
    ap.add_argument("--to", dest="to", default=None, help="结束关 id（如 6）")
    ap.add_argument("--with-film", action="store_true", help="包含阶段 8（需已成片）")
    ap.add_argument("--list", action="store_true", help="只列出各关与依赖状态，不执行")
    a = ap.parse_args()

    stages = stage_defs(a.ep)
    if not a.with_film:
        stages = [s for s in stages if not s.get("film")]
    if a.frm:
        ids = [s["id"] for s in stages]
        if a.frm not in ids:
            print(f"未知起始关 {a.frm}；可选：{'、'.join(ids)}", file=sys.stderr)
            return 1
        stages = stages[ids.index(a.frm):]
    if a.to:
        ids = [s["id"] for s in stages]
        if a.to not in ids:
            print(f"未知结束关 {a.to}；可选：{'、'.join(ids)}", file=sys.stderr)
            return 1
        stages = stages[:ids.index(a.to) + 1]

    print("═" * 74)
    print(f"七阶段门禁流水线 ｜ 第 {a.ep} 集 ｜ {len(stages)} 关"
          f"{'（仅列出）' if a.list else ''}")
    print("  规则：**第 N 关 FAIL → 不进第 N+1 关**；缺产物报 UNVERIFIED（没检查 ≠ 通过）")
    print("═" * 74)

    results, stopped = [], None
    for s in stages:
        if stopped:
            results.append((s, "SKIPPED", f"上游第 {stopped} 关 FAIL，未执行", 0.0))
            continue
        status, note, sec = run_stage(s, a.ep, a.list)
        results.append((s, status, note, sec))
        icon = {"PASS": "✓", "FAIL": "✗", "UNVERIFIED": "⚠", "ERROR": "!", "READY": "·",
                "SKIPPED": "—"}[status]
        print(f"  {icon} [阶段 {s['id']}] {s['name']}"
              + (f"  ({sec:.1f}s)" if sec else ""))
        if note:
            print(f"        ↳ {note}")
        if status == "FAIL":
            stopped = s["id"]
            print(f"\n  ⛔ 第 {s['id']} 关 FAIL → **停止**，不进入后续关卡（代价阶梯："
                  f"越往下游修越贵）。修好后重跑：pipeline_gate.py --ep {a.ep} --from {s['id']}")

    n_fail = sum(1 for _, st, _, _ in results if st == "FAIL")
    n_unv = sum(1 for _, st, _, _ in results if st == "UNVERIFIED")
    n_err = sum(1 for _, st, _, _ in results if st == "ERROR")
    print("─" * 74)
    print(f"PASS {sum(1 for _, st, _, _ in results if st == 'PASS')} ｜ "
          f"UNVERIFIED {n_unv} ｜ FAIL {n_fail} ｜ ERROR {n_err} ｜ "
          f"SKIPPED {sum(1 for _, st, _, _ in results if st == 'SKIPPED')}")

    rep = PROJ / "产线" / "_pipeline_gate"
    rep.mkdir(parents=True, exist_ok=True)
    (rep / f"E{a.ep}_pipeline.json").write_text(json.dumps(
        [{"id": s["id"], "name": s["name"], "status": st, "note": nt, "sec": round(sc, 1)}
         for s, st, nt, sc in results], ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"→ {rep / f'E{a.ep}_pipeline.json'}")
    return 2 if (n_fail or n_err) else 0


if __name__ == "__main__":
    sys.exit(main())
