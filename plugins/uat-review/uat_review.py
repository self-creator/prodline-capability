#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
短剧 UAT 验收复检 —— 产线接入层（SIT/UAT 分层里的 UAT 侧）

分工（2026-09-29 用户定档）：
    SIT（系统集成测试）= 已有的自动化质检链
        · qc_gate.py      L1 规格 / L2 完整性 / L3 身份 / L4 口型 / L5 文字（全 CPU，每段出片即检）
        · run_queue.py    钩子：不合格自动换种子重出，≤2 轮
        · cross-check.mjs 代码/逻辑/数据 的"同题 × 3 家"复检
        → 问的是「造对了吗」，量化判据，机器判，无需模型
    UAT（验收测试）= 本脚本 + drama-review.mjs
        · 受众 / 创作者 / 平台合规  三个角色，每个角色内部仍跑三家交叉
        → 问的是「能收吗」，专业视角，按交付节点触发，结论含人工取舍

硬门槛：**SIT 未过不进 UAT**（见 --sit-gate）。

用法：
    P="<HOME>/.workbuddy/binaries/python/versions/3.13.12/python.exe"
    "$P" uat_review.py --stage script --target <剧本.md>
    "$P" uat_review.py --stage film   --sit-gate --target <分镜表.md>
    "$P" uat_review.py --stage script --roles 平台合规 --target <剧本.md>     # 最省，3 次调用
    "$P" uat_review.py --stage script --dry-run --target <剧本.md>            # 零 API 预检

退出码：0=无硬门禁问题 | 1=用法/配置错误 | 2=合规硬门禁不通过(片内可改) | 3=SIT 未过，未跑 UAT
产物：<outdir>/<名>_<时间戳>.payload.json / .log ; 以及 drama-review 落盘的 _result_<时间戳>.json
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
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJ = Path(_proj_mod().PROJ.as_posix())
E1 = PROJ / "成片" / "E1"

HUB = Path(_proj_mod().CODE_ROOT.as_posix() + r"/cross-check-hub")
EXECUTOR = HUB / "drama-review.mjs"
DEFAULT_OUTDIR = HERE / "_uat"

MAX_PAYLOAD_BYTES = 64 * 1024          # 与 review-lib.MAX_INPUT_BYTES 一致（每个角色 ×3 家，费用按角色数放大）
ALL_ROLES = ["受众", "创作者", "平台合规"]

# ── 范围锁模板（防漂移条款①：不锁范围 = 本次复检无效）────────────────────────
# Y（明确不评）必须显式包含与本次无关的领域，否则模型会自然漂移到"它能想到的所有问题"。
SCOPE = {
    "script": {
        "只评": "第 {ep} 集**剧本本身**（竖屏 AI 短剧，每集约 86 秒，全剧 60 集）的内容层。",
        "细目": [
            "受众视角：留存与划走点、一眼看懂程度、钩子有效性",
            "创作者视角：结构 / 节奏 / 人设 / 台词 / 画风统一 / AI 制作可行性",
            "平台合规视角：仅评剧本内容层面的法规红线（版权来源、题材红线、价值观取向），"
            "以及「计划采用的 AI 制作方式」本身有无平台禁令",
        ],
        "不评": [
            "成片技术参数（1080×1920 / ≥25fps / ≥5500kbps / AI 标识帧）—— 片子还没出，属 SIT 关",
            "配音、BGM、字幕的具体质量与听感",
            "成本、工期、GPU 排期、算力",
            "商业变现、投流分发、账号运营策略",
        ],
        "进度": "剧本已定稿（与本 payload 一致）；成片出片进度见 SIT 报告。",
    },
    "boards": {
        "只评": "第 {ep} 集**分镜脚本**的制作可行性与镜头语言。",
        "细目": [
            "受众视角：镜头节奏能否留住人、信息是否一眼看懂",
            "创作者视角：镜头语言 / 转场 / 单人同框与人数连续性 / 角色一致性风险 / AI 生成可行性",
            "平台合规视角：仅评画面内容层面的红线（血腥、恐怖、低俗、迷信渲染）",
        ],
        "不评": [
            "备案、资质、许可采购、密钥体系、组织控制 —— 这些必须人去办，代码与文档解决不了",
            "成本、排期、算力、采购",
            "投放与变现策略",
            "成片技术参数（属 SIT 关）",
        ],
        "进度": "分镜已定稿；出片尚未开始或进行中。",
    },
    "film": {
        "只评": "第 {ep} 集**成片**的可看性与内容合规（技术指标已由 SIT 关卡把关，不重复评）。",
        "细目": [
            "受众视角：前 3 秒吸引力、留存与划走点、信息一眼看懂程度、结尾钩子",
            "创作者视角：节奏 / 剧情连贯 / 人物一致性 / 声画配合 / 有无「一眼假」的崩坏",
            "平台合规视角：内容合规（题材红线、价值观、AI 生成内容标识之外**内容层面**的风险）",
        ],
        "不评": [
            "分辨率 / 帧率 / 码率 / 音画偏移 / 身份相似度 / 画面乱码 —— **已由 SIT 实测并附在下方，不重复评**",
            "成本、工期、算力",
            "投流与变现",
            "备案、资质、授权链 —— 属【必须人去办】",
        ],
        "进度": "成片已按红果规格导出；SIT 结论见下方摘要。",
    },
    "raw": {
        "只评": "本次给出的交付物本身。",
        "细目": ["按你写的内容判断；不清楚属于哪个视角时写「需更多信息」，不要猜。"],
        "不评": [
            "与本次交付物无关的领域（成本 / 排期 / 采购 / 备案 / 资质 / 密钥体系 / 组织流程）",
            "已经由 SIT 量化关卡把关的技术参数",
        ],
        "进度": "以 payload 内容为准。",
    },
}

ROLE_NOTE = """【本次复检只启用以下视角】：{roles}
你必须自始至终只以该（些）角色的身份思考与判断：
- 本角色清单之外的事（别的角色才关心的）一律不写，即使你觉得很重要；
- 不要写"综合来看"、不要给跨视角总结；你的结论只代表你所分到的角色；
- 信息不足时写"需更多信息"，不要替别的角色猜。
"""


def build_scope(stage: str, ep: str, roles: list[str], extra_note: str = "",
                sit_summary: str = "") -> str:
    t = SCOPE[stage]
    lines = ["【复检范围·必读（违反则本次复检无效）】",
             f"本次仅评：{t['只评'].format(ep=ep)}"]
    lines += [f"- {x}" for x in t["细目"]]
    lines.append("")
    lines.append("明确**不评**（尚未到那一步，评了也没用）：")
    lines += [f"- {x}" for x in t["不评"]]
    lines.append("若你认为上述某项才是关键，只在回复末尾用**一行**备注，不得据此否定本次结论。")
    lines.append("")
    lines.append(f"【当前进度】{t['进度']}")
    if sit_summary:
        lines += ["", "【SIT 已过的关卡（供参考，不要重复评）】", sit_summary]
    if extra_note:
        lines += ["", "【用户补充说明】", extra_note]
    lines += ["", ROLE_NOTE.format(roles="、".join(roles)), "", "=== 交付物全文 ===", ""]
    return "\n".join(lines)


def find_node() -> str:
    cands = []
    if os.environ.get("UAT_NODE"):
        cands.append(os.environ["UAT_NODE"])
    base = Path(os.environ.get("USERPROFILE", "")) / ".workbuddy" / "binaries" / "node" / "versions"
    if base.is_dir():
        cands += sorted((p / "node.exe" for p in base.iterdir() if (p / "node.exe").exists()),
                        key=lambda p: p.stat().st_mtime, reverse=True)
    w = shutil.which("node")
    if w:
        cands.append(w)
    for c in cands:
        if c and Path(c).exists():
            return str(c)
    raise SystemExit("找不到 node.exe（设 UAT_NODE 环境变量，或用 ~/.workbuddy/binaries 下的托管 node）")


def run_sit_gate() -> tuple[bool, str]:
    """跑 SIT 全量质检，返回 (是否通过, 摘要文本)。"""
    py = sys.executable
    qc = _proj_mod().plugin_file("qc_gate.py")   # 跨插件（qc-gate）
    print(f"[SIT] 先跑全量质检：{qc.name} --all （不占 GPU，可能需数分钟）", flush=True)
    r = subprocess.run([py, str(qc), "--all"], cwd=str(HERE), capture_output=True,
                       text=True, encoding="utf-8", errors="replace")
    tail = "\n".join(x for x in (r.stdout or "").splitlines()[-40:])
    print(tail, flush=True)
    if r.returncode != 0:
        print(f"[SIT] ✗ 质检未通过（退出码 {r.returncode}）—— 按「SIT 未过不进 UAT」跳过 UAT。"
              f"\n      先修：成片/E1/_qc/ 下的 *_qc.json 与 contact sheet。", flush=True)
        return False, ""

    summary = ""
    sfile = E1 / "_qc" / "_qc_summary.json"
    if sfile.exists():
        try:
            d = json.loads(sfile.read_text(encoding="utf-8"))
            s = json.dumps(d, ensure_ascii=False)
            summary = ("`qc_gate.py --all` 已通过（退出码 0）。结构化结论摘要（截断）：\n"
                       + (s[:1500] + "…" if len(s) > 1500 else s))
        except Exception:  # noqa: BLE001
            summary = "`qc_gate.py --all` 已通过（退出码 0），详见 成片/E1/_qc/_qc_summary.json"
    else:
        summary = "`qc_gate.py --all` 已通过（退出码 0）"
    print("[SIT] ✓ 通过，继续 UAT", flush=True)
    return True, summary


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        pass

    ap = argparse.ArgumentParser(description="短剧 UAT 验收复检（角色矩阵 × 三家交叉）")
    ap.add_argument("--target", required=True,
                    help="交付物文本文件（.md/.txt/.json 的 payload 皆可）")
    ap.add_argument("--stage", default="script", choices=sorted(SCOPE),
                    help="决定范围锁模板：script(剧本)/boards(分镜)/film(成片)/raw(通用)")
    ap.add_argument("--ep", default="1", help="集号，仅用于模板文案")
    ap.add_argument("--roles", default=",".join(ALL_ROLES), help="逗号分隔；默认三角色全跑")
    ap.add_argument("--title", default=None)
    ap.add_argument("--note", default="", help="追加到 payload 的补充说明")
    ap.add_argument("--outdir", default=str(DEFAULT_OUTDIR))
    ap.add_argument("--sit-gate", action="store_true",
                    help="先跑 qc_gate.py --all；未过则拒跑 UAT（退出码 3）")
    ap.add_argument("--dry-run", action="store_true", help="只生成 payload 并校验，不调用模型")
    a = ap.parse_args()

    roles = [r.strip() for r in a.roles.split(",") if r.strip()]
    bad = [r for r in roles if r not in ALL_ROLES]
    if not roles or bad:
        print(f"角色不合法：{bad or '(空)'}。可用：{' '.join(ALL_ROLES)}", file=sys.stderr)
        return 1

    if not EXECUTOR.exists():
        print(f"执行器不存在：{EXECUTOR}", file=sys.stderr)
        return 1

    tgt = Path(a.target)
    if not tgt.exists():
        print(f"交付物不存在：{tgt}", file=sys.stderr)
        return 1

    outdir = Path(a.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    name = a.title or f"{tgt.stem}_uat"

    # ── 读交付物：.json 视为现成 payload 直通，其余当文本 ────────────────────
    if tgt.suffix.lower() == ".json":
        payload = json.loads(tgt.read_text(encoding="utf-8"))
        payload.setdefault("title", name)
        payload.setdefault("dimensions", roles)
        print(f"直通现成 payload：{tgt.name}")
    else:
        body = tgt.read_text(encoding="utf-8")
        sit_ok, sit_summary = (True, "")
        if a.sit_gate:
            sit_ok, sit_summary = run_sit_gate()
            if not sit_ok:
                return 3
        payload = {
            "title": name,
            "prompt": build_scope(a.stage, a.ep, roles, a.note, sit_summary) + body,
            "dimensions": roles,
            "_meta": {"stage": a.stage, "ep": a.ep, "target": str(tgt),
                      "createdAt": dt.datetime.now().isoformat(timespec="seconds"),
                      "sitGate": bool(a.sit_gate)},
        }

    blob = json.dumps(payload, ensure_ascii=False, indent=2)
    size = len(blob.encode("utf-8"))
    pfile = outdir / f"{name}_{stamp}.payload.json"
    pfile.write_text(blob, encoding="utf-8")
    print(f"payload：{pfile}")
    print(f"体积：{size / 1024:.1f}KB / {MAX_PAYLOAD_BYTES / 1024:.0f}KB  角色 {roles}  "
          f"→ 共 {len(roles)} 批 × 3 家 = {len(roles) * 3} 次调用")
    if size > MAX_PAYLOAD_BYTES:
        print("拒绝执行：payload 超过上限（每个角色都要 ×3 家，费用按角色数放大）。"
              "请先拆分或摘要。", file=sys.stderr)
        return 1
    if a.dry_run:
        print("\n── prompt 前 1200 字（检查范围锁是否符合预期）──")
        print(payload["prompt"][:1200])
        print("\n[dry-run] 未调用任何模型。确认范围锁无误后去掉 --dry-run 再跑。")
        return 0

    node = find_node()
    log = outdir / f"{name}_{stamp}.log"
    print(f"\n启动 UAT：{node} {EXECUTOR.name} {pfile.name}\n日志：{log}\n")
    rc = 0
    # newline='\n'：不写成 CRLF。下游离线回放工具按行尾锚点解析，残留 \r 会让它静默匹配不到
    # （2026-09-29 实踩）；LF 对记事本/编辑器也能正常显示。
    with log.open("w", encoding="utf-8", newline="\n") as lf:
        proc = subprocess.Popen([node, str(EXECUTOR), str(pfile)],
                                cwd=str(HUB), stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True,
                                encoding="utf-8", errors="replace", bufsize=1)
        for line in proc.stdout:  # type: ignore[union-attr]
            sys.stdout.write(line)
            lf.write(line)
            lf.flush()
        rc = proc.wait()

    print(f"\n{'═' * 60}\nUAT 退出码 {rc} —— " +
          {0: "无硬门禁问题（建议/信号请人工取舍）",
           1: "用法/配置错误",
           2: "合规硬门禁不通过（【片内可改】项必须处理）",
           3: "SIT 未过，未跑 UAT"}.get(rc, "未知"))
    print("原始结论（每家完整原文）已落盘，可离线回放：\n"
          f"  node {HUB / '_replay_verdict.mjs'} \"{log}\"")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
