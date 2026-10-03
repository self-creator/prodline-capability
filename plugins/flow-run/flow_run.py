# -*- coding: utf-8 -*-
"""flow-run —— 全流程通用编排器（从创意内容包到交付的端到端驱动）。

═══ 为什么要有它（2026-10-03 事故固化）═══
能力仓库里每个环节都是现成命令（refs / queue / postprocess / qc / assemble /
voice / deliver），但**环节之间没有通用编排**——实际项目全靠手工一段段拼，
于是出现：跳过超分、跳过擦字、跳过验收（首发出片即糊）。本插件把
「标准顺序」固化为一条命令：给一份**项目侧工作流清单**（workflow.json），
按阶段顺序驱动既有能力命令，任何项目、任何剧都适用。

═══ 阶段契约（写在项目侧 workflow.json，能力仓库零内容）═══
    kind = "check"   内容包/产物存在性检查（缺 → fail-closed 并列出缺什么）——
                     **创意阶段就做这一种**：剧本/分镜/角色表没就绪，后面的环节
                     一个都不会启动，这就是"从创意开始"的落地形式。
    kind = "cmd"     驱动能力命令：capability.py run <cmd> -- <args>
    kind = "script"  直接执行插件/项目脚本（sys.executable）

    args 支持 {proj} 与 manifest.vars 变量模板；建议用 JSON 数组形式（免转义）。

═══ 用法 ═══
    python flow_run.py --manifest <项目根>/产线/_project_data/workflow.json
    python flow_run.py --manifest ... --from postprocess      # 断点续跑
    python flow_run.py --manifest ... --only postprocess      # 只跑一段
    python flow_run.py --manifest ... --dry-run               # 只检查不执行

退出码：0 全部完成｜2 用法错｜3 内容包缺（fail-closed）｜4 阶段失败｜5 上锁冲突
状态台账：<项目根>/产线/flow_run_state.json（含每阶段状态/耗时/时间戳）
"""
from __future__ import annotations

# --- 路径真相源（由 tools/decouple_paths.py 注入；单一真相源 = <能力仓库根>/proj.py）---
def _proj_mod():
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
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

_PROJ = _proj_mod()
CAP_ROOT = Path(str(_PROJ.CAPABILITY_ROOT))   # 真相源取值，不做层级反推
CAP_PY = sys.executable
DEFAULT_MANIFEST = Path(str(_PROJ.PROJ)) / "产线" / "_project_data" / "workflow.json"
DEFAULT_STATE = Path(str(_PROJ.PROJ)) / "产线" / "flow_run_state.json"
SCHEMA = "prodline-flow-run/v1"


def log(msg: str) -> None:
    print(f"[{time.strftime('%m-%d %H:%M:%S')}] {msg}", flush=True)


def load_manifest(path: Path) -> dict:
    if not path.exists():
        raise SystemExit(f"✗ 工作流清单不存在：{path}（fail-closed，不猜路径）")
    m = json.loads(path.read_text(encoding="utf-8"))
    if m.get("_schema") != SCHEMA:
        raise SystemExit(f"✗ _schema 必须为 {SCHEMA}，实际 {m.get('_schema')!r}")
    if not m.get("stages"):
        raise SystemExit("✗ manifest.stages 为空——没有任何阶段可跑")
    return m


def resolve(t: str, m: dict) -> str:
    """模板变量：{proj} = 项目根；{<var>} = manifest.vars。"""
    out = t.replace("{proj}", str(_PROJ.PROJ))
    for k, v in (m.get("vars") or {}).items():
        out = out.replace("{" + k + "}", str(v))
    return out


def stage_check(st: dict, m: dict) -> None:
    missing = []
    for rel in st.get("requires", []):
        p = Path(resolve(rel, m))
        if not p.is_absolute():
            p = Path(str(_PROJ.PROJ)) / p
        if not p.exists():
            missing.append(str(p))
    if missing:
        raise SystemExit("✗ 内容包缺失（fail-closed——创意/素材没就绪，后续环节不启动）：\n  "
                         + "\n  ".join(missing))


def stage_cmd(st: dict, m: dict) -> None:
    cmd_name = st["cmd"]
    args_t = st.get("args", "")
    if isinstance(args_t, list):
        parts = [resolve(x, m) for x in args_t]
    else:
        parts = shlex.split(resolve(args_t, m), posix=False)
        parts = [p.strip('"') for p in parts]
    cmd = [CAP_PY, str(CAP_ROOT / "capability.py"), "run", cmd_name, "--"] + parts
    log(f"  $ {' '.join(cmd[1:])}")
    timeout = float(st.get("timeout", 7200))
    subprocess.run(cmd, timeout=timeout, check=True)


def stage_script(st: dict, m: dict) -> None:
    script = Path(resolve(st["script"], m))
    if not script.is_absolute():
        script = CAP_ROOT / script
    if not script.exists():
        raise RuntimeError(f"脚本不存在：{script}")
    args_t = st.get("args", "")
    if isinstance(args_t, list):
        parts = [resolve(x, m) for x in args_t]
    else:
        parts = shlex.split(resolve(args_t, m), posix=False)
        parts = [p.strip('"') for p in parts]
    cmd = [sys.executable, str(script)] + parts
    log(f"  $ {' '.join(cmd)}")
    timeout = float(st.get("timeout", 7200))
    subprocess.run(cmd, timeout=timeout, check=True)


def load_state(path: Path) -> dict:
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            pass
    return {}


def save_state(path: Path, st: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def main() -> int:
    ap = argparse.ArgumentParser(description="全流程通用编排器（创意包检查→能力命令→交付）")
    ap.add_argument("--manifest", default=None, help="工作流清单（缺省=<项目根>/产线/_project_data/workflow.json）")
    ap.add_argument("--from", dest="from_stage", default=None, help="从该阶段开始（断点续跑）")
    ap.add_argument("--only", dest="only_stage", default=None, help="只跑该阶段")
    ap.add_argument("--dry-run", action="store_true", help="只做内容包检查与命令回显，不执行")
    a = ap.parse_args()

    mpath = Path(a.manifest).resolve() if a.manifest else DEFAULT_MANIFEST
    m = load_manifest(mpath)
    state_raw = resolve(m.get("state", ""), m)
    state_path = Path(state_raw)
    if not state_path.is_absolute():
        state_path = Path(str(_PROJ.PROJ)) / state_path          # 项目根相对（manifest 契约）
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state = load_state(state_path)

    stages = m["stages"]
    ids = [s["id"] for s in stages]
    if len(set(ids)) != len(ids):
        raise SystemExit(f"✗ 阶段 id 重复：{ids}")
    if a.only_stage:
        stages = [s for s in stages if s["id"] == a.only_stage]
        if not stages:
            raise SystemExit(f"✗ --only 指定的阶段不存在：{a.only_stage}")
    elif a.from_stage:
        if a.from_stage not in ids:
            raise SystemExit(f"✗ --from 指定的阶段不存在：{a.from_stage}")
        while stages and stages[0]["id"] != a.from_stage:
            stages.pop(0)

    log(f"工作流启动：{len(stages)} 阶段  manifest={mpath}")
    t0 = time.time()
    for st in stages:
        sid, kind = st["id"], st.get("kind")
        if state.get(sid, {}).get("status") == "done" and not a.only_stage and not st.get("force"):
            log(f"{sid} 已完成（台账），跳过")
            continue
        if kind == "check":
            stage_check(st, m)
            log(f"{sid} 内容包检查通过（{len(st.get('requires', []))} 项）")
            state[sid] = {"status": "done", "kind": kind, "ts": time.time()}
            save_state(state_path, state)
            continue
        if kind not in ("cmd", "script"):
            raise SystemExit(f"✗ 阶段 {sid} 的 kind 非法：{kind!r}（check/cmd/script）")
        state[sid] = {"status": "running", "kind": kind, "ts": time.time()}
        save_state(state_path, state)
        try:
            if a.dry_run:
                log(f"{sid} [dry-run] {kind}: {st.get('cmd') or st.get('script')}")
                state[sid] = {"status": "skipped(dry-run)", "kind": kind, "ts": time.time()}
                save_state(state_path, state)
                continue
            (stage_cmd if kind == "cmd" else stage_script)(st, m)
            state[sid] = {"status": "done", "kind": kind, "ts": time.time()}
            save_state(state_path, state)
            log(f"{sid} 完成（{time.time()-t0:.0f}s 累计）")
        except subprocess.CalledProcessError as e:
            state[sid] = {"status": "fail", "kind": kind, "ts": time.time(), "rc": e.returncode}
            save_state(state_path, state)
            log(f"{sid} 失败 rc={e.returncode}（台账已记）")
            return 4
    log(f"工作流全部完成（{time.time()-t0:.0f}s）→ 台账 {state_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
