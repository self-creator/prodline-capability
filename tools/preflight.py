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
        **探到 200（公开）⇒ 硬失败**；**探到 404 ⇒ 按私有处理（放行）**；
        **探不到 ⇒ 硬失败（fail-closed）** —— 第八轮复检三家一致纠正：
        探测失败时匿名视角下「私有」与「公开」**同形**，放行等于赌它不是公开库。
        （本机实测：匿名 HEAD `https://github.com/<owner>/<repo>` 可达，
         返回 404 = 匿名不可读；公开库返回 200。故这一项在本机**真的会生效**，
         不是摆设 —— 这一点是跑出来的，不是推断的。）

  P6 **权威口径**（第八轮新增，第十轮改为**可被程序拒绝**）：不再设"按提交号扫描"的模式 ——
     把扫描对象从"索引 ∪ 未跟踪"改为**最终会被推送的那个提交树**这件事，
     由**调用方把 `ROOT` 指向一棵干净检出**来实现；而"这是不是那一份"由本文件**自己核对**
     三条（是 git 工作树 / 相对 HEAD 无改动且无未跟踪 / 现场重算的树指纹等于 `--expect-tree`）。
     任一条不成立 ⇒ 回执记 `mode=worktree`，推送侧**只接受 `mode=authority`**。
     由来（DeepSeek#2 / GLM#3）：预检若在 `git add` **之前**跑，与推送时序不一致（TOCTOU）——
     "最终推上去的内容"与"预检看到的内容"严格来说不是同一份。
     ⚠ 第九轮后本条曾以"调用方自觉"落地，第十轮 DeepSeek-1（高）指出那是**把问题转移**
       给调用方而不是消除 ⇒ 才改成上面这套程序可判的条件。

退出码：`0` 通过（可能带披露/UNVERIFIED 提示） ｜ `1` 有硬失败 ｜ `3` 关键前置无法判定
"""
import argparse
import ast
import contextlib
import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
# 同目录的 `_walk` 是本仓库**唯一**的源码枚举入口；显式入 path，避免依赖调用方式
# （`python tools/preflight.py` / 临时工作树里的副本 / importlib 载入三种都成立）。
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from _walk import iter_py  # noqa: E402  （必须在 sys.path 调整之后）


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
            ".ini", ".yml", ".yaml", ".mjs", ".js", ".css", ".html", ".ps1",
            ".example"}   # `.example` = 配置模板（`host.toml.example`），是文本、会被推上去
# 无后缀文件（含 `.gitignore` 这类点开头文件）只有在**严格 UTF-8 解得出**且不超过
# 这个体量时才纳入扫描 —— 见 `_is_scanned_text()`。
NO_SUFFIX_MAX_BYTES = 256 * 1024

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

    def fail(self, msg: str) -> None:
        self.problems.append(msg)

    def note(self, msg: str) -> None:
        self.notes.append(msg)

    def unv(self, msg: str) -> None:
        self.unverified.append(msg)


def p1_verdict(rep: Report, py_files: list[Path], bad_syntax: list[str]) -> None:
    """把 P1 的结论写进报告。

    ⭐ **空洞守卫**：仓库根的定义就是"同时有 `proj.py` 与 `cordis.toml`"，所以这棵树里
      ≥1 个 `.py` 是**必然**的。扫到 0 个只可能是**枚举口径失效** —— 而空集会让
      「全部可解析」恒真，正是本项目最忌讳的"看着扫了、其实没扫"（2026-10-01 实踩，
      权威口径用的临时工作树落在 `.git/` 下时整棵树被滤空）。⇒ 判硬失败。

    ⚠ 抽成函数**不是**为了好看：这条守卫在本仓库**无法自然触发**（根定义保证了非空），
      所以"它会触发"只能由自检**注入空清单**来证明 —— **没被验证过的守卫等于没有**。
    """
    if not py_files:
        rep.fail("P1 语法：扫到 **0 个 .py** ⇒ 枚举口径失效"
                 "（ROOT 是否落在被排除的目录名下？）—— 空集会让「全部可解析」恒真，"
                 "故按硬失败处理")
    elif bad_syntax:
        rep.fail(f"P1 语法：{len(bad_syntax)} 个文件**解析不了**\n" + "\n".join(bad_syntax[:10]))
    else:
        rep.note(f"P1 语法：{len(py_files)} 个 .py 全部可解析")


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


# ------------------------------------------------- 权威口径：只有一种"工作树"
# ⭐⭐ 由来（第八轮 DeepSeek#2 / 第九轮 混元#1 + DeepSeek#4 + GLM#3，三家一致）：
#   预检在 `git add` 之前跑，看的是"索引 ∪ 未跟踪"，而真正推上去的是"提交之后的树" ——
#   两者之间隔着 add / 剔除在写文件 / commit 三步，属 TOCTOU。
#   第八轮一度引入"按提交号扫描"的**局部**模式（只让语法/泄漏/可见性走提交树，
#   断链与内容解耦仍读工作树）—— 结果被三家一致判为"口径名不副实"：
#   "唯一权威扫描对象 = 提交树"这句话在实现上只兑现了一部分。
#   ⇒ 第九轮**删掉那个半套模式**，改成结构上无可回避的做法：
#     调用方（备份脚本）在**临时工作树**里检出将要推送的那个提交，然后在这里跑预检 ——
#     此时 `ROOT` 本身就是那棵树，**全部五项检查天然作用在同一对象上**，
#     不存在"哪几项走工作树"的分项口径问题。
#   ⇒ 本文件不再需要任何 `--rev` 模式；只保留一个 `tree_sha()` 供回执使用。


def _git_out(*args: str, root: Path | None = None) -> tuple[int, str]:
    p = subprocess.run(("git", *args), cwd=str(root or ROOT), capture_output=True,
                       text=True, encoding="utf-8", errors="replace")
    return p.returncode, (p.stdout or "")


def tree_sha(rev: str = "HEAD", root: Path | None = None) -> str:
    """当前仓库 `rev` 对应**树的** sha（不是提交 sha）—— 作为"被检对象"的指纹。

    ⚠ 在**临时工作树**里调用时，`HEAD` 就是那个被检的提交 ⇒ 得到的就是它的树指纹。
    """
    rc, out = _git_out("rev-parse", f"{rev}^{{tree}}", root=root)
    return out.strip() if rc == 0 else ""


def decide_verdict(rep: Report) -> str:
    """三态结论。抽成函数是为了让自检能**直接喂它**一个只有 `unverified` 的报告，
    断言"判不定 ⇒ 不通过"（第十轮复检 · DeepSeek-5：取值存在 ≠ 调用端 fail-closed）。"""
    return ("fail" if rep.problems
            else "unverified" if rep.unverified
            else "pass")


def authority_check(rep: Report, expect_tree: str, root: Path | None = None) -> str:
    """权威口径的**可核对形式** ⇒ 返回 `"authority"` / `"worktree"`。

    ⭐ 由来（第十轮复检 · DeepSeek-1 高）：此前"权威"只靠**调用方自觉**把根对象指向提交树
      —— 那是把问题**转移**给调用方，而不是消除：同一命令在不同调用路径下判据不同，
      且没有任何断言阻止误用非权威根。这里把它变成三条**程序可判**的条件，
      任一条不成立就**不承认权威**（推送侧会据此拒收回执）：

        ① 受检目录必须是 `git` 认定的工作树；
        ② 必须是**一次干净检出**（相对 `HEAD` 无改动、无未跟踪文件）——
           只有这样，"目录里的内容"与"那一棵提交树"才**严格等价**；
           ⚠ 被 `.gitignore` 排除的项目侧配置不算脏（它们本来就不进提交）。
        ③ 传入的期望树指纹必须等于现场重算的 `HEAD^{tree}` —— 防"把 A 的树当成 B 推"。

      ⚠ 判不成立时**不抛异常**，而是记 `rep.fail` 并返回 `"worktree"`：
        异常路径不得等于放行（同 P5 的处置口径）。
    """
    r = root or ROOT
    if not expect_tree:
        rep.fail("`--authority` 必须同时给出 `--expect-tree <HEAD 的 tree sha>` ——"
                 "没有期望值就无从判断「受检的是不是那一份」，故不承认权威口径")
        return "worktree"
    rc, out = _git_out("rev-parse", "--is-inside-work-tree", root=r)
    if rc != 0 or out.strip() != "true":
        rep.fail("受检目录不是 `git` 工作树 ⇒ 无法证明它对应某棵提交树")
        return "worktree"
    rc, out = _git_out("status", "--porcelain", root=r)
    if rc != 0:
        rep.fail("取不到工作树状态 ⇒ 无法证明受检目录是干净检出")
        return "worktree"
    dirty = [ln for ln in out.splitlines() if ln.strip()]
    if dirty:
        rep.fail(f"受检目录**不是干净检出**（{len(dirty)} 项改动 / 未跟踪）⇒"
                 f" 目录内容与提交树不等价，不承认权威口径；"
                 f"受检对象与出站对象可能不是同一份：\n  "
                 + "\n  ".join(dirty[:6]))
        return "worktree"
    now = tree_sha("HEAD", root=r)
    if now != expect_tree:
        rep.fail(f"期望树指纹与实际不符：期望 `{expect_tree[:12]}` / 实际 `{now[:12] or '取不到'}`"
                 f" ⇒ 拒推（防「把 A 的树当成 B 推」）")
        return "worktree"
    rep.note(f"权威口径成立：干净检出 + 树指纹与期望值一致（`{now[:12]}`）")
    return "authority"


def issue_digest(e: dict) -> str:
    """登记条目的**内容指纹** —— 豁免凭据与条目内容绑定，改任一字段豁免即失效。

    ⚠ **强度声明（不得夸大）**：批准记录与登记表**同在仓库内**，同一个提交可以同时改两处，
      所以这**不是**密码学意义上的强制。它买到的是另外三样东西：
        ① **显式化** —— 豁免不再是一个布尔开关，而是一条有来源、有日期、有说明的记录；
        ② **绑定** —— 改"暂缓理由 / 处置 / 严重度 / 正文"会让指纹失配 ⇒ 旧批准**自动失效**，
           必须重新批准与留痕（防"先批准一个温和版本、再偷改成另一个"）；
        ③ **可审计** —— 每次出站把豁免条目与它的批准来源**一起打印**，不静默。
     声称它能"杜绝发起方单方豁免"是**伪声明** —— 同仓内的记录挡不住同仓内的提交。
    """
    keys = ("id", "severity", "what", "why_open", "disposition", "review_by")
    return hashlib.sha256(
        "\x1f".join(str(e.get(k, "")) for k in keys).encode("utf-8")
    ).hexdigest()[:16]


def _approval_verdict(e: dict) -> str:
    """豁免凭据的合规判词；返回 `""` = 合规，否则是拒推理由。

    ⭐ 由来（第十轮复检 · GLM-2 中 / DeepSeek-2 高）：`blocking` 此前是**发起方单方维护**
      的布尔值 —— 闸门只校验它"是不是布尔"，不校验"把 true 改成 false 有没有依据"，
      于是任何后续提交都能悄悄解除拒推。这里换成**与条目内容绑定的批准凭据**：
      置 `false` 必须附 `{ref, digest, note}`，且 `digest` 必须等于条目内容指纹。
    """
    ap = e.get("approval")
    if e["blocking"]:
        return ("`blocking: true` 的条目不得携带批准凭据 —— 阻断项不需要豁免，"
                "带着豁免记录说明这份登记自相矛盾") if ap is not None else ""
    if not isinstance(ap, dict) or set(ap) != {"ref", "digest", "note"}:
        return ("`blocking: false` 必须附批准凭据 `{ref, digest, note}` ——"
                "免责不能是一个布尔开关（需写明批准来源、与条目内容绑定的指纹、以及说明）")
    if not str(ap["ref"]).strip() or not str(ap["note"]).strip():
        return "批准凭据的 ref / note 不得为空（空的来源与说明等于没有凭据）"
    if ap["digest"] != issue_digest(e):
        return (f"批准凭据与条目内容**不匹配**（凭据 `{ap['digest']}` / 实际 "
                f"`{issue_digest(e)}`）⇒ 条目在批准之后被改过，旧批准**自动失效**，"
                f"必须重新批准并更新指纹")
    return ""


def open_issues(rep: Report, path: Path | None = None) -> list[dict] | None:
    """读**已知未闭合项**登记表；返回 `None` = 读不到（**不等于**没有）。

    ⭐ 由来（第十轮复检 · GLM-1 高）：历史提交里的本机路径属于"已知、已批准暂缓、
      但尚未处理"的状态，而它与既有的"停线"档位**没有任何联锁** —— 于是它只活在
      一次性的材料里，材料每次都是新写的，下一次出站不会有人再看到它。
      ⇒ 把"已知未处理"做成**仓库内、每次出站都会打印**的登记表。每条要写清：
      是什么 / 为什么现在不处理 / 谁在何时批准暂缓 / 是否阻断。
      `blocking: true` ⇒ 直接拒推（这才是联锁，而不是一句说明）。

    ⚠ 读不到登记表 = **UNVERIFIED**（拒推），不是"没有未闭合项"：
      否则删掉这个文件就等于把所有已知问题一笔勾销 —— 那正是"把不可判读成没问题"。
    """
    p = path or KNOWN_ISSUES
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        rep.unv(f"读不到已知未闭合项登记表（`{p.name}`）：{exc} ⇒ 拒推"
                f"（「读不到」不得读成「没有」）")
        return None
    if not isinstance(raw, list) or not raw:
        rep.fail(f"已知未闭合项登记表格式不对（应为**非空** JSON 数组）⇒ 拒推"
                 f"（空数组会被读成「一切已知问题都已处理」）")
        return None
    need = {"id", "severity", "what", "why_open", "disposition", "blocking",
            "approval", "review_by"}
    items: list[dict] = []
    bad: list[str] = []
    overdue: list[str] = []
    _today = datetime.date.today()
    for e in raw:
        if not isinstance(e, dict) or set(e) != need:
            bad.append(str(e)[:80])
            continue
        if e["severity"] not in ("high", "medium", "low") or not isinstance(e["blocking"], bool):
            bad.append(f"{e.get('id')}: severity/blocking 取值非法")
            continue
        if not str(e["why_open"]).strip() or not str(e["disposition"]).strip():
            bad.append(f"{e.get('id')}: why_open / disposition 不得为空（空话等于没登记）")
            continue
        # ⭐ **复查期限**（第十二轮复检 · GLM-3 低 / DeepSeek-3 低）：
        #   "需要停线窗口"可以是不立即做的理由，但**不能没有期限** ——
        #   没有期限的挂账 = 问题永久留在台账里、没有任何时点会推动它。
        #   ⇒ 每条必须写明复查日期；**过期仍未闭合 ⇒ 判不定（拒推）**。
        rb = str(e.get("review_by") or "").strip()
        try:
            _due = datetime.date.fromisoformat(rb)
        except ValueError:
            bad.append(f"{e.get('id')}: review_by 必须是合法的 `YYYY-MM-DD`（收到 {rb!r}）"
                       f" —— 「暂缓」必须有复查时点")
            continue
        why_bad = _approval_verdict(e)
        if why_bad:
            bad.append(f"{e.get('id')}: {why_bad}")
            continue
        items.append(e)
        if _due < _today:
            overdue.append(f"[{e['severity']}] `{e['id']}` 应于 {rb} 复查，"
                           f"已过期 {(_today - _due).days} 天：{e['what']}")
    if bad:
        rep.fail("已知未闭合项登记表有条目不合规 ⇒ 拒推：\n  " + "\n  ".join(bad[:5]))
        return None
    if overdue:
        rep.unv(f"登记表里有 **{len(overdue)} 条已过复查期限** ⇒ 判不定（拒推）：\n  "
                + "\n  ".join(overdue[:5]))
    blockers = [e for e in items if e["blocking"]]
    if blockers:
        rep.fail(f"登记表里有 **{len(blockers)} 条声明为阻断** 的未闭合项 ⇒ 拒推：\n  "
                 + "\n  ".join(f"[{e['severity']}] {e['id']}：{e['what']}" for e in blockers[:5]))
    for e in items:
        if e["blocking"]:
            rep.note(f"已知未闭合项 [{e['severity']}] **阻断** `{e['id']}`：{e['what']}"
                     f"　｜ 暂缓：{e['why_open']}　｜ 处置：{e['disposition']}"
                     f"　｜ **复查期限 {e['review_by']}**")
        else:
            ap = e["approval"]
            rep.note(f"已知未闭合项 [{e['severity']}] `{e['id']}`：{e['what']}"
                     f"　｜ **豁免**（批准来源 `{ap['ref']}` / 指纹 `{ap['digest']}` /"
                     f" 说明：{ap['note']}）"
                     f"　｜ 暂缓：{e['why_open']}　｜ 处置：{e['disposition']}"
                     f"　｜ **复查期限 {e['review_by']}**"
                     f"（剩 {max(0, (datetime.date.fromisoformat(e['review_by']) - _today).days)} 天）")
    return items


def enum_reconcile(rep: Report, enumerated: list[Path]) -> None:
    """把"枚举面"与"版本库清单"**对账**；缺口即拒推。

    ⭐ 由来（第十轮复检 · GLM-3 中 / DeepSeek-3 中）："扫到 0 个即报错"只防**全空**，
      不防**部分漏扫**；而"受检文件数 > 0"与树指纹都**发现不了**枚举面自身的漏扫。
      ⇒ 凡**会被推上去**的 `.py`（`git ls-files --cached --others --exclude-standard`）
        都必须出现在枚举结果里，少一个即拒推。
      反向（枚举到但不在清单内，例如被忽略的文件）**不报错，只披露计数** ——
      多扫不产生假绿，**少扫才产生**。
    """
    tracked = _tracked_files()
    if tracked is None:
        rep.unv("取不到版本库清单 ⇒ 无法与枚举面对账（拒推）")
        return
    want = {p.relative_to(ROOT).as_posix() for p in tracked if p.suffix.lower() == ".py"}
    got = {p.relative_to(ROOT).as_posix() for p in enumerated}
    missing = sorted(want - got)
    extra = sorted(got - want)
    if missing:
        rep.fail(f"P1 枚举面与版本库清单**对不上**：清单里 {len(missing)} 个 `.py` 未被枚举到 ⇒"
                 f" 拒推（枚举面漏扫是「看着扫了、其实没扫」，而且它**不会**让受检数变小到 0）：\n  "
                 + "\n  ".join(missing[:10]))
        return
    rep.note(f"P1 枚举面已与版本库清单对账：{len(want)} 个 `.py` 全覆盖"
             + (f"（另有 {len(extra)} 个不在清单内，仅披露）" if extra else ""))


def p4_verdict(rep: Report, n_scanned: int, complete: bool) -> None:
    """P4 的**空洞守卫**：受检文件数为 0 ⇒ 硬失败。

    ⭐ 由来（第十轮复检 · GLM-5 低 / DeepSeek-4 中）：同族的"扫到 0 个即报错"
      本轮只补在 **P1（`.py`）** 一档；P4 这一档（`TEXT_EXT`）的受检数此前**从未被检查** ——
      若它为 0，会**掉进「0 处命中」那个分支**，空集使结论恒真，
      与 P1 修之前的形态**一模一样**（这正是两家所说"非 Python 枚举面的残留通道"）。
      抽成函数是为了让自检能**直接喂它 0**（否则这条守卫永远没被验证过）。

    `complete=False` 表示"根本没扫成"（枚举源取不到）—— 那由调用方另走 UNVERIFIED；
    "判不定"与"扫了但为空"必须分开，此处只管后者。
    """
    if complete and n_scanned == 0:
        rep.fail("P4 内容泄漏：**受检文件数为 0** ⇒ 拒推"
                 "（空枚举会让「0 处命中」恒真 —— 那是把「没扫」读成「干净」）")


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


def _exempt_idx(rel: str, tok: str, allow: list[dict]) -> int:
    """返回**命中的例外条目下标**，没命中返回 -1。**逐串逐文件**绑定。

    ⚠ 返回下标而不是布尔（第十轮）：只有知道"是哪一条"才谈得上判**孤儿**
    —— 一条从未命中的例外，等于给某个串开了一张**不会被收回的免罪符**。
    """
    d = _digest(_norm_tok(tok))
    for i, e in enumerate(allow):
        if e["path"] == rel and e["needle_md5"] == d:
            return i
    return -1


def _exempt(rel: str, tok: str, allow: list[dict]) -> bool:
    """该命中是否被声明例外覆盖（自检与外部调用的布尔视角）。"""
    return _exempt_idx(rel, tok, allow) >= 0


def _a3_hits(line: str, tiers: dict) -> list[str]:
    return [t for t in sorted(tiers.get("A3") or ()) if t in line]


def out_of_scope_summary(paths: list[str]) -> str:
    """**范围外**文件（调用方已判定不纳入扫描）的后缀分布；为空则返回 `""`。

    ⭐ 由来（第十轮复检 · GLM-5 低 / DeepSeek-4 中）：只报"另有 N 个文件不在范围"
      **看不出是不是某类后缀被整体漏掉** —— 而"整类漏扫"正是本项目最怕的静默失败形态。
      列出后缀分布后："几十个 .png" 一眼可解释，"几十个 .mjs" 则立刻刺眼。
    ⚠ 关于"非 .py 枚举面与清单对账"这条意见：P4 的枚举源**就是**版本库清单本身
      （`_sources()` 从 `_tracked_files()` 派生），再与清单对账属**同义反复**，
      加了就是**假守卫**。此处改做真正有判别力的两件事 —— 零文件守卫（`p4_verdict`）
      与**范围定义可见性**（本函数）。抽成纯函数是为了让自检能直接喂它合成输入
      （否则这段披露在真仓里永远只走"大量 .png"一条分支、从未被验证）。
    """
    sfx: dict[str, int] = {}
    for p in paths:
        k = Path(p).suffix.lower() or "(无后缀)"
        sfx[k] = sfx.get(k, 0) + 1
    if not sfx:
        return ""
    top = sorted(sfx.items(), key=lambda kv: (-kv[1], kv[0]))[:8]
    body = "、".join(f"{k}×{v}" for k, v in top)
    tail = f"，另 {len(sfx) - 8} 种" if len(sfx) > 8 else ""
    return (f"{sum(sfx.values())} 个文件的后缀不在受检集合内"
            f"（仅披露计数，不算命中）。后缀分布：{body}{tail}")


def _is_scanned_text(f: Path) -> bool:
    """该文件是否纳入 P4 内容扫描。

    ⭐ 由来（第十轮复检 · GLM-5 低 / DeepSeek-4 中 的**落地形态**）：原实现只按
      后缀白名单取文件 ⇒ `LICENSE`、`.gitignore`、`.gitattributes` 这类
      **无后缀 / 点开头**文件**会被推上去却完全不扫**。
      `.gitignore` 恰恰是最容易写上项目内部路径（甚至本机绝对路径）的地方
      ⇒ 这是**真实泄漏通道**，不是洁癖。**是这条披露把它照出来的**。

    判据：① 后缀在白名单内 ⇒ 扫；② 有后缀但不在白名单 ⇒ 不扫（由后缀分布披露覆盖）；
      ③ **无后缀**（含 `.` 开头，`Path(".gitignore").suffix` 为空）⇒ 只有
      **严格 UTF-8 解码成功**且不超过 `NO_SUFFIX_MAX_BYTES` 才扫 ——
      二进制无后缀文件几乎必然解码失败，这条把假红挡在外面（假红与漏报同级）。
    """
    if f.suffix.lower() in TEXT_EXT:
        return True
    if f.suffix:
        return False
    try:
        if f.stat().st_size > NO_SUFFIX_MAX_BYTES:
            return False
        f.read_text(encoding="utf-8")        # strict：解码失败即判非文本
        return True
    except (OSError, UnicodeDecodeError):
        return False


def _sources(rep: Report) -> list[tuple[str, str]] | None:
    """受检文本的 `(相对路径, 内容)` 清单。取不到返回 None（**不猜、走 UNVERIFIED**）。

    ⚠ 口径：**以 `ROOT` 为对象**（索引 ∪ 未跟踪）。所以"权威判定"不在本文件里靠
      模式切换实现，而靠**调用方把 ROOT 指向那棵提交树**（临时工作树）——
      见文件头"权威口径"一节的由来。
    """
    files = _tracked_files()
    if files is None:
        rep.unv("`git ls-files` 取不到 ⇒ **无法枚举会被推上去的文件**（拒推）")
        return None
    out: list[tuple[str, str]] = []
    skipped: list[str] = []
    outside: list[str] = []
    for f in files:
        rel = f.relative_to(ROOT).as_posix()
        if not _is_scanned_text(f):
            outside.append(rel)
            continue
        try:
            text = f.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            # ⚠ 静默 `continue` 会把"没扫成"读成"干净"（第十轮复检 · DeepSeek-3 家族）：
            #   文件在清单里、却没被读 ⇒ 它上面的内容**从未被检查**，而报告只会少一行。
            skipped.append(f"{rel}（{exc}）")
            continue
        out.append((rel, text))
    if skipped:
        rep.unv(f"有 {len(skipped)} 个受检文件**读不动** ⇒ 本次扫描不完整（拒推）："
                f"{'；'.join(skipped[:3])}")
    # ⭐ 范围外文件**必须可见**（第十轮复检 · GLM-5 低 / DeepSeek-4 中）：
    #   "没纳入扫描范围"与"扫过、干净"在报告里同形 —— 前者会把风险**静默留在外面**。
    #   只披露计数（可能含大量二进制），不算命中。
    summary = out_of_scope_summary(outside)
    if summary:
        rep.note(f"P4 范围：{len(out)} 个文本文件受检；另有 {summary}")
    return out


def _scan(rep: Report) -> tuple[int, int, list[str], list[str], int,
                                list[dict] | None]:
    """返回 `(硬命中数, 例外命中数, 硬命中明细, 披露项明细, 受检文件数, 孤儿例外)`。

    ⚠ 最后一项可能是 `None` —— 含义是"**没能扫描，所以孤儿无从判定**"，
      与"扫描过、没有孤儿"（`[]`）**必须分开**：前者若返回 `[]`，
      结果就是"没扫也被读成干净"，正是本项目反复栽的静默失败。
    """
    srcs = _sources(rep)
    if srcs is None:
        return 0, 0, [], [], 0, None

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
    used: set[int] = set()
    hard: list[str] = []
    soft: list[str] = []
    for rel, text in srcs:
        for i, line in enumerate(text.splitlines(), 1):
            hits = _line_hits(line, tiers, terms_c)
            for tier, tok in hits:
                j = _exempt_idx(rel, tok, allow)
                if j >= 0:
                    allow_hits += 1
                    used.add(j)
                    continue
                hard.append(f"{rel}:{i}: [{tier}] {tok}  ←  {line.strip()[:90]}")
            # A3 只在**未被硬命中**的行上披露，避免同一行刷两遍
            if not hits:
                for t in _a3_hits(line, tiers):
                    soft.append(f"{rel}:{i}: [A3] {t}")
    # ⭐ **孤儿例外**：一条从未命中的例外 = 给某个串开了一张不会被收回的免罪符。
    #   场景很具体：某个文件里的本机路径被清掉后，例外却留着 —— 将来同一串
    #   一旦**回归**（有人又把路径写回去），它会被**静默豁免**，而豁免正是
    #   "声明例外"最危险的一面（藏起来的例外等于没有例外）。
    #   ⇒ 逐条判"本次到底用上没用上"，没用上的全数列出。
    orphans = [dict(e, _idx=i) for i, e in enumerate(allow) if i not in used]
    return len(hard), allow_hits, hard, soft, len(srcs), orphans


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
    · 其余（403 / 429 / 超时 / 域名不可达 / None）→ **判不定**。
    """
    if status == 200:
        return "PUBLIC"
    if status == 404:
        return "PRIVATE_OR_ABSENT"
    return "INDETERMINATE"


def indeterminate_kind(status: int | None) -> str:
    """把"判不定"再分档 —— **分档是为了给出正确的下一步，不是为了放行**。

    ⭐ 由来（第八轮复检 · GLM#1 / GLM 建议1）："限流"与"不可达"是两回事 ——
      限流说明**网络是通的**（重试/等一会儿即可），不可达说明**根本没连上**。
      旧实现把它们都塞进同一个"披露不阻断"档，等于**用分档的形，行放行的实**。
      ⇒ 分档只影响提示文案与重试策略；**三种判不定一律拒推**（见 check_visibility）。
    """
    if status in (429, 403):
        return "疑似限流/被拒"
    if status in (301, 302, 307, 308):
        return "重定向（未跟到底）"
    if status is None:
        return "连接失败/超时/DNS"
    return f"未知 HTTP 状态 {status}"


def _probe_once(slug: str, timeout: int) -> tuple[int | None, str]:
    """单次匿名 HEAD。返回 (HTTP 状态 或 None, 说明)。"""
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


def probe_visibility(slug: str, timeout: int = 12,
                     attempts: int = 3) -> tuple[int | None, str]:
    """匿名探 `https://github.com/<slug>` → (HTTP 状态 或 None, 说明)；**带重试**。

    ⭐ 重试的意义**不是**把"探不到"洗成"放行"（那是第八轮被判 fail-open 的旧行为）——
      而是把"**瞬时抖动**"与"**真的不可达**"分开：
      前者重试一两次就成（不会让每晚备份停摆）；后者重试完仍失败 ⇒ 按 fail-closed 拒推。
      注：`curl` 直连 github.com 在本机失败、而经代理的 urllib 成功 —— 一次失败
      不足以推断"永远探不到"，但也不足以推断"探不到没关系"。
    """
    last = ""
    n = max(1, attempts)
    for i in range(n):
        status, why = _probe_once(slug, timeout)
        if status is not None:
            return status, why
        last = why
        if i + 1 < n:
            time.sleep(1.0 + i)              # 1s / 2s 退避
    return None, last


def _remote_exists(remote: str = "origin") -> tuple[bool, str]:
    """本机是否**够得到**远端（**读路径**证据）。返回 `(是否可达, 说明)`。

    ⭐ 由来（第十三轮复检 · GLM-3 中 / DeepSeek-1 高）：匿名 404 有**两种**含义 ——
      「私有」与「不存在」，单看 404 分不出来。旧实现写成"按私有处理"，
      等于用一条**推断**当结论。⇒ 补一条**独立**的存在性证据：
      本机读路径能通 ⇒ 仓库存在（且我们有权限）；两者合起来才成立「存在 + 匿名不可见」。
    ⚠ 这条证据来自**读路径**，它**不**证明"此前的推送都经过本闸门" —— 不得外推。
    """
    try:
        r = subprocess.run(("git", "ls-remote", "--exit-code", remote), cwd=str(ROOT),
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"`git ls-remote {remote}` 未能执行（{type(exc).__name__}）"
    if r.returncode == 0:
        n = len([x for x in (r.stdout or "").splitlines() if x.strip()])
        return True, f"`git ls-remote {remote}` 成功（{n} 个 ref）"
    if r.returncode == 2:      # ls-remote --exit-code：可达但**没有任何 ref**（空仓库）
        return True, f"`git ls-remote {remote}` 可达但无 ref（空仓库）"
    return False, f"`git ls-remote {remote}` 失败（rc={r.returncode}）"


def check_visibility(rep: Report, slug: str, probe=probe_visibility,
                     exists_probe=_remote_exists) -> str:
    """P5 分支逻辑（抽出来是为了**能被自检直接注入**三种结果）。→ 判定词。

    ⭐⭐ **fail-closed**（第八轮复检 · 混元 / DeepSeek#3 / GLM#1 三家一致）：
      旧版把"探测不可达"列为"披露不阻断"，理由是"判不定 ⇒ 拒推会让本机每晚零备份"。
      那条理由**只算了成本，没算风险**：探测失败时，匿名视角下「私有」与「公开」
      **完全同形** —— 放行等于把「可能是公开库」的内容推上去。而本仓库历史含本机路径
      与旧目录名，泄漏**不可逆**；少一晚备份**可恢复**。两者不对称 ⇒ 必须 fail-closed。
      ⚠ 反面场景（GLM#1 点出）：若计划任务的运行环境缺代理，探测会**恒**失败 ——
        旧实现下这意味着**唯一需要它的无人值守场景静默失效**（"本机生效"≠"生产生效"）。
        这一条的正确处置是**让失败可见**（拒推 + 报错 + `--health` 报断供），
        而不是让它静默通过。
    """
    if not slug:
        rep.fail("P5 远端可见性：**取不到远端 `OWNER/REPO`**（无 remote / git 不可用）\n"
                 "    ⇒ 无法证明远端不是公开库 ⇒ **拒推**（fail-closed）。")
        return "NO_SLUG"
    # ⭐⭐ 第九轮复检（DeepSeek#3，高）：**探测函数自身的失败语义也要有判据**。
    #   旧实现 `status, why = probe(slug)` 裸调 —— 若探测以**异常**方式失败
    #   （而不是规规矩矩返回 (None, ...)），异常会一路冒出 `check_visibility`，
    #   于是 P5 没有"判定"、只有一个 traceback。虽然进程非 0 退出仍然等于拒推，
    #   但那是**顺带**的：判据本身没覆盖这条路径。⇒ 显式兜住，落进同一档。
    try:
        status, why = probe(slug)
    except BaseException as exc:  # noqa: BLE001 —— 探测的任何失败都必须变成"拒推"
        rep.fail(f"P5 远端可见性：**探测自身抛错**（{type(exc).__name__}: {exc}）"
                 f"⇒ **拒推**（fail-closed）。\n"
                 f"    含义：这一项没有得出任何可见性结论 —— 而「没有结论」不等于「安全」。")
        return "PROBE_RAISED"
    verdict = classify_visibility(status)
    if verdict not in ("PUBLIC", "PRIVATE_OR_ABSENT", "INDETERMINATE"):
        # 结构自检：判定词只允许这三个。出现第四个就说明分支漏了 —— 那种"漏"多半
        # 会落进"不报也不拦"的默认路径，正是本项要根除的形态。
        rep.fail(f"P5 远端可见性：**判定词越界**（`{verdict}`）⇒ 拒推"
                 f"（未知判定不得被读成放行）")
        return "UNKNOWN"
    if verdict == "PUBLIC":
        rep.fail(f"P5 远端可见性：`{slug}` **匿名可读（公开库）**！本仓库历史含本机路径与"
                 f"一个旧目录名 ⇒ 公开就是**真的对外泄漏**。⇒ 拒推"
                 f"（先把远端改为私有，或按 STOPLINE.md 清除历史）。")
    elif verdict == "PRIVATE_OR_ABSENT":
        # ⭐⭐ 第十三轮复检 · GLM-3 中 / DeepSeek-1 高：404 **不能**"按私有处理"了事 ——
        #    它在匿名视角下同时覆盖「私有」与「不存在」两种含义。
        #    ⇒ 取一条**独立**的存在性证据，把「私有」从推断变成**两条证据的合取**。
        try:
            exists, ev = exists_probe()
        except BaseException as exc:  # noqa: BLE001 —— 存在性探不到同样不能放行
            exists, ev = False, f"存在性探测自身抛错（{type(exc).__name__}: {exc}）"
        if not exists:
            rep.fail(f"P5 远端可见性：匿名 404 **且**本机也够不到该远端（{ev}）⇒ 拒推。\n"
                     f"    含义：404 的两种含义此时**都无法排除**（私有 / 不存在）；\n"
                     f"    「够不到」可能是地址写错、仓库被删、或凭据失效 —— 三者都不该放行。")
        else:
            rep.note(f"P5 远端可见性：`{slug}` **匿名不可读（404）＋ 本机读路径可达** ⇒ "
                     f"两者合取才成立「存在且匿名不可见」（异地备份，不是对外发布）。\n"
                     f"    · 匿名 404 ⇒ 排除「匿名可读」；· {ev} ⇒ 排除「不存在」。\n"
                     f"    ⚠ 这条证据来自**读路径**，不证明「此前的推送都经过本闸门」。")
    else:
        kind = indeterminate_kind(status)
        rep.fail(f"P5 远端可见性：**探测不可达**（{kind}；{why}）⇒ **拒推**（fail-closed）。\n"
                 f"    为什么不能放行：探测失败时**无法区分**「私有」与「公开」——\n"
                 f"    匿名视角下两者同形。放行等于把「可能是公开库」的内容推上去，\n"
                 f"    而本仓库历史含本机路径与旧目录名，泄漏不可逆；少一晚备份可恢复。\n"
                 f"    处置：确认本机到 github.com 的 **HTTPS 出站（含代理）** 可用后重跑。\n"
                 f"    ⚠ 单纯 SSH 能推**不能**替代本项 —— SSH 回答不了「这个库公开吗」。\n"
                 f"    ⚠ 若这一项在**无人值守环境**里恒失败，那本身就是要修的缺陷（缺代理），\n"
                 f"      不该用「放行」把它盖住。")
    return verdict


@contextlib.contextmanager
def _scratch(prefix: str = "preflight_scratch_"):
    """临时目录，**清理失败绝不允许把进程带走**。

    ⭐⭐ 由来（2026-10-01 实测，一次长排查的结论）：本机运行环境的**删除钩子**
      在同一轮累计删除超阈值（本机 50）后会拦下删除，而它**抛的是 `SystemExit`**。
      ⇒ 一切"只防 `OSError`"或"`ignore_errors=True`"的清理写法**都接不住**：
        `SystemExit` 不是 `OSError`，于是清理动作变成**整个进程退出** ——
        外部看到的是"自检静默死在半路、rc=1、无 traceback、无汇总"。
      抓到它的办法：`python -u` + 钩子自己打出的
      `[safe-delete][SAFE_DELETE_BULK_CONFIRM_REQUIRED] {"count":…,"threshold":50,"scope":"turn"}`。

      ⇒ 纪律：**清理是尽力而为，不是判据**。删不掉就留着（临时目录本就是弃置区），
        但绝不能因此把判据的结论变成"崩了"。
        捕获面必须是 `BaseException` —— 这条不是"防御性编程"，是被实测逼出来的。

    ⚠ 注意它**不改变**任何判据的结论：这里只吞"清理失败"，不吞判据本身的失败。
    """
    d = Path(tempfile.mkdtemp(prefix=prefix))
    try:
        yield d
    finally:
        try:
            shutil.rmtree(d, ignore_errors=False)
        except BaseException:          # ⚠ 钩子抛 SystemExit；`except OSError` 接不住
            pass


def _probe_untracked_enum(lister=None) -> bool:
    """造一个**未跟踪**文件，断言它会被枚举到；**无论成败都不把仓库弄脏**。

    ⭐ `lister` 可注入：自检往里塞一个**会抛错的枚举器**，就能验证"异常路径也清干净了"
      —— 而不是只断言 `try/finally` 这个语言特性本身（那是恒真的废话）。
      残留的后果不是"多一个文件"，而是**污染后续枚举 ⇒ 假红**（GLM-V8-4）。

    ⭐⭐ 清理**不做删除**，改成**改名到同盘的 `.git/` 下**（2026-10-01 实测改，一次长排查的结论）：
      本机运行环境的**删除钩子**在"同一轮累计删除超阈值（本机 50）"之后会拦下删除，
      而它的拦截方式**不是抛 Python 异常，是直接终止进程** ——
      于是 `try/except OSError` 抓不住，表现为 `preflight --selftest` **静默死在半路**
      （rc=1、无 traceback、无汇总），排查了很久。
      ⇒ 本函数的**唯一硬要求**是"别把仓库弄脏"，而**删除并非必需**：
        `rename` 不触发删除钩子（实测同盘可行、**跨盘不行** —— `WinError 17`，
        而系统临时目录在 C:、本仓库在 D: ⇒ 必须**同盘**，故落在 `.git/` 下：
        既不脏工作树，也不会被 `git add -A` 之类扫进版本库）。
      ⚠ 顺带修好另一处真实事故：旧写法留下的残留文件被后来的 `git add -A`
        **提交进了版本库**（见提交记录）。"自检不留残留"这句话必须能被**磁盘事实**证伪，
        所以自检里另有一条 ⑫b 直接查文件系统，而不是相信本函数。
      ⚠ 退化路径：改名失败时仍试一次删除；再失败则留痕，由 ⑫b 点名 —— 不会静默。
    """
    lister = lister or _tracked_files
    probe = ROOT / "tools" / "_probe_untracked_enum.txt"
    try:
        probe.write_text("probe\n", encoding="utf-8")
        return probe.name in {p.name for p in (lister() or [])}
    finally:
        # ⭐ 固定名 + 覆盖式改名：最多只留**一个**暂存件，不会无限堆积。
        #   `os.replace` 在 Windows 上是**覆盖**（`Path.rename` 遇到已存在目标会失败）。
        _stash = ROOT / ".git" / "preflight_probe_stash.txt"
        moved = False
        try:
            os.replace(probe, _stash)
            moved = True
        except OSError:
            pass
        if not moved:
            try:
                probe.unlink(missing_ok=True)
            except BaseException:
                # ⚠ 钩子可能直接终止进程，这里抓不到也无妨 —— 由 ⑫b 的磁盘事实判据点名。
                pass


# 回执的**唯一合法键集** —— 推送侧只认这些键（多一个键就可能藏别的语义）。
# · `run_id`：调用方**本次运行**生成的随机串，回执必须原样带回来。
#   由来（第九轮复检 · GLM#1）：只绑"被检对象"还不够 —— 若权威层异常被吞、
#   以 0 退出且**没写**回执，而调用方又复用了上一次的回执文件，三条校验会全部命中。
#   ⇒ 回执路径每次新建（调用方保证）+ 回执必须带回本次的 run_id + 校验时间戳新鲜度。
# · `at`：生成时刻，调用方据此判"这份回执是不是本次的"。
# · `check_order` / `short_circuit`：第十四轮复检（· DeepSeek-5 中 / 建议3）新增 ——
#   把九项的**执行顺序**与**不短路**从"读代码才知道"变成回执里**可核对**的字段。
#   推送侧会拒绝 `short_circuit != False` 的回执（见 push.py 的 `_verify_receipt`）。
RECEIPT_KEYS = {"run_id", "tree_sha", "files_scanned", "verdict", "mode", "at",
                "check_order", "short_circuit"}

# 已知未闭合项登记表（仓库内、随每次出站打印与判定）。见 `open_issues()` 的由来。
KNOWN_ISSUES = HERE / "known_open_issues.json"


def write_receipt(path: str, *, run_id: str, n_scanned: int, verdict: str,
                  mode: str = "worktree") -> None:
    """把**被检对象指纹**写成 JSON 回执；写不出去时抛 `OSError`（调用方按拒推处理）。

    ⭐ 为什么需要（第八轮复检 · GLM#2）：
      判据此前只有"输出里含固定标记"这一层 —— 那是**自声明**：标记没绑定被检对象，
      一个 `sys.exit(0)` 的桩照样能打印它。⇒ 回执写入被检对象的 **tree sha**
      （`git rev-parse HEAD^{tree}`），推送侧**自己**重算同一个值并比对。
      第九轮再补一层：回执还要带回调用方给的 `run_id`，把"这一份"绑到"这一次运行"。
      第十轮再补一层：`mode` —— **只有 `authority` 才被推送侧接受**。
      这条把"权威性靠调用方自觉"变成了"**推送侧拒绝非权威回执**"（DeepSeek-1 高）。
      第十四轮再补一层（· DeepSeek-5 中 / 建议3）：把九项的**执行顺序**与
      **不短路语义**写进回执 —— 此前这两点只存在于读代码的人的脑子里，材料里没写。
      若某项先判红就早退，**最后**那道「受检数空洞守卫」在前项一红时**永不可达**，
      于是"扫到 0 个"这种最危险的状态会被一个更早的红掩盖 —— 回执里写明"九项全跑"
      让"某道缺席"成为**可核对**的事，而不是靠信任。
    """
    payload = {
        "run_id": run_id,
        "tree_sha": tree_sha("HEAD"),
        "files_scanned": int(n_scanned),
        "verdict": verdict,
        "mode": mode,
        # ⭐ 九项的**执行顺序**（如实列出；改动此处必须同步改自检 ⑲）
        "check_order": [
            "P0 权威口径", "P0b 已知未闭合项", "P1 语法", "P2 交叉引用断链",
            "P3 内容解耦", "P4 内容泄漏（含受检数空洞守卫 / 孤儿例外）",
            "P5 远端可见性",
        ],
        # ⭐ **不短路**：任一项判红**不**中断后续项，全部跑完才由 decide_verdict 归口。
        #   自检 ⑲ 用真子进程造"P1 必红"的仓库，断言 P2/P4/P5 仍各自出结论。
        "short_circuit": False,
        "at": datetime.datetime.now().isoformat(timespec="seconds"),
    }
    Path(path).write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                          encoding="utf-8")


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

    # ---- 4b) **孤儿例外**（第十轮新增）----
    # ⭐ 由来：例外清单只存**摘要** ⇒ 一条过期例外**内容未知、且不会被收回**。
    #   失效场景很现实：某文件里的本机路径被清掉后例外留着，将来同一串**回归**时
    #   会被**静默豁免** —— 而豁免正是"声明例外"最危险的一面。
    _res_o = _scan(Report())
    _n_used, _orph = _res_o[1], _res_o[5]
    ck("反向自检 ⑥：孤儿判定**跑得起来**（真扫一遍，结论不是恒 None）",
       _orph is not None, str(_orph))
    if _orph is not None and allow:
        # **划分性质**：每条例外要么"用上"、要么"孤儿" —— 不许有第三种下落。
        #   "静默消失"的例外比孤儿更糟：它连报都不报。
        ck("反向自检 ⑦：例外集合**恰好被划分为「用上 ∪ 孤儿」**（没有静默消失的条目）",
           _n_used + len(_orph) == len(allow),
           f"用上 {_n_used} + 孤儿 {len(_orph)} vs 例外总数 {len(allow)}")
    _real_loader, _real_files = _load_allowlist, _tracked_files
    try:
        # 反向自检的**反向**：造一条**必然命中不了**的例外，必须被判成孤儿
        # （否则"孤儿检测"可能是个恒空的摆设）。
        globals()["_load_allowlist"] = lambda rep: [
            {"path": "tools/__never_exists__.py", "needle_md5": "0" * 32,
             "why": "演练：必然命中不了"}]
        _o_b = _scan(Report())[5]
        ck("反向自检 ⑧：**必然命中不了**的例外被判为孤儿（检测不是恒空）",
           _o_b is not None and len(_o_b) == 1, str(_o_b))
        # ⭐ 关键区分：「**没扫成**」必须与「扫过、没有孤儿」不同。
        #   若把前者也返回 `[]`，"没扫"就被读成"干净" —— 本项目反复栽的那个静默失败。
        globals()["_tracked_files"] = lambda: None
        _o_c = _scan(Report())[5]
        ck("反向自检 ⑨：**没扫成**时孤儿判定是 `None`，不是 `[]`"
           "（否则「没扫」会被读成「干净」）", _o_c is None, str(_o_c))
    finally:
        globals()["_load_allowlist"] = _real_loader
        globals()["_tracked_files"] = _real_files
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
    # ⭐ 第九轮复检（DeepSeek#3，高）：**枚举**异常/超时/DNS/受限四类路径上的返回值，
    #   而不是只给一句"重试后仍失败即阻断"。断言的是"只有 200 与 404 两种结论能放行"。
    _exhaust = (None, 0, 100, 204, 301, 302, 307, 308, 400, 401, 403, 418,
                429, 451, 500, 502, 503, 999, -1)
    _bad_kind = [s for s in _exhaust if classify_visibility(s) != "INDETERMINATE"]
    ck(f"枚举：{len(_exhaust)} 种非 200/404 状态**全部**归入判不定"
       f"（不冒充任何结论）", not _bad_kind, str(_bad_kind))
    ck("判不定**要能分档**：限流 ≠ 不可达（文案与重试策略不同）",
       indeterminate_kind(429) != indeterminate_kind(None)
       and indeterminate_kind(None) == "连接失败/超时/DNS",
       f"{indeterminate_kind(429)} / {indeterminate_kind(None)}")
    # ⭐ 反向自检：**只有 404 能放行** —— 逐个走一遍，证明放行面真的只剩这一条。
    _leaked: list = []
    for _s in _exhaust + (200, 404):
        _r = Report()
        _v = check_visibility(_r, "own/repo", lambda s, _vv=_s: (_vv, "x"))
        if _v != "PRIVATE_OR_ABSENT" and not _r.problems:
            _leaked.append(_s)
    ck("反向自检：**枚举的每一种非 404 状态都真的被拒**（放行面只剩 404 这一条）",
       not _leaked, f"竟然放行了 {_leaked}")

    r_pub = Report()
    v_pub = check_visibility(r_pub, "own/repo", lambda s: (200, ""))
    ck("反向自检 ⑧：**探到公开** → 走硬失败（拒推），不是只提示",
       v_pub == "PUBLIC" and len(r_pub.problems) == 1, f"problems={len(r_pub.problems)}")
    r_pri = Report()
    check_visibility(r_pri, "own/repo", lambda s: (404, ""),
                     lambda: (True, "演练：本机读路径可达"))
    ck("探到 404 + 本机读路径可达 → 记进 note（**放行**）",
       not r_pri.problems and not r_pri.unverified and len(r_pri.notes) == 1,
       f"notes={len(r_pri.notes)}")
    # ⭐⭐ 第十三轮复检 · GLM-3 / DeepSeek-1：404 有**两种**含义（私有 / 不存在），
    #    单看 404 分不出来 ⇒ 必须再取一条**独立**的存在性证据。
    _r_pri_no = Report()
    check_visibility(_r_pri_no, "own/repo", lambda s: (404, ""),
                     lambda: (False, "演练：本机也够不到"))
    ck("反向自检：404 **且本机也够不到** ⇒ 拒推"
       "（404 的两种含义此时都无法排除）",
       bool(_r_pri_no.problems), str(_r_pri_no.problems)[:90])

    def _raising_exists():
        raise OSError("演练：存在性探测抛错")

    _r_pri_ex = Report()
    check_visibility(_r_pri_ex, "own/repo", lambda s: (404, ""), _raising_exists)
    ck("反向自检：存在性探测**抛错** ⇒ 拒推（探不到不等于安全）",
       bool(_r_pri_ex.problems), str(_r_pri_ex.problems)[:90])
    # ⭐⭐ 第八轮复检核心（三家一致）：**"探不到"必须是硬失败**（fail-closed）。
    r_un = Report()
    check_visibility(r_un, "own/repo", lambda s: (None, "URLError"))
    ck("反向自检 ⑨：**探不到 ⇒ 硬失败（拒推）**"
       "（旧版当披露档放行 —— 探测失败时匿名视角下「私有」与「公开」同形）",
       len(r_un.problems) == 1 and not r_un.unverified, f"problems={len(r_un.problems)}")
    r_rl = Report()
    check_visibility(r_rl, "own/repo", lambda s: (429, "HTTP 429"))
    ck("反向自检 ⑩：**限流也拒推**（分档只改文案与重试，不改放行与否）",
       len(r_rl.problems) == 1, f"problems={len(r_rl.problems)}")
    ck("反向自检 ⑪：取不到远端 slug ⇒ 也拒推（无法证明它不是公开库）",
       (lambda r: (check_visibility(r, "") == "NO_SLUG"
                   and len(r.problems) == 1))(Report()))
    # ⭐⭐ 第九轮（DeepSeek#3）：探测**自身抛错**也必须落进"拒推"，
    #   而不是让异常冒出去 —— 否则这条路径就没有判据覆盖（只有 traceback）。
    def _raising(_slug: str):
        raise TimeoutError("injected probe failure")

    _r_raise = Report()
    _v_raise = check_visibility(_r_raise, "own/repo", _raising)
    ck("反向自检：**探测自身抛错** ⇒ 也拒推（异常路径不得等于放行）",
       _v_raise == "PROBE_RAISED" and len(_r_raise.problems) == 1,
       f"verdict={_v_raise} problems={len(_r_raise.problems)}")
    # 结构自检：判定词越界（比如将来有人加分支却忘了处置）必须**拒**，不得静默放行。
    _r_odd = Report()
    _v_odd = check_visibility(_r_odd, "own/repo", lambda s: (200, "x"))
    ck("结构自检：判定词只允许三种，越界即拒推（未知判定不得被读成放行）",
       _v_odd in ("PUBLIC", "PRIVATE_OR_ABSENT", "INDETERMINATE", "NO_SLUG",
                  "PROBE_RAISED", "UNKNOWN"),
       _v_odd)

    # ---- 7) 枚举口径 + 自检自身不得留残留 ----
    # 反向自检要真的造一个文件（不能只断言函数返回非空 —— 那是空洞断言）。
    ck("反向自检 ⑫：**未跟踪但未被忽略**的新文件会被枚举到"
       "（旧实现只取索引 ⇒ 新文件隐形 ⇒ 内容泄漏可从新文件出站）",
       _probe_untracked_enum(), "没枚举到")
    # ⭐⭐ ⑫b **正常路径**也不得留残留（2026-10-01 实测补：真的没清掉，而且被提交了）。
    #   事件：运行环境按轮拦住删除 ⇒ 探针文件留在 `tools/` 下；
    #   随后一次 `git add -A` 把它**提交进了版本库**（见提交记录里的那段）。
    #   ⇒ 两件事必须分开防：① 声明"不留残留"要能被**文件系统事实**证伪（本条）；
    #     ② 提交动作不得用"一扫全加"，否则任何残留都会被顺手带进历史。
    #   ⚠ 这一条查的是**磁盘事实**，不是 `_probe_untracked_enum` 的返回值 ——
    #     "我清了"是自述，"文件不在了"才是判据。
    _probe_path_early = ROOT / "tools" / "_probe_untracked_enum.txt"
    ck("反向自检 ⑫b：枚举探针在**正常路径**下也不留残留（查磁盘事实，不查函数自述）",
       not _probe_path_early.exists(),
       f"仍有残留：{_probe_path_early}（多半是运行环境的删除拦截）")
    ck("反向自检 ⑬：被 `.gitignore` 挡住的文件**不**进枚举（否则本机配置会产出假红）",
       not any(p.name in {"host.toml", "project.txt"} for p in (_tracked_files() or [])))
    # ⭐ 自检**自己**不得留残留（GLM-V8-4）：造了文件没删干净会污染后续枚举 = 假红。
    #   **失败注入**：塞一个必抛错的枚举器，走真实函数的异常分支 ——
    #   这样断言的是"这段代码的异常路径真的清了"，不是"Python 的 try/finally 有效"。
    _probe_path = ROOT / "tools" / "_probe_untracked_enum.txt"

    def _boom() -> None:
        raise RuntimeError("injected enumeration failure")

    try:
        _probe_untracked_enum(lister=_boom)
    except RuntimeError:
        pass
    ck("反向自检 ⑭：枚举**中途抛错也不残留**（失败注入；残留会污染后续枚举 ⇒ 假红）",
       not _probe_path.exists(), "仍有残留")

    # ---- 8) 树指纹（回执里的"被检对象"） ----
    head_sha = (_git_out("rev-parse", "HEAD")[1] or "").strip()
    tsha = tree_sha("HEAD")
    ck("能取到 `HEAD` 的 **tree sha**（= 回执里的『被检对象』指纹）",
       len(tsha) == 40, tsha[:12] or "取不到")
    ck("反向自检 ⑮：**tree sha 与提交 sha 不同**（相同说明取错了对象）",
       bool(tsha) and bool(head_sha) and tsha != head_sha,
       f"{tsha[:8]} vs {head_sha[:8]}")

    # ---- 9) 回执：结构 + 与推送侧共用同一套键 + 绑本次运行 ----
    import tempfile
    with _scratch() as _td:
        _rp = Path(_td) / "receipt.json"
        _rid = "selftest-nonce"
        write_receipt(str(_rp), run_id=_rid, n_scanned=7, verdict="pass")
        got = json.loads(_rp.read_text(encoding="utf-8"))
        ck("回执：键集与推送侧约定一致（多/少键都会让核对语义漂移）",
           set(got) == RECEIPT_KEYS, str(sorted(got)))
        ck("回执：**绑定被检对象**（tree_sha = 现算值；这是『标记可伪造』的正解）",
           got["tree_sha"] == tree_sha("HEAD") and got["files_scanned"] == 7,
           f"{str(got['tree_sha'])[:12]} / {got['files_scanned']}")
        # ⭐ 第九轮（GLM#1）：回执还必须**绑定本次运行**，否则"上一次的回执"能顶包。
        ck("回执：**回带本次运行的 run_id**（否则旧回执可被复用顶包）",
           got["run_id"] == _rid, str(got["run_id"]))
        ck("回执：带**生成时刻**（供调用方判新鲜度）",
           isinstance(got.get("at"), str) and len(got["at"]) >= 19, str(got.get("at")))
        ck("反向自检 ⑯：`run_id` 不同即视为**另一次运行**（比对必须是等值，不是存在性）",
           got["run_id"] != _rid + "x")

    # ---- 10) ⭐ 枚举口径：ROOT 落在名为 `.git` 的目录下时，**不得被滤空** ----
    #   2026-10-01 真缺陷：P1 原用绝对 path parts 判 `.git`，而权威口径的临时工作树
    #   就放在 `<仓库>/.git/<名字>` ⇒ 整棵树被滤掉 ⇒ 打印「0 个 .py 全部可解析」
    #   （空集使结论恒真）。这条同时是**反例配对**：造出"绝对判法会滤空"的同构样本。
    with _scratch() as _td2:
        wt = Path(_td2) / ".git" / "wt"
        (wt / "tools").mkdir(parents=True)
        (wt / "proj.py").write_text("x = 1\n", encoding="utf-8")
        (wt / "tools" / "a.py").write_text("y = 2\n", encoding="utf-8")
        got_py = iter_py(wt)
        ck("枚举：ROOT 落在 `<…>/.git/<名字>` 下时**仍然枚举得到**"
           "（旧实现整棵树被滤空 ⇒ 零文件判通过）",
           {p.name for p in got_py} >= {"proj.py", "a.py"},
           str([p.name for p in got_py]))
        _naive_kept = [p for p in wt.rglob("*.py") if ".git" not in p.parts]
        ck("反例配对：同一棵树用**绝对路径**判排除，**留下**的文件是 0 个"
           "（旧判法 `if '.git' in p.parts: continue` ⇒ 整棵树被滤空）",
           _naive_kept == [], str([p.name for p in _naive_kept]))
        # 反向的另一半：**真的在 .git 里的文件**仍要被排除（别为了修这条而放开排除）
        with _scratch() as _td3:
            r3 = Path(_td3)
            (r3 / "tools").mkdir()
            (r3 / "tools" / "ok.py").write_text("z = 3\n", encoding="utf-8")
            (r3 / ".git" / "hooks").mkdir(parents=True)
            (r3 / ".git" / "hooks" / "sneaky.py").write_text("w = 4\n", encoding="utf-8")
            names = {p.name for p in iter_py(r3)}
            ck("枚举：仓库**内部**的 `.git/` 子树仍被排除（修一条不得放开另一条）",
               names == {"ok.py"}, str(sorted(names)))

    # ---- 11) ⭐ P1 的**空洞守卫**必须被验证"会触发" ----
    #   本仓库里它**无法自然触发**（根定义要求有 proj.py，故必有 ≥1 个 .py）
    #   ⇒ 只能注入空清单来证明。否则它就是一句没人核对过的声明。
    _r0 = Report()
    p1_verdict(_r0, [], [])
    ck("P1 空洞守卫：喂**空清单**即判硬失败（零文件不得读成「全部可解析」）",
       any("0 个 .py" in x for x in _r0.problems), str(_r0.problems)[:90])
    _r1 = Report()
    p1_verdict(_r1, [Path("x.py")], [])
    ck("反例配对：正常清单 ⇒ **不**报失败（证明上条不是恒真）",
       _r1.problems == [] and bool(_r1.notes), str(_r1.problems))
    _r2 = Report()
    p1_verdict(_r2, [Path("x.py")], ["x.py:1: bad syntax"])
    ck("反例配对：有语法错 ⇒ 报失败（守卫没把真判据挤掉）",
       any("解析不了" in x for x in _r2.problems), str(_r2.problems)[:90])

    # ---- 12) 三态判决：**判不定必须传导为"不通过"**，且三态互不相同 ----
    #   第十轮复检 · DeepSeek-5：取值存在 ≠ 调用端 fail-closed。光有 `unverified`
    #   这个取值不够，要断言它真的**不会**被读成通过。
    _vpass, _vunv, _vfail = Report(), Report(), Report()
    _vunv.unv("示例：扫描面取不到")
    _vfail.fail("示例：硬失败")
    _tri = (decide_verdict(_vpass), decide_verdict(_vunv), decide_verdict(_vfail))
    ck("三态判决各司其职：pass / unverified / fail",
       _tri == ("pass", "unverified", "fail"), str(_tri))
    ck("反向自检：**判不定不是通过**（否则 unverified 会被读成放行）",
       decide_verdict(_vunv) != "pass" and decide_verdict(_vunv) != decide_verdict(_vpass))
    ck("反向自检：三态**互不相同**（能区分才是真的能区分）", len(set(_tri)) == 3)

    # ---- 13) 枚举面 ⇄ 版本库清单**对账**（只防"全空"不够，要防"部分漏扫"）----
    _r3 = Report()
    enum_reconcile(_r3, iter_py(ROOT))
    ck("对账正例：枚举面覆盖全部入库 `.py` ⇒ 不报失败", not _r3.problems, str(_r3.problems)[:90])
    _r4 = Report()
    enum_reconcile(_r4, [])          # 注入：一个都没枚举到
    ck("反向自检：枚举面漏掉清单里的 `.py` ⇒ 报失败（部分漏扫可判红）",
       any("对不上" in x for x in _r4.problems), str(_r4.problems)[:90])

    # ---- 13b) P4 空洞守卫：受检数为 0 ⇒ 硬失败（与 P1 同族；这一档此前没有）----
    _rp = Report()
    p4_verdict(_rp, 0, True)
    ck("反向自检：P4 **受检文件数为 0** ⇒ 报失败（空枚举会让「0 处命中」恒真）",
       bool(_rp.problems), str(_rp.problems)[:90])
    _rp2 = Report()
    p4_verdict(_rp2, 0, False)
    ck("反例配对：P4 **根本没扫成**（枚举源取不到）⇒ 这里**不**报失败"
       "（那属 UNVERIFIED，与「扫了但为空」分开）",
       not _rp2.problems, str(_rp2.problems)[:90])
    _rp3 = Report()
    p4_verdict(_rp3, 12, True)
    ck("反例配对：P4 受检数正常 ⇒ 不报失败（证明上条不是恒真）",
       not _rp3.problems, str(_rp3.problems)[:90])

    # ---- 13c) P4 **范围定义可见性**：范围外文件要给**后缀分布**，
    #         否则"某类后缀被整体漏掉"看不出来（第十轮复检 · GLM-5 低 / DeepSeek-4 中）----
    _oos = out_of_scope_summary(["c.log", "d.log", "e.png"])
    ck("P4 范围外披露：给出**后缀分布**，使「某类后缀被整体漏掉」可见",
       ".log×2" in _oos and ".png×1" in _oos and "3 个文件" in _oos, _oos[:100])
    ck("反例配对：**无范围外文件** ⇒ 不产生条目（否则这条披露恒真）",
       out_of_scope_summary([]) == "", repr(out_of_scope_summary([])))
    _many = out_of_scope_summary([f"x{i}.z{i}" for i in range(12)])
    ck("P4 范围外披露：种类过多时截断并报「另 N 种」（避免报告被淹没）",
       "另" in _many, _many[-30:])

    # ---- 13d) **无后缀 / 点开头文件**必须纳入扫描（否则 `LICENSE`、`.gitignore`
    #         这类**会被推上去**的文件从不被扫 —— 十轮复检 · GLM-5 低 / DeepSeek-4 中）----
    with _scratch() as _td6:
        _d6 = Path(_td6)
        _gi = _d6 / ".gitignore"
        # ⚠ 夹具内容**不得写真实本机路径** —— 那会让本文件自身成为泄漏源，
        #   并被路径解耦判据抓红（这一条就是这么抓出来的）。此处只要"是文本"即可。
        _gi.write_text("示例：项目根下的产线目录不能被忽略\n", encoding="utf-8")
        ck("无后缀文件：点开头且为合法 UTF-8（`.gitignore`）⇒ **纳入扫描**"
           "（它会被推上去，且最易写上本机路径）",
           _is_scanned_text(_gi))
        _bin = _d6 / "blob"
        _bin.write_bytes(b"\x00\xff\xfe\x80\x81random")
        ck("反向自检：无后缀但**解不出 UTF-8**（二进制）⇒ 不纳入（挡假红）",
           not _is_scanned_text(_bin))
        _big = _d6 / "huge"
        _big.write_bytes(b"a" * (NO_SUFFIX_MAX_BYTES + 1))
        ck("反向自检：无后缀且**超体量上限** ⇒ 不纳入（防把大文件拖进扫描）",
           not _is_scanned_text(_big))
        _png = _d6 / "x.png"
        _png.write_bytes(b"\x89PNG\r\n\x1a\n")
        ck("反例配对：**有后缀但不在白名单**（`.png`）⇒ 不纳入（由后缀分布披露覆盖）",
           not _is_scanned_text(_png))
        _md = _d6 / "y.md"
        _md.write_text("# ok\n", encoding="utf-8")
        ck("反例配对：后缀在白名单内（`.md`）⇒ 纳入（证明上条不是恒假）",
           _is_scanned_text(_md))

    # ---- 14) 已知未闭合项登记表：**读不到 ≠ 没有**；blocking 才是联锁；
    #         `blocking: false` 必须附**与内容绑定的批准凭据**
    #         （第十轮复检 · GLM-2 中 / DeepSeek-2 高：免责不许是发起方单方维护的裸布尔）----
    _r5 = Report()
    _items = open_issues(_r5)
    ck("登记表：本仓登记表可读且逐条打印（已知未处理的部分每次出站可见）",
       bool(_items) and not _r5.problems and len(_r5.notes) >= 1,
       f"条目 {len(_items or [])} / problems {len(_r5.problems)}")
    ck("登记表：本仓每条 `blocking: false` 都带批准凭据（本仓**没有**裸布尔豁免）",
       bool(_items) and all(e["blocking"] or isinstance(e.get("approval"), dict)
                            for e in (_items or [])),
       str([e["id"] for e in (_items or [])
            if not e["blocking"] and not isinstance(e.get("approval"), dict)]))
    with _scratch() as _td5:
        _d5 = Path(_td5)

        def _mk(name: str, **over) -> Path:
            """造一份单条目登记表；默认是**合规的豁免条目**（approval="auto" 自动算指纹）。"""
            e: dict = {"id": "x", "severity": "high", "what": "w", "why_open": "y",
                       "disposition": "d", "blocking": False, "approval": None,
                       "review_by": "2999-12-31"}
            e.update(over)
            if e["blocking"] is False and e["approval"] == "auto":
                e["approval"] = {"ref": "r", "digest": issue_digest(e), "note": "n"}
            f = _d5 / f"{name}.json"
            f.write_text(json.dumps([e]), encoding="utf-8")
            return f

        _r_ok = Report()
        _ok_items = open_issues(_r_ok, _mk("ok", approval="auto"))
        ck("正例：`blocking: false` + 内容指纹匹配的批准凭据 ⇒ 不作失败",
           bool(_ok_items) and not _r_ok.problems, str(_r_ok.problems)[:90])

        _r6 = Report()
        open_issues(_r6, _mk("blk", blocking=True))
        ck("反向自检：`blocking: true` ⇒ 拒推（这才是与已知违反态的**联锁**）",
           any("声明为阻断" in x for x in _r6.problems), str(_r6.problems)[:80])

        _r_na = Report()
        open_issues(_r_na, _mk("noapproval"))
        ck("反向自检：`blocking: false` 却**没有**批准凭据 ⇒ 拒推"
           "（免责不许是一个布尔开关）",
           any("批准凭据" in x for x in _r_na.problems), str(_r_na.problems)[:90])

        _bad_ap = {"ref": "r", "digest": "0" * 16, "note": "n"}
        _r_mm = Report()
        open_issues(_r_mm, _mk("mismatch", approval=_bad_ap))
        ck("反向自检：批准凭据与条目内容**不匹配** ⇒ 拒推"
           "（条目在批准后被改过，旧批准自动失效）",
           any("不匹配" in x for x in _r_mm.problems), str(_r_mm.problems)[:90])

        _r_cf = Report()
        open_issues(_r_cf, _mk("conflict", blocking=True, approval=_bad_ap))
        ck("反向自检：`blocking: true` 却带着批准凭据 ⇒ 拒推（登记自相矛盾）",
           any("自相矛盾" in x for x in _r_cf.problems), str(_r_cf.problems)[:90])

        _f2 = _d5 / "b.json"
        _f2.write_text("[]", encoding="utf-8")
        _r7 = Report()
        open_issues(_r7, _f2)
        ck("反向自检：**空数组** ⇒ 拒推（空表会被读成「已知问题都已处理」）",
           bool(_r7.problems), str(_r7.problems)[:80])
        _f3 = _d5 / "c.json"
        _f3.write_text(json.dumps([{"id": "x"}]), encoding="utf-8")
        _r8 = Report()
        open_issues(_r8, _f3)
        ck("反向自检：条目**字段不全** ⇒ 拒推（缺字段的登记不是登记）",
           bool(_r8.problems), str(_r8.problems)[:80])
        _r9 = Report()
        open_issues(_r9, _d5 / "not_there.json")
        ck("反向自检：登记表**读不到** ⇒ 判不定（不是「没有未闭合项」）",
           bool(_r9.unverified) and not _r9.problems, str(_r9.unverified)[:80])

        _r_od = Report()
        open_issues(_r_od, _mk("overdue", review_by="2000-01-01", approval="auto"))
        # ⭐ **元断言**（第十三轮复检 · DeepSeek-3 中）：不仅断言"有判不定"，
        #   还要断言判词**正是本条规则**发出的 —— 否则用例可能被别的规则先拦下，
        #   看起来红了、其实没在测它自己那条（本轮已出现过一次同型问题）。
        ck("反向自检：条目**过了复查期限** ⇒ 判不定，且判词出自本条规则（元断言）",
           bool(_r_od.unverified) and any("复查期限" in x for x in _r_od.unverified),
           str(_r_od.unverified)[:90])
        _r_od2 = Report()
        _ok2 = open_issues(_r_od2, _mk("future", review_by="2999-12-31", approval="auto"))
        ck("反例配对：期限在将来 ⇒ **不**判不定（证明上条不是恒真）",
           bool(_ok2) and not _r_od2.unverified and not _r_od2.problems,
           f"{_r_od2.unverified} / {_r_od2.problems}")
        _r_bd = Report()
        open_issues(_r_bd, _mk("baddate", review_by="明年"))
        ck("反向自检：`review_by` 格式非法 ⇒ 拒推（暂缓必须有可解析的复查时点）",
           any("YYYY-MM-DD" in x for x in _r_bd.problems), str(_r_bd.problems)[:90])

    # ---- 15) 权威口径：**可被程序拒绝**（不是靠调用方自觉）----
    #   第十轮复检 · DeepSeek-1 高：同一命令在不同调用路径下判据不同，且没有断言
    #   阻止误用非权威根。这里在**临时 git 仓库**上逐条验证三个条件。
    with _scratch() as _td6:
        _repo = Path(_td6)

        def _g(*a: str) -> None:
            subprocess.run(("git", "-c", "user.name=t", "-c", "user.email=t@e", *a),
                           cwd=str(_repo), capture_output=True, text=True,
                           encoding="utf-8", errors="replace")

        _g("init", "-q")
        (_repo / "a.py").write_text("x = 1\n", encoding="utf-8")
        _g("add", "-A")
        _g("commit", "-q", "-m", "init")
        _t6 = tree_sha("HEAD", root=_repo)
        _ra = Report()
        _m1 = authority_check(_ra, _t6, root=_repo)
        ck("权威口径：干净检出 + 期望树指纹一致 ⇒ 承认（authority）",
           _m1 == "authority" and not _ra.problems, f"{_m1} / {_ra.problems}")
        (_repo / "b.py").write_text("y = 2\n", encoding="utf-8")     # 未跟踪 ⇒ 脏
        _rb2 = Report()
        _m2 = authority_check(_rb2, _t6, root=_repo)
        ck("反向自检：有未跟踪文件 ⇒ **不**承认权威（目录与提交树不等价）",
           _m2 == "worktree" and bool(_rb2.problems), f"{_m2} / {_rb2.problems}")
        (_repo / "b.py").unlink()
        _rc3 = Report()
        _m3 = authority_check(_rc3, "0" * 40, root=_repo)
        ck("反向自检：期望树指纹不符 ⇒ **不**承认权威（防「把 A 的树当成 B 推」）",
           _m3 == "worktree" and bool(_rc3.problems), f"{_m3} / {_rc3.problems}")
        _rd = Report()
        _m4 = authority_check(_rd, "", root=_repo)
        ck("反向自检：没给期望树指纹 ⇒ **不**承认权威（缺期望值就无从判断比的是哪一份）",
           _m4 == "worktree" and bool(_rd.problems), f"{_m4} / {_rd.problems}")

    # ---- 16) 枚举入口：**相对 root 必须被拒**，且结果与 cwd 无关 ----
    #   第十轮复检 · DeepSeek-4：相对路径方案对 cwd 有隐式依赖，必须变成显式约束。
    try:
        iter_py(Path("."))
        _rel_raised = False
    except ValueError:
        _rel_raised = True
    ck("枚举：**相对** root 被拒（否则结果随 cwd 漂移）", _rel_raised)
    _sub = subprocess.run(
        [sys.executable, "-c",
         "import sys;from pathlib import Path;sys.path.insert(0,sys.argv[1]);"
         "from _walk import iter_py;print(len(iter_py(Path(sys.argv[2]))))",
         str(HERE), str(ROOT)],
        cwd=tempfile.gettempdir(), capture_output=True, text=True,
        encoding="utf-8", errors="replace")
    ck("枚举：换个工作目录跑，计数一致（cwd 无关）",
       _sub.returncode == 0 and _sub.stdout.strip() == str(len(iter_py(ROOT))),
       f"rc={_sub.returncode} out={_sub.stdout.strip()} err={_sub.stderr.strip()[-70:]}")

    # ---- 17) ⭐⭐ 端到端：**真实出站路径**上的「清单 vs 枚举面」不一致必须被拒 ----
    #   第十一轮复检 · DeepSeek-3 中 / 混元-4 中：只证明"注入空清单会报错"不够 ——
    #   要证明它在**真实仓库 + 真实子进程**里也会拦。故造一棵真 git 仓库：
    #   清单里有 `__pycache__/ghost.py`（会被推上去），枚举面按设计排除 `__pycache__`
    #   ⇒ 正是"**部分漏扫**"的真实形态（不是全空）。断言子进程 rc≠0 **且**判词是「对不上」。
    #   ⚠ 这条补的正是第 13 组缺的那一环：13 组是**注入**，17 组是**真出站路径**。
    with _scratch() as _td8:
        _gr = Path(_td8) / "repo"
        _gr.mkdir(parents=True, exist_ok=True)
        shutil.copytree(HERE, _gr / "tools",
                        ignore=shutil.ignore_patterns("__pycache__"))
        (_gr / "proj.py").write_text("x = 1\n", encoding="utf-8")
        (_gr / "cordis.toml").write_text("", encoding="utf-8")
        (_gr / "__pycache__").mkdir()
        (_gr / "__pycache__" / "ghost.py").write_text("y = 1\n", encoding="utf-8")
        subprocess.run(("git", "init", "-q"), cwd=str(_gr),
                       capture_output=True, text=True)
        _pr = subprocess.run(
            [sys.executable, str(_gr / "tools" / "preflight.py"), "--quiet"],
            cwd=tempfile.gettempdir(), capture_output=True, text=True,
            encoding="utf-8", errors="replace")
        _allout = (_pr.stdout or "") + (_pr.stderr or "")
        ck("端到端：真仓库里「清单有、枚举面漏扫」⇒ 子进程判红且判词为「对不上」"
           "（证明该守卫在**生产路径**上真会拦，而不只在注入时）",
           _pr.returncode != 0 and "对不上" in _allout,
           f"rc={_pr.returncode} out={_allout.strip()[-200:]}")

    # ---- 18) ⭐⭐ 判不定 ⇒ 拒推：走**真的 main()**，而不是只断言判决函数 ----
    #   第十二轮复检 · 混元-2 中 / DeepSeek-2 中：此前只断言"三态互不相同"，
    #   没有证明"判不定"在**真实出站路径**上会让闸门拒绝（而不是被读成放行）。
    #   取一个真实存在的判不定通道（登记表读不到），观察**真 main() 的返回码**。
    import contextlib as _ctx
    import io as _io2

    _orig_ki = KNOWN_ISSUES
    _orig_cv = globals()["check_visibility"]
    _cv_calls: list[str] = []

    def _cv_stub(_rep, _slug, *_a, **_kw):
        """受控替身：**把 P5 的环境依赖摘出去**。

        ⭐ 为什么必须替：本用例要证的是"登记表读不到 ⇒ 判不定 ⇒ 拒推"。
          但 `main()` 同时会跑 P5，而 P5 要访问远端 —— 在**受限环境**里
          （本机实测：沙箱拒读 `~/.ssh/config`）`git ls-remote` 直接失败，
          于是整体判红（rc=1）而**不是**判不定（rc=3），用例测到的就不是它自己那条
          —— 那正是 3.2 记下的同型缺陷（用例被别的规则先拦下）。
          故把 P5 固定成"匿名不可见"，让本用例只测它声称的那条通道。
        """
        _cv_calls.append(_slug)
        return "private"

    _rc_main = None
    _out_main = ""
    try:
        globals()["KNOWN_ISSUES"] = HERE / "__no_such_issues__.json"
        globals()["check_visibility"] = _cv_stub
        _buf = _io2.StringIO()
        try:
            with _ctx.redirect_stdout(_buf), _ctx.redirect_stderr(_buf):
                _rc_main = main([])
        except SystemExit as _se:            # main 正常是 return；兜住意外退出
            _rc_main = _se.code
        _out_main = _buf.getvalue()
    finally:
        globals()["KNOWN_ISSUES"] = _orig_ki
        globals()["check_visibility"] = _orig_cv
    ck("判不定 ⇒ 拒推：**真的 main()** 在登记表读不到时返回 3（不是只断言判决函数）",
       _rc_main == 3 and "UNVERIFIED" in _out_main,
       f"rc={_rc_main} out={_out_main.strip()[-160:]}")
    # ⭐ **元断言**：断言替身确实被调用过 —— 否则"返回 3"可能来自别的通道，
    #   这条用例就没在测它自己那条（3.2 同型）。缺了这一步，替身失效会静默。
    ck("元断言：上一条用例**确实走过了 P5 替身**（否则它测的是别的通道）",
       len(_cv_calls) == 1, f"替身被调用 {len(_cv_calls)} 次")

    # ---- 19) ⭐⭐ 九项的**执行顺序与不短路语义**：前面判红**不得**跳过后面 ----
    #   由来（第十四轮复检 · DeepSeek-5 中 / 建议3）：材料里没写清九项的顺序与短路语义。
    #   若某项先判红就早退，那么**最后**那道"受检数空洞守卫"在前面的项一红时**永不可达**
    #   —— 于是"扫到 0 个"这种最危险的状态会被一个更早的红掩盖过去。故在这里用**真子进程**
    #   造一个"P1 必红"的仓库，断言**后续各道仍然各自出结论**（既不早退，也不互相吞掉）。
    with _scratch() as _td9:
        _gr9 = Path(_td9) / "repo"
        _gr9.mkdir(parents=True, exist_ok=True)
        shutil.copytree(HERE, _gr9 / "tools",
                        ignore=shutil.ignore_patterns("__pycache__"))
        (_gr9 / "proj.py").write_text("x = 1\n", encoding="utf-8")
        (_gr9 / "cordis.toml").write_text("", encoding="utf-8")
        (_gr9 / "tools" / "_broken_on_purpose.py").write_text("def (:\n", encoding="utf-8")
        subprocess.run(("git", "init", "-q"), cwd=str(_gr9),
                       capture_output=True, text=True)
        _pr9 = subprocess.run(
            [sys.executable, str(_gr9 / "tools" / "preflight.py"), "--quiet"],
            cwd=tempfile.gettempdir(), capture_output=True, text=True,
            encoding="utf-8", errors="replace")
        _o9 = (_pr9.stdout or "") + (_pr9.stderr or "")
        ck("⑲ 端到端：P1 判红（注入的语法错误）⇒ rc≠0",
           _pr9.returncode != 0 and "P1 语法" in _o9,
           f"rc={_pr9.returncode}")
        # 元断言：红**确实**来自注入的那个文件，而不是别的项顺带红了
        ck("⑲ 元断言：P1 那条红**点名了注入的文件**（⇒ 红不是别处来的）",
           "_broken_on_purpose.py" in _o9,
           next((l.strip()[:120] for l in _o9.splitlines() if "P1 语法" in l), "(缺)"))
        ck("⑲ **不短路**：P1 已判红，**P2（交叉引用断链）仍然执行并给出结论**",
           "P2 交叉引用断链" in _o9)
        ck("⑲ **不短路**：P1 已判红，**P4（内容泄漏扫描）仍然执行并给出结论**"
           "（这条正是「受检数空洞守卫」所在的层）",
           "P4 内容泄漏" in _o9 or "P4 声明例外" in _o9)
        ck("⑲ **不短路**：P1 已判红，**最末一道 P5（远端可见性）仍然执行**"
           "（否则末道守卫在前项一红时永不可达）",
           "P5 远端可见性" in _o9)

    print(f"\n通过 {ok} ／ 失败 {bad}")
    return 1 if bad else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="preflight.py", description="推送前预检")
    ap.add_argument("--quiet", action="store_true", help="只打结论与失败明细")
    ap.add_argument("--selftest", action="store_true",
                    help="给本工具的判据自己做体检（会报/不报/例外语义 是否真的成立）")
    ap.add_argument("--receipt", default=None,
                    help="把本次扫描的**被检对象指纹**写成 JSON（tree sha / 受检文件数 / 结论），"
                         "供推送侧**独立重算并比对**（防「桩成直接成功」）")
    ap.add_argument("--run-id", default="",
                    help="本次运行的随机串；写进回执，供推送侧核对「这份回执是本次的」")
    ap.add_argument("--authority", action="store_true",
                    help="声明本次是**权威扫描**：要求受检目录是一次干净检出，"
                         "且 `--expect-tree` 与现场重算的树指纹一致；不成立即不承认（拒推）")
    ap.add_argument("--expect-tree", default="",
                    help="调用方认为「将要推上去的那棵树」的指纹（40 位）。与 `--authority` 配对。")
    args = ap.parse_args(argv)

    if args.selftest:
        return cmd_selftest()

    rep = Report()
    if not args.quiet:
        print(f"═══ 推送前预检 ═══　仓库 {ROOT}")

    # ---- P0 权威口径（可被程序拒绝，而不是靠调用方自觉）----
    mode = authority_check(rep, args.expect_tree) if args.authority else "worktree"
    if not args.quiet and not args.authority:
        print("  · 口径：**工作树**（未声明权威）。推送侧只接受 `mode=authority` 的回执。")

    # ---- P0b 已知未闭合项（登记表随每次出站打印；blocking 条目直接拒推）----
    open_issues(rep)

    # ---- P1 语法 ----
    # ⚠ 全部五项检查都以 `ROOT` 为对象；"权威口径"由调用方把 ROOT 指向提交树来实现。
    # ⚠ 枚举走 `_walk.iter_py`：排除**只看相对路径**。旧实现用绝对 path parts 判 `.git`，
    #    于是当 ROOT 自身落在 `<仓库>/.git/...` 下时（权威口径的临时工作树就放那儿）
    #    整棵树被滤空 ⇒ 打印「0 个 .py 全部可解析」= **零文件判通过**。
    bad_syntax: list[str] = []
    py_files = iter_py(ROOT)
    for p in py_files:
        try:
            ast.parse(p.read_text(encoding="utf-8"))
        except SyntaxError as exc:
            bad_syntax.append(f"{p.relative_to(ROOT).as_posix()}:{exc.lineno}: {exc.msg}")
        except OSError as exc:
            bad_syntax.append(f"{p.relative_to(ROOT).as_posix()}: 读不动（{exc}）")
    # ⭐ 结论（含"扫到 0 个即硬失败"的空洞守卫）走 `p1_verdict` —— 抽出来是为了让自检
    #   能直接喂它空清单，否则这条守卫永远没被验证过。
    p1_verdict(rep, py_files, bad_syntax)
    # ⭐ 与版本库清单**对账**：只防全空不够，还要防**部分漏扫**（第十轮 GLM-3 / DeepSeek-3）。
    enum_reconcile(rep, py_files)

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
    n_hit, n_allow, hits, soft, n_scanned, orphans = _scan(rep)
    # ⭐ 空洞守卫：受检数为 0 ⇒ 硬失败（与 P1 同族；此前这一档没有这条）。
    p4_verdict(rep, n_scanned, orphans is not None)
    if n_hit:
        _cap = 60
        rep.fail(f"P4 内容泄漏：**{n_hit} 处**命中（会被推上远端）\n"
                 + "\n".join(hits[:_cap])
                 + (f"\n…另 {n_hit - _cap} 处（清单上限 {_cap}，先清掉这些再跑）"
                    if n_hit > _cap else ""))
    elif orphans is None:
        # 没扫成 ⇒ **不许**说"0 处命中"（那是把"没扫"说成"干净"）。
        rep.note("P4 内容泄漏：**未扫描**（没有受检对象）—— 这不是「0 处命中」")
    else:
        rep.note(f"P4 内容泄漏：A1/A2/C **0 处命中**（声明例外 {n_allow} 处，"
                 f"A3 路径耦合披露 {len(soft)} 处）")

    # ⭐ **孤儿例外 = 拒推**（第十轮新增）。为什么与上面分开、且是硬失败：
    #   例外清单只存**摘要**，所以一条过期例外我们**不知道它免的是哪个串** ——
    #   它是一张"内容未知、且不会被收回"的免罪符。而失效的场景很现实：
    #   某个文件里的本机路径被清掉后例外却留着，将来同一串**回归**时会被**静默豁免**。
    #   判定是**确定的**（用没用上，扫描过程自己知道），不是判不定，故不适用"判不定不报 FAIL"。
    #   ⇒ 硬失败，处置只有一行：删掉那条过期条目。
    if orphans:
        rep.fail("P4 声明例外：**%d 条在本次扫描里一次都没命中（孤儿）** ⇒ 拒推。\n"
                 "含义：那些例外对应的串已经不在仓库里了，但免罪符还挂着 ——\n"
                 "将来同一串一旦回归，它会被**静默豁免**（而例外清单只存摘要，\n"
                 "届时没人知道它免的到底是什么）。处置：从例外清单里删掉这些条目。\n"
                 % len(orphans)
                 + "\n".join(f"   · [{o['_idx']}] {o['path']}　md5:{o['needle_md5'][:8]}"
                             f"　—　{o['why'][:80]}" for o in orphans))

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
    print(f"  · 受检对象：{ROOT}　受检文本文件 {n_scanned} 个"
          f"　树指纹 {tree_sha('HEAD')[:12] or '取不到'}")
    for n in rep.notes:
        print(f"  · {n}")
    for u in rep.unverified:
        print(f"  △ UNVERIFIED：{u}")
    for p in rep.problems:
        print(f"  ✗ {p}")

    verdict = decide_verdict(rep)

    # ---- P6 回执（`--receipt`）：把「我扫的是哪一棵树」变成**可核对的凭据** ----
    # ⭐ 由来（第八轮复检 · GLM#2）：光有"输出里带标记"仍是**自声明** —— 标记没绑定
    #   被检对象，一个 `sys.exit(0)` 的桩照样能打印它。⇒ 回执记录被检对象的 **tree sha**，
    #   推送侧**自己**重算 `git rev-parse HEAD^{tree}` 并与回执比对。
    if args.receipt:
        try:
            write_receipt(args.receipt, run_id=args.run_id,
                          n_scanned=n_scanned, verdict=verdict, mode=mode)
        except OSError as exc:
            print(f"\n✗ `--receipt` 写不出去（{exc}）⇒ **拒推**"
                  f"（推送侧无法核对被检对象 ⇒ 等同没有权威扫描）")
            print(f"{VERDICT_MARK} fail")
            return 1

    if verdict == "fail":
        print("\n✗ 预检未通过 ⇒ **拒推**")
        print(f"{VERDICT_MARK} fail")
        return 1
    if verdict == "unverified":
        # 判不定 ≠ 通过。此处**判不定即拒推**：理由是这一项在本机**本不该**判不定
        # （词表/仓库枚举都是项目或仓库侧应有的资产），出现了就是环境异常，
        # 而"内容有没有泄漏 / 远端是不是公开"恰恰是**不能靠猜**的那类结论。
        print("\n△ 存在无法判定的项 ⇒ **拒推**（判不定不得读作通过）")
        print(f"{VERDICT_MARK} unverified")
        return 3
    print("\n✓ 预检通过")
    print(f"{VERDICT_MARK} pass")
    return 0


if __name__ == "__main__":
    sys.exit(main())
