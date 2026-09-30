# -*- coding: utf-8 -*-
# regression: selftest
"""推送前预检（preflight）—— **全 CPU / 零 GPU / 零网络 / 秒级**。

由备份脚本在**推送之前**调用；非 0 退出码即拒推。
它也是"内容泄漏检测"第一次真正被放到**出站路径**上（此前那套检测只是仓库自检，
不在推送路径上 —— 第六轮复检两家把它当成出站检测，属事实误读，但其关切成立）。

五项检查（都是"能不能判定 + 判定了是什么"两段式，**不把判不定读成通过**）：

  P1 **语法**：仓库内所有 `*.py` 必须能 `ast.parse` —— 推上去的代码至少要是代码。
  P2 **断链**：`tools/check_refs.py` —— 插件树里的交叉引用不许断。
  P3 **内容解耦守卫**：装配器 / 配音两个 `_test_*_decoupled.py`（结构判定 + 内联内容）。
  P4 **内容泄漏扫描**（**本轮新增，且类目扩了两档**）：
     · A 类 直接标识：剧名 / 角色名 / 数据包里**真实出现过**的资产名与内容串
       （台词、镜次描述、集标题、项目内路径、带集标签的数据包名）
     · C 类 间接标识：拼音 / 英文代称 / 旧目录名沿革 —— 词表在**项目侧**
       `<项目>/产线/_project_data/_leak_terms.json`
       （词表放项目侧的理由：这些词本身就是项目标识，放进能力仓库等于让扫描器
         自己先把项目特征写进仓库 —— 那正是它要防的事。）
     ⇒ 词表缺失时：**项目在** → 判不定 ⇒ 拒推（rc=3，异常态）；
        **项目不在**（只有能力仓库的机器）→ 整类跳过（rc 不受影响），并显式声明跳过。
     · **为什么没有"镜号形状"这一类**：形状（`<集>-<镜>_红果规格.mp4`）是**命名约定**，
       不是内容，仓库里必须能讨论它；把它当泄漏判据会让所有测试样例**永久假红**。
       真正的内容是**具体是哪个镜号**，那由 A 类（数据包里真实出现的素材名）覆盖。
     · **声明例外**：`tools/leak_allowlist.json` —— 每条 = 路径 + **串摘要** + 理由
       （⚠ 存摘要**不存字面量**：写下 needle 就等于让这份清单自己变成泄漏源）。
       例外是**逐串逐文件**绑定的：给某个文件开一个串，不等于给别的文件或别的串开。
       每一次运行都会把例外**全量打印**（藏起来的例外等于没有例外）。
  P5 **远端可见性**（本轮新增）：**只把"确定是公开"当危险**。
     由来（第七轮复检 · 混元#1 / GLM#5 / DeepSeek#6）：三家都指出"数据外送"
     在仓库历史含本机路径与旧目录名的前提下**持续有效**，而"如实披露"不等于缓解。
     审查后的结论：① 阻断含路径的文件 ⇒ 每晚零备份（不可接受，且那些文件正是备份对象）；
     ② 脱敏后再推 ⇒ 推的不再是真身，异地恢复价值受损，且"脱敏"本身又是个要人维护的判据；
     ③ 真正能做且**可判定**的一条是：**远端必须是私有库**（公开库 + 含本机路径的历史
        = 真的对外泄漏；私有库 = 异地备份）。⇒ 因此实现为：
        **能探到且是公开 ⇒ 硬失败**；探不到 ⇒ **披露不阻断**
        （本机实测：匿名 HEAD `https://github.com/<owner>/<repo>` 可达，
         返回 404 = 匿名不可读；公开库返回 200。故这一项在本机**真的会生效**，
         不是摆设 —— 这一点是跑出来的，不是推断的。）

退出码：`0` 通过（可能带披露/UNVERIFIED 提示） ｜ `1` 有硬失败 ｜ `3` 关键前置无法判定
"""
import argparse
import ast
import json
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def capability_root() -> Path:
    for p in HERE.parents:
        if (p / "proj.py").exists() and (p / "cordis.toml").exists():
            return p
    raise SystemExit("✗ 找不到能力仓库根（需同时有 proj.py 与 cordis.toml）")


ROOT = capability_root()
ALLOWLIST = HERE / "leak_allowlist.json"

# ⭐ **判据标记**：把"我这次真的把检查跑完了"变成一个**机读、且难以伪造**的输出。
#   由来（第七轮复检 · DeepSeek#2）：上面那句"判据缺失即拒推"只是**声明** ——
#   第三方无法核对"出站路径上的预检真的在跑"，而不是被替换成了一个 `sys.exit(0)` 的桩。
#   ⇒ 结论行必须带标记；调用方（备份脚本）**要求标记存在**，缺标记即拒推。
#   这把"预检被桩掉/被改写"从"看不出来"变成"当场失败"。
VERDICT_MARK = "PREFLIGHT-VERDICT"

# 例外条目的**唯一合法键集**：多一个键就可能藏明文 needle（会被自检 ⑦ 拒绝）。
_ALLOW_KEYS = {"path", "needle_md5", "why"}

# 参与文本扫描的后缀。刻意给白名单而不是"除二进制都扫"：
# 前者漏一个后缀是**看得见**的（改清单），后者把二进制当文本会让判据变成随机行为。
TEXT_EXT = {".py", ".md", ".toml", ".json", ".txt", ".cmd", ".bat", ".sh", ".cfg",
            ".ini", ".yml", ".yaml", ".mjs", ".js", ".css", ".html", ".ps1"}

_SHOT_ASSET = re.compile(r"\b\d+-\d+[A-Za-z]?(?:[-_][A-Za-z0-9]+)*\.(?:mp4|png|wav|jpg|jpeg)\b")
_CJK = re.compile(r"[\u4e00-\u9fff]")
_MEDIA_EXT = re.compile(r"\.(?:mp4|mov|mkv|webm|avi|wav|mp3|m4a|flac|aac|jpg|jpeg|png|webp|psd|bmp|ass)$", re.I)
_NAME_EXT = re.compile(r"\.(?:md|json|txt|csv|toml|ya?ml)$", re.I)
_CONVENTION_LEAF = re.compile(r"^\d{2}-")     # 索引式命名约定（`01-正面特写.png`）


def _leaf(s: str) -> str:
    return re.split(r"[\\/]", s)[-1]


def _cjk_n(s: str) -> int:
    return len(_CJK.findall(s))


# ---------------------------------------------------------------- 结果收集
class Report:
    def __init__(self) -> None:
        self.problems: list[str] = []
        self.notes: list[str] = []
        self.unverified: list[str] = []
        # ⭐ **第三档**：判不定、但**不该因此拒推**的项。
        #   为什么必须与 `unverified` 分开："判不定 ⇒ 拒推"这条铁律是为
        #   「内容有没有泄漏」那类**本机本不该判不定**的项设的；
        #   而有些项的"判不定"是**常态**（本机 github.com 在 443 上不可达），
        #   把它并进 unverified 会让每晚备份在这台机器上**永久停摆** ——
        #   那正是本项目反复警惕的"用安全换来每天都失败"，净负收益。
        #   ⇒ 单开一档：照样**每次打印**（披露），但不改 rc。
        self.deferred: list[str] = []

    def fail(self, msg: str) -> None:
        self.problems.append(msg)

    def note(self, msg: str) -> None:
        self.notes.append(msg)

    def unv(self, msg: str) -> None:
        self.unverified.append(msg)

    def unv_defer(self, msg: str) -> None:
        self.deferred.append(msg)


def _run_script(rel: str, rep: Report, label: str) -> None:
    """跑一个仓库内脚本并把它当判据 —— **空跑不等于通过**。

    ⚠ `out=$(cmd 2>&1); rc=$?` 是唯一正确的取码方式：若用管道（`| head`）拿 `$?`，
      量到的是**管道最后一环**的退出码（恒 0）。本项目在备份判据上真踩过这个坑，
      所以这里在**进程内**取 returncode，连 shell 都不经过。
    """
    p = ROOT / rel
    if not p.exists():
        rep.fail(f"{label}：找不到 {rel}（判据缺失 ⇒ 拒推）")
        return
    r = subprocess.run((sys.executable, str(p)), cwd=str(ROOT),
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        tail = "\n".join((r.stdout or "").strip().splitlines()[-12:])
        rep.fail(f"{label}：rc={r.returncode}\n{tail}")
    else:
        rep.note(f"{label}：通过（{rel}）")


# ---------------------------------------------------------------- P4 扫描
def _tier(s: str) -> str:
    """把一个指纹串归到哪一档 —— **档位决定处置方式，不是决定"报不报"**。

    ⚠ 为什么要分档：一个"全阻断"的宽判据会把**已登记的技术债**也当成泄漏。
      本仓库里 `SCOPE.md` 早就记着"12/14 插件仍有写死的项目路径"（126 处），
      那是**已知且已入账**的债，不是"新发现的内容泄漏"。把它当泄漏阻断，
      后果是**每晚备份永久停摆** —— 用安全换来了每天都没有异地副本，净负收益。
      ⇒ 分档：

      · **A1 内容本体**（阻断）：剧名 / 角色名 / 台词 / 集标题 / 镜次描述
        —— 判据 = 含中文且**不含路径、不带扩展名**。这类东西出现在能力仓库里
        **没有任何正当理由**。
      · **A2 内容资产名**（阻断）：**媒体**文件名（`.mp4/.png/.wav/…`）
        —— 它是"具体哪个镜头/哪张参考图"，属内容；测试样例用**真实**素材名
        同样没有正当理由（换个假镜号一样能测）。
      · **A3 路径耦合**（**披露 + 计数，不阻断**）：项目侧的非媒体文件名
        （`.md`/`.json`）与目录路径 —— 属 `SCOPE.md` 已登记的**路径耦合技术债**，
        代码必须写死才能跑，且替换它属 `decouple_paths.py` 的工作范围。
        每次预检都会把它们**全量打印并计数**（藏起来 = 等于没有）。
    """
    if "/" in s or "\\" in s:
        return "A2" if _MEDIA_EXT.search(_leaf(s)) else "A3"
    if _MEDIA_EXT.search(s):
        return "A2"
    if _NAME_EXT.search(s):
        return "A3"
    return "A1" if _CJK.search(s) else "A3"


def _tracked_files() -> list[Path] | None:
    """`将要被推上去的那批文件`。取不到返回 None（**不猜**）。

    ⚠ 枚举口径（2026-10-01 实测修，**这是一个真 fail-open**）：
      旧实现用 `git ls-files`（= **索引**），于是**尚未 `git add` 的新文件对她隐形**。
      而推送脚本的次序是 `预检 → git add -A → 守卫 → 提交 → 推送`（`main()` 中
      预检在暂存之前），所以**一个刚写出来、还没 `add` 的新文件里的内容泄漏
      会顺利通过预检、然后被 add 并推上去**。
      实证：本轮新建的 `preflight.py` 在提交前一直"0 处命中"，一旦提交（进入索引）
      立刻暴露出它自己注释里的 3 处真实内容串 —— 那些串本来会被推上远端。
      ⇒ 改为 `--cached --others --exclude-standard`：已跟踪 ∪ 已暂存 ∪ 未跟踪但未被忽略。
        （与 `tools/_test_decouple_paths.py` 同一口径；那边早写过这条教训。）

    ⚠ 同时**不用**"目录里有什么"：`host.toml` / `project.txt` / `.workbuddy/`
      这类本机配置本来就带项目路径，但它们被 `.gitignore` 挡住、不会进仓库。
      `--exclude-standard` 负责这一点；拿整个工作树来判会产出假红，
      然后所有人学会无视这个判据。
    """
    r = subprocess.run(("git", "ls-files", "-z", "--cached", "--others",
                        "--exclude-standard"),
                       cwd=str(ROOT), capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if r.returncode != 0:
        return None
    return [ROOT / f for f in (r.stdout or "").split("\0") if f]


def _project_terms() -> tuple[dict[str, set[str]], str]:
    """A 类指纹 —— **全部现推自项目侧数据**，本文件里一个内容串都没有。

    返回 `({档位: 词集}, 状态说明)`。档位见 `_tier()`；`状态说明` 为
    `ok` / `no-project` / `partial`。
    """
    try:
        sys.path.insert(0, str(ROOT))
        import proj as pj                                     # noqa: PLC0415
    except Exception as exc:                                  # noqa: BLE001
        return {}, f"no-project（{type(exc).__name__}: {exc}）"
    tiers: dict[str, set[str]] = {"A1": set(), "A2": set(), "A3": set()}

    def add(s: str) -> None:
        if s:
            tiers[_tier(s)].add(s)

    try:
        add(pj.PROJ.name)                                     # 剧名 —— 恒为 A1
        for kind in ("human", "beast"):
            for n in pj.cast_names(kind):
                add(n)                                        # 角色名 —— 恒为 A1
    except Exception:                                         # noqa: BLE001
        pass
    # 数据包里的**特异串**（台词 / 素材名 / 集标签 / 标题 / 项目内路径）。
    def _walk(o):
        if isinstance(o, str):
            yield o
        elif isinstance(o, dict):
            for k, v in o.items():
                if isinstance(k, str) and k.startswith("_"):
                    continue                                      # `_doc` 是说明文字
                yield from _walk(v)
        elif isinstance(o, list):
            for v in o:
                yield from _walk(v)

    #
    # ⚠ 这里**必须收得很紧**，否则判据会退化成"被无视的判据"——
    #   第一版用「含中文就算内容」的宽判据，实测报出 **495 处** 假红，
    #   而真正的来源只是数据包里的**通用词汇**：`参考图` / `参考音` / `试听` /
    #   `素材` / `_粗剪` —— 它们是 schema 说明和目录名片段，代码与文档里本来就有。
    #   假红的下场不是"更安全"，是**所有人学会跳过这个判据**（比不扫更糟）。
    #   ⇒ 只收两种**够特异**的串：
    #     ① 像**资产**：整串是路径、或末级带扩展名、或长得像镜号素材名；
    #     ② 像**台词/标题/镜次描述**：含中文且**长度 ≥ 6**（`参考图`=3 自然落选）。
    # ⚠ 三条**收窄**规则，每条都对应第一版实测出来的假红来源：
    #   ① **末级够特异才算路径**：`配音/voice_map.json`、`成片/E1`、`编剧/分集剧本`
    #      这类**通用目录 + 通用文件名**不是内容（它们本来就该出现在通用脚本里）。
    #   ② **裸文件名不再单凭扩展名入选**：`.json` 后缀会捞进 `voice_map.json` /
    #      `dialogue_manifest.json` 这些**约定名**，与项目无关。
    #   ③ **≥6 字中文才算台词/标题**：`参考图`(3) / `试听`(2) / `_粗剪`(3) / `槽位表.md`(3)
    #      这类 schema 词汇被排除。
    def _leaf_specific(s: str) -> bool:
        leaf = _leaf(s)
        # ⚠ **两位数字前缀 = 索引式命名约定**（`00-定妆照` / `01-正面特写` / `06-角部形态特写`…）——
        #    那是"参考图一套怎么编号"的**约定**，每个角色都有一份，不是某一部剧的内容。
        #    第一版把它当内容 ⇒ 连 `docs/methodology/` 里讲约定的示例 JSON 都被判泄漏。
        #    （真正的内容资产是**具体哪一条**，形如「集-镜+后缀_红果规格.mp4」，单位数前缀。）
        if _CONVENTION_LEAF.match(leaf):
            return False
        if _SHOT_ASSET.search(leaf):
            return True
        if re.search(r"\.(?:mp4|png|wav|jpg|jpeg|json|md|ass|txt|mp3)$", leaf, re.I):
            return _cjk_n(leaf) >= 4
        return _cjk_n(leaf) >= 6

    def _specific(s: str) -> bool:
        if "/" in s or "\\" in s:
            return _leaf_specific(s)
        if _SHOT_ASSET.search(s):
            return True
        return _cjk_n(s) >= 6

    try:
        for f in sorted(pj.PROJECT_DATA.glob("*.json")):
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            for s in _walk(data):
                if _specific(s):
                    add(s)
                    if "/" in s or "\\" in s:
                        add(_leaf(s))
            # 数据包**文件名**：只有带**集标签**前缀的才算（`E1_assemble.json` ⇒ 集标签 E1
            # 是内容；通用写法是 `<集>_assemble.json`）。`cast.json` / `pipeline.json`
            # 这类是**接口契约名**，通用脚本里本来就该出现，不算泄漏。
            if re.match(r"^[A-Za-z]+\d+_", f.name):
                add(f.name)
    except Exception:                                         # noqa: BLE001
        return tiers, "partial（数据包读取异常）"
    # 长度闸：中文 2 字已足够特异（**角色名就是两个字**这类情形），
    #         ASCII 短串则与通用词碰撞（本机实测过两个两字母串会满屏假红）。
    for k in tiers:
        tiers[k] = {s for s in tiers[k]
                    if (len(s) >= 2 if _CJK.search(s) else len(s) >= 3)}
    if not any(tiers.values()):
        return tiers, "no-project（指纹为空 ⇒ 判据会恒真）"
    return tiers, "ok"


def _load_terms(rep: Report) -> tuple[list[str], str]:
    """C 类间接标识词表（**项目侧**）。返回 `(词表, 状态)`。"""
    try:
        sys.path.insert(0, str(ROOT))
        import proj as pj                                     # noqa: PLC0415
        path = pj.PROJECT_DATA / "_leak_terms.json"
    except Exception as exc:                                  # noqa: BLE001
        return [], f"no-project（{type(exc).__name__}: {exc}）"
    if not path.exists():
        return [], "missing"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        terms = [t for t in (data.get("terms") or []) if isinstance(t, str) and len(t) >= 3]
    except (OSError, ValueError) as exc:
        rep.unv(f"C 类间接标识词表读不动（{exc}）")
        return [], "corrupt"
    return terms, "ok"


def _load_allowlist(rep: Report) -> list[dict]:
    """读例外清单。**只存摘要、不存字面量** —— 清单自己不能变成泄漏源。"""
    if not ALLOWLIST.exists():
        return []
    try:
        data = json.loads(ALLOWLIST.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        rep.fail(f"泄漏例外清单不可解析（{exc}）⇒ 例外无法判定，拒推")
        return []
    out = []
    for e in (data.get("entries") or []):
        ok = (isinstance(e, dict) and e.get("path") and e.get("why")
              and re.fullmatch(r"[0-9a-f]{32}", str(e.get("needle_md5") or "")))
        if not ok:
            rep.fail(f"泄漏例外条目不完整（需 path/needle_md5(32 位小写 hex)/why）：{e!r}")
            continue
        out.append(e)
    return out


def _digest(s: str) -> str:
    import hashlib
    return hashlib.md5(s.encode("utf-8")).hexdigest()


def _norm_tok(t: str) -> str:
    """比对摘要前**去掉包裹的引号**。

    ⚠ 词表里的条目可能带引号（`"旧目录名"`，用来只匹配**代码里当字面量用**的那种写法），
      而命中串会连着引号一起被切出来 ⇒ 不去引号的话，同一件事会因为"有没有引号"
      算出两个摘要，例外清单就得为每种写法各开一条（漏一条 = 假红）。
    """
    return t.strip("\"'")


def _line_hits(line: str, tiers: dict, terms_c: list) -> list[tuple[str, str]]:
    """一行里命中了哪些档位/哪些串。抽成函数是为了**能被自检直接调**。"""
    hits: list[tuple[str, str]] = []
    for tier in ("A1", "A2"):
        for t in sorted(tiers.get(tier) or ()):
            if t in line:
                hits.append((tier, t))
    for t in sorted(terms_c):
        if t in line:
            hits.append(("C", t))
    return hits


def _exempt(rel: str, tok: str, allow: list[dict]) -> bool:
    """该命中是否被声明例外覆盖。**逐串逐文件**绑定（见 leak_allowlist.json 的 `_rule`）。"""
    return any(e["path"] == rel and e["needle_md5"] == _digest(_norm_tok(tok))
               for e in allow)


def _a3_hits(line: str, tiers: dict) -> list[str]:
    return [t for t in sorted(tiers.get("A3") or ()) if t in line]


def _scan(rep: Report) -> tuple[int, int, list[str], list[str]]:
    """返回 `(硬命中数, 例外命中数, 硬命中明细, 披露项明细)`。"""
    files = _tracked_files()
    if files is None:
        rep.unv("`git ls-files` 取不到 ⇒ **无法枚举会被推上去的文件**（拒推）")
        return 0, 0, [], []

    tiers, st_a = _project_terms()
    terms_c, st_c = _load_terms(rep)
    allow = _load_allowlist(rep)

    if st_a.startswith("no-project"):
        rep.note(f"P4-A 直接标识：**跳过**（{st_a}）—— 本机没有项目上下文，"
                 f"只有能力仓库时这是正常状态，不是通过")
    else:
        rep.note(f"P4-A 直接标识：A1 内容本体 {len(tiers['A1'])} / "
                 f"A2 内容资产名 {len(tiers['A2'])} / A3 路径耦合 {len(tiers['A3'])}（{st_a}）")
    if st_c == "no-project":
        rep.note("P4-C 间接标识：**跳过**（本机没有项目上下文）")
    elif st_c != "ok":
        # 项目在、词表却没了/坏了 ⇒ **判不定**。按本项目铁律：判不定不报 FAIL，
        # 但"判不定"本身在这里是**异常态**（词表是项目侧资产），故走 UNVERIFIED 档，
        # 由调用方决定是否放行 —— 不静默读成"没有坏消息"。
        rep.unv(f"C 类间接标识词表状态 `{st_c}` ⇒ 拼音/英文代称**未被扫描**")
    else:
        rep.note(f"P4-C 间接标识：词表 {len(terms_c)} 条（项目侧）")

    allow_hits = 0
    hard: list[str] = []
    soft: list[str] = []
    for f in files:
        if f.suffix.lower() not in TEXT_EXT:
            continue
        try:
            text = f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        rel = f.relative_to(ROOT).as_posix()
        for i, line in enumerate(text.splitlines(), 1):
            hits = _line_hits(line, tiers, terms_c)
            for tier, tok in hits:
                if _exempt(rel, tok, allow):
                    allow_hits += 1
                    continue
                hard.append(f"{rel}:{i}: [{tier}] {tok}  ←  {line.strip()[:90]}")
            # A3 只在**未被硬命中**的行上披露，避免同一行刷两遍
            if not hits:
                for t in _a3_hits(line, tiers):
                    soft.append(f"{rel}:{i}: [A3] {t}")
    return len(hard), allow_hits, hard, soft


def _remote_slug() -> str:
    """从 git remote 取 `OWNER/REPO`（取不到返回空串）。"""
    try:
        r = subprocess.run(("git", "config", "--get", "remote.origin.url"),
                           cwd=str(ROOT), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=30)
    except (OSError, subprocess.SubprocessError):
        return ""
    m = re.search(r"[:/]([^/:\s]+/[^/\s]+?)(?:\.git)?$", (r.stdout or "").strip())
    return m.group(1) if m else ""


def classify_visibility(status: int | None) -> str:
    """HTTP 状态 → 可见性判定。**只把"确定是公开"当危险。**

    · `200` → 匿名可读 = **公开**（危险：本仓库历史里含本机路径与旧目录名）
    · `404` → 匿名看不到。私有库与"不存在"在匿名视角下**同形**，
      而我们另有 SSH 推送路径能证明它存在，故按私有处理 ——
      ⚠ 这是**推断**，报告里如实写明，不写成"已确认为私有"。
    · 其余（403 / 超时 / 域名不可达 / None）→ **判不定**。
    """
    if status == 200:
        return "PUBLIC"
    if status == 404:
        return "PRIVATE_OR_ABSENT"
    return "INDETERMINATE"


def probe_visibility(slug: str, timeout: int = 12) -> tuple[int | None, str]:
    """匿名探 `https://github.com/<slug>` → (HTTP 状态 或 None, 说明)。"""
    import urllib.error
    import urllib.request
    req = urllib.request.Request(f"https://github.com/{slug}", method="HEAD",
                                 headers={"User-Agent": "prodline-preflight"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return int(resp.status), ""
    except urllib.error.HTTPError as exc:
        return int(exc.code), f"HTTP {exc.code}"
    except Exception as exc:  # noqa: BLE001 —— 网络类异常统一按"探不到"处理
        return None, f"{type(exc).__name__}: {exc}"


def check_visibility(rep: Report, slug: str, probe=probe_visibility) -> str:
    """P5 分支逻辑（抽出来是为了**能被自检直接注入**三种结果）。→ 判定词。"""
    if not slug:
        rep.unv_defer("P5 远端可见性：取不到远端 `OWNER/REPO`（无 remote 或 git 不可用）"
                      "—— 披露不阻断")
        return "NO_SLUG"
    status, why = probe(slug)
    verdict = classify_visibility(status)
    if verdict == "PUBLIC":
        rep.fail(f"P5 远端可见性：`{slug}` **匿名可读（公开库）**！本仓库历史含本机路径与"
                 f"一个旧目录名 ⇒ 公开就是**真的对外泄漏**。⇒ 拒推"
                 f"（先把远端改为私有，或按 STOPLINE.md 清除历史）。")
    elif verdict == "PRIVATE_OR_ABSENT":
        rep.note(f"P5 远端可见性：`{slug}` 匿名不可读（404）⇒ **按私有处理**"
                 f"（异地备份，不是对外发布）。⚠ 404 是推断：私有与不存在匿名视角同形，"
                 f"存在性由 SSH 推送路径另行证明。")
    else:
        rep.unv_defer(f"P5 远端可见性：探测不可达（{why}）⇒ **披露不阻断**。"
                      f"把它当『判不定 ⇒ 拒推』会让这台机器每晚零备份 —— 净负收益。"
                      f"（注意：**不能**因为一次探测失败就推断「本机永远探不到」——"
                      f"本机实测过 `curl` 直连 github.com 失败、而经代理的 urllib 成功。）")
    return verdict


def cmd_selftest() -> int:
    """**给采集判据自己做体检** —— 每条规则都要能证明它会报、也会不报。

    ⭐ 为什么必须有（本项目反复踩的同一类坑）：
      · 「检查项本身没人检查」—— 一条恒真的判据与没有判据在输出上完全一样；
      · 「拿被改过的东西判自己」—— 自检若读运行期全局而不是源码字面量，会造出永真的假绿；
      · 「空数据下的假绿」—— 指纹为空时"0 处命中"毫无意义。
      ⇒ 这里逐条造**正例 + 反例**，且**断言数必须真的跑过**（进程内取返回值，不走管道）。
    """
    ok = bad = 0

    def ck(name: str, cond: bool, extra: str = "") -> None:
        nonlocal ok, bad
        if cond:
            ok += 1
            print(f"  ✓ {name}")
        else:
            bad += 1
            print(f"  ✗ {name}　{extra}")

    print("═══ preflight 判据自检 ═══")

    # ---- 1) 指纹必须非空（空集 ⇒ 「0 处命中」是假绿）----
    tiers, st = _project_terms()
    total = sum(len(v) for v in tiers.values())
    ck("A 类指纹非空（空集会让 P4 恒过）", total > 0, f"{st} / {total} 条")
    ck("A1（内容本体）非空", len(tiers.get("A1") or ()) > 0, str(len(tiers.get("A1") or ())))
    terms_c, st_c = _load_terms(Report())
    ck("C 类词表可读（读不到就会走 UNVERIFIED 拒推）", st_c == "ok", st_c)

    # ---- 2) 分档规则：三档各给一个正例 ----
    ck("分档 A1：纯中文长串（台词/标题）", _tier("某个纯中文的镜次描述示例") == "A1",
       _tier("某个纯中文的镜次描述示例"))
    # ⚠ 自检样例**必须用合成名**，不能拿真实资产名/角色名当例子：
    #   自检代码也在仓库里，也会被推上去 —— 用真名举例等于把内容带进仓库。
    #   （这条是本轮被 P4 自己抓出来的：先前的样例用了真实资产名与角色名。）
    ck("分档 A2：媒体文件名", _tier("9-9z_红果规格.mp4") == "A2", _tier("9-9z_红果规格.mp4"))
    ck("分档 A3：项目侧非媒体文件名（已登记技术债）",
       _tier("产线/示例.json") == "A3", _tier("产线/示例.json"))

    # ---- 3) 扫描器：**会报** 且 **不会全报** ----
    probe = sorted(tiers["A1"], key=len, reverse=True)[0]
    hits = _line_hits(f'X = "{probe}"\n', tiers, terms_c)
    ck("反向自检 ①：含真实内容串的行**会被报**（证明判据不是恒假）",
       any(t == probe for _, t in hits), str(hits))
    ck("反向自检 ②：普通技术行**不被报**（证明判据不是恒真/满屏噪音）",
       _line_hits("def normalize(path: Path) -> str:", tiers, terms_c) == [],
       str(_line_hits("def normalize(path: Path) -> str:", tiers, terms_c)))

    # ---- 4) 例外语义：**逐串逐文件** ----
    allow = _load_allowlist(Report())
    ck("例外清单条目结构完整（缺字段会拒推，但静默失效更糟）", len(allow) > 0, str(len(allow)))
    if allow:
        e = allow[0]
        ck("反向自检 ③：清单里的**那一对**（文件 + 串摘要）会被豁免",
           _exempt(e["path"], "任意串", [{"path": e["path"],
                                         "needle_md5": _digest("任意串"),
                                         "why": "x"}]))
        ck("反向自检 ④：**换个文件**同一串不再豁免（例外不跨文件扩散）",
           not _exempt("tools/other.py", "任意串", allow))
        ck("反向自检 ⑤：**换个串**同一文件不再豁免（例外不整文件放行）",
           not _exempt(e["path"], "另一个串", allow))
    # ---- 5) 清单不得自指：例外清单**自己不能成为泄漏源** ----
    # ⚠ 判据里**不得写任何项目字面量**。上一版把剧名硬写在这条断言里，等于"守卫自己携带特征"，
    #   被 `tools/_test_decouple_paths.py`（扫**全部**入库文件）正确抓到 —— 那是守卫按设计工作，
    #   不是误报。用户长期记忆里也有同一条：**测试/守卫文件里不得出现内容串**。
    #   ⇒ 改为两条**不引入任何字面量**的断言：① 拿运行期现推的指纹去比对清单原文
    #      （比只查一个剧名严格得多：覆盖全部 A1/A2 条目）；② 结构上就存不下明文 needle。
    n_checked = sum(len(tiers.get(t) or ()) for t in ("A1", "A2"))
    raw_allow = ALLOWLIST.read_text(encoding="utf-8") if ALLOWLIST.exists() else ""
    a_terms: set[str] = set()
    for _t in ("A1", "A2"):
        a_terms |= set(tiers.get(_t) or ())
    leaked = sorted(t for t in a_terms if t in raw_allow)
    ck(f"反向自检 ⑥：例外清单原文里**不含任何指纹串**（受检 {n_checked} 条；"
       f"清单不能自己成为泄漏源）",
       n_checked > 0 and not leaked, str(leaked[:5]))
    ck("反向自检 ⑦：例外条目**只认 path/needle_md5/why 三个键**"
       "（多一个键就可能藏明文 needle）",
       bool(allow) and all(set(e) == _ALLOW_KEYS for e in allow),
       str([sorted(e) for e in allow][:3]))

    # ---- 6) P5 远端可见性：三态各一条 + **反向自检**（"探不到"不得被读成"安全"）----
    ck("可见性判定：200 → PUBLIC（危险，必须能报出来）",
       classify_visibility(200) == "PUBLIC", classify_visibility(200))
    ck("可见性判定：404 → 按私有处理",
       classify_visibility(404) == "PRIVATE_OR_ABSENT", classify_visibility(404))
    for _st in (403, 500, 302, None):
        ck(f"可见性判定：{_st} → 判不定（不冒充结论）",
           classify_visibility(_st) == "INDETERMINATE", classify_visibility(_st))

    r_pub = Report()
    v_pub = check_visibility(r_pub, "own/repo", lambda s: (200, ""))
    ck("反向自检：**探到公开** → 走硬失败（拒推），不是只提示",
       v_pub == "PUBLIC" and len(r_pub.problems) == 1 and not r_pub.unverified,
       f"problems={len(r_pub.problems)}")
    r_pri = Report()
    check_visibility(r_pri, "own/repo", lambda s: (404, ""))
    ck("探到 404 → 记进 note（不影响 rc）",
       not r_pri.problems and len(r_pri.notes) == 1, f"notes={len(r_pri.notes)}")
    r_un = Report()
    check_visibility(r_un, "own/repo", lambda s: (None, "URLError"))
    ck("反向自检：探不到 → 进**披露档**，**不是** unverified"
       "（否则本机 github 不可达 ⇒ 每晚备份永久停摆）",
       not r_un.problems and not r_un.unverified and len(r_un.deferred) == 1,
       f"unverified={len(r_un.unverified)} deferred={len(r_un.deferred)}")
    ck("取不到远端 slug → 也是披露档，不是硬失败",
       (lambda r: (check_visibility(r, "") == "NO_SLUG"
                   and not r.problems and len(r.deferred) == 1))(Report()))

    # ---- 7) 枚举口径：**未跟踪的新文件必须被扫到** ----
    # 反向自检要真的造一个文件（不能只断言函数返回非空 —— 那是空洞断言）。
    probe = ROOT / "tools" / "_probe_untracked_enum.txt"
    try:
        probe.write_text("probe\n", encoding="utf-8")
        seen = {p.name for p in (_tracked_files() or [])}
        ck("反向自检：**未跟踪但未被忽略**的新文件会被枚举到"
           "（旧实现只取索引 ⇒ 新文件隐形 ⇒ 内容泄漏可从新文件出站）",
           probe.name in seen, f"枚举到 {len(seen)} 个文件")
    finally:
        probe.unlink(missing_ok=True)
    ck("反向自检：被 `.gitignore` 挡住的文件**不**进枚举（否则本机配置会产出假红）",
       not any(p.name in {"host.toml", "project.txt"} for p in (_tracked_files() or [])))

    print(f"\n通过 {ok} ／ 失败 {bad}")
    return 1 if bad else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="preflight.py", description="推送前预检")
    ap.add_argument("--quiet", action="store_true", help="只打结论与失败明细")
    ap.add_argument("--selftest", action="store_true",
                    help="给本工具的判据自己做体检（会报/不报/例外语义 是否真的成立）")
    args = ap.parse_args(argv)

    if args.selftest:
        return cmd_selftest()

    rep = Report()
    if not args.quiet:
        print(f"═══ 推送前预检 ═══　仓库 {ROOT}")

    # ---- P1 语法 ----
    py_files = [p for p in (ROOT.rglob("*.py"))
                if ".git" not in p.parts and "__pycache__" not in p.parts]
    bad_syntax: list[str] = []
    for p in py_files:
        try:
            ast.parse(p.read_text(encoding="utf-8"))
        except SyntaxError as exc:
            bad_syntax.append(f"{p.relative_to(ROOT).as_posix()}:{exc.lineno}: {exc.msg}")
        except OSError as exc:
            bad_syntax.append(f"{p.relative_to(ROOT).as_posix()}: 读不动（{exc}）")
    if bad_syntax:
        rep.fail(f"P1 语法：{len(bad_syntax)} 个文件**解析不了**\n" + "\n".join(bad_syntax[:10]))
    else:
        rep.note(f"P1 语法：{len(py_files)} 个 .py 全部可解析")

    # ---- P2 断链 ----
    _run_script("tools/check_refs.py", rep, "P2 交叉引用断链")

    # ---- P3 内容解耦守卫（依赖项目数据；取不到则跳过并声明）----
    _, st_a2 = _project_terms()
    if st_a2.startswith("no-project"):
        rep.note(f"P3 内容解耦守卫：**跳过**（{st_a2}）")
    else:
        for rel in ("plugins/assemble/_test_content_decoupled.py",
                    "plugins/audio-voice/_test_voice_decoupled.py"):
            _run_script(rel, rep, f"P3 内容解耦（{Path(rel).name}）")

    # ---- P4 内容泄漏扫描 ----
    n_hit, n_allow, hits, soft = _scan(rep)
    if n_hit:
        _cap = 60
        rep.fail(f"P4 内容泄漏：**{n_hit} 处**命中（会被推上远端）\n"
                 + "\n".join(hits[:_cap])
                 + (f"\n…另 {n_hit - _cap} 处（清单上限 {_cap}，先清掉这些再跑）"
                    if n_hit > _cap else ""))
    else:
        rep.note(f"P4 内容泄漏：A1/A2/C **0 处命中**（声明例外 {n_allow} 处，"
                 f"A3 路径耦合披露 {len(soft)} 处）")

    # A3（已登记的路径耦合技术债）**每次全量披露**，但不阻断 ——
    # 阻断它等于用"每晚零备份"去换一个已经入账的债，净负收益。
    if soft:
        print(f"  △ A3 路径耦合披露（不阻断，属 SCOPE.md 已登记技术债）：{len(soft)} 处")
        for s in soft[:12]:
            print(f"      {s}")
        if len(soft) > 12:
            print(f"      …另 {len(soft) - 12} 处")

    # 例外**每次全量打印** —— 藏起来的例外等于没有例外
    for e in _load_allowlist(Report()):
        print(f"  · 声明例外：{e['path']}　md5:{e['needle_md5'][:8]}　—　{e['why'][:96]}")

    # ---- P5 远端可见性（只把"确定是公开"当危险；见函数头注释的由来）----
    check_visibility(rep, _remote_slug())

    print("== 结论 ==")
    for n in rep.notes:
        print(f"  · {n}")
    for d in rep.deferred:
        print(f"  △ 披露（不阻断）：{d}")
    for u in rep.unverified:
        print(f"  △ UNVERIFIED：{u}")
    for p in rep.problems:
        print(f"  ✗ {p}")

    if rep.problems:
        print("\n✗ 预检未通过 ⇒ **拒推**")
        print(f"{VERDICT_MARK} fail")
        return 1
    if rep.unverified:
        # 判不定 ≠ 通过。此处**判不定即拒推**：理由是这一项在本机**本不该**判不定
        # （词表/仓库枚举都是仓库或项目侧应有的资产），出现了就是环境异常，
        # 而"内容有没有泄漏"恰恰是**不能靠猜**的那类结论。
        print("\n△ 存在无法判定的项 ⇒ **拒推**（判不定不得读作通过）")
        print(f"{VERDICT_MARK} unverified")
        return 3
    print("\n✓ 预检通过")
    print(f"{VERDICT_MARK} pass")
    return 0


if __name__ == "__main__":
    sys.exit(main())
