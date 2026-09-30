#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""每晚定时备份 —— 提交**能力仓库**的本地改动并推送到 GitHub 私有库。

**推什么、不推什么**：只推能力仓库这棵插件树（代码 + 判据参数 + 方法论）。
成片、参考图、参考音、BGM 这些**媒体**，以及队列/日志/锁/质检结果这些**运行态数据**，
都不进这个仓库 —— 能力要能被复用到别的项目，内容与运行记录跟着项目走。
这条约定不靠"记得别改错"，而是由 `guard_capability_repo()` 在每次推送前强制检查。

凭据：SSH Deploy Key（无口令 ed25519），经 `~/.ssh/config` 的 `Host github-prodline`
       别名走 ssh.github.com:443（本机 22 端口被封，443 端点实测可达）。

⚠ 2026-10-01 去项目化改名与迁移：
   · 能力仓库从 `<项目根>/<旧目录名>/` 迁到独立位置（**不再住在项目里**）
     —— 它是**通用产品**，不该住在某个项目里，更不该叫项目名。
   · SSH 别名与本地密钥名**均已改为不带项目名的通用名**（旧名一律弃用；
     改动只涉及本地文件名与别名，GitHub 上的 Deploy Key 按**公钥内容**绑定，无需重加）。
   · GitHub 仓库名需同步改为不带项目名的通用名（改名后 GitHub 会保留旧名重定向）。
   · 旧名 → 新名的**具体对照**不在本仓库留存（本仓库要能公开且不带项目特征），
     见项目侧记忆日志 `2026-10-01.md`。

设计要点（每条都对应一个真实踩过的坑）：
  1. **stdio 编码**：计划任务/重定向下子进程 stdout 会退化为 GBK(cp936)，
     打印 ⚠ / ✓ / ✗ 会抛 UnicodeEncodeError 直接崩掉整个脚本
     → import 后立刻 reconfigure(encoding="utf-8", errors="replace")。
  2. **中文路径**：`schtasks /TR` 按 GBK 解析 argv，中文路径必乱码
     → 本脚本置于纯 ASCII 路径，中文路径只出现在源码字符串里。
  3. **在写文件**：出片队列用 ffmpeg 直写目标路径，没有"先写临时再改名"的保护
     → 跳过 mtime 在 INFLIGHT_SEC 内的文件，避免把半截 mp4 提交进历史（下一晚再收）。
  4. **无变更不空提交**：否则仓库被垃圾 commit 撑大。
  5. **日志必须落盘**：绝不接 DEVNULL —— 「诊断信息比日志干净更重要」。
  6. **无人值守必须自己会拒绝**：指错仓库不会被任何人当场发现
     → 推送前检查能力标记 + 拒绝媒体文件（退出码 3）。

用法：
  python push.py              # 正常备份
  python push.py --dry-run    # 只报告将要提交/推送什么，不提交、不推送
  python push.py --status     # 只打印仓库与远端状态
  python push.py --health     # 判「离机备份还活着吗」（rc=0 才算健康；装机体检用）
  python push.py --selftest   # 给 --health 判据自己做体检（**改完判据必跑**）
"""

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

# ---- 跨宿主 stdio 编码加固（坑 1）-----------------------------------------
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# ---- 常量（中文路径只在这里出现，坑 2）-------------------------------------
# ⚠ 本脚本只推**能力仓库**，**不推项目仓库**。
#   项目仓库里有成片/参考图/配音等媒体，推上去既没必要也违背"GitHub 只放能力"的约定。
#   为了不靠"记得别改错"来保证这件事，下面加了 guard_capability_repo() **硬守卫**：
#   仓库标记缺失、或暂存区里出现任何媒体文件 → 直接拒绝，退出码 3。
#
# ⚠ 2026-10-01 路径变更：能力仓库已从 `<项目根>/<旧目录名>/` 迁到独立位置
#   （现名 `prodline-capability/`）—— 它现在是**与项目解耦的通用产品**，不再住在项目里。
#   守卫判据（下面那 4 个标记）不变。
#
# ⭐ **本脚本不写死仓库位置**，按下面顺序定位：
#     ① 环境变量 PRODLINE_CAPABILITY
#     ② **同目录的 `repo_path.txt`**（一行 = 能力仓库根；本机指针，**不进 git**）
#        —— 本工具**通常装在能力仓库之外**（本机就是如此），此时"向上找标记"必然找不到，
#           所以这个指针是**装机时唯一必需的本机配置**，别删。
#     ③ 向上逐级找"同时含 capability.py 与 cordis.toml"的那一级
#        （只有工具**住在仓库内**时才成立，如仓库存档副本）
#   ⇒ 三条都落空时**明确报"没定位到"**，由 main() 走"未定位"分支（rc=6）。
#
# ⚠⚠ 2026-10-01 V3 三模型复检（DeepSeek / GLM）指出一个**位置用错**的问题：
#     备份是**可用性**场景，"定位不到就拒绝"会让**当晚零备份**，
#     而这件事**在 push.log 里，没人会看** → 「静默断备数周」比"推到错地方"更容易发生。
#     ⇒ 本轮的处置**不是**改成"猜一个路径接着推"（猜错 = 把内容推到错的地方，
#        正是守卫存在的理由）；而是**把这个失败变成显式可见**：
#        · 醒目横幅打到 stdout（任务计划/日志采集都能看见）；
#        · 失败原因写进 `push_state.json`；
#        · 新增 `--health`：把"最近一次成功备份是多久以前"变成**可判定的退出码**，
#          由装机体检（bootstrap-verify）纳入硬失败 —— 这样"断备"就再也藏不住。
#     ⇒ 同时**区分两种失败**（V3 明确要求）：
#        · **没定位到**（装机时忘了配指针）→ rc=6，提示怎么补；
#        · **定位到了但不是能力仓库**（指针指错）→ rc=3，守卫拒绝。
HERE = Path(__file__).resolve().parent
LOG = HERE / "push.log"
STATE = HERE / "push_state.json"
POINTER = HERE / "repo_path.txt"


def _locate_repo() -> tuple[Path, str]:
    """返回 `(仓库路径, 来源)`；定位不到时返回 `(哨兵, "missing")`。"""
    env = os.environ.get("PRODLINE_CAPABILITY")
    if env:
        return Path(env).expanduser(), "env:PRODLINE_CAPABILITY"
    if POINTER.exists():
        text = POINTER.read_text(encoding="utf-8", errors="replace").strip()
        if text:
            return Path(text.splitlines()[0].strip()).expanduser(), "pointer:repo_path.txt"
    for p in Path(__file__).resolve().parents:
        if (p / "capability.py").exists() and (p / "cordis.toml").exists():
            return p, "walkup（工具住在仓库内）"
    return Path("<未定位：请设 PRODLINE_CAPABILITY 或在本目录放 repo_path.txt>"), "missing"


REPO, LOCATE_SOURCE = _locate_repo()
LOCATED = LOCATE_SOURCE != "missing"


def write_state(**kw) -> None:
    """把本次结果记进 `push_state.json`（原子替换；失败不影响主流程）。

    ⭐ 存在意义：让"备份有没有成功、上次是什么时候"变成**机器可读**的事实 ——
      否则唯一的线索是 push.log，而没人会主动去看。
    """
    try:
        cur = {}
        if STATE.exists():
            try:
                cur = json.loads(STATE.read_text(encoding="utf-8")) or {}
            except ValueError:
                cur = {"_corrupt": True}
        cur.update(kw)
        tmp = STATE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cur, ensure_ascii=False, indent=2, sort_keys=True),
                       encoding="utf-8")
        os.replace(tmp, STATE)
    except OSError:
        pass

OWNER = "self-creator"
REPO_NAME = "prodline-capability"      # ⚠ 若在 GitHub 上改了名，这里要同步改
REMOTE = "origin"
BRANCH = "main"
SSH_ALIAS = "github-prodline"          # 定义在 ~/.ssh/config（443 + 指定密钥）
REMOTE_URL = f"{SSH_ALIAS}:{OWNER}/{REPO_NAME}.git"

INFLIGHT_SEC = 180                     # mtime 在此秒数内视为"可能正在被写"（坑 3）
LOG_MAX_LINES = 4000

# 能力仓库必须有的标记（缺任一 → 说明 REPO 指错了地方）
CAPABILITY_MARKERS = ("capability.py", "kernel/context.py", "plugins", "cordis.toml")
# 一旦出现就说明"这不是能力仓库"的后缀
MEDIA_SUFFIXES = {
    ".mp4", ".mov", ".mkv", ".webm", ".avi",
    ".wav", ".mp3", ".m4a", ".flac", ".aac",
    ".jpg", ".jpeg", ".png", ".webp", ".psd", ".bmp",
    ".ttf", ".otf",
}


def guard_capability_repo(files: list[str]) -> str | None:
    """推之前自检：这真的是**只装能力**的那棵树吗？返回错误说明，或 None 表示通过。

    存在意义：本脚本的服务对象是"每晚无人值守自动推"。无人值守的脚本一旦指错仓库，
    不会有任何人当场发现 —— 所以它必须自己会拒绝。
    """
    missing = [m for m in CAPABILITY_MARKERS if not (REPO / m).exists()]
    if missing:
        return f"仓库缺能力标记 {missing} → 疑似 REPO 指向了错误的仓库"
    media = [f for f in files if Path(f).suffix.lower() in MEDIA_SUFFIXES]
    if media:
        shown = "、".join(media[:5])
        more = f"（另 {len(media) - 5} 个）" if len(media) > 5 else ""
        return f"暂存区含媒体文件：{shown}{more} → 能力仓库不收媒体"
    return None


def log(msg: str) -> None:
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line, flush=True)
    try:
        with LOG.open("a", encoding="utf-8", errors="replace") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def rotate_log() -> None:
    """日志只留尾部若干行，避免无限增长。"""
    try:
        if not LOG.exists() or LOG.stat().st_size < 2_000_000:
            return
        lines = LOG.read_text(encoding="utf-8", errors="replace").splitlines()
        LOG.write_text("\n".join(lines[-LOG_MAX_LINES:]) + "\n", encoding="utf-8")
    except OSError:
        pass


def git(*args: str, check: bool = False) -> subprocess.CompletedProcess:
    """在仓库目录跑 git。SSH 走 ~/.ssh/config 的别名，无需额外参数。"""
    env = dict(os.environ)
    # 🔴 2026-10-01 修（真缺陷，高严重度）：这里原本是 `str(Path.home()/".ssh"/"config")`，
    #    在 Windows 上得到**反斜杠**路径 `C:\\Users\\...\\.ssh\\config`。
    #    而 `GIT_SSH_COMMAND` 是由 **shell** 解析的 ⇒ 反斜杠被当**转义**吃掉，
    #    ssh 实际收到 `C:UsersAdministrator.sshconfig` ⇒
    #    `Can't open user config file ... fatal: Could not read from remote repository`。
    #    ⇒ **所有走 SSH 的 git 操作都会失败**（`ls-remote` / `push` 全在内）。
    #    后果：**每晚备份从未真正推送成功过**，而诊断信息只在 push.log 里。
    #    修法：用**正斜杠**（`as_posix()`）。实测四种写法只有反斜杠那份是坏的。
    env["GIT_SSH_COMMAND"] = ssh_command()
    env["GIT_TERMINAL_PROMPT"] = "0"           # 无人值守：绝不等待输入
    env["PYTHONIOENCODING"] = "utf-8"
    p = subprocess.run(("git",) + args, cwd=str(REPO), env=env,
                       capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if check and p.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} 失败 rc={p.returncode}\n{p.stdout}\n{p.stderr}")
    return p


def ensure_remote() -> None:
    """远端没配就自动配上（幂等）。"""
    cur = git("remote", "get-url", REMOTE)
    if cur.returncode != 0:
        git("remote", "add", REMOTE, REMOTE_URL, check=True)
        log(f"· 已配置远端 {REMOTE} → {REMOTE_URL}")
    elif cur.stdout.strip() != REMOTE_URL:
        log(f"· 远端已是 {cur.stdout.strip()}（与预期 {REMOTE_URL} 不同，保留现状）")


def staged_files() -> list[str]:
    p = git("diff", "--cached", "--name-only", "-z")
    return [f for f in p.stdout.split("\0") if f]


def unstage(paths: list[str]) -> None:
    if paths:
        git("restore", "--staged", "--", *paths)


def human(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f}{unit}" if unit != "B" else f"{n}B"
        n /= 1024
    return f"{n:.1f}GB"


def staged_size(paths: list[str]) -> int:
    total = 0
    for rel in paths:
        f = REPO / rel
        try:
            total += f.stat().st_size
        except OSError:
            pass
    return total


def cmd_status() -> int:
    log("=" * 60)
    log(f"仓库 {REPO}")
    head = git("log", "-1", "--format=%h %s")
    log(f"HEAD  {head.stdout.strip() or '(无提交)'}")
    url = git("remote", "get-url", REMOTE)
    log(f"远端  {url.stdout.strip() if url.returncode == 0 else '(未配置)'}")
    st = git("status", "--short", "--untracked-files=all")
    n = len([l for l in st.stdout.splitlines() if l.strip()])
    log(f"待提交 {n} 项")
    for line in st.stdout.splitlines()[:15]:
        log("   " + line)
    return 0


def ssh_command() -> str:
    """给 git 用的 SSH 命令。

    ⚠ **必须正斜杠**：这个值是交给 **shell** 解析的，Windows 反斜杠路径
      会被当**转义**吃掉（`C:\\Users\\x\\.ssh\\config` → `C:Usersx.sshconfig`），
      于是 ssh 读不到 config、认不出 `Host` 别名 ⇒ 所有 SSH 操作失败。
    """
    return "ssh -F " + (Path.home() / ".ssh" / "config").as_posix()


def local_head() -> str:
    """本地 HEAD 的完整 sha（拿不到返回空串）。"""
    p = git("rev-parse", "HEAD")
    return (p.stdout or "").strip() if p.returncode == 0 else ""


def remote_head() -> str:
    """远端该分支**真实**的 HEAD sha（拿不到返回空串）。

    ⚠ 用 `ls-remote` 而不是读 `origin/main` 这个**本地缓存引用**：
      本机从不 `fetch`，缓存引用可能严重滞后 → 拿它判"是否已同步"会**长期假绿**。
    """
    p = git("ls-remote", REMOTE, BRANCH)
    if p.returncode != 0:
        return ""
    for line in (p.stdout or "").splitlines():
        parts = line.split()
        if len(parts) >= 2:
            return parts[0].strip()
    return ""


def unpushed_files(remote_sha: str = "") -> list[str]:
    """**本地领先远端**的那批提交里改动过的文件（用于媒体守卫）。

    ⭐ 为什么必须有它：修掉"有未推送提交时跳过推送"之后，多了一条
      "直接推已有本地提交"的路径 —— 而**那些提交不在暂存区里**，
      只看暂存区的媒体守卫**对它们完全盲查**。
      ⇒ 若不补这一条，就是把"漏推"换成"**推了未经守卫的内容**"。

    `remote_sha` 拿不到时退回本地缓存的 `origin/main`：
    **宁可多列（守卫更严），不可少列**。
    """
    base = remote_sha or "origin/main"
    p = git("diff", "--name-only", f"{base}..HEAD")
    if p.returncode != 0:
        return []
    return [x.strip() for x in (p.stdout or "").splitlines() if x.strip()]


def cmd_health(max_days: float = 3.0) -> int:
    """把「离机备份还活着吗」变成**可判定的退出码**（装机体检据此报硬失败）。

    ⭐ 2026-10-01 V3 三模型复检（DeepSeek / GLM）：备份失败原本只写进 `push.log`，
      而**没人会主动去看** —— 「**静默断备数周**」比"某一晚没推成功"严重得多
      （这台机器是租的、D 盘到期清空，断供 = 代码没有异地副本）。
      ⇒ 本命令让它成为硬判据：**rc=0 才算"备份健康"**。

    退出码：`0`=健康 ｜ `1`=从未成功备份过 ｜ `2`=超过 max_days 天没成功过 ｜ `3`=无法判定（未定位/状态损坏/时间戳读不懂）

    ⚠ `1` 与 `3` 必须分开（"装了没跑"和"跑没跑成都不知道"是两件事，修法不同）：
      状态文件是**每次尝试都会写**的，所以"文件不存在" ≡ "这工具从没跑过" ≡
      **「从未成功备份过」是一个可判定的结论**（rc=1），不是"无法判定"（rc=3）。
      2026-10-01 自查发现旧版这两处是矛盾的：消息说"从未成功"，却返回 3。
    """
    if not LOCATED:
        print(f"✗ 仓库未定位（来源 {LOCATE_SOURCE}）→ 备份**根本没在跑**")
        print(f"  修法：往 {POINTER} 写一行「能力仓库根的绝对路径」，或设环境变量 PRODLINE_CAPABILITY")
        return 3
    if not STATE.exists():
        print(f"✗ 没有状态文件 {STATE.name} → 从未成功备份过（工具从未运行过）")
        return 1
    try:
        st = json.loads(STATE.read_text(encoding="utf-8"))
    except ValueError as exc:
        print(f"✗ 状态文件损坏（{exc}）→ 无法判定备份健康度（fail-closed）")
        return 3
    last = st.get("last_success")
    if not last:
        print(f"✗ 从未成功备份过（最近尝试 {st.get('last_attempt') or '无'}；"
              f"原因 {st.get('last_error') or '未知'}）")
        return 1
    age = _parse_age_days(last)
    if age is None:
        print(f"✗ 状态文件里的时间戳无法解析：{last!r}")
        return 3
    if age > max_days:
        print(f"✗ 最近一次成功备份在 {age:.1f} 天前（{last}），超过 {max_days:g} 天 → "
              f"**离机备份已断供**（代码目前只在这台机器上）")
        return 2
    print(f"✓ 备份健康：最近一次成功 {last}（{age:.1f} 天前）")
    return 0


def _parse_age_days(ts) -> float | None:
    """时间戳 → 距今多少天；认不出来返回 `None`（**不猜**）。

    ⚠ 这里**刻意比 `write_state` 宽松**：写方固定用 `%Y-%m-%d %H:%M:%S`，
      但"读方比写方严格"是自找的假红灯 —— 一个旧版本写下的 ISO 串会让
      `--health` 长期报"无法判定"，于是没人再看它。多认一种格式 = 少一个假红。
    """
    s = str(ts).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d", "%Y/%m/%d %H:%M:%S"):
        try:
            return (time.time() - datetime.strptime(s, fmt).timestamp()) / 86400.0
        except ValueError:
            continue
    return None


def _selftest_ahead(ck) -> None:
    """真造"本地 + 远端"两个仓库，验证**"本地领先远端"能被判出来**。

    ⭐ 这条自检的存在理由（2026-10-01 实测抓到的真缺陷）：
      旧版判"无变更"只看**暂存区**（= 有没有未提交的改动），**没看本地是否领先远端**。
      于是"**本地提交过了、但还没推上去**"会被判成"无变更（本地 == 远端）"而
      **直接跳过推送**，而且那一支还刷新 `last_success` ⇒ `--health` 报**健康**。
      ⇒ **带绿灯的静默断备**：每晚都"成功"，代码却永远上不去。
      这种缺陷**只在"干净工作树 + 有本地提交"这个组合下出现**，用真实仓库的
      当前状态碰不到（状态是变的）⇒ 必须**自己造出那个组合**。

    ⚠ 实测中还发现：`git push` 返回 0 不等于推上去了（可能是
      "Everything up-to-date"）⇒ 主流程已补"推送后比对远端真实 sha"。
    """
    import tempfile
    global REPO, REMOTE, BRANCH
    real = (REPO, REMOTE, BRANCH)
    d = tempfile.TemporaryDirectory()
    try:
        root = Path(d.name)
        bare, work = root / "remote.git", root / "work"
        if subprocess.run(("git", "init", "--bare", "-q", str(bare)),
                          capture_output=True).returncode != 0:
            print("  · 跳过（本机 git 不可用）")
            return
        subprocess.run(("git", "init", "-q", str(work)), capture_output=True)
        REPO, REMOTE, BRANCH = work, "origin", "main"
        ident = ("-c", "user.email=selftest@local", "-c", "user.name=selftest")
        subprocess.run(("git", "checkout", "-q", "-b", "main"), cwd=str(work),
                       capture_output=True)
        (work / "a.txt").write_text("v1\n", encoding="utf-8")
        git("add", "-A")
        git(*ident, "commit", "-q", "-m", "first")
        git("remote", "add", "origin", str(bare))
        git("push", "-q", "-u", "origin", "main")

        ck("刚推完：本地 HEAD == 远端（判为已同步）", local_head() == remote_head(),
           f"{local_head()[:8]} vs {remote_head()[:8]}")

        # ⭐ 造出真实故障场景：**工作树干净、但本地领先远端**
        (work / "b.txt").write_text("v2\n", encoding="utf-8")
        git("add", "-A")
        git(*ident, "commit", "-q", "-m", "second")
        ck("本地提交后：工作树干净（暂存区为空）", staged_files() == [], str(staged_files()))
        ck("**本地领先远端能被判出来**（旧版在这里判成'无变更'→ 永久漏推）",
           local_head() != remote_head(), f"{local_head()[:8]} == {remote_head()[:8]}")
        ck("未推送提交里的文件能被枚举出来（媒体守卫才不是盲查）",
           "b.txt" in unpushed_files(remote_head()), str(unpushed_files(remote_head())))

        git("push", "-q", "origin", "main")
        ck("补推之后：又回到已同步", local_head() == remote_head())
    finally:
        REPO, REMOTE, BRANCH = real
        d.cleanup()


def _selftest_guard(ck) -> None:
    """端到端真演练：**守卫前置 + 失败即中止 + 推送后用外部事实核对**。

    ⭐ 2026-10-01 第五轮复检（DeepSeek）：
      · "守卫是否**前置**到 push 之前、失败是否**中止** push" —— 若只是"检查后放行"，
        守卫失败不影响已执行的 push ⇒ **仍可能推未过守卫的内容**；
      · "断言必须来自**独立读到的外部事实**（如远端 sha），
        禁止用**被验证方自己写下的状态**作为断言依据"。
    ⭐ 复检（GLM）同向：无人值守通路必须**定期真跑一次端到端并核对远端 sha**，
      否则"SSH 坏路径导致从未推成功"这类问题会**一直没人发现**（本轮就是这样）。

    ⇒ 这里**真的**建一个裸库当远端、真的跑完整 `main()`：
      · 注入一个**媒体文件** → 必须 rc=3 且**远端 sha 不变**（不是空洞断言：
        因为我们确实调用了会推送的那条代码路径，只是它被拦下了）；
      · 再放行一次正常提交 → 必须 rc=0 且 `remote_head() == local_head()`
        （**外部事实**，不是读自己写的 last_success）。
    """
    import tempfile
    global REPO, REMOTE, BRANCH, STATE, LOCATED, LOCATE_SOURCE
    global log, rotate_log, ensure_remote
    real = (REPO, REMOTE, BRANCH, STATE, LOCATED, LOCATE_SOURCE)
    real_log, real_rotate, real_ensure = log, rotate_log, ensure_remote
    d = tempfile.TemporaryDirectory()
    try:
        root = Path(d.name)
        bare, work = root / "remote.git", root / "work"
        if subprocess.run(("git", "init", "--bare", "-q", str(bare)),
                          capture_output=True).returncode != 0:
            print("  · 跳过（本机 git 不可用）")
            return
        subprocess.run(("git", "init", "-q", str(work)), capture_output=True)
        REPO, REMOTE, BRANCH = work, "origin", "main"
        STATE = root / "push_state.json"
        LOCATED, LOCATE_SOURCE = True, "selftest"
        # 静音副作用：不写真实 push.log、不把远端改回 GitHub（否则演练会真的推到生产远端！
        # ⚠ 这一步是本自检能安全存在的前提，不是"为了好看"）。
        log = lambda *_a, **_k: None
        rotate_log = lambda: None
        ensure_remote = lambda: None
        subprocess.run(("git", "checkout", "-q", "-b", "main"), cwd=str(work),
                       capture_output=True)
        subprocess.run(("git", "config", "user.email", "selftest@local"), cwd=str(work),
                       capture_output=True)
        subprocess.run(("git", "config", "user.name", "selftest"), cwd=str(work),
                       capture_output=True)
        for m in CAPABILITY_MARKERS:                       # 让守卫**只因媒体**拒绝
            p = work / m
            if m == "plugins":
                p.mkdir(parents=True, exist_ok=True)
            else:
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("x\n", encoding="utf-8")
        (work / "README.md").write_text("v1\n", encoding="utf-8")
        git("add", "-A")
        git("commit", "-q", "-m", "first")
        git("remote", "add", "origin", str(bare))
        git("push", "-q", "-u", "origin", "main")
        base = remote_head()

        # ---- ① 静态顺序断言：守卫必须出现在 push 之前 ----
        import ast as _ast
        src = Path(__file__).read_text(encoding="utf-8")
        tree = _ast.parse(src)
        main_fn = next((n for n in tree.body
                        if isinstance(n, _ast.FunctionDef) and n.name == "main"), None)
        gl, pl, cl = [], [], []
        for n in _ast.walk(main_fn) if main_fn else []:
            if not (isinstance(n, _ast.Call) and isinstance(n.func, _ast.Name)):
                continue
            if n.func.id == "guard_capability_repo":
                gl.append(n.lineno)
            elif n.func.id == "git" and n.args and getattr(n.args[0], "value", None) == "push":
                pl.append(n.lineno)
            elif n.func.id == "git" and n.args and getattr(n.args[0], "value", None) == "commit":
                cl.append(n.lineno)
        ck("守卫调用出现在 `git commit` 与 `git push` **之前**（静态顺序断言）",
           bool(gl) and bool(pl) and bool(cl) and max(gl) < min(cl) and max(gl) < min(pl),
           f"guard@{gl} commit@{cl} push@{pl}")

        # ---- ② 失败注入：媒体文件必须被拦下，且**远端 sha 不变** ----
        mp4 = work / "shot.mp4"
        mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 128)
        old = time.time() - 3600                           # 避开"疑似在写"的跳过逻辑
        os.utime(mp4, (old, old))
        sys.argv = ["push.py"]
        rc_bad = main()
        ck("注入媒体 → 主流程 rc=3（守卫**中止**推送，而非'检查后照推'）",
           rc_bad == 3, f"rc={rc_bad}")
        ck("守卫拒绝后**远端 sha 未变**（真的没推上去 —— 来自外部事实，非自证）",
           remote_head() == base, f"{base[:8]} vs {remote_head()[:8]}")

        # ---- ③ 正向端到端：正常内容必须真推上去，且以**远端 sha** 为准 ----
        mp4.unlink()
        note = work / "notes.md"
        note.write_text("v2\n", encoding="utf-8")
        # ⚠ 必须把 mtime 拨老：刚写的文件会被"疑似正在被写"逻辑（坑 3）跳过，
        #   那样主流程会走"无变更（已同步）"分支并**正常返回 0** ——
        #   演练就成了**空洞断言**（rc=0 了，但其实什么都没推）。
        #   （第一版演练正是这样"通过"的，靠下面那条"远端确实前进了"才抓出来。）
        os.utime(note, (old, old))
        rc_ok = main()
        ck("正常内容 → 主流程 rc=0", rc_ok == 0, f"rc={rc_ok}")
        ck("推送后 **remote_head() == local_head()**（外部事实核对，不是读自己写的状态）",
           remote_head() == local_head() != "", f"{local_head()[:8]} vs {remote_head()[:8]}")
        ck("且远端确实前进了（防「空转也报 0」的空洞通过）",
           remote_head() != base, f"{base[:8]} vs {remote_head()[:8]}")
    finally:
        REPO, REMOTE, BRANCH, STATE, LOCATED, LOCATE_SOURCE = real
        log, rotate_log, ensure_remote = real_log, real_rotate, real_ensure
        d.cleanup()


def cmd_selftest() -> int:
    """**给健康判据自己做体检** —— 四态必须真的互不相同。

    ⭐ 2026-10-01 自查发现：上一轮"四态实测通过"是**假的**。当时的做法是
      `python push.py --health | head` 然后看 `$?` —— 而 `$?` 拿到的是
      **`head` 的退出码（恒 0）**，不是 python 的。⇒ 这条判据当时**一次都没有
      被真正验证过**，而它正是用来判"备份是否断供"的那个判据。
      （同型错误在本项目反复出现：**检查项本身没人检查**。）

    ⇒ 所以自检**必须在进程内直接拿返回值**，不许经过任何管道/子进程。
    """
    import contextlib
    import io
    import tempfile

    global LOCATED, LOCATE_SOURCE, STATE
    ok = bad = 0

    def ck(name: str, cond: bool, extra: str = "") -> None:
        nonlocal ok, bad
        if cond:
            ok += 1
            print(f"  ✓ {name}")
        else:
            bad += 1
            print(f"  ✗ {name}　{extra}")

    def probe() -> int:
        with contextlib.redirect_stdout(io.StringIO()):     # 吞掉判据自己的打印
            return cmd_health()

    real = (LOCATED, LOCATE_SOURCE, STATE)
    tmp = tempfile.TemporaryDirectory()
    try:
        STATE = Path(tmp.name) / "push_state.json"
        LOCATED, LOCATE_SOURCE = True, "selftest"

        ck("从未运行过（无状态文件）→ rc=1（可判定：一次都没成功过）", probe() == 1, f"rc={probe()}")

        STATE.write_text(json.dumps({"last_attempt": "2026-01-01 00:00:00"}), encoding="utf-8")
        ck("有状态但无 last_success → rc=1", probe() == 1, f"rc={probe()}")

        STATE.write_text(json.dumps(
            {"last_success": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}), encoding="utf-8")
        ck("刚成功过 → rc=0（健康）", probe() == 0, f"rc={probe()}")

        old = (datetime.now() - timedelta(days=9)).strftime("%Y-%m-%d %H:%M:%S")
        STATE.write_text(json.dumps({"last_success": old}), encoding="utf-8")
        ck("9 天没成功 → rc=2（断供）", probe() == 2, f"rc={probe()}")

        iso = (datetime.now() - timedelta(days=9)).strftime("%Y-%m-%dT%H:%M:%S")
        STATE.write_text(json.dumps({"last_success": iso}), encoding="utf-8")
        ck("ISO 格式时间戳也认（读方比写方宽松 ⇒ 少一个假红灯）", probe() == 2, f"rc={probe()}")

        STATE.write_text("{ 这不是合法 JSON", encoding="utf-8")
        ck("状态文件损坏 → rc=3（无法判定，fail-closed）", probe() == 3, f"rc={probe()}")

        STATE.write_text(json.dumps({"last_success": "不是时间"}), encoding="utf-8")
        ck("时间戳读不懂 → rc=3（不猜）", probe() == 3, f"rc={probe()}")

        LOCATED, LOCATE_SOURCE = False, "missing"
        ck("仓库未定位 → rc=3（并打印修法）", probe() == 3, f"rc={probe()}")

        # ⭐ 关键：四态**互不相同**才算"能区分"（否则报出来的码没有信息量）
        seen = set()
        for loc, payload in ((False, None),
                             (True, None),
                             (True, {"last_success": "不是时间"}),
                             (True, {"last_success": (datetime.now() - timedelta(days=30))
                                     .strftime("%Y-%m-%d %H:%M:%S")}),
                             (True, {"last_success": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})):
            LOCATED, LOCATE_SOURCE = loc, ("selftest" if loc else "missing")
            if payload is None:
                STATE.unlink(missing_ok=True)
            else:
                STATE.write_text(json.dumps(payload), encoding="utf-8")
            seen.add(probe())
        ck("五种情形给出 **≥4 个不同** 退出码（判据真的有分辨力，不是常量）",
           len(seen) >= 4, f"实际 {sorted(seen)}")
    finally:
        LOCATED, LOCATE_SOURCE, STATE = real
        tmp.cleanup()

    # ⭐ 「本地领先远端」必须可判（2026-10-01 修的真缺陷，见 _selftest_ahead 文档）
    _selftest_ahead(ck)

    # ⭐ 第五轮复检（DeepSeek / GLM）：端到端真演练 + 失败注入 + 外部事实断言。
    _selftest_guard(ck)

    # ⭐ SSH 命令里的 config 路径**不能有反斜杠**（会被 shell 当转义吃掉）
    #    —— 这正是"每晚备份从未真正推成功过"的根因，必须锁死。
    _sc = ssh_command()
    ck("SSH config 路径无反斜杠（反斜杠 → ssh 读不到 config → 所有 SSH 操作失败）",
       "\\" not in _sc, _sc)
    ck("SSH 命令指向 ~/.ssh/config", ".ssh/config" in _sc, _sc)

    # 真实连通性探测：**只校验返回值的形状**，不把"网络不通"算成自检失败
    #（网络断与判据坏是两回事，混在一起会制造假红）。
    _rh = remote_head()
    ck("若远端可达，解析出的必须是 40 位 sha（验证解析逻辑，不依赖网络）",
       (_rh == "") or (len(_rh) == 40 and all(c in "0123456789abcdef" for c in _rh)),
       _rh or "（远端当前不可达 → 本项跳过形状校验）")

    print(f"\n通过 {ok} ／ 失败 {bad}")
    return 1 if bad else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="只报告，不提交不推送")
    ap.add_argument("--status", action="store_true", help="只打印状态")
    ap.add_argument("--health", action="store_true",
                    help="判「离机备份还活着吗」（rc=0 才算健康；装机体检用）")
    ap.add_argument("--selftest", action="store_true",
                    help="给 --health 判据自己做体检（四态是否真的可分）")
    ap.add_argument("--max-days", type=float, default=3.0,
                    help="配合 --health：容忍的最大断供天数（默认 3）")
    args = ap.parse_args()

    # ⚠ 自检必须在**写真实状态之前**返回 —— 否则它会把生产用的 push_state.json 覆盖掉。
    if args.selftest:
        return cmd_selftest()

    rotate_log()
    if args.status:
        return cmd_status()
    if args.health:
        return cmd_health(args.max_days)

    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    write_state(last_attempt=stamp)

    if not LOCATED:
        # ⚠ 这一支**不是**"没变更所以跳过"，而是"**根本没跑**"。
        #   必须让它足够吵 —— 否则就是"静默断备"。
        log("!" * 62)
        log("✗✗ 仓库未定位 → 今晚**没有备份**（不是「无变更」，是「根本没跑」）")
        log(f"     来源：{LOCATE_SOURCE}")
        log(f"     修法：往 {POINTER} 写一行能力仓库根的绝对路径，"
            f"或设环境变量 PRODLINE_CAPABILITY")
        log("!" * 62)
        write_state(last_error="仓库未定位（缺 repo_path.txt / PRODLINE_CAPABILITY）")
        return 6

    if not (REPO / ".git").exists():
        log(f"✗ 不是 git 仓库：{REPO}（来源 {LOCATE_SOURCE}）")
        write_state(last_error=f"定位到的路径不是 git 仓库：{REPO}")
        return 2

    log("=" * 60)
    log(f"开始每晚备份（仓库由 {LOCATE_SOURCE} 定位）" + ("（dry-run）" if args.dry_run else ""))
    ensure_remote()

    # ---- 1) 暂存全部改动 ----
    git("add", "-A", check=True)
    files = staged_files()

    # ⭐⭐ 2026-10-01 修（真缺陷）：**"是否已同步"必须同时看两件事** ——
    #    ① 暂存区有没有东西（= 有未提交的改动）
    #    ② **本地 HEAD 有没有领先远端**
    #    旧版只看 ①，于是"**本地提交过了、但还没推上去**"会被判成
    #    "无变更（本地 == 远端）"而**直接跳过推送**；更糟的是那一支还会刷新
    #    `last_success` ⇒ `--health` 报**健康**。
    #    ⇒ 结果是「**带绿灯的静默断备**」—— 每晚都"成功"，代码却永远上不去。
    #      这比这个工具本来要防的问题更严重（原问题是"失败了没人知道"，
    #      这个是"成功了但其实没做"）。
    #    ⚠ 教训：上一轮我为了让"无变更"不报**假红灯**，给它加了刷新 `last_success`
    #      —— 只解决了假红，**没问过这一支究竟在断言什么**。修假红时若不同时问
    #      "这条分支的判据本身对不对"，就会把假红换成更危险的假绿。
    lh, rh = local_head(), remote_head()
    synced = bool(lh) and lh == rh
    if not files and synced:
        log("· 无变更（工作树干净，且本地 HEAD == 远端），备份视为已同步")
        # ⚠ 这里**也要**刷新 last_success：否则"仓库本来就没变"会被 --health
        #   误报成"断供"（**假红灯**一样会让人不再看它）。
        write_state(last_success=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    last_error="", head=lh, note="无变更（已同步）")
        return 0
    if not files and not synced:
        log(f"· 工作树干净，但**本地领先远端**（{rh[:8] or '未知'} → {lh[:8] or '未知'}）"
            f" ⇒ 有已提交未推送的内容，**必须推送**")

    # ---- 2) 摘掉"可能正在被写"的文件（坑 3）----
    now = time.time()
    inflight = []
    for rel in files:
        f = REPO / rel
        try:
            if now - f.stat().st_mtime < INFLIGHT_SEC:
                inflight.append(rel)
        except OSError:
            pass
    if inflight:
        unstage(inflight)
        files = staged_files()
        log(f"⚠ 跳过 {len(inflight)} 个疑似正在写入的文件（mtime < {INFLIGHT_SEC}s），下一晚再收：")
        for rel in inflight[:8]:
            log("     " + rel)
        if len(inflight) > 8:
            log(f"     …另 {len(inflight) - 8} 个")
    if not files and not synced:
        log("· 摘掉在写文件后无新改动；但仍有**已提交未推送**的内容 ⇒ 继续推送")
    elif not files:
        log("· 摘掉在写文件后无变更（工作树干净且已同步）")
        write_state(last_success=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    last_error="", head=lh, note="无变更（摘掉在写文件后）")
        return 0

    ahead = unpushed_files(rh) if not synced else []
    if ahead:
        log(f"· 另有 {len(ahead)} 个文件属于**已提交未推送**的提交（一并受守卫检查）")

    # ---- 2.5) 硬守卫：确认推的是能力仓库、且不含媒体 ----
    # ⚠ 受检集合 = 暂存区 ∪ **未推送提交里改动的文件** —— 后者同样会被推上去，
    #   漏掉它 = 让"直接推已有提交"这条路径绕过媒体守卫。
    verify = sorted(set(files) | set(ahead))
    verdict = guard_capability_repo(verify)
    if verdict:
        log(f"✗ 守卫拒绝：{verdict}")
        unstage(files)                      # 把暂存区退回，别让错误状态留在仓库里
        write_state(last_error=f"守卫拒绝：{verdict}")
        return 3
    log("· 守卫通过：这是能力仓库，被推内容里无媒体")

    if files:
        log(f"· 待提交 {len(files)} 个文件 / {human(staged_size(files))}")
    else:
        log("· 本次无新文件要提交（只推送本地已有的提交）")

    if args.dry_run:
        for rel in files[:20]:
            log("     " + rel)
        if len(files) > 20:
            log(f"     …另 {len(files) - 20} 个")
        if not synced:
            log(f"     （将推送本地提交 {rh[:8] or '未知'} → {lh[:8] or '未知'}，"
                f"{len(ahead)} 个文件受影响）")
        return 0

    # ---- 3) 提交（仅当有新的暂存内容）----
    if files:
        msg = f"chore(自动备份): {datetime.now():%Y-%m-%d %H:%M} · {len(files)} 个文件"
        c = git("commit", "-q", "-m", msg)
        if c.returncode != 0:
            log(f"✗ 提交失败 rc={c.returncode}\n{c.stdout}\n{c.stderr}")
            write_state(last_error=f"提交失败 rc={c.returncode}")
            return 4
        log(f"✓ 已提交：{msg}")

    # ---- 4) 推送 ----
    push = git("push", REMOTE, BRANCH)
    if push.returncode != 0:
        log(f"⚠ 常规 push 失败，尝试建立上游追踪…\n{push.stderr.strip()[:400]}")
        push = git("push", "-u", REMOTE, BRANCH)
    if push.returncode != 0:
        log(f"✗ 推送失败 rc={push.returncode}\n{push.stderr.strip()[:800]}")
        write_state(last_error=f"推送失败 rc={push.returncode}（本地已提交，只是没上去）")
        return 5
    for line in (push.stderr or push.stdout).splitlines():
        if line.strip():
            log("   " + line.strip())

    # ---- 4.5) 复核：**推送真的把远端推到本地这一版了吗**
    #      ⚠ 不看这一步就会重演刚修的那个错：`git push` 返回 0（例如
    #        "Everything up-to-date"）却被当成"备份成功"。
    #      ⇒ 判据用**远端真实 sha**（`ls-remote`），与本地 HEAD 逐个比对。
    now_head = local_head()
    after = remote_head()
    if not after or after != now_head:
        log(f"✗ 推送后核对失败：本地 {now_head[:8] or '未知'} ≠ 远端 {after[:8] or '未知'}"
            f" ⇒ **本次备份不算成功**（不刷新 last_success）")
        write_state(last_error=f"推送后核对失败：本地 {now_head[:8]} vs 远端 {after[:8] or '未知'}")
        return 5

    short = git("log", "-1", "--format=%h")
    # ⭐ 只有**推送并核对成功**才刷新 last_success —— `--health` 看的就是这个时间戳。
    write_state(last_success=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                last_error="", head=short.stdout.strip(),
                files=len(files), note=(f"含已提交未推送 {len(ahead)} 个文件" if ahead else "常规备份"))
    log(f"✓ 推送完成并核对一致，远端 {OWNER}/{REPO_NAME}#{BRANCH} 现为 {after[:8]}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:                      # 任何异常都要留痕，绝不静默
        # ⭐ 第五轮复检（DeepSeek）：关键失败**不能只写在日志文件里** ——
        #   日志是单向增长的长文件，没人主动看；而 `push_state.json` 是**体检会读**的地方。
        #   ⇒ 未捕获异常同样落进 last_error（--health / doctor 才看得见失败原因）。
        log(f"✗ 未捕获异常：{type(exc).__name__}: {exc}")
        try:
            write_state(last_error=f"未捕获异常 {type(exc).__name__}: {exc}")
        except Exception:                         # noqa: BLE001 —— 连状态都写不了时，
            log("✗ 连 push_state.json 都写不进去（磁盘/权限问题？）")   # 至少别静默
        sys.exit(1)
