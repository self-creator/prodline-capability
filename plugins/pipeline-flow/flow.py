# -*- coding: utf-8 -*-
"""flow.py —— 七阶段工作流：把「阶段完成 → 立即验证」变成**机制**，而不是纪律。

**要解决的问题**（2026-10-01 用户实感原话）：
    「我看出片以后在等我确认，但是我一看有明显错误。把每个阶段的复检落到实处，
      可以写事件监听器，任务做完马上验证。到了我这验证必须是没有真 bug 才可以。」

根因**不是**"没有门禁" —— 段级 `qc_gate` 一直在队列里跑。根因是：
**每个阶段的产物做完了，没有任何东西被触发去验证它**；
成片级那几关（接缝 / 画风 / 外观 / 整片 / 物料）更是**全靠人记得手动敲**，
于是产物径直流到了人面前。

所以本文件做三件事，**都不重写已有门禁**（那是最常见的自伤）：
  ① **阶段契约**：七阶段 → 各自「跑哪几关」+「产物在哪」（产物路径从项目数据包取）；
  ② **完成即验证**：订阅 `stage.done` 事件，**同进程同步**跑该阶段的门禁并写台账；
  ③ **总闸 `ready`**：在"交给用户确认"之前，**只读**检查台账 —— 要求**全阶段新鲜 PASS**，
     任何一个 FAIL / UNVERIFIED / ERROR / STALE / MISSING 都不放行。

⚠ **判据纪律（本项目已踩出的铁律，全部沿用）**：
  · **UNVERIFIED（盲区）不放行** —— 「没检查」不等于「通过」；
  · **STALE 不放行** —— 产物改了，旧结论作废（"复检落到实处"的核心保障）；
  · **fail-closed** —— 门禁跑不成 / 台账读不出 / 产物定位不了，一律不放行；
  · **只报真 bug** —— 判不定的事报 UNVERIFIED 并说明原因，不报 FAIL
    （否则门禁会被"假红灯"训练成没人看）。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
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
_PKG = HERE.parent                       # plugins/
_GATES = _PKG / "stage-gates"            # 门禁实现都在这里（跨插件引用走 plugin_file）

STATUS_PASS = "PASS"

# ⭐ **七阶段契约** —— 机制部分（"哪一阶段该跑哪几关"）留在这里；
#    产物路径属内容，从 `<项目根>/产线/_project_data/pipeline.json` 的 `stages` 段取。
#
#    `gate_from`/`gate_to` 是 `pipeline_gate.py` 的关卡区间（复用已验证的 12 关编排，
#    不另起一套判据 —— 两套判据打架是实测翻过车的坑）。
STAGES: list[dict] = [
    {"id": "1", "name": "题材与来源台账（不抄袭的可自证性）",
     "gate_from": "0", "gate_to": "0", "film": False,
     "products": ["provenance.json"]},
    {"id": "2", "name": "剧本创作（语义体检：静帧承载动作 / 人数 / 高危动作）",
     "gate_from": "2", "gate_to": "2", "film": False, "products": []},
    {"id": "3", "name": "文本结构对账（槽镜 / 时长 / 配音 / 道具台账）",
     "gate_from": "2.5", "gate_to": "2.5", "film": False, "products": []},
    {"id": "4", "name": "角色铆钉与参考图集（身份锚点 / 跨角色可分 / 幻觉文字）",
     "gate_from": "4", "gate_to": "4", "film": False,
     "products": ["角色库/**/*.png"],
     # 角色表决定"该有谁、各是什么出场级"——它变了，图集体检的结论就不再成立。
     "inputs": ["产线/_project_data/cast.json"]},
    {"id": "5", "name": "分镜与出片输入（剧本↔分镜对撞 / 队列与 prompt 自洽）",
     "gate_from": "5", "gate_to": "5.5", "film": False, "products": [],
     # 流水线配置（在役队列 / 剧本 / 分镜）是这一关的判据输入。
     "inputs": ["产线/_project_data/pipeline.json"]},
    {"id": "6", "name": "出片与画面一致性（接缝 / 画风台账 / 外观锚点漂移）",
     "gate_from": "8a", "gate_to": "8d", "film": True,
     # ⚠ 产物**只取段素材**（`*_红果规格.mp4`），不写 `**/*.mp4` ——
     #   后者会把装配产物（粗剪/交付版）也算进来，于是"每次重装配 → 阶段 6 变 STALE"，
     #   把相位搞混。8a/8c/8d 的受检对象本来就是段素材。
     "products": ["成片/E{ep}/*_红果规格.mp4"],
     # ⭐ 这三份**不是产物，但决定结论**：接缝类型声明、画风基线台账、说话镜清单。
     #    它们改了（如某条接缝 CONT→CUT），产物一字未动而结论已变 ⇒ 必须触发重验。
     "inputs": ["产线/seam_types.json", "产线/_style_baseline.json",
                "产线/shots_manifest.json"]},
    {"id": "7", "name": "整片与交付物料（整片质检 / 发布物料合规）",
     "gate_from": "8", "gate_to": "8b", "film": True,
     "products": ["成片/E{ep}/E{ep}_字幕预览.mp4", "成片/E{ep}/交付包"]},
]
STAGE_BY_ID = {s["id"]: s for s in STAGES}


# ---------------------------------------------------------------- 台账
def state_dir() -> Path:
    """台账目录 —— **每阶段一个文件**。

    ⚠ 旧版是"一个 JSON 装全部阶段"，靠「读-改-写」更新 —— 两个阶段并发触发时会
      **互相覆盖**（2026-10-01 V2 复检指出）。改成一阶段一文件后，不同阶段之间
      天然无竞态；同一阶段的重复触发最多是"后写的生效"，语义上也是对的。
    """
    return _proj_mod().WORKSPACE / "_events" / "verify_state"


def entry_path(ep: int, stage_id: str) -> Path:
    return state_dir() / f"E{ep}_{stage_id}.json"


def load_entry(ep: int, stage_id: str) -> dict | None:
    p = entry_path(ep, stage_id)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        # ⚠ 台账**损坏**绝不能等同于"没有台账"—— 那等于静默清掉了既有结论。
        #    返回显式的 CORRUPT，让总闸按"未验证"处理（fail-closed）。
        return {"status": "CORRUPT", "note": "台账文件损坏或不可读（须重跑该阶段验证）",
                "products": {}, "inputs": {}}


def save_entry(ep: int, stage_id: str, entry: dict) -> None:
    p = entry_path(ep, stage_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(entry, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, p)                      # 原子替换：读到的永远是一个完整文件


def all_entries() -> dict:
    """台账全量（供展示用）：`"E<ep>_<stage>" -> entry`。"""
    d = state_dir()
    if not d.is_dir():
        return {}
    out = {}
    for f in sorted(d.glob("*.json")):
        try:
            out[f.stem] = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            out[f.stem] = {"status": "CORRUPT", "note": "台账文件损坏或不可读"}
    return out


# ---------------------------------------------------------------- 产物定位
def stage_products(st: dict, ep: int) -> list[Path]:
    """本阶段的产物文件（用于 STALE 检测：产物变了，旧验证结论就作废）。

    路径来源：内置 `products`（通用形状）+ 项目数据包 `stages.<id>.products` 覆盖。
    """
    return _expand(st, ep, key="products")


def stage_inputs(st: dict, ep: int) -> list[Path]:
    """**非产物输入** —— 决定判据的声明表 / 台账 / 数据包。

    ⭐ 为什么必须一起进指纹（2026-10-01 V2 复检指出，属真缺口）：
      「产物没变」**不等于**「判据结论仍然成立」。例：接缝类型声明表里把某条接缝
      从 CONT（连续）改成 CUT（硬切）—— 产物一个字节没动，但**结论已经不同了**。
      旧版只比对产物 ⇒ 这种变更**不触发重验**，旧 PASS 会被一直沿用（漏闸）。
    """
    return _expand(st, ep, key="inputs")


def _expand(st: dict, ep: int, *, key: str) -> list[Path]:
    """把「内置默认 + 项目数据包覆盖」的路径模板展开成实际文件列表。

    覆盖规则与其余内容外置一致：项目侧 `<workspace>/_project_data/pipeline.json` 的
    `stages.<阶段id>.<key>` 若存在，**它说了算**（换剧只改数据包）。
    """
    P = _proj_mod()
    pipe = P.project_data("pipeline") or {}
    override = ((pipe.get("stages") or {}).get(st["id"]) or {}).get(key)
    pats = override if override else st.get(key) or []
    if not pats:
        return []
    out: list[Path] = []
    for pat in pats:
        pat = str(pat).format(ep=ep)
        if any(ch in pat for ch in "*?["):
            # ⚠ 必须用 `PROJ.glob(pat)` —— `Path.glob` 的 `**` 只能在**模式**里递归；
            #   早期写法 `p.parent.glob(p.name)` 会把 `**` 当目录名去找，永远匹配不到。
            out.extend(sorted(x for x in P.PROJ.glob(pat) if x.is_file()))
        else:
            p = P.PROJ / pat
            if p.is_file():
                out.append(p)
            elif p.is_dir():
                out.extend(sorted(x for x in p.rglob("*") if x.is_file()))
    return out


def fingerprint(paths: list[Path]) -> dict:
    """产物的"身份指纹" —— mtime + size。

    ⚠ **诚实边界**：mtime/size 检测不出"内容变了但 mtime 与 size 都不变"的改动
      （如原处覆盖写入等长内容）。这是**刻意**的取舍：md5 要对成片级大文件全量哈希
      （几百 MB–数 GB），每次总闸都算一遍不现实。门禁本身在**验证时**做深检，
      指纹只负责回答"**产物从那以后有没有被动过**"。
      要更强的话，`--md5` 可切换到全量哈希（慢，但可用于不可逆的交付前终检）。
    """
    fp = {}
    for p in paths:
        try:
            s = p.stat()
        except OSError:
            continue
        fp[p.relative_to(_proj_mod().PROJ).as_posix()] = {"mtime": round(s.st_mtime, 3),
                                                          "size": s.st_size}
    return fp


def _md5_of(p: Path) -> str:
    import hashlib
    d = hashlib.md5()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            d.update(chunk)
    return d.hexdigest()


def _stale(entry: dict, now_fp: dict, now_ifp: dict | None = None,
           use_md5: bool = False) -> list[str]:
    """返回"导致 STALE 的项"。旧结论里的指纹与当前不一致 → 结论作废。

    `now_fp` = 产物指纹；`now_ifp` = **非产物输入**指纹（声明表/台账/数据包）。
    两者任一变化都必须让结论失效 —— 「产物没变」不等于「结论仍然成立」。
    """
    bad = _diff(entry.get("products") or {}, now_fp, use_md5, "产物")
    if now_ifp is not None:
        bad += _diff(entry.get("inputs") or {}, now_ifp, False, "判据输入")
    return bad


def _diff(old: dict, now_fp: dict, use_md5: bool, label: str) -> list[str]:
    bad: list[str] = []
    for rel, cur in now_fp.items():
        prev = old.get(rel)
        if prev is None:
            bad.append(f"{label} {rel}（验证后才出现/才参与）")
        elif prev.get("size") != cur.get("size") or abs(prev.get("mtime", 0) - cur["mtime"]) > 0.5:
            bad.append(f"{label} {rel}（验证后被改动）")
    for rel in old:
        if rel not in now_fp:
            bad.append(f"{label} {rel}（验证后已消失）")
    if use_md5:
        for rel in list(now_fp):
            f = _proj_mod().PROJ / rel
            if f.is_file() and old.get(rel, {}).get("md5") != _md5_of(f):
                if not any(rel in r for r in bad):
                    bad.append(f"{label} {rel}（内容已变——md5）")
    return bad


# ---------------------------------------------------------------- 跑验证
def gate_argv(st: dict, ep: int) -> list[str]:
    gp = _proj_mod().plugin_file("pipeline_gate.py")
    argv = [sys.executable, str(gp), "--ep", str(ep),
            "--from", st["gate_from"], "--to", st["gate_to"]]
    if st.get("film"):
        argv.append("--with-film")
    return argv


def _digest(out: str, limit: int = 240) -> str:
    """从门禁输出里提取**结论行**，而不是简单取尾巴。

    ⚠ 取尾巴是不可用的：`pipeline_gate.py` 的最后几行是汇总
      （`PASS 0 ｜ FAIL 1 ｜ → 路径`）—— 它**不告诉你哪一关挂了、为什么挂**，
      结果台账里存的是一句"修越贵）。修好后重跑…"。这是 2026-10-01 实测踩出的。

    门禁的结论行有固定前缀：`✗`「哪一关 + 说明」、`↳`「为什么」、`⛔`「后果」。
    """
    keep = []
    for ln in out.splitlines():
        s = ln.strip()
        if s[:1] in ("✗", "⛔", "⚠", "↳"):        # 门禁的结论行前缀（见 pipeline_gate 输出格式）
            keep.append(s)
    text = " ｜ ".join(keep) if keep else " ｜ ".join(
        x.strip() for x in out.splitlines() if x.strip())
    return text[:limit] + ("…" if len(text) > limit else "")


def verify_stage(st: dict, ep: int, use_md5: bool = False, timeout: int = 3600) -> dict:
    """跑一个阶段的全部门禁，写台账，返回结论行。

    ⚠ **fail-closed**：门禁跑不成（脚本不在 / 超时 / 解释器异常）→ 记 `ERROR`，
      **绝不记 PASS**。旧版"未验证就放行"是**假绿通道**。
    """
    P = _proj_mod()
    # ⭐ **最后阶段默认算内容哈希**（2026-10-01 V2 三模型复检一致建议）：
    #    mtime+size 检测不出"内容变了但长度与时间戳都没变"的原地覆盖。
    #    成本可控 —— 只在**交付前的那一关**对最终产物全量哈希一次，不是每次都算。
    use_md5 = use_md5 or st["id"] == STAGES[-1]["id"]
    gp = P.plugin_file("pipeline_gate.py")
    if not gp.exists():
        return _record(st, ep, "ERROR", -1, f"缺门禁编排脚本 {gp.name}（fail-closed：不放行）")
    prods = stage_products(st, ep)
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1",
           "PRODLINE_PROJECT": str(P.PROJ)}
    try:
        p = subprocess.run(gate_argv(st, ep), cwd=str(_GATES), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout, env=env)
    except Exception as exc:  # noqa: BLE001
        return _record(st, ep, "ERROR", -1, f"门禁进程异常 {type(exc).__name__}: {exc}（fail-closed）",
                       prods, use_md5)
    out = (p.stdout or "") + (p.stderr or "")
    tail = _digest(out)
    status = {0: STATUS_PASS, 2: "FAIL", 3: "UNVERIFIED"}.get(p.returncode, "ERROR")
    return _record(st, ep, status, p.returncode, tail, prods, use_md5)


def _record(st: dict, ep: int, status: str, rc: int, note: str,
            prods: list[Path] | None = None, use_md5: bool = False) -> dict:
    import time
    prods = prods if prods is not None else stage_products(st, ep)
    inps = stage_inputs(st, ep)
    fp, ifp = fingerprint(prods), fingerprint(inps)
    if use_md5:
        for rel in fp:
            f = _proj_mod().PROJ / rel
            if f.is_file():
                fp[rel]["md5"] = _md5_of(f)
    entry = {"stage": st["id"], "stage_name": st["name"], "ep": ep,
             "status": status, "rc": rc, "note": note,
             "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
             "products": fp, "inputs": ifp}
    save_entry(ep, st["id"], entry)          # 一阶段一文件，原子替换
    return entry


# ---------------------------------------------------------------- 总闸
def ready(ep: int, stages: list[dict] | None = None, use_md5: bool = False) -> tuple[bool, list[dict]]:
    """**总闸**：现在这一集能不能进"待用户确认"？

    逐阶段检查（**只读台账，不跑门禁**，秒级）：产物在不在 / 有没有验过 / 结论是不是 PASS / 结论新不新鲜。

    返回 (是否可放行, 逐阶段明细)。**任何一项不 PASS 或 STALE 都不放行** ——
    这正是用户那句"到了我这验证必须是没有真 bug 才可以"的落地形态。
    """
    rows = []
    for st in (stages or STAGES):
        prods = stage_products(st, ep)
        inps = stage_inputs(st, ep)
        entry = load_entry(ep, st["id"])
        row = {"id": st["id"], "name": st["name"], "products": len(prods)}
        if not prods and not entry:
            row["status"] = "MISSING"
            row["why"] = "该阶段还没产出（也未验证过）"
        elif entry is None:
            row["status"] = "NEVER"
            row["why"] = f"从没验证过（产物 {len(prods)} 个）"
        elif entry.get("status") != STATUS_PASS:
            row["status"] = entry.get("status") or "ERROR"
            row["why"] = (entry.get("note") or "")[:200] or f"rc={entry.get('rc')}"
        else:
            # 最后阶段放行前**复核内容哈希**（其余阶段用 mtime+size，够用且快）。
            bad = _stale(entry, fingerprint(prods), fingerprint(inps),
                         use_md5=use_md5 or st["id"] == STAGES[-1]["id"])
            if bad:
                row["status"] = "STALE"
                row["why"] = "；".join(bad[:4])
            else:
                row["status"] = STATUS_PASS
                row["why"] = f"验证于 {entry.get('ts')}"
        rows.append(row)
    return all(r["status"] == STATUS_PASS for r in rows), rows


# ---------------------------------------------------------------- 产出方钩子
def event_log_path() -> Path:
    """事件日志路径 —— 与 `services/events.py` 服务**同一个文件**（同一份格式）。"""
    return _proj_mod().WORKSPACE / "_events" / "events.jsonl"


def emit_event(event: str, **payload) -> dict:
    """从**子进程**发事件（插件脚本没有内核 `ctx`，只能落盘）。

    格式复用 `services/eventfile`，不自己拼 JSON —— 同一语义只准一处实现。
    """
    _proj_mod()                                    # 确保能力仓库根已进 sys.path
    from services import eventfile
    row = {"ts": eventfile.now(), "event": event, **payload}
    eventfile.append(event_log_path(), row)
    return row


def on_product(stage: str, ep: int = 1, *, target: str = "", note: str = "",
               verify: bool = True) -> dict | None:
    """**产出方调用的钩子**：某个刚做完 → ①发事件留痕 ②立即跑本阶段验证。

    用法（在产出脚本的收尾处，如 `assemble_e1.py` 跑完 STEP 5）：

        from flow import on_product      # 或经 plugin_file 定位后 import
        on_product("7", ep=1, target="E1_交付版.mp4")

    ⚠ **为什么是"同步调用"而不是"发完事件等别人来订阅"**：
      本机没有常驻 watcher（长跑进程会被沙箱回收，产线已有 Keeper 那套教训），
      而产出脚本跑完就退出 —— 发完事件没人来接，等于没发。
      **在产出方进程内直接把验证跑掉**，才是"任务做完马上验证"里唯一不依赖
      任何额外东西的形态。事件日志保留下来，用于"事后可查"。

    ⚠ **验证失败不抛异常**：产出方（可能在长跑队列里）不该因为一个验证钩子崩掉；
      验证结论写在台账里，由 `ready()` 总闸拦。
    """
    st = STAGE_BY_ID.get(str(stage))
    row = emit_event("stage.done", stage=str(stage), ep=int(ep),
                     target=target, note=note)
    if st is None or not verify:
        return None
    r = verify_stage(st, int(ep))
    print(f"  ↳ [flow] 阶段 {st['id']}（{st['name']}）验证：**{r['status']}**")
    if r.get("note"):
        print(f"            ↳ {str(r['note'])[:200]}")
    return r


# ---------------------------------------------------------------- CLI
def main(argv: list[str] | None = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="flow.py", description="七阶段工作流：事件驱动的验证与放行总闸")
    ap.add_argument("--ep", type=int, default=1)
    ap.add_argument("--stage", default=None, help="只处理某一阶段（1–7）")
    ap.add_argument("--list", action="store_true", help="列出七阶段契约")
    ap.add_argument("--ready", action="store_true", help="**总闸**：能不能交给用户确认")
    ap.add_argument("--log", action="store_true", help="看事件日志与验证台账")
    ap.add_argument("--md5", action="store_true", help="指纹用全量 md5（慢，交付前终检用）")
    ap.add_argument("--json", action="store_true", help="以 JSON 输出结论")
    a = ap.parse_args(argv)

    P = _proj_mod()

    if a.list:
        print("═" * 78)
        print("七阶段工作流契约（阶段 → 关卡区间 → 产物）")
        print("═" * 78)
        for st in STAGES:
            n = len(stage_products(st, a.ep))
            print(f"  [{st['id']}] {st['name']}")
            print(f"      门禁 : pipeline_gate.py --from {st['gate_from']} --to {st['gate_to']}"
                  f"{' --with-film' if st.get('film') else ''}")
            print(f"      产物 : {n} 个{'' if st.get('products') else '（未声明 products，仅凭台账判定）'}")
        return 0

    if a.log:
        ev = event_log_path()
        from services import eventfile
        rows = eventfile.read(ev)
        print(f"事件日志：{ev}（{len(rows)} 条）")
        for r in rows[-25:]:
            extra = {k: v for k, v in r.items() if k not in ("ts", "event")}
            print(f"  {r.get('ts')}  {r.get('event')}  {extra}")
        ent = all_entries()
        print(f"\n验证台账：{state_dir()}（{len(ent)} 条）")
        for k in sorted(ent):
            e = ent[k]
            print(f"  {k:<8} {str(e.get('status')):<11} {e.get('ts')}  {(e.get('note') or '')[:70]}")
        return 0

    if a.ready:
        stages = [STAGE_BY_ID[a.stage]] if a.stage in STAGE_BY_ID else None
        ok, rows = ready(a.ep, stages, use_md5=a.md5)
        if a.json:
            print(json.dumps({"ep": a.ep, "ready": ok, "stages": rows}, ensure_ascii=False, indent=2))
            return 0 if ok else 3
        print("═" * 78)
        print(f"放行总闸 ｜ 第 {a.ep} 集 ｜ 判据：**全阶段新鲜 PASS**（FAIL/UNVERIFIED/STALE/MISSING 任一 → 不放行）")
        print("═" * 78)
        icon = {"PASS": "✓", "FAIL": "✗", "UNVERIFIED": "⚠", "ERROR": "!", "STALE": "↻",
                "NEVER": "∅", "MISSING": "·"}
        for r in rows:
            print(f"  {icon.get(r['status'], '?')} [阶段 {r['id']}] {r['name']}")
            print(f"        {r['status']:<11} {r['why']}")
        print("─" * 78)
        if ok:
            print("  ✓ **READY_FOR_REVIEW** —— 全部阶段新鲜 PASS，可以交给人确认。")
            return 0
        bad = [r for r in rows if r["status"] != STATUS_PASS]
        print(f"  ⛔ **NOT_READY** —— {len(bad)} 个阶段未达放行条件"
              f"（{'、'.join(r['id'] for r in bad)}）。")
        print("     这些是**必须修掉**的项，不是「待确认」项 —— 先修，再交人。")
        return 3

    # 默认：跑验证
    if a.stage not in STAGE_BY_ID:
        print(f"未知阶段 {a.stage}；可选：{'、'.join(STAGE_BY_ID)}", file=sys.stderr)
        return 1
    st = STAGE_BY_ID[a.stage]
    print(f"跑阶段 {st['id']}（{st['name']}）验证 …")
    # 手动补跑也要留痕：否则事件日志里只有"产物完成"，看不出"谁在什么时候又验过一次"。
    emit_event("stage.verify", stage=st["id"], ep=a.ep, trigger="manual")
    r = verify_stage(st, a.ep, use_md5=a.md5)
    print(f"结论：**{r['status']}**（rc={r['rc']}）")
    if r.get("note"):
        print(f"  {str(r['note'])[:400]}")
    print(f"→ 台账 {entry_path(a.ep, st['id'])}")
    return 0 if r["status"] == STATUS_PASS else (2 if r["status"] == "FAIL" else 3)


if __name__ == "__main__":
    sys.exit(main())

