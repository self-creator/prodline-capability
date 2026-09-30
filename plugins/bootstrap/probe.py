#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""bootstrap —— 把这条产线装到任何一台 Windows 机器上。

四个动词（全部**只读、零 GPU、不碰生产**）：

  --probe     对照 manifest.toml 检查本机现状：每项是「就位 / 缺失 / 判不定 / 服务未起」
  --plan      生成分层装配计划（哪些能脚本自动、哪些必须人工）
  --verify    硬判据验收；required + scriptable 层有缺失 → 非零退出
  --collect   反向采集本机实测版本（commit / python 版本）与 manifest 的 pin 对比，
              报「漂移」并给出建议值 —— 对齐 `brew bundle dump` 的思路：
              **不靠手抄，从装着的那台机器上采集真相**。

设计要点
--------
1. **五态，不给假绿也不给假红**（本项目铁律「判不定的事不报 FAIL」）：
   OK / MISSING / UNVERIFIED / SERVICE_DOWN / SKIP
   — 命令跑不起来、超时、无权限 → UNVERIFIED（**不算失败**），照实说"判不定"。
   — 服务类（H3 7860 / SoVITS 9880）没起 → SERVICE_DOWN。依赖装了但没启动，
     与"依赖没装"是两回事，混在一起会误导。

2. **路径换盘自适应**：manifest 里的路径用**占位符**（`{SOFT}` / `{PROJECT}` …）而非某个
   本机盘符；换机若换了盘，只改 `host.toml` 的映射，清单本身不动。

3. **不猜版本**：`--collect` 从实际安装里读 commit / python 版本，
   与 manifest 的 `pin` 对比。读不到就报 UNVERIFIED，绝不按"应该是"填。

用法
----
    python probe.py --probe
    python probe.py --plan
    python probe.py --verify
    python probe.py --collect [--write]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
MANIFEST = HERE / "manifest.toml"

CAP_ROOT = HERE.parents[1]        # 能力仓库根

# ---- 使用方路径：**容错读取**（与 proj.py 的 fail-closed 刻意不同）----
# 为什么态度不同：bootstrap 的定位恰恰是「**换机时项目内容可能还没到位**」。
#   若此处也 fail-closed，装机检查会在最需要它的时候先崩掉 —— 反而失去诊断能力。
#   所以这里只读「拿没拿到」；拿不到就把占位符**原样留着**，不拿错路径兜底。
if str(CAP_ROOT) not in sys.path:
    sys.path.insert(0, str(CAP_ROOT))
import hostcfg as _cfg                            # noqa: E402

# manifest 里统一用这些占位符书写外部路径（**正斜杠**）
PLACEHOLDER_KEYS = {
    "PROJECT": "project",   # 项目根
    "SOFT": "soft",         # 外部软件安装根
    "CODE": "code",         # 自研代码 / 工具仓根
    "TOOLS": "tools",       # 外部素材根
}

_ROOTS: dict | None = None


def roots() -> dict:
    """占位符 → 本机实际路径。**取不到的键不进表** → 于是它在输出里原样保留。"""
    global _ROOTS
    if _ROOTS is None:
        # 能力仓库自身：位置已知，**不需要使用方配置**
        _ROOTS = {"CAPABILITY": _cfg.CAPABILITY_ROOT}
        for ph, key in PLACEHOLDER_KEYS.items():
            node = _cfg.resolve(key)
            if node is not None:
                _ROOTS[ph] = node
    return _ROOTS


def project_desc() -> str:
    """报告用的项目根描述（取不到时**说清为什么**，而不是显示一个错的路径）。"""
    p = _cfg.resolve("project")
    if p:
        return str(p)
    return (f"⚠ 未定 —— 本仓库是通用产品，不知道自己服务于哪个项目；请设 "
            f"{_cfg.PROJECT_ENV} / {_cfg.HOST_CFG.name} / {_cfg.PROJECT_TXT.name}")

# ---- 状态 ----
OK, MISSING, UNVERIFIED, SVC_DOWN, SKIP = "OK", "MISSING", "UNVERIFIED", "SERVICE_DOWN", "SKIP"
MARK = {OK: "✓", MISSING: "✗", UNVERIFIED: "?", SVC_DOWN: "-", SKIP: "·"}

CMD_TIMEOUT = 10   # 秒；命令类判据够用，且绝不长跑
HTTP_TIMEOUT = 3


def log(msg: str) -> None:
    print(msg, flush=True)


# --------------------------------------------------------------------------- #
# 路径重映射：换盘符不至于让整张表作废
# --------------------------------------------------------------------------- #
def install_root() -> Path | None:
    """外部软件安装根（**换机早期可能还没配** → None）。"""
    return _cfg.resolve("soft")


def remap_str(s) -> str:
    """把字符串里的**占位符**换成使用方实际路径（**不转 Path**，供命令串使用）。

    ⚠ 命令类判据（`cmd:` / `cmd_has:` / `collect`）里也会带路径，那些**不能**转成 Path
      （会把整条命令当成一个路径），必须走这个函数。
      —— 2026-10-01 实测踩到：起初只给 `path:` 加了占位符解析，结果
      `cmd:{SOFT}/ffmpeg/ffmpeg.exe -version` 把 `{SOFT}` 当命令名去执行，报
      "命令不存在"，看上去像"依赖没装"，实为解析漏了一处。

        {PROJECT} 项目根     {SOFT} 软件安装根
        {CODE}    自研代码根  {TOOLS} 外部素材根   {CAPABILITY} 能力仓库自身

    ⚠ 取不到的占位符**原样保留**：上层拿到含 `{...}` 的路径会因"文件不存在"报 MISSING，
      而不是拿到一个"看着合理"的错路径 —— **宁可不猜**。
    """
    out = str(s)
    for ph, node in roots().items():
        out = out.replace("{" + ph + "}", node.as_posix())
    return out


def remap(raw) -> Path:
    """路径版：占位符 → 实际路径，并展开 `~`（用户目录）。

    ⚠ 2026-10-01 改：此前是拿一串**写死的本机路径**做前缀匹配（旧盘符 → 本机盘符），
      那等于把某台机器的盘符固化进了通用产品。现在改为占位符：
      **换机 / 换盘只需要改 host.toml**，清单本身不动。
    """
    return Path(os.path.expanduser(remap_str(raw).strip()))


# --------------------------------------------------------------------------- #
# 判据求值
# --------------------------------------------------------------------------- #
def _run_cmd_full(cmd: str) -> tuple[str, int, str]:
    """跑命令 → (类别, rc, 完整输出)。

    类别 ∈ {"ran"（跑起来了，结论看 rc）/ "notfound"（命令本身不存在）/
            "unverified"（超时、无法执行 → 判不定）}。

    ⚠ 单独分出 "notfound" 是为了**保住原有五态语义**：
      [命令不存在] = 明确缺失 → MISSING；[超时 / 无权限] = 判不定 → UNVERIFIED。
      本项目铁律「判不定的事不报 FAIL」，两者不可合并成一个 False。
    """
    exe = [e.strip('"') for e in shlex.split(cmd, posix=False)]
    if not exe:
        return "unverified", -1, "空命令"
    target = exe[0]
    if not (Path(target).exists() or shutil.which(target)):
        return "notfound", -1, f"命令不存在: {target}"
    try:
        r = subprocess.run(exe, capture_output=True, text=True, timeout=CMD_TIMEOUT,
                           stdin=subprocess.DEVNULL, errors="replace")
        return "ran", r.returncode, ((r.stdout or "") + (r.stderr or "")).strip()
    except subprocess.TimeoutExpired:
        return "unverified", -1, f"超时（>{CMD_TIMEOUT}s）"
    except OSError as exc:
        return "unverified", -1, f"无法执行（{exc.__class__.__name__}）"


def _run_cmd(cmd: str) -> tuple[bool, str]:
    """返回 (是否成功, 说明)。跑不起来/超时 → 判不定，不是失败。"""
    cat, rc, out = _run_cmd_full(cmd)
    if cat == "notfound":
        return False, out
    if cat == "unverified":
        return False, f"{out} → 判不定"
    head = out.splitlines()[0][:60] if out else ""
    return rc == 0, f"rc={rc} {head}".strip()


def _task_exists(name: str) -> bool:
    """计划任务：直接看 Task Scheduler 的 XML 落盘文件（快，且不用 schtasks）。"""
    for root in (os.environ.get("SystemRoot", r"C:\Windows"),):
        if (Path(root) / "System32" / "Tasks" / name).exists():
            return True
    return False


# 判据类型（写进 manifest 的 verify 数组）：
#   path:<路径> / dir:<目录>        存在性（经换盘重映射）
#   cmd:<命令>                      以 **rc==0** 为通过
#   cmd_has:<命令> => <期望子串>     以 **输出含该子串** 为通过 —— 给"成功却返回非 0"的命令用
#   http: / service:<URL>           HTTP 应答（连不上 → 服务未启动，非依赖缺失）
#   task:<计划任务名>                看 Task Scheduler 的 XML 落盘文件
def eval_one(spec: str) -> tuple[str, str]:
    """求值单条判据 → (状态, 说明)。"""
    kind, _, val = spec.partition(":")
    val = val.strip()

    if kind in ("path", "dir"):
        p = remap(val)
        if kind == "dir" and p.is_dir():
            return OK, str(p)
        if kind == "path" and p.exists():
            return OK, str(p)
        return MISSING, f"不存在: {p}"

    if kind == "cmd":
        cmd = remap_str(val)                        # 命令串里也可能带占位符
        ok, why = _run_cmd(cmd)
        if not ok and ("判不定" in why):
            return UNVERIFIED, f"{cmd} → {why}"
        return (OK if ok else MISSING), f"{cmd} → {why}"

    if kind == "cmd_has":
        # ⚠ 有些命令**成功时也返回非 0**，最典型就是 GitHub 的 `ssh -T git@github.com`：
        #    认证成功，但因为不提供 shell 访问而**故意** rc=1。
        #    这类判据用 `cmd:` 会永久假红（红灯挂久了就被当噪音忽略，等于没有检查），
        #    故改为以**输出内容**为准。
        sub, sep, needle = val.partition("=>")
        sub, needle = remap_str(sub.strip()), needle.strip()
        if not sep or not needle:
            return UNVERIFIED, f"判据格式错误（应写作 `cmd_has:<命令> => <期望子串>`）: {spec}"
        cat, rc, out = _run_cmd_full(sub)
        if cat == "notfound":
            return MISSING, f"{sub} → {out}"
        if cat == "unverified":
            return UNVERIFIED, f"{sub} → {out} → 判不定"
        if needle in out:
            first = out.splitlines()[0][:70] if out else ""
            return OK, f"{sub} → 输出含「{needle}」（rc={rc}）｜{first}"
        return MISSING, f"{sub} → 输出不含「{needle}」（rc={rc}）｜{out[:100]}"

    if kind in ("http", "service"):
        import urllib.error
        import urllib.request
        try:
            with urllib.request.urlopen(val, timeout=HTTP_TIMEOUT) as resp:
                return OK, f"{val} 应答 {resp.status}"
        except urllib.error.URLError as exc:
            reason = exc.__class__.__name__
            # 连接被拒 = 服务没起（依赖可能装了）；这是"服务未起"，不是"依赖缺失"
            return SVC_DOWN, f"{val} 未应答（{reason}）→ 服务未启动，不代表未安装"
        except Exception as exc:  # noqa: BLE001
            return UNVERIFIED, f"{val} 判不定（{exc.__class__.__name__}）"

    if kind == "task":
        if _task_exists(val):
            return OK, f"计划任务 {val} 已安装"
        return MISSING, f"计划任务 {val} 未安装"

    return UNVERIFIED, f"未知判据类型: {kind}"


def item_status(item: dict) -> tuple[str, list[str], list[str]]:
    """综合状态 → (状态, 全部明细, **未通过**明细)。

    ⚠ 必须单独返回「未通过明细」：曾经的写法在报告里取 details[0]，
    结果把**第一条（恰好通过的）判据**当成失败原因打印出来 —— 完全误导。
    一个条目有多条判据时，"哪条没过"才是报告要说的。
    """
    checks = item.get("verify") or []
    if not checks:
        return SKIP, ["（无判据：纯人工项，见 install 说明）"], []
    details: list[str] = []
    failed: list[str] = []
    states: list[str] = []
    for spec in checks:
        st, why = eval_one(spec)
        states.append(st)
        line = f"{MARK[st]} {why}"
        details.append(line)
        if st != OK:
            failed.append(line)
    for bad in (MISSING, UNVERIFIED, SVC_DOWN):
        if bad in states:
            return bad, details, failed
    return OK, details, failed


# --------------------------------------------------------------------------- #
# 载入
# --------------------------------------------------------------------------- #
def load_manifest() -> dict:
    if not MANIFEST.exists():
        log(f"✗ 找不到清单: {MANIFEST}")
        raise SystemExit(2)
    with MANIFEST.open("rb") as fh:
        data = tomllib.load(fh)
    items = data.get("item", [])
    if not items:
        log("⚠ 清单里没有任何 [[item]]，请检查格式")
    return data


def scan(man: dict) -> list[dict]:
    rows = []
    for item in man.get("item", []):
        st, details, failed = item_status(item)
        rows.append({**item, "_status": st, "_details": details, "_failed": failed})
    return rows


# --------------------------------------------------------------------------- #
# probe
# --------------------------------------------------------------------------- #
def cmd_probe(rows: list[dict], as_json: bool, verbose: bool) -> int:
    if as_json:
        log(json.dumps([{k: v for k, v in r.items() if not k.startswith("_")} |
                        {"_status": r["_status"]} for r in rows],
                       ensure_ascii=False, indent=2))
        return 0

    by_layer = {"bundled": [], "scriptable": [], "manual": []}
    for r in rows:
        by_layer.setdefault(r.get("layer", "manual"), []).append(r)

    log("=" * 78)
    log("产线基础设施体检（bootstrap --probe）")
    proj_desc = project_desc()
    log(f"清单: {MANIFEST.name}  |  条目: {len(rows)}  |  项目根: {proj_desc}")
    log("=" * 78)

    order = ["scriptable", "manual", "bundled"]
    title = {
        "scriptable": "① 可脚本重建（自动装配的主要工作面）",
        "manual": "② 必须人工（凭据 / 超大下载 / 系统设置）—— agent 做不了",
        "bundled": "③ 仓库自带（git 拉下来就有）",
    }
    for layer in order:
        group = by_layer.get(layer) or []
        if not group:
            continue
        done = sum(1 for r in group if r["_status"] == OK)
        miss = sum(1 for r in group if r["_status"] == MISSING)
        log("")
        log(f"── {title[layer]} ｜ 就位 {done}/{len(group)}"
            + (f"，缺失 {miss}" if miss else ""))
        for r in group:
            req = "必" if r.get("priority") == "required" else "选"
            log(f"  {MARK[r['_status']]} [{req}] {r['id']:<26} {r.get('title', '')}")
            if r["_status"] != OK or verbose:
                for d in r["_details"]:
                    log(f"        {d}")

    log("")
    log("─" * 78)
    req_script = [r for r in rows
                  if r.get("priority") == "required" and r.get("layer") == "scriptable"]
    req_manual = [r for r in rows
                  if r.get("priority") == "required" and r.get("layer") == "manual"]
    bad_script = [r for r in req_script if r["_status"] == MISSING]
    # ⚠ 只把「明确缺失 / 判不定」算作待人工；SERVICE_DOWN 是"装了但服务没起"，
    #   那是运维动作不是装配缺口，混进来会让结论虚高。
    pend_manual = [r for r in req_manual if r["_status"] in (MISSING, UNVERIFIED)]
    svc_manual = [r for r in req_manual if r["_status"] == SVC_DOWN]

    if not bad_script and not pend_manual:
        log("结论：**这台机器已具备跑产线的全部条件**（必需项全绿）。")
    else:
        if bad_script:
            log(f"结论：**可自动装的部分还缺 {len(bad_script)} 项** → 见 --plan")
            for r in bad_script:
                first = (r.get("why") or "").strip().splitlines()[0][:56]
                log(f"    · {r['id']} —— {first}")
        if pend_manual:
            log(f"结论：**还有 {len(pend_manual)} 项需要人工介入**（agent 代劳不了）")
            for r in pend_manual:
                log(f"    · {r['id']} —— {r.get('title', '')}")
    if svc_manual:
        log(f"提示：{len(svc_manual)} 项依赖已就位但**服务未启动**（属运维动作，非装配缺口）：")
        for r in svc_manual:
            log(f"    · {r['id']} —— {r.get('title', '')}")
    log("─" * 78)
    return 0


# --------------------------------------------------------------------------- #
# plan
# --------------------------------------------------------------------------- #
def cmd_plan(rows: list[dict]) -> int:
    script = [r for r in rows if r.get("layer") == "scriptable"
              and r["_status"] in (MISSING, UNVERIFIED)]
    # 与 --probe 同口径：SERVICE_DOWN（装了但服务没起）不是装配缺口，不进"须人工"。
    manual = [r for r in rows if r.get("layer") == "manual"
              and r["_status"] in (MISSING, UNVERIFIED)]

    log("=" * 78)
    log("换机装配计划（bootstrap --plan）")
    log("=" * 78)
    log("")
    log("第 0 步（所有机器都要做，且只做一次）：")
    log("  1. 装好显卡驱动 + CUDA 运行时；nvidia-smi 能列出设备")
    log("  2. 装 Python 3.11.9 / uv / Git / FFmpeg（见清单 §0、§1）")
    log("")

    log(f"第 1 步 · 可脚本重建（{len(script)} 项待做）")
    if not script:
        log("   （无 —— 这一层已全绿）")
    for r in script:
        log("")
        log(f"  ▸ {r['id']}  —  {r.get('title', '')}")
        if r.get("source"):
            log(f"      来源 : {r['source']}")
        if r.get("source_alt"):
            log(f"      备用 : {r['source_alt']}")
        if r.get("pin"):
            log(f"      版本 : {r['pin']}")
        if r.get("path"):
            log(f"      装到 : {r['path']}   ({r.get('size', '大小未记')})")
        if r.get("patches"):
            log(f"      ⚠ 补丁: {', '.join(r['patches'])} → 明细见 PATCHES.md（**漏打会崩/联网挂**）")
        for line in (r.get("install") or "").strip().splitlines():
            log(f"        {line}")

    log("")
    log(f"第 2 步 · 必须人工（{len(manual)} 项，agent 无法代劳）")
    if not manual:
        log("   （无）")
    for r in manual:
        log("")
        log(f"  ▸ {r['id']}  —  {r.get('title', '')}")
        for line in (r.get("install") or "").strip().splitlines():
            log(f"        {line}")

    log("")
    log("─" * 78)
    log("第 3 步 · 验收：`capability.py run bootstrap-verify`（required 项硬判据）")
    log("─" * 78)
    return 0


# --------------------------------------------------------------------------- #
# verify
# --------------------------------------------------------------------------- #
def cmd_verify(rows: list[dict]) -> int:
    """硬判据：只对 required 项。UNVERIFIED 不判失败（判不定的事不报 FAIL）。"""
    hard_fail = [r for r in rows
                 if r.get("priority") == "required" and r["_status"] == MISSING]
    unknown = [r for r in rows
               if r.get("priority") == "required" and r["_status"] == UNVERIFIED]
    svc = [r for r in rows if r["_status"] == SVC_DOWN]

    log("=" * 78)
    log("装配验收（bootstrap --verify）")
    log("=" * 78)

    def why(r: dict) -> str:
        return r["_failed"][0] if r.get("_failed") else "（无明显失败项）"

    if hard_fail:
        log(f"✗ 硬失败 {len(hard_fail)} 项（required 且明确缺失）：")
        for r in hard_fail:
            log(f"    · {r['id']}: {why(r)}")
    if unknown:
        log(f"? 判不定 {len(unknown)} 项（**不判失败**，需人工确认）：")
        for r in unknown:
            log(f"    · {r['id']}: {why(r)}")
    if svc:
        log(f"- 服务未启动 {len(svc)} 项（依赖可能已装，只是没起）：")
        for r in svc:
            log(f"    · {r['id']}: {why(r)}")
    if not (hard_fail or unknown or svc):
        log("✓ 全部必需项通过")
    log("=" * 78)
    return 3 if hard_fail else 0


# --------------------------------------------------------------------------- #
# collect —— 从本机反向采集真值，与 manifest 的 pin 对比
# --------------------------------------------------------------------------- #
def _git_commit(path: Path) -> str | None:
    try:
        r = subprocess.run(["git", "-C", str(path), "rev-parse", "--short", "HEAD"],
                           capture_output=True, text=True, timeout=CMD_TIMEOUT,
                           stdin=subprocess.DEVNULL, errors="replace")
        return r.stdout.strip() or None if r.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def _py_version(exe: Path) -> str | None:
    try:
        r = subprocess.run([str(exe), "--version"], capture_output=True, text=True,
                           timeout=CMD_TIMEOUT, stdin=subprocess.DEVNULL, errors="replace")
        out = (r.stdout or r.stderr or "").strip()
        return out.replace("Python ", "") or None
    except (OSError, subprocess.TimeoutExpired):
        return None


def collect_truth(item: dict) -> dict[str, str]:
    """按条目类型采集本机真值。采不到就留空（**绝不猜**）。"""
    truth: dict[str, str] = {}
    p = remap(item.get("path", "")) if item.get("path") else None
    kind = item.get("kind", "")

    # 声明式：条目可写 collect = "cmd:<命令>"，取其首行输出作为版本
    cc = (item.get("collect") or "").strip()
    if cc.startswith("cmd:"):
        exe = [e.strip('"') for e in shlex.split(remap_str(cc[4:]), posix=False)]
        target = exe[0] if exe else ""
        if target and (Path(target).exists() or shutil.which(target)):
            try:
                r = subprocess.run(exe, capture_output=True, text=True, timeout=CMD_TIMEOUT,
                                   stdin=subprocess.DEVNULL, errors="replace")
                out = (r.stdout or r.stderr or "").strip().splitlines()
                if out:
                    truth["version"] = out[0][:70]
            except (OSError, subprocess.TimeoutExpired):
                pass

    if kind == "git" and p and p.exists():
        c = _git_commit(p)
        if c:
            truth["commit"] = c
    if kind == "runtime" and p and p.exists():
        for exe in (p / "python.exe", p / "Scripts" / "python.exe"):
            if exe.exists():
                v = _py_version(exe)
                if v:
                    truth["python"] = v
                break
    # venv 型：从 verify 里指向 python.exe 的判据反查解释器版本
    if kind in ("venv", "runtime"):
        for s in (item.get("verify") or []):
            if s.startswith("path:") and s.lower().endswith("python.exe"):
                cand = remap(s[len("path:"):])
                if cand.exists():
                    v = _py_version(cand)
                    if v:
                        truth["python"] = v
                break
    return truth


def _ver_tokens(s: str) -> set[str]:
    """抽出数字版本号（1.2 / 1.2.3 …）。"""
    return set(re.findall(r"\d+\.\d+(?:\.\d+)*", s or ""))


def _pin_matches(pin: str, truth: dict[str, str]) -> bool:
    """pin 与实测是否**语义一致**。

    ⚠ 不能只做字符串精确相等：`uv 0.12.19 (bea138450 2026-09-24 …)` 与 pin `0.12.19`
    说的是同一件事，精确匹配却会把它误报成"漂移" —— 误报多了，真漂移就没人看了。
    故：字符串互相包含 **或** 版本号有交集，都算一致。
    """
    if not pin.strip():
        return True
    pt = _ver_tokens(pin)
    for v in truth.values():
        if not v:
            continue
        if v in pin or pin in v:
            return True
        if pt and (pt & _ver_tokens(v)):
            return True
    return False


def cmd_collect(rows: list[dict], write: bool) -> int:
    log("=" * 78)
    log("反向采集（bootstrap --collect）—— 从本机读真值，与清单 pin 对比")
    log("=" * 78)
    drift, checked, unknown = [], 0, []
    for r in rows:
        truth = collect_truth(r)
        if not truth:
            unknown.append(r["id"])
            continue
        checked += 1
        pin = (r.get("pin") or "").strip()
        shown = ", ".join(f"{k}={v}" for k, v in truth.items())
        if not _pin_matches(pin, truth):
            drift.append((r, truth))
            log(f"  ⚠ {r['id']:<26} 清单写 {pin!r} ← 实测 {shown}")
        else:
            log(f"  ✓ {r['id']:<26} {shown}")
    log("")
    log(f"可判定 {checked} 项；漂移 {len(drift)} 项；无法采集 {len(unknown)} 项（非 git/无固定版本）")
    if unknown:
        log(f"  未采集: {', '.join(unknown[:12])}{' …' if len(unknown) > 12 else ''}")
    if drift:
        log("")
        log("建议把清单里的 pin 改成实测值（保持「清单 = 装着的那台机器的真相」）：")
        for r, truth in drift:
            log(f"    {r['id']:<26} pin 应为 "
                + " / ".join(f"{v}" for v in truth.values()))
        if write:
            n = 0
            text = MANIFEST.read_text(encoding="utf-8")
            for r, truth in drift:
                newval = " / ".join(v for v in truth.values() if v)
                # 只替换该 item 段内第一条 pin = "..." 行，不碰注释
                pat = re.compile(
                    r'(id\s*=\s*"' + re.escape(r["id"]) + r'".*?\n)(.*?)(pin\s*=\s*)"[^"]*"',
                    re.S)
                text, k = pat.subn(lambda m: m.group(1) + m.group(2) + m.group(3) + f'"{newval}"',
                                   text, count=1)
                n += k
            MANIFEST.write_text(text, encoding="utf-8")
            log(f"\n已回填 {n} 处（建议 git diff 复核后再提交）")
    log("=" * 78)
    return 0


# --------------------------------------------------------------------------- #
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="probe.py", description="产线基础设施装配器")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--probe", action="store_true", help="本机现状体检")
    g.add_argument("--plan", action="store_true", help="生成分层装配计划")
    g.add_argument("--verify", action="store_true", help="硬判据验收")
    g.add_argument("--collect", action="store_true", help="反向采集本机真值")
    ap.add_argument("--json", action="store_true", help="JSON 输出（仅 --probe）")
    ap.add_argument("--verbose", action="store_true", help="显示每项判据明细")
    ap.add_argument("--write", action="store_true", help="--collect 时回填 manifest")
    args = ap.parse_args(argv)

    man = load_manifest()

    if args.collect:
        return cmd_collect(scan(man), args.write)
    rows = scan(man)
    if args.probe:
        return cmd_probe(rows, args.json, args.verbose)
    if args.plan:
        return cmd_plan(rows)
    return cmd_verify(rows)


if __name__ == "__main__":
    sys.exit(main())
