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


class _EntryLock:
    """条目级**跨进程**互斥（`O_CREAT|O_EXCL` 建锁文件）。

    ⚠ 2026-10-01 V3 复检（GLM）："一阶段一文件"只消除了**跨阶段**互抹；
      **同一集同一阶段**被并发写时仍是"末写胜" —— **先写的那次结论被静默丢掉**。
      本项目的触发路径（产出方收尾）确实极少真并发，但"极少"不等于"不会"，
      而且丢了**不报错**（与本次要修的 fail-open 同型）⇒ 加锁 + 写后读回。
    ⚠ 持锁进程被杀会留下陈旧锁 → 由"锁文件超龄"判定夺锁，避免永久卡死。
    """

    def __init__(self, path: Path, timeout: float = 20.0) -> None:
        self.path, self.timeout, self._fd = Path(path), timeout, None

    def __enter__(self):
        import time
        t0 = time.time()
        while True:
            try:
                self._fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(self._fd, f"{os.getpid()}\n".encode())
                return self
            except FileExistsError:
                try:
                    if time.time() - self.path.stat().st_mtime > self.timeout * 3:
                        self.path.unlink(missing_ok=True)      # 陈旧锁：夺
                        continue
                except OSError:
                    pass
                if time.time() - t0 > self.timeout:
                    raise TimeoutError(f"等台账锁超时 {self.timeout}s：{self.path.name}")
                time.sleep(0.05)

    def __exit__(self, *exc):
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            pass
        return False


def lock_path(ep: int, stage_id: str) -> Path:
    return state_dir() / f"E{ep}_{stage_id}.lock"


def save_entry(ep: int, stage_id: str, entry: dict) -> None:
    p = entry_path(ep, stage_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps(entry, ensure_ascii=False, indent=2, sort_keys=True)
    with _EntryLock(lock_path(ep, stage_id)):
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(body, encoding="utf-8")
        os.replace(tmp, p)                  # 原子替换：读到的永远是一个完整文件
        # ⭐ **写后读回校验**：并发下"末写胜"会把本次结论悄悄抹掉，
        #    所以必须确认落到盘上的就是本次这份；不一致 = 有人并发覆盖 → 明确抛错，
        #    而不是"写完了但内容不是我的"（静默丢结论）。
        try:
            back = p.read_text(encoding="utf-8")
        except OSError as exc:
            raise RuntimeError(f"台账写后读回失败：{p}（{exc}）") from exc
        if back != body:
            raise RuntimeError(f"台账写后读回**不一致**（疑似并发覆盖）：{p}")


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


#: 判据实现所在的插件目录（**判据代码变了，旧结论就必须作废**）
GATE_PLUGIN_DIRS = ("stage-gates", "qc-gate")


def gate_code() -> list[Path]:
    """参与判定的**门禁脚本**清单（判据的"实现"本身，不是它的输入）。"""
    P = _proj_mod()
    out: list[Path] = []
    gp = P.plugin_file("pipeline_gate.py")
    if gp.exists():
        out.append(gp)
    for d in GATE_PLUGIN_DIRS:
        dd = P.CAPABILITY_ROOT / "plugins" / d
        if dd.is_dir():
            out += [p for p in dd.glob("*.py") if not p.name.startswith("_test_")]
    return sorted(set(out))


def gate_code_fingerprint() -> dict:
    """判据实现的内容指纹（md5）。

    ⭐ 2026-10-01 V3 复检（GLM）指出：旧台账只记"判据**输入**指纹"，
      漏了"判据**实现**指纹" —— 于是**门禁代码修完之后，之前那个 PASS 仍被当成有效**，
      正是 V2 那条 STALE 的同类问题（"代码已修、台账还绿" = 假绿）。

    ⚠ 用 **md5 而不是 mtime**：门禁脚本都是小文件，哈希成本可忽略；
      而 mtime 会因为重新检出/复制整片变化 → 制造**伪 STALE**，
      把总闸长期刷红之后就没人看了（这正是 DeepSeek 提醒的反面风险）。
    """
    P = _proj_mod()
    out = {}
    for f in gate_code():
        try:
            out[f.relative_to(P.CAPABILITY_ROOT).as_posix()] = _md5_of(f)
        except OSError:
            out[f.name] = "UNREADABLE"
    return out


def _stale(entry: dict, now_fp: dict, now_ifp: dict | None = None,
           use_md5: bool = False) -> list[str]:
    """返回"导致 STALE 的项"。旧结论里的指纹与当前不一致 → 结论作废。

    `now_fp` = 产物指纹；`now_ifp` = **非产物输入**指纹（声明表/台账/数据包）。
    两者任一变化都必须让结论失效 —— 「产物没变」不等于「结论仍然成立」。
    **再加上判据实现指纹** —— 「判据代码变了」同样让旧结论失效。
    """
    bad = _diff(entry.get("products") or {}, now_fp, use_md5, "产物")
    if now_ifp is not None:
        bad += _diff(entry.get("inputs") or {}, now_ifp, False, "判据输入")
    old_code = entry.get("gate_code") or {}
    now_code = gate_code_fingerprint()
    for rel, h in now_code.items():
        if old_code.get(rel) != h:
            bad.append(f"判据实现 {rel}（{'验证后被改动' if rel in old_code else '验证后才纳入指纹'}）")
    for rel in old_code:
        if rel not in now_code:
            bad.append(f"判据实现 {rel}（验证后已消失）")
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
             "products": fp, "inputs": ifp,
             # ⭐ 判据**实现**指纹（2026-10-01 V3 复检）：门禁代码一改，旧 PASS 即作废。
             "gate_code": gate_code_fingerprint()}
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
#: 事件名（体检按这三者配对；字符串只在这里出现一次）
EV_INTENT = "flow.verify_intent"      # 产出方动手前的"待验证"意图（flowhook 写）
EV_MISSING = "flow.verify_missing"    # 验证**没能执行**（带原因）
EV_RESULT = "flow.verify_result"      # 验证**跑完了**（带状态）


def _age_hours(ts: str | None) -> float | None:
    """事件时间戳 → 距今小时数（解析不出来返回 None = 未知）。"""
    import time as _t
    if not ts:
        return None
    try:
        return (_t.time() - _t.mktime(_t.strptime(str(ts), "%Y-%m-%d %H:%M:%S"))) / 3600.0
    except ValueError:
        return None


def read_events() -> tuple[list[dict], dict]:
    """读事件日志 + **诊断**（`state` = `ABSENT` / `OK` / `UNREADABLE`，含坏行计数）。

    ⚠ 调用方拿它下结论时**必须看 `state`**：`ABSENT` 不能读成"没有坏消息"。
    """
    _proj_mod()
    from services import eventfile
    return eventfile.read_report(event_log_path())


def unfinished_intents(grace_hours: float = 3.0) -> list[dict]:
    """**有意图、却既无结果、也无"未执行"记录**的验证 —— 即"中途死了"。

    ⭐ 2026-10-01 V3 复检（DeepSeek / GLM 共同方向）：旧版只有"跳过时补一条记录"，
      而这条记录**本身也在产出方的控制流里** —— 产出方在收尾前被杀，就什么都留不下，
      而"什么都没有"与"一切正常"**不可区分**。
      ⇒ 改成"意图先落、结果后补"：从此"有开始无结果"是一个**可判定的异常**。

    ⚠ 必须留**宽限期**：验证本身可能跑几十分钟（门禁超时 3600s），
      此刻正在执行的意图当然还没有结果 —— 那不是异常，报出去就是**假红灯**。
    """
    rows, _diag = read_events()
    done = {str(r.get("run_id")) for r in rows
            if r.get("event") in (EV_RESULT, EV_MISSING) and r.get("run_id")}
    out = []
    for r in rows:
        if r.get("event") != EV_INTENT:
            continue
        rid = str(r.get("run_id") or "")
        if rid and rid in done:
            continue
        age = _age_hours(r.get("ts"))
        if age is not None and age < grace_hours:
            continue                      # 可能正在跑，不算异常
        out.append({**r, "age_hours": None if age is None else round(age, 2)})
    return out


def event_log_path() -> Path:
    """事件日志路径 —— **公式只在 `services/eventfile.log_path` 里算一次**。

    ⚠ 2026-10-01 V3 复检（DeepSeek / GLM）指出「**证据黑洞**」：
      写入方（内核服务 / 插件脚本 / 产出方钩子）与读取方（体检）若各算各的路径，
      写进 A、读的是 B ⇒ **留了痕却永远查不到，等价于没留**。
      ⇒ 收敛成一处；`capability.py doctor` 另有一条断言比对两侧是否同一个文件。
    """
    _proj_mod()                                   # 先确保能力仓库根已进 sys.path
    from services import eventfile
    return eventfile.log_path(_proj_mod().WORKSPACE)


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
               verify: bool = True, run_id: str = "") -> dict | None:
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

    ⭐ `run_id`：由 `services/flowhook` 生成的**意图编号** —— 本函数必须**无论如何**
      都补一条 `flow.verify_result`，否则"意图永远悬着"，
      体检会（正确地）把它报成"有开始无结果"。
    """
    st = STAGE_BY_ID.get(str(stage))
    emit_event("stage.done", stage=str(stage), ep=int(ep),
               target=target, note=note, run_id=run_id)

    if st is None:
        # 阶段号不认识 = 契约外的调用 → 留结果（别让意图悬着），且**明确报出来**。
        emit_event(EV_RESULT, run_id=run_id, stage=str(stage), ep=int(ep),
                   status="ERROR", why=f"阶段号 {stage!r} 不在七阶段契约里（没人验证任何东西）")
        print(f"  ⚠⚠ 阶段号 {stage!r} 不在契约里 → 无法验证（已留痕）")
        return None
    if not verify:
        emit_event(EV_RESULT, run_id=run_id, stage=st["id"], ep=int(ep),
                   status="SKIP", why="调用方显式要求不验证")
        return None
    try:
        r = verify_stage(st, int(ep))
    except Exception as exc:                            # noqa: BLE001
        # 台账写不进去 / 锁超时 / 读回不一致 —— 都必须留结果，否则意图悬着。
        emit_event(EV_RESULT, run_id=run_id, stage=st["id"], ep=int(ep),
                   status="ERROR", why=f"验证过程异常 {type(exc).__name__}: {exc}")
        print(f"  ⚠⚠ 阶段 {st['id']} 验证过程异常（已留痕）：{type(exc).__name__}: {exc}")
        return None
    emit_event(EV_RESULT, run_id=run_id, stage=st["id"], ep=int(ep),
               status=r["status"], rc=r.get("rc"), why=str(r.get("note") or "")[:200])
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

