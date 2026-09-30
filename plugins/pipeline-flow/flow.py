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

    ⭐ 2026-10-01 **V4 复检（GLM）**指出旧版夺锁"无阈值定义、与慢写无协调"：
      只按**锁文件龄期**夺锁 ⇒ **写入本身超过该阈值就会被并发者夺走**，
      "末写胜"原样复活（读回校验只能把假绿换成假红）。
      ⇒ 改为**先判持有者身份**（复用本项目唯一的锁判据 `services.process.classify_lock`）：
        · `dead`（持有者进程已不在）/ `stale`（编号被复用）→ **确定为残留，可夺**；
        · `same`（持有者**确实还活着**且身份一致）→ **绝不夺**，等超时后**明确报错**；
        · `unknown`（身份判不出）→ 保守不动；**只有超"硬阈值"（timeout×10）才夺**，
          兼顾"持锁进程被杀且锁文件内容残缺"不会永久卡死。
    """

    def __init__(self, path: Path, timeout: float = 20.0) -> None:
        self.path, self.timeout, self._fd = Path(path), timeout, None

    def _holder(self) -> tuple[str, str]:
        """读锁文件 → `(状态, 人话)`；状态 ∈ `same` / `stale` / `dead` / `unknown`。"""
        try:
            lines = self.path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return "unknown", "锁文件读不到"
        pid = int(lines[0]) if lines and lines[0].strip().isdigit() else None
        tok = int(lines[1]) if len(lines) > 1 and lines[1].strip().isdigit() else None
        from services import process as _proc
        return _proc.classify_lock(pid, tok)

    def __enter__(self):
        import time
        from services import process as _proc
        t0 = time.time()
        while True:
            try:
                self._fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                tok = _proc.start_token(os.getpid())
                os.write(self._fd, f"{os.getpid()}\n{'' if tok is None else tok}\n".encode())
                return self
            except FileExistsError:
                state, why = self._holder()
                try:
                    age = time.time() - self.path.stat().st_mtime
                except OSError:
                    age = None
                if state in ("dead", "stale") or (age is not None and age > self.timeout * 10):
                    try:
                        os.unlink(self.path)          # 确定是残留（或超硬阈值）→ 夺
                    except OSError:
                        pass
                    continue
                if time.time() - t0 > self.timeout:
                    # ⭐ 第五轮复检（DeepSeek）：把"**卡了多久**"写进报错 ——
                    #   只报"超时"无法区分"刚超"与"按硬阈值卡了十倍"。
                    waited = time.time() - t0
                    raise TimeoutError(
                        f"等台账锁超时：已等待 {waited:.1f}s（阈值 {self.timeout}s）；"
                        f"锁 {self.path.name} 年龄 "
                        f"{'未知' if age is None else f'{age:.1f}s'}；"
                        f"持有者判定 = {state}（{why}）"
                        f"{'；怀疑残留锁：可核对后手工删除该 .lock' if state == 'unknown' else ''}")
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


def lock_residue() -> list[dict]:
    """扫描残留的台账锁（`E*_*.lock`）→ 每条含龄期与持有者判定。

    ⭐ 第五轮复检（DeepSeek）：`_EntryLock` 在"身份判不出（`unknown`）"时会等到
      `timeout*10` 才夺锁 —— 也就是**引入了"可用性损失"**换取"不误夺活锁"。
      这个取舍本身正确，但**它必须可观测**：否则无人值守的夜里，
      一个残缺锁文件就能让写入**按设计卡住十倍超时**，而没有任何地方看得出来。
      ⇒ 锁龄期 + 持有者四态在这里被**显式报出**，体检据此报警。
    ⚠ 本函数**只读、只报**，绝不清理（清理属于 `_EntryLock` 的夺锁路径，
      且必须基于"确定是残留"）。
    """
    import time
    from services import process as _proc
    d = state_dir()
    if not d.is_dir():
        return []
    out: list[dict] = []
    for f in sorted(d.glob("E*_*.lock")):
        try:
            age = time.time() - f.stat().st_mtime
        except OSError:
            continue
        try:
            lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            lines = []
        pid = int(lines[0]) if lines and lines[0].strip().isdigit() else None
        tok = int(lines[1]) if len(lines) > 1 and lines[1].strip().isdigit() else None
        state, why = _proc.classify_lock(pid, tok)
        out.append({"name": f.name, "age_s": round(age, 1),
                    "holder_pid": pid, "holder_state": state, "why": why,
                    "suspicious": state in ("dead", "stale") or age > 20 * 10})
    return out


def save_entry(ep: int, stage_id: str, entry: dict) -> None:
    p = entry_path(ep, stage_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps(entry, ensure_ascii=False, indent=2, sort_keys=True)
    with _EntryLock(lock_path(ep, stage_id)):
        tmp = p.with_suffix(".json.tmp")
        # ⚠ `try/finally` 保证**落盘失败也不留 `.tmp` 半成品**（2026-10-01 T10 注入实测）：
        #   旧写法在 `os.replace` 抛错时会把带本次 body 的 .tmp 留在目录里 ——
        #   它不是"正确性"错误（读方只读 E*.json），但它让**目录里出现一份
        #   语义不明的半成品**，事后排查时会被误读成"本次写出来的东西"。
        try:
            tmp.write_text(body, encoding="utf-8")
            os.replace(tmp, p)              # 原子替换：读到的永远是一个完整文件
        except BaseException:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise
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


#: 指纹里代表"判据**动态构造**的路径读取模板"的伪条目（见 `_dyn_path_templates`）
DYN_PATHS_KEY = "__dyn_paths__"

# ⚠ **没有**"人工递增的语义版本"这个字段了（第六轮复检后移除，三家一致要求）。
#   V5 曾引入一个人工 +1 的整数来区分"语义变更（全表作废）"与"实现变更（按文件比）"。
#   复检指出：那是**把失效开关从"闭包没覆盖"挪到了"人没 +1"** —— 单点人为失效面，
#   而它要防的病根（"代码已修、台账还绿"）一个字都没治好。
#   移除的理由（可自行核算）：只要下面两条同时成立，语义变更**必然**被捕获，
#   不需要任何人记 +1 ——
#     ① **已覆盖文件**的哈希变了 → 硬 STALE（语义只存在于字节里，改语义必改字节）；
#     ② **新纳入覆盖**的文件 → 记为**覆盖缺口**，且缺口现在**阻塞放行**（见 `ready`），
#        不是信息级提示 ⇒ 不存在"新入集文件在首纳前的改动不可检测且照样放行"的静默窗口。
#   ⇒ 机械推导取代人工维护：`_stale`（已覆盖）+ `coverage_gaps`（未覆盖）两条合起来是完备的。


def _under_root(p: Path, root: Path) -> bool:
    try:
        return root == p or root in p.parents
    except OSError:
        return False


def _repo_imports(src: Path) -> list[Path]:
    """AST 解析该文件 import 到的**仓库内**模块文件（含相对导入）。

    ⚠ 用 AST 不用正则：正则会把注释/docstring 里的示范 import 当真（本项目踩过）。
    ⚠ 解析不出来（语法错/读不动）就**跳过** —— 指纹会因"少算了一个依赖"而偏松，
      但那比"因解析失败而整个指纹炸掉"好；且门禁脚本本身语法错会先在别处暴露。
    """
    import ast
    P = _proj_mod()
    root = P.CAPABILITY_ROOT.resolve()
    try:
        tree = ast.parse(src.read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return []
    here = src.parent
    pairs: list[tuple[str, int]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            pairs += [(a.name, 0) for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            base, lvl = node.module or "", node.level or 0
            pairs.append((base, lvl))
            for a in node.names:                      # `from services import eventfile`
                pairs.append(((base + "." + a.name) if base else a.name, lvl))
    out: list[Path] = []
    for mod, lvl in pairs:
        if lvl:                                       # 相对导入
            base_dir = here
            for _ in range(lvl - 1):
                base_dir = base_dir.parent
            cands = ([base_dir / (mod.replace(".", "/") + ".py"),
                      base_dir / mod.replace(".", "/") / "__init__.py"] if mod
                     else [base_dir / "__init__.py"])
        else:                                         # 绝对导入：先仓库根，再同目录
            rel = mod.replace(".", "/")
            cands = [root / (rel + ".py"), root / rel / "__init__.py",
                     here / (rel + ".py"), here / rel / "__init__.py"]
        for c in cands:
            try:
                if c.is_file() and _under_root(c.resolve(), root):
                    out.append(c.resolve())
                    break
            except OSError:
                continue
    return out


#: 依赖闭包缓存（进程内一次算完；跨进程重算，故不存在"改了代码还用旧闭包"）
_GATE_CODE_CACHE: tuple[list[Path], list[str]] | None = None


#: 路径字面量只有**像仓库内文件**才纳入读取面（后缀白名单）——
#: 否则每条日志文案都会被当成依赖，指纹虚胖 ⇒ 改一句提示就 STALE（等于另一种伪红）。
_READ_PATH_SUFFIXES = (".py", ".toml", ".json", ".jsonl")


def _string_constants(src: Path) -> list[str]:
    """AST 取该文件的字符串常量（**排除文档字符串**）。

    ⚠ 排除 docstring 是刻意的：本项目已有"**正则扫原文会把注释/示例当真实引用**"的教训，
      docstring 里的路径示例同理 —— 把它当依赖会让指纹虚胖。
      所以"扫字符串常量"必须用 **AST + 排除 docstring**，不是 grep 原文。
    """
    import ast
    try:
        tree = ast.parse(src.read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return []
    doc_ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = getattr(node, "body", None) or []
            if (body and isinstance(body[0], ast.Expr)
                    and isinstance(body[0].value, ast.Constant)
                    and isinstance(body[0].value.value, str)):
                doc_ids.add(id(body[0].value))
    out: list[str] = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.Constant) and isinstance(node.value, str)
                and id(node) not in doc_ids):
            out.append(node.value)
    return out


def _dyn_import_names(src: Path) -> list[str]:
    """`importlib.import_module("x")` / `__import__("x")` 里的**模块名**。

    ⭐ 这类"动态导入"不是 AST `Import` 节点 ⇒ 旧闭包**永远看不到它**，
      而它是**真实运行期依赖**（本项目的插件按名加载）。这就是复检所说的残留洞之一。
    """
    import ast
    try:
        tree = ast.parse(src.read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return []
    out: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not node.args:
            continue
        a0 = node.args[0]
        if not (isinstance(a0, ast.Constant) and isinstance(a0.value, str)):
            continue
        fn = node.func
        fname = fn.attr if isinstance(fn, ast.Attribute) else (fn.id if isinstance(fn, ast.Name) else "")
        if fname in ("import_module", "__import__"):
            out.append(a0.value)
    return out


def _env_read_names(src: Path) -> list[str]:
    """判据**读取的环境变量名**（`os.environ.get("X")` / `os.environ["X"]` / `os.getenv("X")`）。

    ⭐ 进指纹的是**变量名**（判据的"读取面"），**不是它的值**：
      名字变了 = 判据改了看法（语义面）；值变了 = 运行参数变了（那是**输入**，
      另有 `stage_inputs` 管）。二者混在一起会让"今晚改了环境变量"也刷出伪 STALE。
    """
    import ast
    try:
        tree = ast.parse(src.read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return []
    out: list[str] = []
    for node in ast.walk(tree):
        # 形态一：os.environ["X"] / environ["X"]
        if isinstance(node, ast.Subscript):
            base = node.value
            bname = base.attr if isinstance(base, ast.Attribute) else (
                base.id if isinstance(base, ast.Name) else "")
            if bname == "environ" and isinstance(node.slice, ast.Constant) \
                    and isinstance(node.slice.value, str):
                out.append(node.slice.value)
            continue
        # 形态二：os.environ.get("X") / os.getenv("X") / environ.setdefault("X", ...)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and node.func.attr in ("get", "getenv", "setdefault") and node.args:
            base = node.func.value
            bname = base.attr if isinstance(base, ast.Attribute) else (
                base.id if isinstance(base, ast.Name) else "")
            if bname == "environ" or node.func.attr == "getenv":
                a0 = node.args[0]
                if isinstance(a0, ast.Constant) and isinstance(a0.value, str):
                    out.append(a0.value)
    return out


def _module_to_file(mod: str, root: Path, near: Path) -> Path | None:
    """模块名 → 仓库内文件（与 `_repo_imports` 同一套解析规则，避免两处口径不一）。"""
    rel = mod.replace(".", "/")
    for c in (root / (rel + ".py"), root / rel / "__init__.py",
              near / (rel + ".py"), near / rel / "__init__.py"):
        try:
            if c.is_file() and _under_root(c.resolve(), root):
                return c.resolve()
        except OSError:
            continue
    return None


def _dyn_path_templates(src: Path) -> list[str]:
    """**动态构造**的路径读取模板（f-string / 路径拼接）→ 归一化文本。

    ⭐ 2026-10-01 第六轮复检（GLM / DeepSeek 各自提到）：
      只取**字面量**路径会漏掉"拼出来的"路径 ——
      `f"{{root}}/_anchors/{{name}}.json"`、`Path(HERE) / name / "x.json"`，
      以及 `environ.get(前缀 + 名)`。这类读取的目标**静态定不下来**。
      处置分两半（**都不静默**）：
        · **模板本身进指纹**（本函数）⇒ 模板一改就失效 —— 虽然不知道目标是谁，
          但"读取方式变了"这件事被记录下来；
        · **体检显式告警**：这些读取点的**解析目标未被静态确定**（见 `dyn_path_reads`），
          属于已知的**判据覆盖边界**，不许当成"覆盖完整"。
      ⚠ 不硬凑"把目标也静态解析出来"：那需要一个近似解释器，
        代价与误报都远大于收益；如实标注边界比假装覆盖更诚实。
    """
    import ast
    try:
        tree = ast.parse(src.read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return []
    out: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            consts = [v.value for v in node.values
                      if isinstance(v, ast.Constant) and isinstance(v.value, str)]
            tmpl = "".join(v.value if (isinstance(v, ast.Constant) and isinstance(v.value, str))
                           else "{…}" for v in node.values)
            # ⚠ 噪声闸：**含空白的 f-string 一律不当作路径模板** ——
            #   日志/提示文案里常带 "/"（如 "抽到 3/12 帧"），把它们当成"路径读取"
            #   会让指纹虚胖（改一句提示就失效）。路径是不会带空格的。
            if any((" " in c) or ("\t" in c) for c in consts):
                continue
            if "{…}" in tmpl and (tmpl.endswith(_READ_PATH_SUFFIXES)
                                   or "/" in tmpl or "\\" in tmpl):
                out.append(tmpl)
        elif isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Div, ast.Add, ast.Mod)):
            # ⚠ 三种运算符都算：`Path(a)/x`（Div）、`a + "/x.json"`（Add）、
            #   `"%s/x.json" % name`（Mod）。**不做语义臆测**：仅靠"含路径样字面量"过滤，
            #   所以 `3 / 4` 这类纯数字运算不会被误收（它没有字符串常量）。
            consts = [n.value for n in ast.walk(node)
                      if isinstance(n, ast.Constant) and isinstance(n.value, str)]
            if consts and any(c.endswith(_READ_PATH_SUFFIXES) or "/" in c for c in consts):
                out.append(_safe_unparse(node))
    return sorted(set(out))


def _safe_unparse(node) -> str:
    """`ast.unparse` 的兜底（解析不出就退回类型名，绝不让指纹整个炸掉）。"""
    import ast
    try:
        return ast.unparse(node)
    except Exception:                                     # noqa: BLE001
        return type(node).__name__


def _read_surface(src: Path) -> tuple[list[Path], list[str]]:
    """单个文件的**非 import 读取面** → `(仓库内文件, 环境变量名)`。

    ⭐ 2026-10-01 第五轮复检（DeepSeek 与 GLM **各自独立**命中同一洞）：
      只沿 AST import 传播的闭包**漏掉运行期耦合** ——
        · `import_module("插件名")` 式**动态导入**；
        · 按**路径字面量**去读的阈值/锚点文件（如 `_identity_anchors.json`）——
          它是**判据输入**却没有任何 `stage_inputs` 声明，于是"改了锚点、台账还绿"；
        · 判据据以改变行为的**环境变量名**。
      改这些都不动 import 图 ⇒ 指纹不变 ⇒ V3-② 那条判据的洞可以原样复现。

    ⭐ 第六轮复检放宽了**路径字面量**的收法：原来只收"后缀在白名单里"的，
      于是**无后缀**的锚点/清单文件（`_style_baseline` 这类）漏在外面。
      现在改为"**看起来像路径**（带分隔符 或 带已知后缀）**且确实存在于仓库内**"
      —— 存在的文件是硬约束，足以压住噪声（不存在的候选一律丢弃）。
    """
    root = _proj_mod().CAPABILITY_ROOT.resolve()
    near = src.parent
    files: list[Path] = []
    for mod in _dyn_import_names(src):
        f = _module_to_file(mod, root, near)
        if f and f not in files:
            files.append(f)
    for s in _string_constants(src):
        t = s.strip()
        if not t or len(t) > 200 or any(ch in t for ch in "\n\r\t"):
            continue
        if not (t.endswith(_READ_PATH_SUFFIXES) or "/" in t or "\\" in t):
            continue
        for c in ((root / t), (near / t)):
            try:
                if c.is_file() and _under_root(c.resolve(), root) and c.resolve() not in files:
                    files.append(c.resolve())
                    break
            except OSError:
                continue
    return files, sorted(set(_env_read_names(src)))


def gate_code(use_cache: bool = True) -> list[Path]:
    """参与判定的**门禁脚本** ＋ 它们**实际依赖的仓库内模块**（依赖闭包）。

    ⭐ 2026-10-01 **V4 复检（GLM）**指出：只算门禁脚本本身不够 ——
      判据依赖的**共享模块**（事件日志路径公式 / 读日志契约 / 指纹函数本身）
      改了却**不触发 STALE** ⇒ "**代码已修、台账还绿**"可以原样复现，
      而这正是 V3-② 这条判据要堵的洞。
      （复核属实：本次会话确实改了 `services/eventfile.py`，
        而当时台账不会因此失效 —— **我自己就撞上了这个洞**。）

    ⇒ 改成**从门禁脚本出发做传递闭包**：只有落在能力仓库内的依赖才算
      （标准库/第三方不计，否则引入一条"Python 升级就全表 STALE"的噪声源）。
    """
    global _GATE_CODE_CACHE
    if use_cache and _GATE_CODE_CACHE is not None:
        return _GATE_CODE_CACHE[0]
    P = _proj_mod()
    root = P.CAPABILITY_ROOT.resolve()
    # ⚠ 种子必须包含 **flow.py 自己**：它才是"结论是否仍然有效"的判定实现
    #   （算指纹、比 STALE、放行总闸都在这）。少了它，改 `_stale` 的语义
    #   同样不会让旧台账失效 —— 与 GLM 指出的同型漏洞。
    #   而 flow.py 一旦入种子，它对 `services.eventfile` 的依赖会被闭包带进来，
    #   **共享层的改动这才真正触发 STALE**。
    seeds: list[Path] = [Path(__file__).resolve()]
    gp = P.plugin_file("pipeline_gate.py")
    if gp.exists():
        seeds.append(gp.resolve())
    for d in GATE_PLUGIN_DIRS:
        dd = P.CAPABILITY_ROOT / "plugins" / d
        if dd.is_dir():
            seeds += [p.resolve() for p in dd.glob("*.py")
                      if not p.name.startswith("_test_")]
    seen: set[Path] = set()
    envs: set[str] = set()
    dyn: set[str] = set()
    queue = list(seeds)
    while queue and len(seen) <= 400:                  # 上限：防止依赖环/意外爆量
        f = queue.pop()
        if f in seen:
            continue
        seen.add(f)
        queue += [d for d in _repo_imports(f) if d not in seen]
        # ⭐ 运行期读取面（动态导入 / 路径字面量 / 环境变量名）—— 见 `_read_surface`
        rf, re_ = _read_surface(f)
        queue += [d for d in rf if d not in seen]
        envs |= set(re_)
        # ⭐ **动态构造**的路径读取模板（静态定不到目标）—— 见 `_dyn_path_templates`
        dyn |= {f"{f.name}::{t}" for t in _dyn_path_templates(f)}
    _GATE_CODE_CACHE = (sorted(p for p in seen if _under_root(p, root)),
                        sorted(envs), sorted(dyn))
    return _GATE_CODE_CACHE[0]


def read_surface_envs() -> list[str]:
    """判据读取的环境变量**名**（进指纹；进的是名字，不是值）。"""
    gate_code()
    return list(_GATE_CODE_CACHE[1]) if _GATE_CODE_CACHE else []


def dyn_path_reads() -> list[str]:
    """判据里**动态构造**的路径读取模板（静态定不到目标 ⇒ 属已知覆盖边界）。"""
    gate_code()
    return list(_GATE_CODE_CACHE[2]) if _GATE_CODE_CACHE else []


def gate_code_fingerprint() -> dict:
    """判据实现的内容指纹（md5）+ **读取面**（环境变量名，见 `_read_surface`）。

    ⭐ 2026-10-01 V3 复检（GLM）指出：旧台账只记"判据**输入**指纹"，
      漏了"判据**实现**指纹" —— 于是**门禁代码修完之后，之前那个 PASS 仍被当成有效**，
      正是 V2 那条 STALE 的同类问题（"代码已修、台账还绿" = 假绿）。

    ⚠ 用 **md5 而不是 mtime**：门禁脚本都是小文件，哈希成本可忽略；
      而 mtime 会因为重新检出/复制整片变化 → 制造**伪 STALE**，
      把总闸长期刷红之后就没人看了（这正是 DeepSeek 提醒的反面风险）。

    ⭐ 第五轮复检（DeepSeek / GLM）把"依赖闭包只收 import"判为**残留洞** ⇒
      现为"**import 闭包 ∪ 运行期读取面**"。⚠ 注意断言与实现的错位：
      指纹**不含**判据读取的**文件内容**（那是 `stage_inputs` 的职责），
      它含的是"**读了哪些东西**"这个集合本身。
    """
    P = _proj_mod()
    out = {}
    for f in gate_code():
        try:
            out[f.relative_to(P.CAPABILITY_ROOT).as_posix()] = _md5_of(f)
        except OSError:
            out[f.name] = "UNREADABLE"
    envs = read_surface_envs()
    if envs:
        # 值是**名字的拼接**（不是哈希）：STALE 消息里要能直接看出"多了/少读了哪个变量"。
        out[ENV_READS_KEY] = ",".join(envs)
    dyn = dyn_path_reads()
    if dyn:
        # 动态路径模板的**集合指纹**：不列全文（太长且含源码片段），只留哈希。
        out[DYN_PATHS_KEY] = _md5_text("\n".join(dyn))
    return out


def _md5_text(s: str) -> str:
    import hashlib
    return hashlib.md5(s.encode("utf-8")).hexdigest()


#: 指纹里代表"判据读取的环境变量名清单"的伪条目（不是文件，故用醒目键名）
ENV_READS_KEY = "__env_reads__"


def _gap_digest(gaps: list[str]) -> str:
    """缺口集合的指纹 —— 用于把"显式确认"**绑定到当时那一批缺口**。

    ⚠ 关键：确认只对**当次这批缺口**有效。缺口集合一变（又加宽了指纹定义），
      旧的确认**自动失效** ⇒ 不存在"一次确认永久豁免"这种后门。
    """
    return _md5_text("\n".join(sorted(gaps)))


def coverage_gaps(entry: dict) -> list[str]:
    """台账**没覆盖到**的现行判据实现项（指纹定义曾被加宽）。

    ⭐ 2026-10-01 第五轮复检（三家一致）：**加宽指纹定义本身不该让旧结论作废** ——
      那只是"当时少看了几个文件"，并不能推出"结论已错"。

    ⚠⚠ **第六轮复检（GLM / DeepSeek）纠正了上一轮的落点**：
      上一轮把缺口做成"**信息级**提示"，结果是**"已知缺口下的绿灯"** ——
      存在缺口的阶段旧结论照样过放行闸，与体系自设契约
      「**没验证过就不许放行**」直接相悖（正是前几轮反复命中的同族缺陷）。
      ⇒ 现在缺口**阻塞放行**（`ready` 判 `GAPPED`），出口有两条、**都要留痕**：
        ① `--rebuild` 差分重验（跑一遍就把新文件记进台账，缺口自然闭合）；
        ② `--ack-gaps` 显式确认（**绑定当次缺口集合的指纹**，缺口一变即失效）。
      `coverage_gaps` 本身仍只负责"列出"，是否阻塞由调用方（放行闸）决定 ——
      但放行闸的默认答案现在是**不放行**。
    """
    now = set(gate_code_fingerprint())
    old = set(entry.get("gate_code") or {})
    return sorted(now - old)


def ack_coverage_gaps(ep: int, stage_id: str, reason: str, by: str = "") -> dict:
    """**显式确认**某阶段当前这批覆盖缺口（留痕，且绑定缺口指纹）。

    出口 ② 的落地：允许"人看过、知道少看了几个文件、仍接受这条旧结论"，
    但必须（a）写进台账，（b）绑定当时的缺口集合 —— 缺口一变就自动失效。
    ⚠ 这不是"给个 --force 就过"，它**不允许**绕过"已覆盖文件被改动"那类硬失效。
    """
    import time
    e = load_entry(ep, stage_id)
    if e is None:
        raise KeyError(f"没有台账条目 E{ep}_{stage_id}（无从确认缺口；先跑一次验证）")
    gaps = coverage_gaps(e)
    if not gaps:
        return {"ok": False, "note": "该条目没有覆盖缺口，无需确认"}
    e["gaps_acked"] = {"gap_digest": _gap_digest(gaps), "gaps": gaps, "reason": reason,
                       "by": by, "ts": time.strftime("%Y-%m-%d %H:%M:%S")}
    e["self_digest"] = _self_digest(e)          # 改了内容 ⇒ 必须重算自摘要
    save_entry(ep, stage_id, e)
    return {"ok": True, "gaps": gaps, "note": f"已确认 {len(gaps)} 项覆盖缺口"}


def _stale(entry: dict, now_fp: dict, now_ifp: dict | None = None,
           use_md5: bool = False) -> list[str]:
    """返回"导致 STALE 的项"。旧结论里的指纹与当前不一致 → 结论作废。

    `now_fp` = 产物指纹；`now_ifp` = **非产物输入**指纹（声明表/台账/数据包）。
    两者任一变化都必须让结论失效 —— 「产物没变」不等于「结论仍然成立」。
    **再加上判据实现指纹** —— 「判据代码变了」同样让旧结论失效。

    ⭐ 2026-10-01 第五轮复检（三家一致）修订判据实现那一段：**加宽定义 ≠ 结论作废**。
      · **已被旧台账记录过的文件** md5 变了 → 硬 STALE（真的改过）；
      · **只在现行集合里、旧台账没记过** → 本函数**不判 STALE**
        （只是"当时少看了几个文件"）→ 由 `coverage_gaps()` 交给**放行闸**处理，
        放行闸的默认答案是 **GAPPED（不放行）**。
      ⚠ 第六轮复检后**不再有人工语义版本**：语义变更必然落在"已覆盖文件的字节"里
        （→ 硬 STALE）或"新纳入覆盖"（→ GAPPED），两条合起来是完备的。
    ⚠ 旧条目若**完全没有** `gate_code`（早于该判据引入）→ 仍判 STALE：那不是"少看几个"，
      是"当时根本没有这条判据"，两种情形不能混。
    """
    bad = _diff(entry.get("products") or {}, now_fp, use_md5, "产物")
    if now_ifp is not None:
        bad += _diff(entry.get("inputs") or {}, now_ifp, False, "判据输入")
    old_code = entry.get("gate_code") or {}
    now_code = gate_code_fingerprint()
    if not old_code:
        bad.append("判据实现指纹（台账**根本没有**该字段 ⇒ 早于本判据引入，须重验）")
        return bad
    for rel, h in now_code.items():
        if rel not in old_code:
            continue                       # ⭐ 加宽指纹不判 STALE（见 coverage_gaps）
        if old_code[rel] != h:
            label = {ENV_READS_KEY: "判据读取的环境变量名",
                     DYN_PATHS_KEY: "判据里的动态路径读取模板"}.get(rel, f"判据实现 {rel}")
            bad.append(f"{label}（验证后被改动）")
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


#: 台账条目**必须具备**的结构字段。少任何一个，这条结论就**不许当作有效结论**。
ENTRY_REQUIRED = ("status", "stage", "ep", "ts", "products", "inputs")


def entry_defects(entry: dict) -> list[str]:
    """条目**结构完整性 / 可信度**缺陷 —— **体检面与放行闸唯一共用的一处定义**。

    ⭐ 2026-10-01 第六轮复检（DeepSeek#5，"中"）：体检报了红**却仍能放行** ——
      因为没有一条**可执行**的规则把两面绑在一起。
      ⇒ 本函数就是那条规则。两边**不许各写一份**：

        · `ready()`（放行闸）：有条目缺陷 ⇒ 判 `CORRUPT` ⇒ **不放行**；
        · `capability.py doctor`（体检面）：同一函数 ⇒ 报 problem ⇒ **rc≠0**。

      ⚠ 为什么非得共用：第一版两面**各有一份**"缺字段"清单，而放行闸那份
        只查 `self_digest`，`ts`/`products` 缺失它**照样 PASS** ——
        体检红、闸门绿，正是复检指出的那条缝。两份清单的漂移是**必然**的
        （改一处忘另一处），所以这里改成"一处定义、两面引用"，
        并由回归测试**静态断言** doctor 里不再有那份副本。
    """
    d = [f"缺 {f}" for f in ENTRY_REQUIRED if f not in entry]
    if entry.get("status") != "CORRUPT":
        if "gate_code" not in entry:
            d.append("缺 gate_code（未经判据实现指纹校验）")
        if "self_digest" not in entry:
            d.append("缺 self_digest")
        elif entry["self_digest"] != _self_digest(entry):
            d.append("self_digest 不符（条目被事后改动）")
    return d


def _self_digest(entry: dict) -> str:
    """条目**自身**的内容摘要（算的时候排除 `self_digest` 键本身）。

    ⭐ 2026-10-01 第五轮复检（DeepSeek / GLM 各自建议）：写方把内容摘要随条目落盘，
      体检端**独立重算**并比对 —— 这与"写后读回"互补：
        · 写后读回：防"我写的和别人并发覆盖"（**当时**）；
        · 自摘要：防"文件**事后**被改动/截断/手工编辑"（**之后**）。
      两者都不能替代对方，所以都要有。
    ⚠ 摘要不是防篡改（没有密钥），它是**完整性**判据：不一致 ⇒ 条文不可信 ⇒ 须重验。
    """
    import hashlib
    import json as _json
    body = {k: v for k, v in entry.items() if k != "self_digest"}
    blob = _json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.md5(blob.encode("utf-8")).hexdigest()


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
             #   ⚠ 第六轮起**不再有** `gate_code_schema`（人工语义版本已移除，见文件上方注释）：
             #     语义变更要么落在"已覆盖文件的字节"（→ 硬 STALE），
             #     要么表现为"新纳入覆盖"（→ 放行闸判 GAPPED）。两条合起来完备。
             "gate_code": gate_code_fingerprint()}
    entry["self_digest"] = _self_digest(entry)   # 条目自摘要（体检端独立重算比对）
    save_entry(ep, st["id"], entry)          # 一阶段一文件，原子替换
    return entry


# ---------------------------------------------------------------- 总闸
def ready(ep: int, stages: list[dict] | None = None, use_md5: bool = False) -> tuple[bool, list[dict]]:
    """**总闸**：现在这一集能不能进"待用户确认"？

    逐阶段检查（**只读台账，不跑门禁**，秒级）：产物在不在 / 有没有验过 / 结论是不是 PASS / 结论新不新鲜。

    返回 (是否可放行, 逐阶段明细)。**任何一项不 PASS / STALE / GAPPED / CORRUPT / NEVER 都不放行** ——
    这正是用户那句"到了我这验证必须是没有真 bug 才可以"的落地形态。

    ⚠⚠ 第六轮复检（GLM / DeepSeek）修正了一处**自相矛盾**：
      上一轮把"判据覆盖缺口"做成**信息级**提示（仍算 PASS），于是存在缺口的阶段
      **照样过放行闸** —— 这就是"**已知缺口下的绿灯**"，与本函数存在的全部意义相悖。
      ⇒ 现在：缺口**未闭合** ⇒ 判 `GAPPED`（**不放行**）。出口两条，都要留痕：
        · `--rebuild` 差分重验（跑一遍即把新文件记进台账，缺口自然闭合）；
        · `--ack-gaps` 显式确认（**绑定当次缺口集合的指纹**，缺口一变即失效）。
    ⚠ 同样地，条目**缺** `self_digest` 现在也判 CORRUPT（旧版只在"存在但不符"时拦，
      等于"缺字段 = 通过" —— 又一处 fail-open）。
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
        elif (dfects := entry_defects(entry)):
            # ⭐ 第六轮复检（DeepSeek#5）：这里原来**只**查 self_digest 的两态，
            #   `ts`/`products`/`gate_code` 缺失它照样 PASS ⇒ **体检红、闸门绿**。
            #   现在改叫 `entry_defects()` —— 与体检面**同一个函数**（一处定义、两面引用）。
            row["status"] = "CORRUPT"
            row["why"] = ("台账条目**结构不完整/不可信**：" + "；".join(dfects)
                          + " ⇒ 该条结论不许当作有效结论、须重跑该阶段验证"
                            "（修法：`flow.py --rebuild`，**不动判据**）")
        else:
            # 最后阶段放行前**复核内容哈希**（其余阶段用 mtime+size，够用且快）。
            bad = _stale(entry, fingerprint(prods), fingerprint(inps),
                         use_md5=use_md5 or st["id"] == STAGES[-1]["id"])
            if bad:
                row["status"] = "STALE"
                row["why"] = "；".join(bad[:4])
            else:
                gaps = coverage_gaps(entry)
                ack = entry.get("gaps_acked") or {}
                if gaps and ack.get("gap_digest") != _gap_digest(gaps):
                    # ⭐ **未闭合的覆盖缺口 = 不放行**（第六轮复检：这是"已知缺口下的绿灯"）。
                    row["status"] = "GAPPED"
                    row["coverage_gaps"] = gaps
                    row["why"] = (f"判据覆盖缺口 {len(gaps)} 项**未闭合**（当时少看了这些）"
                                  f"⇒ 不放行。修法二选一且都要留痕："
                                  f"`flow.py --rebuild`（差分重验，跑完即闭合）"
                                  f"或 `flow.py --ack-gaps --ep {ep} --stage {st['id']} "
                                  f"--reason <理由>`（绑定本次缺口集合，缺口一变即失效）")
                else:
                    row["status"] = STATUS_PASS
                    row["why"] = f"验证于 {entry.get('ts')}"
                    if gaps:                      # 已显式确认过
                        row["coverage_gaps"] = gaps
                        row["why"] += (f"（覆盖缺口 {len(gaps)} 项**已显式确认**："
                                       f"{ack.get('by') or '未署名'}，{ack.get('ts')}）")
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


def intent_grace_hours() -> float:
    """意图的宽限期（小时）—— 可用 `PRODLINE_INTENT_GRACE_HOURS` 覆盖。

    ⚠ 2026-10-01 **V4 复检（DeepSeek / GLM）**指出固定的 3 小时两头都会错：
      阶段真跑 4 小时时**假红**（还没结束就被报"中途死了"）；
      而进程被杀时又是**晚发现**。⇒ 至少让它**可配**，
      并把"宽限期内、还没结果"的意图**显式列出来**（见 `pending_intents`），
      这样"跑很久"能被人看见，而不是靠把阈值调大来掩盖。
    """
    import os
    try:
        v = float(os.environ.get("PRODLINE_INTENT_GRACE_HOURS", "") or 3.0)
    except ValueError:
        return 3.0
    return v if v > 0 else 3.0


def read_events() -> tuple[list[dict], dict]:
    """读事件日志 + **诊断**（`state` = `ABSENT` / `OK` / `UNREADABLE`，含坏行计数）。

    ⚠ 调用方拿它下结论时**必须看 `state`**：`ABSENT` 不能读成"没有坏消息"。
    """
    _proj_mod()
    from services import eventfile
    return eventfile.read_report(event_log_path())


def _pair_events(rows: list[dict]) -> tuple[dict, dict]:
    """把事件按 `run_id` 配对 → `(意图表, 结果表)`，值都是**列表**（不丢弃重复）。"""
    intents: dict[str, list[dict]] = {}
    results: dict[str, list[dict]] = {}
    for r in rows:
        rid = str(r.get("run_id") or "")
        if not rid:
            continue
        if r.get("event") == EV_INTENT:
            intents.setdefault(rid, []).append(r)
        elif r.get("event") in (EV_RESULT, EV_MISSING):
            results.setdefault(rid, []).append(r)
    return intents, results


def event_anomalies(grace_hours: float | None = None) -> list[dict]:
    """证据链的**异常清单**（四类）—— 体检据此判硬失败/警告。

    | kind | 含义 | 严重度 |
    |---|---|---|
    | `unfinished` | 有意图、无结果、且超过宽限期 | **硬失败**（产出方或验证中途死了） |
    | `orphan_result` | 有结果、**却找不到对应意图** | **硬失败**（意图写失败/日志被截断 ⇒ 配对链断了） |
    | `duplicate_result` | 同一 `run_id` 挂了**多个**结果 | **硬失败**（配对不再一对一 ⇒ 结论不可信） |
    | `duplicate_intent` | 同一 `run_id` 出现**多次意图** | **硬失败**（同上） |

    ⭐ 2026-10-01 **V4 复检（DeepSeek / GLM）**：
      · 旧版只判"有意图无结果"，**没定义"有结果无意图"** ——
        而意图写失败（或日志被截断）时，那半条链会**静默消失**，
        与 V3-① 要堵的 fail-open 同型；
      · 编号若碰撞，"配对成功"仍是**假绿** ⇒ 必须做**一对一**校验。

    ⭐ **第五轮复检（DeepSeek）把两条 `duplicate_*` 从"警告"改判为硬失败**，理由成立：
      "**报出但不阻断 = 把 fail-open 从静默降级成「有噪音的放行」**"。
      编号碰撞时**配对结论本身不可信**，而这一对判据存在的全部意义就是"配对可信" ——
      放过它，等于给 V4-2（防碰撞）开了个后门。⇒ 四类**同为硬失败**。
      （`severity` 字段保留并显式写出，是为了让"哪类多严重"是**可读的契约**，
        而不是散在调用方的 if 里；改策略时只改这一处。）
    """
    g = intent_grace_hours() if grace_hours is None else grace_hours
    rows, _diag = read_events()
    intents, results = _pair_events(rows)
    out: list[dict] = []
    for rid, rs in results.items():
        if rid not in intents:
            first = rs[0]
            out.append({"kind": "orphan_result", "severity": "hard", "run_id": rid,
                        "stage": first.get("stage"), "ep": first.get("ep"),
                        "why": "有结果、但没有对应意图（意图写失败或日志被截断 ⇒ 配对链断了）"})
        if len(rs) > 1:
            out.append({"kind": "duplicate_result", "severity": "hard", "run_id": rid,
                        "count": len(rs),
                        "why": f"同一编号挂了 {len(rs)} 个结果（配对不再一对一 ⇒ 结论不可信）"})
    for rid, ins in intents.items():
        if len(ins) > 1:
            out.append({"kind": "duplicate_intent", "severity": "hard", "run_id": rid,
                        "count": len(ins),
                        "why": f"同一编号出现 {len(ins)} 次意图（配对不再一对一 ⇒ 结论不可信）"})
        if rid in results:
            continue
        age = _age_hours(ins[0].get("ts"))
        if age is not None and age < g:
            continue                      # 可能正在跑，不算异常（下面 pending 会列出来）
        out.append({**ins[0], "kind": "unfinished", "severity": "hard",
                    "age_hours": None if age is None else round(age, 2),
                    "why": "有意图、无结果、且超过宽限期 ⇒ 产出方或验证中途死了"})
    return out


def hard_anomalies(grace_hours: float | None = None) -> list[dict]:
    """`event_anomalies` 里**硬失败**那些（体检 rc 据此判）。"""
    return [a for a in event_anomalies(grace_hours) if a.get("severity") == "hard"]


def longest_pending_hours(grace_hours: float | None = None) -> float | None:
    """宽限期内未完成意图的**最长已等待时长**（小时）；没有则 `None`。

    ⭐ 第五轮复检（DeepSeek / GLM）：只"列出" pending 意图不够 ——
      报不出"**到底卡了多久**"就等于没有可观测的卡住度量。
      体检据此在超过宽限期一半时发**警告**（还没到硬失败，但已经不正常）。
      ⚠ 阈值取 `g/2` 而非固定值：宽限期本身可配，硬编码一半的绝对值会与之脱节。
    """
    pend = pending_intents(grace_hours)
    ages = [p.get("age_hours") for p in pend if p.get("age_hours") is not None]
    return max(ages) if ages else None


def pending_intents(grace_hours: float | None = None) -> list[dict]:
    """**宽限期内、尚未有结果**的意图（信息级，不判失败）。

    ⭐ 存在的理由见 `intent_grace_hours`：把"跑很久"变成**可见**，
      而不是靠调大阈值来掩盖。
    """
    g = intent_grace_hours() if grace_hours is None else grace_hours
    rows, _diag = read_events()
    intents, results = _pair_events(rows)
    out = []
    for rid, ins in intents.items():
        if rid in results:
            continue
        age = _age_hours(ins[0].get("ts"))
        if age is not None and age < g:
            out.append({**ins[0], "age_hours": round(age, 2)})
    return out


def unfinished_intents(grace_hours: float | None = None) -> list[dict]:
    """**有意图、却既无结果、也无"未执行"记录、且超过宽限期**的验证 —— 即"中途死了"。

    ⭐ 2026-10-01 V3 复检（DeepSeek / GLM 共同方向）：旧版只有"跳过时补一条记录"，
      而这条记录**本身也在产出方的控制流里** —— 产出方在收尾前被杀，就什么都留不下，
      而"什么都没有"与"一切正常"**不可区分**。
      ⇒ 改成"意图先落、结果后补"：从此"有开始无结果"是一个**可判定的异常**。

    ⚠ 必须留**宽限期**：验证本身可能跑几十分钟（门禁超时 3600s），
      此刻正在执行的意图当然还没有结果 —— 那不是异常，报出去就是**假红灯**。

    （保留它是为了向后兼容；新代码请用 `event_anomalies` /
      `pending_intents`，它们还覆盖"孤儿结果"与"编号碰撞"。）
    """
    return [a for a in event_anomalies(grace_hours) if a.get("kind") == "unfinished"]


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
    ap.add_argument("--rebuild", action="store_true",
                    help="批量重验所有未达放行条件的阶段（升级后旧台账被判 STALE 时用）")
    ap.add_argument("--ack-gaps", action="store_true",
                    help="显式确认某阶段的**判据覆盖缺口**（须配 --stage 与 --reason；"
                         "确认绑定当次缺口集合，缺口一变即失效）")
    ap.add_argument("--reason", default=None, help="配合 --ack-gaps：凭什么接受这批缺口")
    ap.add_argument("--by", default=None, help="配合 --ack-gaps：确认人（留痕用）")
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

    if a.rebuild:
        # ⭐ 2026-10-01 V4 复检（DeepSeek / GLM，答"披露 6"）共同建议：
        #   新增"判据实现指纹"后，**旧台账全部被判 STALE、放行全变红** ——
        #   这是正确的 fail-closed，但"全红"会诱发"为了快点过而放宽判据"。
        #   ⇒ 给一条**显式、可留痕**的批量重验通道：不改判据，只把该重跑的跑一遍，
        #     且**按风险排序**（真失败在前，单纯过期在后），让人先看到要紧的。
        def _run() -> tuple[bool, list[dict]]:
            return ready(a.ep, use_md5=a.md5)

        ok, rows = _run()
        # ⭐ 第五轮复检：**覆盖缺口**也要进重验队列（差分重验）——
        #   它们现在是 PASS（不判 STALE），但"当时少看了几个文件"必须被**实际复核一次**，
        #   否则"加宽指纹"就只是把缺口从"红色可闻"改成了"绿色静默"。
        order = {"FAIL": 0, "ERROR": 1, "CORRUPT": 2, "UNVERIFIED": 3,
                 "STALE": 4, "GAPPED": 5, "NEVER": 6, "MISSING": 9}
        todo = sorted((r for r in rows
                       if r["status"] != STATUS_PASS or r.get("coverage_gaps")),
                      key=lambda r: order.get(r.get("coverage_gaps") and "GAPPED" or r["status"], 6))
        if not todo:
            print(f"✓ 第 {a.ep} 集全部阶段已新鲜 PASS，无需重验。")
            return 0
        print("═" * 78)
        print(f"批量重验 ｜ 第 {a.ep} 集 ｜ 待处理 {len(todo)} 个阶段"
              f"（按风险排序；MISSING=还没产物，跳过）")
        print("═" * 78)
        for r in todo:
            if r["status"] == "MISSING":
                print(f"  · [阶段 {r['id']}] {r['status']} —— {r['why']}（跳过）")
                continue
            tag = "差分重验（判据覆盖缺口）" if r.get("coverage_gaps") else "重验"
            print(f"  ─ {tag} [阶段 {r['id']}]（{r['name']}）　原状态 {r['status']}：{r['why'][:80]}")
            res = verify_stage(STAGE_BY_ID[r["id"]], a.ep, use_md5=a.md5)
            print(f"     → {res['status']}　{(res.get('note') or '')[:160]}")
        ok, rows = _run()
        bad = [r for r in rows if r["status"] != STATUS_PASS]
        print("─" * 78)
        if ok:
            print("  ✓ **READY_FOR_REVIEW** —— 重验后全部阶段新鲜 PASS。")
            return 0
        print(f"  ⛔ **仍未放行** —— {len(bad)} 个阶段没通过"
              f"（{'、'.join(r['id'] + ':' + r['status'] for r in bad)}）。")
        print("     这些是**真问题**，不是「待确认」—— 要修，不要靠重复跑。")
        return 3

    if a.ready:
        stages = [STAGE_BY_ID[a.stage]] if a.stage in STAGE_BY_ID else None
        ok, rows = ready(a.ep, stages, use_md5=a.md5)
        if a.json:
            print(json.dumps({"ep": a.ep, "ready": ok, "stages": rows}, ensure_ascii=False, indent=2))
            return 0 if ok else 3
        print("═" * 78)
        print(f"放行总闸 ｜ 第 {a.ep} 集 ｜ 判据：**全阶段新鲜 PASS**"
              f"（FAIL/UNVERIFIED/STALE/GAPPED/CORRUPT/MISSING 任一 → 不放行）")
        print("═" * 78)
        icon = {"PASS": "✓", "FAIL": "✗", "UNVERIFIED": "⚠", "ERROR": "!", "STALE": "↻",
                "NEVER": "∅", "MISSING": "·", "GAPPED": "◐", "CORRUPT": "☠"}
        for r in rows:
            print(f"  {icon.get(r['status'], '?')} [阶段 {r['id']}] {r['name']}")
            print(f"        {r['status']:<11} {r['why']}")
            gaps = r.get("coverage_gaps") or []
            if len(gaps) > 4:
                print(f"        └ 覆盖缺口示例：{'；'.join(gaps[:4])} …（共 {len(gaps)} 项）")
        print("─" * 78)
        if ok:
            print("  ✓ **READY_FOR_REVIEW** —— 全部阶段新鲜 PASS，可以交给人确认。")
            return 0
        bad = [r for r in rows if r["status"] != STATUS_PASS]
        print(f"  ⛔ **NOT_READY** —— {len(bad)} 个阶段未达放行条件"
              f"（{'、'.join(r['id'] + ':' + r['status'] for r in bad)}）。")
        if any(r["status"] == "GAPPED" for r in bad):
            print("     ◐ 其中含 **判据覆盖缺口未闭合**（GAPPED）：这不是'结论错了'，"
                  "而是'当时少看了几个文件'。\n"
                  "        修法二选一，**都会留痕**："
                  f"`--rebuild`（差分重验）或 "
                  f"`--ack-gaps --ep {a.ep} --stage <编号> --reason <理由>`（显式确认）。")
        print("     其余是**必须修掉**的项，不是「待确认」项 —— 先修，再交人。")
        return 3

    if a.ack_gaps:
        st = STAGE_BY_ID.get(a.stage or "")
        if st is None:
            print(f"未知阶段 {a.stage!r}；可选：{'、'.join(STAGE_BY_ID)}", file=sys.stderr)
            return 1
        if not a.reason:
            print("必须给 --reason（留痕：凭什么接受这批缺口）", file=sys.stderr)
            return 1
        try:
            res = ack_coverage_gaps(a.ep, st["id"], a.reason, by=a.by or "")
        except KeyError as exc:
            print(f"✗ {exc}", file=sys.stderr)
            return 1
        if not res.get("ok"):
            print(f"· {res.get('note')}")
            return 0
        print(f"✓ 已确认 [阶段 {st['id']}] 的 {len(res['gaps'])} 项覆盖缺口"
              f"（绑定缺口指纹；缺口集合一变则本次确认自动失效）")
        return 0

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

