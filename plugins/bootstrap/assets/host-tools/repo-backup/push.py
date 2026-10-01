#!/usr/bin/env python
# -*- coding: utf-8 -*-
# regression: selftest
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
import ast
import atexit
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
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


def read_state() -> dict:
    """读回 `push_state.json`。读不到/坏掉 → 空 dict（**不猜**、不抛）。"""
    try:
        data = json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


# ⭐ 停线标记的键名（写在 `push_state.json` 里）。
#   由来（第九轮复检 · DeepSeek#5 / GLM#2，中）：回滚**失败**时那段没过闸的内容会留在
#   本地历史 → **之后每一次**权威复核都必拒。此时若无人值守链路继续跑，就只是每晚
#   重复失败一次，而且没人会注意到 —— 这正是"看起来还在备份、其实早已停摆"。
#   ⇒ 把"持续失败"变成**显式停线**：置位后**阻断后续运行**，必须人工处置并 `--unblock`。
BLOCK_KEYS = ("blocked", "blocked_reason", "blocked_at")

OWNER = "self-creator"
REPO_NAME = "prodline-capability"      # ⚠ 若在 GitHub 上改了名，这里要同步改
REMOTE = "origin"
BRANCH = "main"
SSH_ALIAS = "github-prodline"          # 定义在 ~/.ssh/config（443 + 指定密钥）
REMOTE_URL = f"{SSH_ALIAS}:{OWNER}/{REPO_NAME}.git"

INFLIGHT_SEC = 180                     # mtime 在此秒数内视为"可能正在被写"（坑 3）
LOG_MAX_LINES = 4000

# ---- egress 安全（第六轮复检 DeepSeek#1，高）--------------------------------
# ⚠ 本脚本是**无人值守**的：它每晚自己决定把内容推到哪儿。
#   所以"远端是谁"必须由**白名单**决定，而不是"远端配置里写的是什么就是什么"。
#   三类现实风险，逐一封口（每一条都配了反向自检，见 _selftest_guard ④）：
#     ① **选项注入**：URL 以 `-` 开头时，git/ssh 会把它当**参数**（而非主机）解析，
#        例如 `-oProxyCommand=...` 可直接变成任意命令执行。
#     ② **推错地方**：远端被改成别的仓库 ⇒ 内容泄漏到非预期位置。
#        故要求 URL 的路径**必须与 OWNER/REPO_NAME 一致** ——
#        这原本只是源码里的一句注释（"改名了记得同步改"），注释不会被强制执行，
#        现在它是一条**断言**。
#     ③ **凭据索要通道**：http(s) 远端会在无人值守时索要用户名/口令（挂住或泄凭据）。
#        本工具只走 SSH（Deploy Key），别的协议一律拒绝。
ALLOWED_REMOTE_HOSTS = frozenset({"github.com", "ssh.github.com"})
ALLOWED_SSH_ALIASES = frozenset({SSH_ALIAS})
EXPECTED_REMOTE_PATH = f"{OWNER}/{REPO_NAME}.git"
# 生产默认：**不接受本地路径 / file:// 作为远端**。
# 演练需要它（临时裸库当远端），但那是**显式传参**开出来的，不是改这个默认值。
ALLOW_LOCAL_REMOTE = False

# ⭐ 推送前预检**必须**在输出里带的判据标记（与 `tools/preflight.py` 的 `VERDICT_MARK` 同值）。
#    ⚠ 同一条事实只允许一处定义、但**跨进程**无法共享常量，故此处是"跨进程的契约值"：
#      两边都得改才行 —— 所以这条本身也要有断言（见自检里"桩掉预检"那一组）。
PREFLIGHT_MARK = "PREFLIGHT-VERDICT"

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
    """远端没配就自动配上（幂等）。

    ⚠ 这里**只负责"配得上"**，不负责"配得对" —— 后者是 `guard_remote_url()`
      的职责，且在**每次推送前**都对**实际生效的 URL** 复核一遍。
      （旧实现遇到"远端已存在但与预期不同"就 `保留现状` 并只写一行日志 ⇒
        远端被改成别处时无人值守路径**照样推**，这属于 egress 漏洞。）
    """
    cur = git("remote", "get-url", REMOTE)
    if cur.returncode != 0:
        git("remote", "add", REMOTE, REMOTE_URL, check=True)
        log(f"· 已配置远端 {REMOTE} → {REMOTE_URL}")
    elif cur.stdout.strip() != REMOTE_URL:
        log(f"· 远端已是 {cur.stdout.strip()}（≠ 预期 {REMOTE_URL}，将由 egress 守卫裁决）")


def effective_remote_url() -> str:
    """实际会用的远端 URL（**推送前复核用的就是它**，不是常量）。"""
    p = git("remote", "get-url", REMOTE)
    return (p.stdout or "").strip() if p.returncode == 0 else ""


def parse_remote(url: str) -> tuple[str, str, str]:
    """把远端 URL 拆成 `(形态, 主机, 路径)`；形态 ∈ `alias|ssh|local|invalid`。

    ⚠ 刻意**不抛异常、不做猜测**：认不出来就返回 `invalid`，由调用方 fail-closed。
      这比"尽力解析"安全 —— 解析歧义正是注入的入口。
    """
    u = (url or "").strip()
    if not u:
        return "invalid", "", ""
    # 控制字符/空白/引号一律拒绝：这些是把多个参数塞进一个 URL 的经典手法
    if any(c.isspace() or ord(c) < 0x21 for c in u) or '"' in u or "'" in u:
        return "invalid", u, ""
    # `-` 开头 ⇒ 会被 git/ssh 当**选项**解析（选项注入）
    if u.startswith("-"):
        return "invalid", u, ""
    if "://" in u:
        scheme, rest = u.split("://", 1)
        if scheme.lower() != "ssh":
            # http/https/git/file 等一律不走（会索要凭据或本地兜底）
            return "invalid", u, ""
        rest = rest.lstrip("/")
        host_part, _, path = rest.partition("/")
        host = host_part.split("@")[-1].split(":")[0].lower()
        return ("ssh" if host else "invalid"), host, path
    if ":" in u:
        head, _, tail = u.partition(":")
        host = head.split("@")[-1].lower()
        if not host or "/" in head or "\\" in head:
            return "invalid", u, ""
        if tail.startswith(("/", "\\")) or tail.startswith("//"):
            # `C:\...` / `//server/share` / `/abs/path` ⇒ 本地路径，不是 scp 形式
            return "local", u, tail
        return ("alias" if host in ALLOWED_SSH_ALIASES else "ssh"), host, tail
    return "local", u, u


def guard_remote_url(url: str, *, hosts=None, aliases=None, want_path=None,
                     allow_local=None) -> str | None:
    """**egress 守卫**：这个远端 URL 可以推吗？返回拒绝原因，或 None 表示放行。

    ⚠ 参数是**依赖注入**而不是"开关"：默认值就是生产白名单，演练显式传入自己的
      允许集。这样"演练能过"与"生产 fail-closed"是两件**同时成立**的事，
      不存在"演练把守卫关掉"的窗口（反向自检见 `_selftest_guard` ④）。
    """
    hosts = ALLOWED_REMOTE_HOSTS if hosts is None else frozenset(hosts)
    aliases = ALLOWED_SSH_ALIASES if aliases is None else frozenset(aliases)
    want_path = EXPECTED_REMOTE_PATH if want_path is None else want_path
    allow_local = ALLOW_LOCAL_REMOTE if allow_local is None else allow_local

    kind, host, path = parse_remote(url)
    if kind == "invalid":
        return (f"远端 URL 不合法或含被禁字符（空白/控制字符/引号/以 `-` 开头/协议非 ssh）："
                f"{url[:120]!r} ⇒ **拒绝推送**（选项注入与凭据索要通道都从这里进来）")
    if kind == "local":
        if not allow_local:
            return (f"远端是本地路径/文件（{url[:120]!r}）而生产默认**不接受** ⇒ 拒绝推送"
                    f"（本工具的唯一远端应经 SSH 别名）")
        p = Path(url)                      # ⚠ 用**原始整串**判绝对性：
        #   `parse_remote` 对 `C:\...` 会把盘符当前缀拆掉（那是 scp 形式的启发式），
        #   拿拆剩的 `\Users\...` 去判绝对性 ⇒ 在 Windows 上恒为"非绝对" ⇒ 必然误拒。
        #   （这正是本段自检第一次跑就抓到的假红。）
        if not (p.is_absolute() or p.drive or url.startswith(("\\\\", "//"))):
            return f"本地远端必须是**绝对路径**（相对路径会随 CWD 漂移）：{url[:120]!r}"
        return None
    if kind == "alias":
        if host not in aliases:
            return f"SSH 别名 {host!r} 不在允许清单 {sorted(aliases)} ⇒ 拒绝推送"
    elif host not in hosts:
        return f"远端主机 {host!r} 不在允许清单 {sorted(hosts)} ⇒ 拒绝推送（防推到非预期主机）"

    got = path.lstrip("/")
    want = want_path.lstrip("/")
    if got not in (want, want[:-4] if want.endswith(".git") else want):
        return (f"远端路径 {got!r} ≠ 预期的 {want!r} ⇒ 拒绝推送"
                f"（远端若真的改了名，请同步改本脚本的 OWNER/REPO_NAME 常量，"
                f"而不是放宽这条判据）")
    return None


def ssh_config_blocks(text: str) -> dict:
    """把 `~/.ssh/config` 的**正文**解析成 `{别名: {小写键: 值}}`（多别名的 Host 行共享同一块）。

    ⭐ 本函数**只做解析、不负责读文件**（2026-10-01 改）。
      旧版自己读文件，且把 `OSError` **静默吞掉**返回空字典 ——
      于是"**读不到**配置"和"配置**里没有**这个别名"在下游**长得一模一样**，
      守卫报出来的是后者（"没有 Host 块，现有别名：[]"），属**误诊断**：
      照它去改配置，改半天也不会好，因为真因是权限 / 沙箱 / 杀软拦了读。
      读到不到与没配置的**处置完全不同**，必须在上游就分开。
    """
    blocks: dict[str, dict] = {}
    cur: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 1)
        if len(parts) < 2:
            continue
        key, val = parts[0].lower(), parts[1].strip()
        if key == "host":
            cur = [a for a in val.split() if a != "*"]
            for a in cur:
                blocks.setdefault(a, {})
        else:
            for a in cur:
                blocks.setdefault(a, {})[key] = val
    return blocks


def guard_ssh_setup(*, hosts=None, cfg_path=None, reader=None) -> str | None:
    """**SSH 通道守卫**：别名、主机、身份、主机密钥是否都落到了实处？

    ⭐ 为什么不是"在命令行上加一堆 `-o`"：`~/.ssh/config` 里已经声明了
      `StrictHostKeyChecking` / `IdentitiesOnly`；**再在命令行抄一遍 = 同一个事实两处定义**，
      两处早晚不一致，而不一致时**没人知道哪处生效**。⇒ 本函数只做一件事：
      **读 config，断言它确实声明了这些**（把"配置里应该有"变成可执行检查）。
      命令行上只补 config 里**没有**、且与"无人值守"直接相关的两项
      （`BatchMode=yes` 禁止任何交互提示、`ConnectTimeout` 禁止无限挂住）。

    ⭐⭐ **"读不到" ≠ "没配置"**（2026-10-01 实测补）：
      受限运行环境里 `~/.ssh/config` 会被拒读（沙箱 / 杀软 / 权限），
      此时**绝不能**报成"配置里没有这个别名" —— 那是**误诊断**，
      会把人送去改一份本来就正确的配置。本函数因此把三条路径分开报：
        · 文件**看不见**（存在性判断为否，且父目录也不可列举）→ 说"看不见"；
        · 文件**在但读不到**（OSError）→ 说"读不到"，并点明与"没配置"的处置不同；
        · 文件**读到了但缺块 / 缺项** → 才是真正的配置问题。
      三者**都拒绝推送**（fail-closed：判不了不等于配好了），只是诊断不同。
    """
    hosts = ALLOWED_REMOTE_HOSTS if hosts is None else frozenset(hosts)
    cfg = Path(cfg_path) if cfg_path is not None else (Path.home() / ".ssh" / "config")
    reader = reader or (lambda p: p.read_text(encoding="utf-8", errors="replace"))

    if not cfg.exists():
        ssh_dir = cfg.parent
        try:
            listable = ssh_dir.exists() and any(ssh_dir.iterdir())
        except OSError:
            listable = False
        if not listable:
            return (f"看不到 {cfg}，且 `{ssh_dir}` 也读不动 ⇒ **无法确认** SSH 是否配过"
                    f"（⚠ 这可能是**权限 / 沙箱 / 杀软**挡着，不等于「没配置」）。"
                    f"⇒ 拒绝推送（判不了不等于配好了）")
        return (f"{cfg} 不存在（`{ssh_dir}` 可以列举、里面没有 config）"
                f" ⇒ SSH 别名无法解析，所有 SSH 操作都会失败（拒绝推送）")

    try:
        text = reader(cfg)
    except OSError as exc:
        return (f"{cfg} **读不到**（{type(exc).__name__}）⇒ **无法确认** SSH 别名是否已配置。"
                f"⚠ 注意这是**读不到**、**不是**「配置里没有」—— 两者处置不同："
                f"前者查权限 / 沙箱 / 杀软（本机实测会被沙箱拒读），后者才是去补配置。"
                f"⇒ 拒绝推送（判不了不等于配好了）")

    blocks = ssh_config_blocks(text)
    b = blocks.get(SSH_ALIAS)
    if not b:
        return (f"`~/.ssh/config` **已读到**（解析出 {len(blocks)} 个别名），"
                f"但没有 `Host {SSH_ALIAS}` 块 ⇒ 远端别名解析不到"
                f"（现有别名：{sorted(blocks)[:6]}）")
    hn = (b.get("hostname") or "").lower()
    if not hn:
        return f"别名 {SSH_ALIAS} 未写 HostName ⇒ 会去连字面主机名 `{SSH_ALIAS}`（拒绝推送）"
    if hn not in hosts:
        return f"别名 {SSH_ALIAS} 的 HostName={hn!r} 不在允许清单 {sorted(hosts)} ⇒ 拒绝推送"
    if not b.get("identityfile") and not b.get("identitiesonly"):
        return (f"别名 {SSH_ALIAS} 既没 IdentityFile 也没 IdentitiesOnly "
                f"⇒ 身份来源不确定（可能用到非预期的密钥）")
    if (b.get("stricthostkeychecking") or "").lower() not in ("yes", "accept-new"):
        return (f"别名 {SSH_ALIAS} 的 StrictHostKeyChecking="
                f"{b.get('stricthostkeychecking')!r} ⇒ 主机密钥可能不被校验（MITM 面）")

    # 主机密钥必须**已经固定过一次**：否则首次连接是 TOFU，而无人值守的 TOFU
    # 等于"第一次连到谁就是谁"，无从发现。
    kh = Path.home() / ".ssh" / "known_hosts"
    if not kh.exists():
        try:
            kh_listable = any((Path.home() / ".ssh").iterdir())
        except OSError:
            kh_listable = False
        if not kh_listable:
            return (f"看不到 {kh}，且 `~/.ssh` 也读不动 ⇒ **无法确认**主机密钥是否已固定"
                    f"（⚠ 可能是**权限 / 沙箱 / 杀软**挡着，不等于「没固定过」）。拒绝推送")
        return f"{kh} 不存在 ⇒ 从未校验过 {hn} 的主机密钥（拒绝推送）"
    try:
        kh_text = kh.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return (f"{kh} **读不到**（{type(exc).__name__}）⇒ **无法确认**主机密钥已固定"
                f"（⚠ 读不到 ≠ 没固定）。拒绝推送")
    port = (b.get("port") or "").strip()
    wanted = (f"[{hn}]:{port}" if port else hn)
    if wanted not in kh_text and hn not in kh_text:
        return (f"known_hosts 里没有 {wanted} 的条目 ⇒ 主机密钥未固定（拒绝推送）。"
                f"修法：先手动 `ssh -F {cfg.as_posix()} {SSH_ALIAS}` 确认指纹")
    return None


def _bare_count(repo: Path) -> int:
    """裸库里**可达提交数** —— 用作"远端真的动过/没动过"的第二个外部事实。

    ⭐ 只比 HEAD sha 仍属"单点观测"：`push --force`、tag、别的分支都可能改变对象图
      而不改变该分支 HEAD。计数是**另一个维度**的物理副作用，两者同时成立才说明
      这次 push 真的没发生 / 真的发生了。取不到返回 -1（**不猜**）。
    """
    p = subprocess.run(("git", "-C", str(repo), "rev-list", "--count", "--all"),
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    try:
        return int((p.stdout or "").strip())
    except (TypeError, ValueError):
        return -1


# 回执的**唯一合法键集**（与 `tools/preflight.py` 的 `RECEIPT_KEYS` 同值）。
# ⚠ 这是"跨进程的契约值"：两边都得改才行 —— 故它在自检里有对应断言。
PREFLIGHT_RECEIPT_KEYS = frozenset({"run_id", "tree_sha", "files_scanned",
                                    "verdict", "mode", "at",
                                    "check_order", "short_circuit"})
# 回执的**最大可接受年龄**（秒）。由来（第九轮复检 · GLM#1）：只绑"被检对象"不够 ——
# 若权威层异常被吞、以 0 退出且没写回执，而调用方又复用了**上一次**的回执文件，
# 三条校验会全部命中。⇒ 每次运行用新路径 + 回执必须回带本次的 `run_id` + 校验时间戳。
# 900s 远大于一次预检的耗时，同时把"拿旧回执顶包"挡在门外。
# ⚠ 依据与可调性（第十轮复检 · DeepSeek-7 低）：一次预检实测在**秒级到几十秒**，
#   900s ≈ 15~100 倍余量；它同时要覆盖"预检跑完 → 本轮其它检查 → 走到核对"这段。
#   若本机有时钟回拨等合法异常，可用 `PRODLINE_RECEIPT_MAX_AGE` 覆盖（但不该长期放宽）。
RECEIPT_MAX_AGE_DEFAULT = 900.0
# ⭐⭐ **硬上限：环境变量不得突破**（第十一轮复检 · GLM-3 低）。
#   由来：上一版 `RECEIPT_MAX_AGE = float(os.environ.get(...) or 900.0)` 把**可调**
#   做成了**无界可调** —— `PRODLINE_RECEIPT_MAX_AGE=999999999` 一设，
#   "拿旧回执顶包"这道守卫就**形同虚设**，而且**静默**（没有任何输出提示放宽了）。
#   ⇒ 覆盖必须同时满足三件事：① 不得越过硬上限（越过即**夹紧**）；
#     ② 取值非法（非数字 / 非正数）即**不采纳**并回落到默认；
#     ③ **每一次覆盖都留痕**（进日志 + 进 `push_state.json`，事后可审计）。
#   ⚠ 语义要点：**"可配置"不等于"可任意放宽"** —— 凡安全判据留了可调阈值，
#     就必须同时定义"可调到哪里为止"。
RECEIPT_MAX_AGE_CEILING = 3600.0


def _resolve_receipt_max_age(raw: str | None = None) -> tuple[float, str]:
    """解析回执新鲜度上限；返回 `(生效值, 留痕说明)`（无覆盖时说明为 `""`）。"""
    if raw is None:
        raw = (os.environ.get("PRODLINE_RECEIPT_MAX_AGE") or "").strip()
    if not raw:
        return RECEIPT_MAX_AGE_DEFAULT, ""
    try:
        val = float(raw)
    except ValueError:
        return (RECEIPT_MAX_AGE_DEFAULT,
                f"⚠ `PRODLINE_RECEIPT_MAX_AGE={raw!r}` **不是数字** ⇒ 不采纳，"
                f"仍用默认 {RECEIPT_MAX_AGE_DEFAULT:.0f}s")
    if val <= 0:
        return (RECEIPT_MAX_AGE_DEFAULT,
                f"⚠ `PRODLINE_RECEIPT_MAX_AGE={val:g}` **非正数** ⇒ 不采纳，"
                f"仍用默认 {RECEIPT_MAX_AGE_DEFAULT:.0f}s")
    if val > RECEIPT_MAX_AGE_CEILING:
        return (RECEIPT_MAX_AGE_CEILING,
                f"⚠ `PRODLINE_RECEIPT_MAX_AGE={val:g}s` **超过硬上限**"
                f" {RECEIPT_MAX_AGE_CEILING:.0f}s ⇒ **夹紧到硬上限**（不予放宽）。\n"
                f"     含义：该上限不可被环境变量突破 —— 否则「拿旧回执为本次背书」"
                f"这道守卫会被**静默架空**。")
    return (val, f"⚠ 回执新鲜度上限被环境变量**调宽**到 {val:g}s"
                 f"（默认 {RECEIPT_MAX_AGE_DEFAULT:.0f}s，硬上限 {RECEIPT_MAX_AGE_CEILING:.0f}s）"
                 f"　—— 本次运行已在日志与 push_state.json 留痕")


RECEIPT_MAX_AGE, RECEIPT_AGE_NOTE = _resolve_receipt_max_age()
# 允许的时钟前偏（回执时间戳比现在还"晚"一点点不算异常，多了就按伪造处理）
RECEIPT_FUTURE_SKEW = 60.0

# 运行锁：**并发推送 + 回滚 = 工作树状态打架**（第九轮复检 · 混元#2）。
# 无人值守任务与人工手动跑可能重叠，而权威复核失败时会 `git reset` ——
# 两个进程同时改 HEAD/索引，后果是"两边的判断都基于一个已经变了的仓库"。
# ⚠ 锁是**基于文件年龄**的（拿不到可靠时钟之外的依赖），但过期接管**额外**要求
#   "持锁进程已不在" —— 见 `_pid_alive()`。第十轮之前只判年龄，于是"进程挂起"会被
#   误当成"崩溃残留"而接管 ⇒ 两个推送同时改 HEAD/索引。
LOCK = HERE / "push.lock"
LOCK_MAX_AGE = 3600.0


def _rm(path: str) -> None:
    """尽力删掉临时文件（删不掉不影响主流程，但**要清**：留在盘上就是残留）。"""
    if not path:
        return
    try:
        Path(path).unlink(missing_ok=True)
    except OSError:
        pass


def _rmtree(path) -> None:
    if path:
        shutil.rmtree(str(path), ignore_errors=True)


def _read_receipt(path: str) -> dict:
    """读回执并校验**键集**；任何异常/键不符 → 空 dict（**不猜**）。"""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or set(data) != PREFLIGHT_RECEIPT_KEYS:
        return {}
    return data


def receipt_age_seconds(receipt: dict) -> float | None:
    """回执的年龄（秒）；时间戳缺失/解析不了/离谱地指向未来 → None（**不猜**）。"""
    raw = receipt.get("at")
    if not isinstance(raw, str):
        return None
    try:
        t = datetime.fromisoformat(raw)
    except ValueError:
        return None
    age = (datetime.now() - t).total_seconds()
    if age < -RECEIPT_FUTURE_SKEW:      # 明显指向未来 ⇒ 不是正常产生的回执
        return None
    return age


# --------------------------------------------------------------- 运行锁
def _pid_alive(pid: int) -> bool | None:
    """进程是否还活着。返回 `None` = **判不出**（不猜）。

    ⚠ **不能用 `os.kill(pid, 0)`**：Windows 上 `os.kill` 对 `sig=0` 之外的一切都会走
      `TerminateProcess` —— 也就是"探活"会把那个进程**真的杀掉**（Python 文档明说）。
      ⇒ Windows 走 `ctypes` 的 `OpenProcess(SYNCHRONIZE)` 并用 `GetLastError` 区分
        「拒绝访问（进程在，但我们打不开）」与「无效参数（进程不在）」；其它平台用
        `os.kill(pid, 0)`。
    """
    if pid <= 0:
        return None
    if os.name == "nt":
        try:
            import ctypes
            k32 = ctypes.windll.kernel32
            h = k32.OpenProcess(0x00100000, False, pid)   # SYNCHRONIZE
            if h:
                k32.CloseHandle(h)
                return True
            return k32.GetLastError() == 5               # 5 = ERROR_ACCESS_DENIED ⇒ 存在
        except Exception:                                 # noqa: BLE001 —— 探活失败 ⇒ 判不出
            return None
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except OSError:
        return None


def _lock_pid() -> int | None:
    """读锁文件里登记的持锁 pid；读不到/没有该字段 ⇒ `None`（判不出，不猜）。"""
    try:
        raw = json.loads(LOCK.read_text(encoding="utf-8"))
        pid = raw.get("pid")
        return int(pid) if isinstance(pid, int) or (isinstance(pid, str) and pid.isdigit()) else None
    except (OSError, ValueError, AttributeError):
        return None


def acquire_lock() -> tuple[bool, str]:
    """取运行锁。返回 `(拿到?, 说明)`。**拿不到即本次不推送**（fail-closed）。

    ⭐ 过期接管的**附加条件**（第十轮复检 · GLM-4 低）：
      只看"锁文件够老"就接管，会在"持锁进程只是**挂起**"时被误接管 ⇒ 两个推送
      同时改 `HEAD`/索引（而权威复核失败时会 `git reset`）⇒ 工作树状态打架。
      ⇒ 接管前**核对持锁者是否还活着**：活着 ⇒ 不接管（人工确认）；
        判不出 ⇒ 也**不**接管（判不定不得读作可以接管）。
      ⚠ 代价如实：这一步把"崩溃残留"与"进程还活着但卡住"分开了 —— 后者需要人工介入，
        这正是"用可用性换正确性"；而"备份停一晚"比"两个进程同时改仓库"可恢复得多。
    """
    try:
        age = time.time() - LOCK.stat().st_mtime
    except OSError:
        age = None
    if age is not None:
        if age < LOCK_MAX_AGE:
            return False, (f"已有一次备份在跑（`{LOCK.name}`：{age:.0f}s 前创建）——"
                           f"并发推送会与「拒绝后回滚」打架")
        holder = _lock_pid()
        alive = _pid_alive(holder) if holder is not None else None
        if alive is True:
            return False, (f"锁已过期（{age / 3600:.1f} 小时前创建），但**持锁进程 {holder} "
                           f"仍在运行** ⇒ 不接管（说明它只是卡住，不是崩溃残留）。\n"
                           f"  处置：确认那个进程确实不在干活后，手工删除 `{LOCK}`。")
        if alive is None:
            return False, (f"锁已过期（{age / 3600:.1f} 小时前创建），但**持锁者是否存活判不出**"
                           f"（pid={holder}）⇒ 不接管（判不定不得读作可以接管）。\n"
                           f"  处置：确认后手工删除 `{LOCK}`。")
        log(f"⚠ 发现**过期的**运行锁（{age / 3600:.1f} 小时前），持锁进程 {holder} 已不在"
            f" —— 按崩溃残留接管")
    try:
        LOCK.write_text(json.dumps(
            {"pid": os.getpid(), "at": datetime.now().isoformat(timespec="seconds")},
            ensure_ascii=False), encoding="utf-8")
    except OSError as exc:
        return False, f"运行锁写不出去（{exc}）"
    atexit.register(release_lock)       # 正常/异常退出都释放；被 kill 时留给过期接管
    return True, ""


def release_lock() -> None:
    _rm(str(LOCK))


def tree_sha(rev: str) -> str:
    """**本进程自己**算的 tree sha —— 不经过预检脚本，故**无法被它伪造**。

    ⭐ 这是"标记可被伪造"那条的正解：判据不能由**被检查方**自报。
    """
    p = git("rev-parse", f"{rev}^{{tree}}")
    return (p.stdout or "").strip() if p.returncode == 0 else ""


def make_worktree(rev: str) -> tuple[Path | None, str]:
    """把 `rev` 检出到**临时工作树**，返回 `(路径, 错误说明)`。

    ⭐⭐ 由来（第九轮复检 · 混元#1 + DeepSeek#4 + GLM#3，**三家一致**）：
      第八轮曾让预检"按提交号扫"，但只做到**局部** —— 语法/内容泄漏/可见性走提交树，
      断链与内容解耦仍读工作树。三家一致判为"口径名不副实"：
      "唯一权威扫描对象 = 提交树"这句话在实现上只兑现了一部分。
      ⇒ 第九轮不再靠"在预检里切换模式"实现权威口径，而是**换掉它的 ROOT**：
        把提交检出到临时工作树，在**那里**跑完整预检 ⇒
        **五项检查天然作用在同一棵树上**，不存在分项口径问题。
    """
    git("worktree", "prune")                 # 清掉历史遗留的登记（崩溃残留）
    d = Path(tempfile.mkdtemp(prefix="prodline_tree_"))
    d.rmdir()                                # git worktree add 要求目标不存在
    p = git("worktree", "add", "--detach", "--quiet", str(d), rev)
    if p.returncode != 0:
        _rmtree(d)
        return None, (p.stderr or p.stdout or "").strip()[:300]
    # ⚠ **必须**把使用方配置带进去：`project.txt` / `host.toml` 被 .gitignore 覆盖
    #   （既不会被扫，也不会进 git）。缺了它们，`proj.py` 解析不到项目 ⇒
    #   P3 与 P4-A 会**静默跳过** —— 那正是"看起来跑了、其实没跑"的形态。
    for name in ("project.txt", "host.toml"):
        src = REPO / name
        if src.exists():
            try:
                shutil.copy2(src, d / name)
            except OSError as exc:
                log(f"⚠ 使用方配置 {name} 没拷进临时工作树（{exc}）——"
                    f" 内容泄漏扫描的项目侧指纹可能取不到")
    return d, ""


def drop_worktree(d: Path | None) -> None:
    if d is None:
        return
    git("worktree", "remove", "--force", str(d))
    git("worktree", "prune")
    _rmtree(d)


def run_preflight(authoritative: bool = False,
                  workdir: Path | None = None) -> tuple[int, str, dict]:
    """跑**推送前预检**（`tools/preflight.py`）。返回 `(rc, 输出尾部, 回执)`。

    · `authoritative=False`：**提交前**快速反馈（在仓库自己的工作树上跑）。
    · `authoritative=True`：**权威判定** —— 在调用方给的**临时工作树**（`workdir`）里跑，
      并要求一份**绑定被检对象**的回执（tree sha / 受检文件数 / 本次 run_id / 生成时刻），
      由**本进程独立重算 tree sha 后比对**、并判新鲜度。

    ⭐ 2026-10-01 第六轮复检（混元#2 / GLM#2）：此前的"内容泄漏检测"其实只是
      **仓库自检**，**根本不在推送路径上** —— 两家把它当成了出站检测（属事实误读），
      但关切成立：出站路径上没有任何内容闸。⇒ 本轮把预检挂在**推送之前**。

    ⭐⭐ 第八轮复检三家一致指出**两处仍然 fail-open**，由此分两阶段：
      · **时序**（混元#1 / DeepSeek#2 / GLM#3）：预检在 `git add` **之前**跑，
        它看的是"索引 ∪ 未跟踪"，而真正推上去的是"提交之后的树" ——
        中间隔着 add / unstage / commit（TOCTOU）。
        ⇒ 提交之后把**那棵提交树检出到临时工作树**，让预检以它为对象重跑一遍
        （第九轮之前是"按提交号取内容"的半套模式，只覆盖三项检查，已删）。
      · **自声明**（GLM#2）：光有"输出里带标记"仍是自声明 —— 标记没绑定被检对象，
        一个 `sys.exit(0)` 的桩照样能打印它。⇒ 权威模式必须交出**回执**，
        且 `tree_sha` 由**本进程**重算比对（见下）。

    ⚠ **工具缺失也拒推**（fail-closed）。理由与本文件既有的"定位不到就报错"一致：
      「工具不在 ⇒ 检查没做 ⇒ 但没人知道」= 用安全换来了"静默不做检查"。
      而失败一定**可见**：横幅 + `push_state.json` + `last_success` 不刷新
      （⇒ `--health` 会报断供），所以它不会变成"悄悄每晚都失败"。
    """
    wd = Path(workdir) if workdir else REPO
    p = wd / "tools" / "preflight.py"
    if not p.exists():
        return 7, (f"缺 `tools/preflight.py` ⇒ 推送前预检**无法执行**（拒推）。"
                   f"它是能力仓库的必备件（含内容泄漏检测）；"
                   f"缺失说明这份副本不完整。"), {}
    cmd = [sys.executable, str(p)]
    receipt_path = ""
    run_id = ""
    if authoritative:
        run_id = secrets.token_hex(8)
        fd, receipt_path = tempfile.mkstemp(prefix="pf_receipt_", suffix=".json")
        os.close(fd)
        # ⚠ 立刻删掉这个**空文件**：让"预检没写回执"表现为"文件不存在"，
        #   而不是"读到一个空文件"（两种都要拒推，但前者的解释更干净）。
        os.unlink(receipt_path)
        # ⭐ 第十轮复检 · DeepSeek-1（高）：权威性此前**只靠调用方自觉** ——
        #   那是把核心问题**转移**给调用方，不是消除。⇒ 现在由**被调用的闸门自己**核对：
        #   ① 受检目录必须是一次**干净检出**（目录内容与提交树严格等价）；
        #   ② `--expect-tree` 必须等于它现场重算的树指纹。
        #   两条不成立 ⇒ 闸门**不承认**权威口径（拿不到 `mode=authority` 的回执）⇒ 拒推。
        expect_tree = tree_sha("HEAD")
        if not expect_tree:
            return 7, "提交后取不到 `HEAD` 的 tree sha ⇒ 无法声明权威口径 ⇒ 拒推", {}
        cmd += ["--receipt", receipt_path, "--run-id", run_id,
                "--authority", "--expect-tree", expect_tree]
    try:
        r = subprocess.run(tuple(cmd), cwd=str(wd), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=900)
    except (OSError, subprocess.SubprocessError) as exc:
        _rm(receipt_path)
        return 7, f"预检**跑不起来**（{type(exc).__name__}: {exc}）⇒ 拒推", {}
    tail = "\n".join((r.stdout or "").strip().splitlines()[-20:])
    if r.returncode != 0:
        _rm(receipt_path)
        return 7, f"预检未通过（rc={r.returncode}）⇒ 拒推\n{tail}", {}
    # ⭐ **判据标记**：出站路径上的预检必须**可被第三方核对"真的跑完了"**。
    #    由来（第七轮复检 · DeepSeek#2，高）："预检非 0 即拒推"只是一句**声明** ——
    #    若这个文件被替换成 `sys.exit(0)` 的桩、或被跳过，声明照样成立而检查并未发生。
    #    ⇒ 要求输出里带固定标记，缺即拒推。
    #    ⚠ 但标记**本身仍是自声明**（第八轮 GLM#2）：桩也能打印它。
    #      故权威模式**不靠标记**，靠下面那份**绑定了被检对象**的回执 + 独立重算。
    if PREFLIGHT_MARK not in (r.stdout or ""):
        _rm(receipt_path)
        return 7, (f"预检**跑完了但输出里没有判据标记**（`{PREFLIGHT_MARK}`）⇒ 拒推。\n"
                   f"含义：这个脚本可能被替换成了「直接成功返回」的桩，或中途被跳过 ——\n"
                   f"两种情况都等于**检查没有发生**。\n{tail}"), {}
    if not authoritative:
        return 0, tail, {}
    receipt = _read_receipt(receipt_path)
    _rm(receipt_path)
    if not receipt:
        return 7, ("权威复核**没拿到可核对的回执** ⇒ 拒推。\n"
                   "含义：预检虽返回 0，却没有交出「我扫的是哪一棵树」的凭据 ——\n"
                   "这正是**自声明**（桩能返回 0，也能打印标记）。"), {}
    # ⭐ 回执必须**回带本次运行**的 run_id（第九轮 GLM#1）：只绑"被检对象"不够 ——
    #    若上一次的回执被复用，而树又没变，对象指纹是能对上的。
    if receipt.get("run_id") != run_id:
        return 7, (f"回执**不是本次运行的** ⇒ 拒推。\n"
                   f"  本次 run_id `{run_id}`，回执带回 `{receipt.get('run_id')}`。\n"
                   f"含义：这份回执属于**另一次**运行（或被伪造），不能用来为本次背书。"), {}
    age = receipt_age_seconds(receipt)
    if age is None or age > RECEIPT_MAX_AGE:
        return 7, (f"回执**不够新**（{'时间戳不可解析' if age is None else f'{age:.0f}s'}，"
                   f"上限 {RECEIPT_MAX_AGE:.0f}s）⇒ 拒推。\n"
                   f"含义：拿一份旧回执为本次背书，与「没检查」等价。\n"
                   f"（若本机有合法的时钟回拨，可用 `PRODLINE_RECEIPT_MAX_AGE` "
                   f"调宽该上限；但先确认不是伪造。）"), {}
    # ⭐⭐ 第十轮复检 · DeepSeek-1（高）：回执必须声明**权威口径**。
    #    这一条把"权威性靠调用方自觉"变成"**推送侧拒绝非权威回执**"：
    #    人工在工作树上跑出来的回执也带 `tree_sha`、也能对得上，但它扫的是**目录**，
    #    而目录可能带未提交的改动 —— 与"将要推的那棵树"不是同一份。
    if receipt.get("mode") != "authority":
        return 7, (f"回执的口径不是**权威**（`mode={receipt.get('mode')!r}`）⇒ 拒推。\n"
                   f"含义：这次扫描的对象是**工作树目录**，不是「将要推送的那棵树」；\n"
                   f"目录可以带未提交改动，故两者不保证是同一份。\n"
                   f"权威口径要求：受检目录是一次干净检出，且树指纹与期望值一致。"), {}
    # ⭐⭐ **独立重算**：tree sha 由本进程自己取，回执里的值只用来**比对**，不做依据。
    want = tree_sha("HEAD")
    if not want:
        return 7, "取不到 `HEAD` 的 tree sha ⇒ 无法核对被检对象 ⇒ 拒推", {}
    if receipt.get("tree_sha") != want:
        return 7, (f"权威复核**被检对象对不上** ⇒ 拒推。\n"
                   f"  回执称扫的是 tree `{str(receipt.get('tree_sha'))[:12]}`，\n"
                   f"  本进程现算 `{want[:12]}`。\n"
                   f"含义：预检扫描的对象**不是**将要推送的那棵树。"), {}
    if int(receipt.get("files_scanned") or 0) <= 0:
        return 7, "回执称**受检文件数为 0** ⇒ 空扫不等于通过 ⇒ 拒推", {}
    if receipt.get("verdict") != "pass":
        return 7, f"回执结论 `{receipt.get('verdict')}` ≠ pass ⇒ 拒推", {}
    # ⭐⭐ 九项的**不短路语义**必须由回执显式声明为 False（第十四轮复检 · DeepSeek-5）。
    #   为什么推送侧要管这件事：若闸门某项先判红就早退，**最后**那道「受检数空洞守卫」
    #   在前项一红时**永不可达** —— 于是"扫到 0 个"这种最危险的状态会被更早的红掩盖。
    #   故"不短路"不能只是散文里的承诺，得是一条**可核对且会拒推**的字段。
    if receipt.get("short_circuit") is not False:
        # ⚠ 判词的**末行**必须自带关键词：`last_error` 只留 `out_a.splitlines()[-1]`
        #   （见下方 write_state），末行不带关键词时，状态文件里就只剩一句空话。
        return 7, (f"回执未声明**不短路**（`short_circuit={receipt.get('short_circuit')!r}`）"
                   f"⇒ 拒推。\n"
                   f"含义：无法排除「某项先判红即早退」，那样末道「受检数空洞守卫」"
                   f"在前项一红时永不可达 ——「扫到 0 个」会被更早的红掩盖，"
                   f"故回执必须显式声明**不短路**。"), {}
    _order = receipt.get("check_order")
    if not isinstance(_order, list) or not any("空洞守卫" in str(x) for x in _order):
        return 7, (f"回执的执行顺序里**没有**「受检数空洞守卫」所在的那一道"
                   f"（`check_order={_order!r}`）⇒ 拒推。\n"
                   f"含义：受检面可能整体缺席，而这与「全部通过」在输出上同形。"), {}
    return 0, tail, receipt


def rollback_commit(target: str) -> tuple[bool, str]:
    """把 HEAD 退回 `target`，**保留工作树内容**。返回 `(成功?, 说明)`。

    ⭐ 由来（第八轮 3.1 / 第九轮 DeepSeek#5 + GLM#2）：
      权威复核跑在**提交之后**（它要扫"将要推的那一份"，这是定义决定的）。
      于是"拒绝"发生时那段内容**已经进了本地历史** —— 只拦不推的话，
      下一次推送会把它一起带上去，闸门退化成"只拖了一晚"。
    ⚠ 语义**明确**为 `--mixed`：只动 HEAD 与索引，**工作树文件一个不丢**。
      不用 `HEAD~1`：明确给目标 sha，避免"父提交不是我以为的那个"。
    ⚠ 返回值必须**可核对**：`reset` 返回 0 不等于真的退回去了，故再读一次 HEAD 比对。
    """
    if not target:
        return False, "没有可回退的目标 sha"
    # ⭐ 空操作守卫（第十轮自检抓出的真缺陷）：目标是**当前 HEAD** 时，
    #   `git reset` 会成功返回 0，但**什么都没退** —— 报"已回滚"就是伪成功，
    #   而后果是那段没过闸的内容**留在本地历史**、下次照推。⇒ 直接判失败。
    if local_head() == target:
        return False, "回退目标就是当前 HEAD（空操作）—— 拒绝报成已回滚"
    p = git("reset", "--mixed", target)
    if p.returncode != 0:
        return False, (p.stderr or p.stdout or "").strip()[:200] or f"rc={p.returncode}"
    now = local_head()
    if now != target:
        return False, f"`reset` 返回 0 但 HEAD 仍是 {now[:8] or '?'}（未生效）"
    return True, f"HEAD → {target[:8]}"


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
    if url.returncode == 0:
        # egress 守卫的结论**在 --status 里也看得见** —— 否则它只在"拒绝推送"那一刻
        # （无人值守的深夜）才现身，白天想确认"远端还对不对"就没地方看。
        _u = url.stdout.strip()
        _v = guard_remote_url(_u)
        if _v:
            log(f"  ✗ egress 守卫：会拒绝 —— {_v}")
        else:
            _k, _h, _ = parse_remote(_u)
            _v2 = guard_ssh_setup() if _k != "local" else None
            log(f"  ✓ egress 守卫：放行（{_h}）" if not _v2 else f"  ✗ SSH 通道守卫：{_v2}")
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

    ⚠ 这里只补 **config 里没有、且与"无人值守"直接相关**的两项：
      · `BatchMode=yes` —— 任何交互提示（口令/口令短语/主机密钥确认）都直接失败，
        而不是**挂在那里等一个永远不会来的输入**（挂住 = 当晚零备份且无人察觉）；
      · `ConnectTimeout=15` —— 网络黑洞时快速失败，把"卡住"变成"可诊断的失败"。
      主机密钥校验/身份文件**不在这里重复声明**，由 `guard_ssh_setup()` 断言
      `~/.ssh/config` 已声明（同一个事实只允许有一处定义）。
    """
    cfg = (Path.home() / ".ssh" / "config").as_posix()
    return f"ssh -F {cfg} -o BatchMode=yes -o ConnectTimeout=15"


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

    退出码：`0`=健康 ｜ `1`=从未成功备份过 ｜ `2`=超过 max_days 天没成功过
           ｜ `3`=无法判定（未定位/状态损坏/时间戳读不懂） ｜ `4`=**已停线**（待人工处置）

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
    # ⚠ 停线必须**单独报**（第九轮 DeepSeek#5 / GLM#2）：它的表现与"断供"一样
    #   （`last_success` 不刷新），但成因与处置完全不同 —— 混进 rc=2 会让人去查网络，
    #   而真正要做的是一条 `git reset`。诊断分得开，排障才不用猜。
    if st.get("blocked"):
        print(f"✗ **备份已停线**（{st.get('blocked_at') or '时间未知'}）："
              f"{st.get('blocked_reason') or '(未记录)'}")
        print("  处置：`git reset --mixed <上一个干净提交>`，然后 `python push.py --unblock`")
        return 4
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

    ⭐ 2026-10-01 第六轮复检（DeepSeek#1 高 / #2 高）再补三段：
      · **④ egress 白名单**：本脚本无人值守，远端必须由**白名单**决定；
        且每条拒绝理由都配**反向自检**（证明判据不是恒真/恒假）。
      · **⑤ 空洞断言族对照**：凡断言「退出码/状态为 X」，必须配一条**物理副作用**
        对照（远端 sha ＋ 远端可达提交数 ＋ 暂存区残留 ＋ 状态文件是否被错误刷新）。
        单纯 `rc==0` 在「什么都没发生」时同样为真 —— 第三步就踩过这个坑。
      · **⑥ 远端不可达**：失败路径同样要「失败 + 留痕 + 不给假绿灯」，
        否则「推送失败」与「无变更」在状态文件里长得一样。
    """
    import tempfile
    global REPO, REMOTE, BRANCH, STATE, LOCATED, LOCATE_SOURCE, ALLOW_LOCAL_REMOTE
    global log, rotate_log, ensure_remote, LOCK, acquire_lock, release_lock
    # ⚠ `rollback_commit` 也要在列：不声明 global 的话，下面 `rollback_commit = ...`
    #   只会造一个**函数局部名**，而 `main()` 读的是模块全局 ⇒ 注入**根本没生效**，
    #   用例会"通过"却什么也没测到（本节 ⑰ 就是靠它注入回滚失败的）。
    global rollback_commit
    real = (REPO, REMOTE, BRANCH, STATE, LOCATED, LOCATE_SOURCE, ALLOW_LOCAL_REMOTE)
    real_log, real_rotate, real_ensure = log, rotate_log, ensure_remote
    real_lock = LOCK
    _real_acquire, _real_release = acquire_lock, release_lock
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
        # ⭐ 演练需要一个**本地**裸库当远端：这是**显式开出来的演练条件**，
        #   不是把生产判据改宽 —— 生产默认（False）在 ④ 末尾有反向自检兜着。
        ALLOW_LOCAL_REMOTE = True
        # 预检的四种桩（值从常量派生，不另抄字面量）：
        #   _STUB_OK            真预检的**等价物**：带判据标记 + rc=0，
        #                       且**在权威模式下真的交出绑定被检对象的回执**
        #                       （tree sha 现算）→ 主流程继续走推送
        #   _STUB_BARE_OK       **被桩成"直接成功"**：rc=0 但无标记 → 必须被拒
        #   _STUB_MARK_NO_RCPT  有标记、rc=0，但**不交回执** → 必须被拒（第八轮新增）
        #   _STUB_MARK_BAD_TREE 有标记、rc=0，回执里的 tree sha 是**编的** → 必须被拒
        #   _STUB_FAIL          rc=1 → 必须被拒
        # ⚠ `_STUB_OK` 之所以要"真的算 tree sha"，正是本轮结论的体现：
        #   一个**不看仓库**的桩不该能通过权威复核 —— 能通过就说明判据仍是自声明。
        # ⚠ 这段是**桩**：它写死的是"真预检会做什么"，故必须与真身**同形** ——
        #   键集、参数名、语义都要对得上，否则"桩过得去"就说明判据没在看真东西。
        _STUB_HEAD = (
            "import json,subprocess,sys,datetime\n"
            "a=sys.argv[1:]\n"
            "rp=a[a.index('--receipt')+1] if '--receipt' in a else ''\n"
            "rid=a[a.index('--run-id')+1] if '--run-id' in a else ''\n"
            "ts=subprocess.run(('git','rev-parse','HEAD^{tree}'),capture_output=True,"
            "text=True).stdout.strip()\n"
            "n=len([x for x in subprocess.run(('git','ls-tree','-r','-z','--name-only','HEAD'),"
            "capture_output=True,text=True).stdout.split('\\0') if x])\n")
        # 第十四轮（DeepSeek-5）：回执的**两个新字段**。诚实的桩与"只在某一项上撒谎"的桩
        #   都必须带上它们 —— 否则会因**键集不符**被提前拦下，于是"判词是不是它自己那条"
        #   这类断言就会失真（本节 ⑬-ter 正是靠这一点抓出来的）。
        _RCPT_EXTRA = (",'check_order':['P1 语法','P4 内容泄漏（含受检数空洞守卫 / 孤儿例外）'],"
                       "'short_circuit':False")
        # ⚠ 尾部必须**连闭合花括号一起**给：原先只插 `_RCPT_EXTRA` 再手写 `,`，
        #   等于把 dict 的 `}` 吃掉了 —— 生成出来的桩直接语法错。前提自检当场抓到的就是这个。
        _RCPT_TAIL = _RCPT_EXTRA + "},"
        _STUB_OK = (
            _STUB_HEAD
            + "if rp:\n"
            "    json.dump({'run_id':rid,'tree_sha':ts,'files_scanned':n,'verdict':'pass',"
            "'mode':'authority','at':datetime.datetime.now().isoformat(timespec='seconds'),"
            # 第十四轮（DeepSeek-5）：诚实的桩必须**同样声明**九项顺序与不短路
            "'check_order':['P1 语法','P4 内容泄漏（含受检数空洞守卫 / 孤儿例外）'],"
            "'short_circuit':False},"
            "open(rp,'w',encoding='utf-8'))\n"
            f"print({PREFLIGHT_MARK!r})\n"
            "sys.exit(0)\n")
        # 第十四轮（DeepSeek-5）：其余字段全对、也"真扫过"，**只**在"不短路"这一条上撒谎。
        _STUB_SC_TRUE = (
            _STUB_HEAD
            + "if rp:\n"
            "    json.dump({'run_id':rid,'tree_sha':ts,'files_scanned':n,'verdict':'pass',"
            "'mode':'authority','at':datetime.datetime.now().isoformat(timespec='seconds'),"
            "'check_order':['P1 语法','P2 交叉引用断链','P4 内容泄漏'],"
            "'short_circuit':True},"
            "open(rp,'w',encoding='utf-8'))\n"
            f"print({PREFLIGHT_MARK!r})\n"
            "sys.exit(0)\n")
        # 第十四轮（DeepSeek-5）：不短路声明了，但**顺序里没有**空洞守卫那一道
        #   ⇒ 受检面可能整体缺席，而"扫到 0 个"与"全部通过"在输出上同形。
        _STUB_SC_NO_GUARD = (
            _STUB_HEAD
            + "if rp:\n"
            "    json.dump({'run_id':rid,'tree_sha':ts,'files_scanned':n,'verdict':'pass',"
            "'mode':'authority','at':datetime.datetime.now().isoformat(timespec='seconds'),"
            "'check_order':['P1 语法','P2 交叉引用断链'],'short_circuit':False},"
            "open(rp,'w',encoding='utf-8'))\n"
            f"print({PREFLIGHT_MARK!r})\n"
            "sys.exit(0)\n")
        _STUB_BARE_OK = "import sys\nsys.exit(0)\n"
        _STUB_MARK_NO_RCPT = f"import sys\nprint({PREFLIGHT_MARK!r})\nsys.exit(0)\n"
        _STUB_MARK_BAD_TREE = (
            _STUB_HEAD
            + "if rp:\n"
            "    json.dump({'run_id':rid,'tree_sha':'0'*40,'files_scanned':n,'verdict':'pass',"
            "'mode':'authority','at':datetime.datetime.now().isoformat(timespec='seconds')"
            f"{_RCPT_TAIL}"
            "open(rp,'w',encoding='utf-8'))\n"
            f"print({PREFLIGHT_MARK!r})\n"
            "sys.exit(0)\n")
        # 第九轮（GLM#1）：对象指纹**全对**，但回执是**很久以前**那份 —— 必须被拒。
        _STUB_MARK_STALE = (
            _STUB_HEAD
            + "if rp:\n"
            "    json.dump({'run_id':rid,'tree_sha':ts,'files_scanned':n,'verdict':'pass',"
            "'mode':'authority','at':'2001-01-01T00:00:00'"
            f"{_RCPT_TAIL}"
            "open(rp,'w',encoding='utf-8'))\n"
            f"print({PREFLIGHT_MARK!r})\n"
            "sys.exit(0)\n")
        # 第九轮（GLM#1）：回执**新鲜**、对象也对，但 run_id 不是本次的 —— 必须被拒。
        _STUB_MARK_OLD_RUN = (
            _STUB_HEAD
            + "if rp:\n"
            "    json.dump({'run_id':'someone-elses-run','tree_sha':ts,'files_scanned':n,"
            "'verdict':'pass','mode':'authority',"
            "'at':datetime.datetime.now().isoformat(timespec='seconds')"
            f"{_RCPT_TAIL}"
            "open(rp,'w',encoding='utf-8'))\n"
            f"print({PREFLIGHT_MARK!r})\n"
            "sys.exit(0)\n")
        _STUB_FAIL = "import sys\nsys.exit(1)\n"
        # 第十轮（DeepSeek-1）：字段**全对**、也"确实扫过"，只是**口径不是权威** ——
        #   它扫的是工作树目录，而目录可以带未提交改动，与"将要推的那棵树"不保证同一份。
        _STUB_MODE_WORKTREE = (
            _STUB_HEAD
            + "if rp:\n"
            "    json.dump({'run_id':rid,'tree_sha':ts,'files_scanned':n,'verdict':'pass',"
            "'mode':'worktree','at':datetime.datetime.now().isoformat(timespec='seconds')"
            f"{_RCPT_TAIL}"
            "open(rp,'w',encoding='utf-8'))\n"
            f"print({PREFLIGHT_MARK!r})\n"
            "sys.exit(0)\n")
        # ⚠ 前提自检（2026-10-01 写本轮改动时实踩）：桩是**生成出来的源码字符串**，
        #   给它补字段时很容易拼出语法错误 —— 那时所有用例会一起失真，而表象完全不同。
        #   故先在此**逐条解析**（这一条本该在我改坏的那一分钟就响）。
        _stub_sources = {
            "_STUB_OK": _STUB_OK, "_STUB_BARE_OK": _STUB_BARE_OK,
            "_STUB_MARK_NO_RCPT": _STUB_MARK_NO_RCPT,
            "_STUB_MARK_BAD_TREE": _STUB_MARK_BAD_TREE,
            "_STUB_MARK_STALE": _STUB_MARK_STALE,
            "_STUB_MARK_OLD_RUN": _STUB_MARK_OLD_RUN,
            "_STUB_MODE_WORKTREE": _STUB_MODE_WORKTREE,
            "_STUB_SC_TRUE": _STUB_SC_TRUE, "_STUB_SC_NO_GUARD": _STUB_SC_NO_GUARD,
            "_STUB_FAIL": _STUB_FAIL,
        }
        _bad_src = []
        for _n, _s in _stub_sources.items():
            try:
                ast.parse(_s)
            except SyntaxError as _e:
                _bad_src.append(f"{_n}: {_e}")
        ck("前提自检：全部预检桩的**源码可解析**（拼字段拼错会让所有用例一起失真）",
           not _bad_src, "；".join(_bad_src)[:200])
        # 元断言：诚实的桩与各反例桩**键集一致、只差在值上** —— 否则反例会被
        # "键集不符"提前拦下，于是"判词是不是它自己那条"的断言就测不到它声称的东西。
        ck("元断言：诚实的桩与各反例桩都带 `check_order` / `short_circuit`"
           "（只差值 ⇒ 反例才是被它自己那条判词拒的）",
           all(k in _STUB_SC_TRUE and k in _STUB_MARK_BAD_TREE
               and k in _STUB_MODE_WORKTREE and k in _STUB_SC_NO_GUARD
               for k in ("check_order", "short_circuit")))

        # 静音副作用：不写真实 push.log、不把远端改回 GitHub（否则演练会真的推到生产远端！
        # ⚠ 这一步是本自检能安全存在的前提，不是"为了好看"）。        log = lambda *_a, **_k: None
        rotate_log = lambda: None
        ensure_remote = lambda: None
        # 运行锁指向**临时**文件：否则演练会在真实位置留下锁，把真实的每晚备份挡在门外
        # （自检自己制造停摆 —— 这条与"静音副作用"同理，是本自检能安全存在的前提）。
        LOCK = root / "push.lock"
        # ⚠ 批量跑 main() 时若**持锁不放**，第二次调用会被自己挡下（rc=9），
        #   于是后面所有用例一起失真。故主流程用例里换成"不持锁"，
        #   而**锁本身的逻辑另有一段专项断言**（见 ⑮，用真函数 + 临时锁文件）。
        acquire_lock = lambda: (True, "")            # noqa: E731 —— 演练专用
        release_lock = lambda: None                  # noqa: E731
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
        # 预检桩：临时仓库里放一个**必然通过**的预检，好让主流程走到推送那一步。
        # （真预检要扫整个仓库，临时仓库里没有它 —— 缺了会走"工具缺失拒推"分支，
        #   那样 ②③ 两条用例就测不到推送路径了。）
        (work / "tools").mkdir(parents=True, exist_ok=True)
        # ⚠ 桩**必须打印判据标记**：标记由常量派生（不另抄一份值），
        #   否则"桩掉预检"的用例与这里的桩会各自用一份字面量、早晚漂移。
        (work / "tools" / "preflight.py").write_text(_STUB_OK, encoding="utf-8")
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
        # ⚠ 先塞一个**已知的** last_success 当哨兵：后面要靠"它**没被刷新**"来证明
        #   失败没有被误记成成功（这才是"绿灯有没有被错误点亮"的对照断言）。
        sentinel = "2026-01-01 00:00:00"
        STATE.write_text(json.dumps({"last_success": sentinel}), encoding="utf-8")
        n0 = _bare_count(bare)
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
        # ---- ⑤ 空洞断言族对照：rc 只是其中一面，"确实什么都没发生"要另证 ----
        ck("守卫拒绝后远端**可达提交数未增加**（第二个维度的外部事实，非单点观测）",
           _bare_count(bare) == n0, f"{n0} → {_bare_count(bare)}")
        ck("守卫拒绝后**暂存区已清空**（失败不留残留状态，否则下一晚会把脏内容提交掉）",
           staged_files() == [], str(staged_files()))
        _st = {}
        try:
            _st = json.loads(STATE.read_text(encoding="utf-8"))
        except ValueError:
            pass
        ck("拒绝原因落进了 push_state.json（不是只写进没人看的日志）",
           "守卫" in str(_st.get("last_error") or ""), str(_st.get("last_error"))[:90])
        ck("拒绝时**未刷新 last_success**（不给假绿灯 —— 这是最危险的一类空洞通过）",
           _st.get("last_success") == sentinel, f"{_st.get('last_success')!r} vs {sentinel!r}")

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
        ck("远端可达提交数**恰好 +1**（同一件事的第二个维度，两个都成立才算数）",
           _bare_count(bare) == n0 + 1, f"{n0} → {_bare_count(bare)}")

        # ---- ④ egress 守卫：白名单 / 选项注入 / 协议 / 路径 + **反向自检** ----
        ck("egress 放行：预期 URL（SSH 别名形式）", guard_remote_url(REMOTE_URL) is None,
           str(guard_remote_url(REMOTE_URL)))
        for bad, why in (
            ("-oProxyCommand=calc", "以 `-` 开头（会被 git/ssh 当**选项**解析）"),
            ("git@evil.example.com:someone/x.git", "主机不在白名单"),
            ("https://github.com/self-creator/prodline-capability.git",
             "非 SSH 协议（无人值守时会索要凭据 / 挂住）"),
            ("github-prodline:someone/else.git", "路径 ≠ OWNER/REPO_NAME（内容会落到别人仓库）"),
            ("github-prodline:self-creator/prodline-capability.git\nrm -rf /", "含换行字符"),
            ("", "空 URL"),
        ):
            ck(f"egress 拒绝：{why}", guard_remote_url(bad) is not None)
        ck("SSH 通道守卫：真读 ~/.ssh/config 与 known_hosts 后通过（不是假设它配好了）",
           guard_ssh_setup() is None, str(guard_ssh_setup()))

        # ---- ⭐⭐ 「读不到」≠「没配置」（2026-10-01 实测补）----
        #   由来：受限于沙箱时 `~/.ssh/config` 被拒读，守卫却报
        #   「没有 `Host <别名>` 块（现有别名：[]）」—— 把**读不到**说成了**没配**，
        #   属**误诊断**：照它去改配置，改到天亮也不会好。
        #   ⚠ 下面四条**全部注入路径/读取器**，不依赖本机 SSH 环境，故在任何环境下都可判。
        _sd = Path(tempfile.mkdtemp(prefix="sshguard_"))
        try:
            _cfg_unread = _sd / "config_unread"
            _cfg_unread.write_text(f"Host {SSH_ALIAS}\n  HostName github.com\n",
                                   encoding="utf-8")

            def _boom(_p):
                raise PermissionError("injected: 沙箱拒读")

            _v = guard_ssh_setup(cfg_path=_cfg_unread, reader=_boom)
            ck("SSH 守卫：配置**读不到** ⇒ 判词点名「读不到」并**拒绝推送**",
               _v is not None and "读不到" in _v, str(_v))
            # ⭐ **元断言**：证明上一条走的**确实是"读不到"分支** ——
            #   若它走的是"缺块"分支，"读不到"字样也会因为别的理由出现，用例就测偏了。
            ck("元断言：上一条走的是**读不到**分支（判词里不得出现「没有 `Host」）",
               _v is not None and "没有 `Host" not in _v, str(_v))
            ck("读不到的判词里点明与「没配置」处置不同（否则等于没说）",
               _v is not None and "不是" in _v and "权限" in _v, str(_v))

            # 反例配对：**读得到**但缺别名 ⇒ 判词必须说「已读到」
            _cfg_other = _sd / "config_other"
            _cfg_other.write_text("Host somethingelse\n  HostName github.com\n",
                                  encoding="utf-8")
            _v2 = guard_ssh_setup(cfg_path=_cfg_other)
            ck("反例配对：**读到了**但缺别名 ⇒ 判词说「已读到」（与「读不到」区分开）",
               _v2 is not None and "已读到" in _v2 and "读不到" not in _v2, str(_v2))

            # 反例配对：文件真的不存在、但父目录可列举 ⇒ 说「不存在」
            _v3 = guard_ssh_setup(cfg_path=_sd / "config_absent")
            ck("反例配对：文件不存在且父目录可列举 ⇒ 说「不存在」（不是「看不到」）",
               _v3 is not None and "不存在" in _v3 and "看不到" not in _v3, str(_v3))

            # 反例配对：连父目录都不存在 ⇒ 说「看不到」并点明可能是权限挡着
            _v4 = guard_ssh_setup(cfg_path=_sd / "no_dir" / "config")
            ck("反例配对：父目录也不存在 ⇒ 说「看不到」并点明可能是权限挡着",
               _v4 is not None and "看不到" in _v4 and "权限" in _v4, str(_v4))
        finally:
            shutil.rmtree(_sd, ignore_errors=True)
        # ⭐ 反向自检：证明上面那些「放行/拒绝」不是恒真/恒假。
        #    ⚠ 注意断言写的是**源码里的字面量默认值**，不是运行期全局 ——
        #      演练本身把全局改成了 True，拿运行期值判"生产默认"就是在**问被改过的东西**
        #      （这会造出一个永真的假绿，正是本节要防的形态）。
        _default_local = [n.value.value for n in tree.body      # 只看**模块顶层**赋值：
                          # 函数体里还有一个 `= True`（演练显式开），扫全树会把它也收进来
                          if isinstance(n, _ast.Assign)
                          for t in n.targets
                          if isinstance(t, _ast.Name) and t.id == "ALLOW_LOCAL_REMOTE"
                          and isinstance(n.value, _ast.Constant)]
        ck("反向自检：源码里 ALLOW_LOCAL_REMOTE 的**字面量默认值**为 False（生产 fail-closed）",
           _default_local == [False], str(_default_local))
        ck("反向自检：显式 allow_local=False 时本地路径远端被拒（行为与默认值一致）",
           guard_remote_url(str(bare), allow_local=False) is not None)
        ck("反向自检：显式 allow_local=True 才放行（证明上一条不是恒真）",
           guard_remote_url(str(bare), allow_local=True) is None)
        ck("反向自检：路径判据**真会**因路径不同而拒绝（同一个合法主机，只换路径）",
           guard_remote_url(f"{SSH_ALIAS}:{OWNER}/other.git") is not None)

        # ---- ⑥ 远端不可达：必须失败 + 留痕 + **不给假绿灯** ----
        #     ⚠ 这一段是「⑥」而不是「②」的补充：② 是"被守卫拦下"，这里是"守卫放行
        #       但网络/远端真的不通"。两者都会"没推上去"，但成因与处置完全不同，
        #       在状态文件里必须能分开（否则排障只能猜）。
        work2 = root / "work2"
        subprocess.run(("git", "init", "-q", str(work2)), capture_output=True)
        REPO = work2
        subprocess.run(("git", "checkout", "-q", "-b", "main"), cwd=str(work2),
                       capture_output=True)
        subprocess.run(("git", "config", "user.email", "selftest@local"), cwd=str(work2),
                       capture_output=True)
        subprocess.run(("git", "config", "user.name", "selftest"), cwd=str(work2),
                       capture_output=True)
        for m in CAPABILITY_MARKERS:
            p = work2 / m
            if m == "plugins":
                p.mkdir(parents=True, exist_ok=True)
            else:
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("x\n", encoding="utf-8")
        (work2 / "README.md").write_text("v1\n", encoding="utf-8")
        (work2 / "tools").mkdir(parents=True, exist_ok=True)
        (work2 / "tools" / "preflight.py").write_text(_STUB_OK, encoding="utf-8")
        git("add", "-A")
        git("commit", "-q", "-m", "first")
        git("remote", "add", "origin", str(root / "does-not-exist.git"))
        STATE.write_text(json.dumps({"last_success": sentinel}), encoding="utf-8")
        dead = work2 / "more.md"
        dead.write_text("v2\n", encoding="utf-8")
        os.utime(dead, (old, old))
        rc_dead = main()
        ck("远端不可达 → 主流程 rc=5（**是失败**，不是静默返回 0）", rc_dead == 5, f"rc={rc_dead}")
        _st2 = {}
        try:
            _st2 = json.loads(STATE.read_text(encoding="utf-8"))
        except ValueError:
            pass
        ck("远端不可达时失败原因落进状态文件（`--health` 才看得见）",
           "推送失败" in str(_st2.get("last_error") or ""), str(_st2.get("last_error"))[:90])
        ck("远端不可达时**未刷新 last_success**（「推失败」不得与「无变更」长得一样）",
           _st2.get("last_success") == sentinel, f"{_st2.get('last_success')!r}")

        # ---- ⑦ 预检失败注入：预检必须**拦在提交与推送之前** ----
        #     ⭐ 这条同时是"出站内容闸真的在出站路径上"的**唯一硬证据** ——
        #       光看源码里调用了 preflight 不算数（那正是本项目反复栽的"声称 vs 实际"）。
        REPO = work
        pfp = work / "tools" / "preflight.py"

        # ⭐⭐ 前提自检（第十轮 · 本轮抓出的**假绿**根因）：
        #   权威复核读的是**提交树**里的 `tools/preflight.py`。而主流程开头会把
        #   mtime 在 `INFLIGHT_SEC` 内的文件当成「疑似正在写入」**取消暂存** ——
        #   于是"我刚写进去的桩"根本没进提交，临时工作树里读到的仍是**上一次**提交的旧桩。
        #   后果：`_STUB_OK`（会写回执的那个）留在树里，四条"必须拒推"的用例全部
        #   返回 0，看上去像"判据失效"，实际是**测试没测到它以为测的东西**。
        #   ⇒ 先把这条机制**显式断言**出来，再让后面的桩一律走 `put_stub()`。
        _fresh = work / "tools" / "_fresh_probe.py"
        _fresh.write_text("probe\n", encoding="utf-8")
        _fresh_is_inflight = (time.time() - _fresh.stat().st_mtime) < INFLIGHT_SEC
        _fresh.unlink()
        ck("前提自检：**刚写的文件确实会被『疑似正在写入』取消暂存**"
           "（⇒ 往提交里塞桩必须先拨老 mtime，否则测的是旧桩 = 假绿）",
           _fresh_is_inflight)

        def put_stub(content: str) -> None:
            """写入预检桩并**拨老 mtime** —— 否则它进不了提交（见上一条前提自检）。"""
            pfp.write_text(content, encoding="utf-8")
            os.utime(pfp, (old, old))

        put_stub(_STUB_FAIL)
        mm = work / "later.md"
        mm.write_text("v3\n", encoding="utf-8")
        os.utime(mm, (old, old))
        head_before = local_head()
        cnt_before = _bare_count(bare)
        rc_pf = main()
        ck("预检失败 → 主流程 rc=7（拒推）", rc_pf == 7, f"rc={rc_pf}")
        ck("预检失败 → **远端未变**（闸门确实在推送前生效）",
           remote_head() == head_before, f"{head_before[:8]} vs {remote_head()[:8]}")
        ck("预检失败 → **本地也未提交**（不留半成品提交，失败是干净的）",
           local_head() == head_before, f"{local_head()[:8]} vs {head_before[:8]}")
        ck("预检失败 → 远端提交数不变（第二维度外部事实）",
           _bare_count(bare) == cnt_before, f"{cnt_before} → {_bare_count(bare)}")
        _st3 = {}
        try:
            _st3 = json.loads(STATE.read_text(encoding="utf-8"))
        except ValueError:
            pass
        ck("预检失败原因落进状态文件（不是只写日志）",
           "预处理拒绝" in str(_st3.get("last_error") or ""), str(_st3.get("last_error"))[:80])

        # ---- ⑧ 预检工具**缺失**：必须也拒推（"没做检查"不许静默读成"检查通过"）----
        pfp.unlink()
        rc_no = main()
        ck("预检工具缺失 → 仍拒推 rc=7（fail-closed，不是静默跳过）",
           rc_no == 7, f"rc={rc_no}")

        # ---- ⑨ 预检被**桩成"直接成功"**：rc=0 但没有判据标记 ⇒ 仍须拒推 ----
        #     ⭐ 第七轮复检（DeepSeek#2，高）要的正是这条：只声称"预检缺失即拒推"
        #       是不够的 —— 一个被替换成 `sys.exit(0)` 的桩**不缺**，且"成功"，
        #       于是"检查没发生"被读成"检查通过"。标记把这种情况变成当场失败。
        put_stub(_STUB_BARE_OK)
        mm2 = work / "later2.md"
        mm2.write_text("v4\n", encoding="utf-8")
        os.utime(mm2, (old, old))
        head_b4 = local_head()
        cnt_b4 = _bare_count(bare)
        rc_bare = main()
        ck("预检被桩成「直接成功」（rc=0 但无判据标记）⇒ **拒推 rc=7**",
           rc_bare == 7, f"rc={rc_bare}")
        ck("反向自检：标记缺失时**远端与本地都没动**（不是先推了再报错）",
           remote_head() == head_b4 and local_head() == head_b4
           and _bare_count(bare) == cnt_b4,
           f"远端 {remote_head()[:8]} / 本地 {local_head()[:8]}")
        # ---- ⑩ 权威复核：**有标记但交不出可核对回执** ⇒ 仍须拒推 ----
        #     ⭐⭐ 第八轮复检（GLM#2，中）要的正是这条：仅凭"输出里有标记"仍是
        #        **自声明** —— 标记没绑定被检对象，一个 `sys.exit(0)` 的桩照样能打印它。
        put_stub(_STUB_MARK_NO_RCPT)
        # ⭐ 前提断言（必须在 `main()` **之前**判）：桩要真的进得了提交，得同时满足
        #   ① 内容就是它 ② mtime 已拨老（否则被「疑似在写」取消暂存）。
        #   上一版正是这两条都没验，才让四条「必须拒推」的用例集体假绿。
        #   ⚠ 不能事后拿 `HEAD:tools/preflight.py` 验：被拒时 `main()` 已把提交回滚了。
        ck("前提自检：待测桩已就位且 mtime 已拨老 ⇒ 它真的会进本次提交"
           "（上一版因缺这条，权威用例在测**旧桩** = 假绿）",
           pfp.read_text(encoding="utf-8") == _STUB_MARK_NO_RCPT
           and time.time() - pfp.stat().st_mtime >= INFLIGHT_SEC)
        mm3 = work / "later3.md"
        mm3.write_text("v5\n", encoding="utf-8")
        os.utime(mm3, (old, old))
        head_b5 = local_head()
        cnt_b5 = _bare_count(bare)
        rc_nr = main()
        ck("权威复核：预检**有标记但没交回执** ⇒ **拒推 rc=7**"
           "（标记可伪造 ⇒ 不能作为放行依据）",
           rc_nr == 7, f"rc={rc_nr}")
        ck("权威复核拒绝时**远端未动**（内容没出站）",
           remote_head() == head_b5 and _bare_count(bare) == cnt_b5,
           f"远端 {remote_head()[:8]} / 计数 {_bare_count(bare)} vs {cnt_b5}")
        ck("权威复核拒绝时**本次提交已回滚**（不留半成品进本地历史 ——"
           "否则下次推送照样把它带上去，闸门只拖了一晚）",
           local_head() == head_b5, f"本地 {local_head()[:8]} vs {head_b5[:8]}")
        _st5 = {}
        try:
            _st5 = json.loads(STATE.read_text(encoding="utf-8"))
        except ValueError:
            pass
        ck("权威复核拒绝的重因写明是**自声明**（不是笼统的『失败』）",
           "自声明" in str(_st5.get("last_error") or ""), str(_st5.get("last_error"))[:90])

        # ---- ⑪ 权威复核：回执里的 tree sha 是**编的** ⇒ 独立重算当场揭穿 ----
        put_stub(_STUB_MARK_BAD_TREE)
        mm4 = work / "later4.md"
        mm4.write_text("v6\n", encoding="utf-8")
        os.utime(mm4, (old, old))
        head_b6 = local_head()
        rc_bt = main()
        ck("权威复核：回执称扫的是**另一棵树**（本进程重算后对不上）⇒ **拒推 rc=7**",
           rc_bt == 7, f"rc={rc_bt}")
        ck("反向自检：tree sha 对不上时本地也已回滚（不是先留下再报错）",
           local_head() == head_b6, f"本地 {local_head()[:8]} vs {head_b6[:8]}")
        _st6 = {}
        try:
            _st6 = json.loads(STATE.read_text(encoding="utf-8"))
        except ValueError:
            pass
        ck("该拒绝的判词是**被检对象对不上**（不是别的失败被误当成这一条）",
           "将要推送的那棵树" in str(_st6.get("last_error") or ""),
           str(_st6.get("last_error"))[:90])

        # ---- ⑫ 回执**不新鲜** ⇒ 拒推（第九轮 · GLM#1）----
        #     对象指纹全对，只是那份回执是"很久以前"的 —— 拿它给本次背书 = 没检查。
        put_stub(_STUB_MARK_STALE)
        mm5 = work / "later5.md"
        mm5.write_text("v7\n", encoding="utf-8")
        os.utime(mm5, (old, old))
        head_b7 = local_head()
        rc_st = main()
        ck("权威复核：回执**超出新鲜度上限**（对象对得上也不行）⇒ **拒推 rc=7**",
           rc_st == 7, f"rc={rc_st}")
        ck("反向自检：过期回执被拒时本地也已回滚", local_head() == head_b7,
           f"本地 {local_head()[:8]} vs {head_b7[:8]}")

        # ---- ⑬ 回执的 run_id **不是本次的** ⇒ 拒推（第九轮 · GLM#1）----
        put_stub(_STUB_MARK_OLD_RUN)
        mm6 = work / "later6.md"
        mm6.write_text("v8\n", encoding="utf-8")
        os.utime(mm6, (old, old))
        head_b8 = local_head()
        rc_or = main()
        ck("权威复核：回执**绑的是另一次运行**（run_id 不等）⇒ **拒推 rc=7**"
           "（否则上一次的回执能顶包）", rc_or == 7, f"rc={rc_or}")
        ck("反向自检：run_id 不符被拒时本地也已回滚", local_head() == head_b8,
           f"本地 {local_head()[:8]} vs {head_b8[:8]}")

        # ---- ⑬-bis 回执声明的口径**不是权威** ⇒ 拒推（第十轮 · DeepSeek-1 高）----
        #     字段全对、也"确实扫过"，但它扫的是**目录**：目录可以带未提交改动，
        #     与"将要推送的那棵树"不保证是同一份 ⇒ "权威性靠调用方自觉"没被消除。
        put_stub(_STUB_MODE_WORKTREE)
        mm6b = work / "later6b.md"
        mm6b.write_text("v8b\n", encoding="utf-8")
        os.utime(mm6b, (old, old))
        head_b8b = local_head()
        rc_mw = main()
        ck("权威复核：回执口径是**工作树**（其余字段全对）⇒ **拒推 rc=7**",
           rc_mw == 7, f"rc={rc_mw}")
        ck("反向自检：口径不符被拒时本地也已回滚", local_head() == head_b8b,
           f"本地 {local_head()[:8]} vs {head_b8b[:8]}")
        _st6b = {}
        try:
            _st6b = json.loads(STATE.read_text(encoding="utf-8"))
        except ValueError:
            pass
        ck("该拒绝的判词写的是**口径不是权威**（不是别的失败被误当成这一条）",
           "口径" in str(_st6b.get("last_error") or "")
           and "权威" in str(_st6b.get("last_error") or ""),
           str(_st6b.get("last_error"))[:90])

        # ---- ⑬-ter 回执**未声明不短路** ⇒ 拒推（第十四轮 · DeepSeek-5 中）----
        #     九项若某项先判红即早退，**最后**那道「受检数空洞守卫」在前项一红时永不可达，
        #     于是"扫到 0 个"这种最危险的状态会被一个更早的红掩盖。
        put_stub(_STUB_SC_TRUE)
        mm6c = work / "later6c.md"
        mm6c.write_text("v8c\n", encoding="utf-8")
        os.utime(mm6c, (old, old))
        head_b8c = local_head()
        rc_sc = main()
        ck("权威复核：回执**未声明不短路**（其余字段全对）⇒ **拒推 rc=7**",
           rc_sc == 7, f"rc={rc_sc}")
        ck("反向自检：不短路未声明被拒时本地也已回滚", local_head() == head_b8c,
           f"本地 {local_head()[:8]} vs {head_b8c[:8]}")
        _st6c = {}
        try:
            _st6c = json.loads(STATE.read_text(encoding="utf-8"))
        except ValueError:
            pass
        ck("该拒绝的判词写的是**不短路**（不是别的失败被误当成这一条）",
           "不短路" in str(_st6c.get("last_error") or ""),
           str(_st6c.get("last_error"))[:90])

        # ---- ⑬-quater 回执的顺序里**没有空洞守卫那一道** ⇒ 拒推（第十四轮 · DeepSeek-5）----
        put_stub(_STUB_SC_NO_GUARD)
        mm6d = work / "later6d.md"
        mm6d.write_text("v8d\n", encoding="utf-8")
        os.utime(mm6d, (old, old))
        head_b8d = local_head()
        rc_ng = main()
        ck("权威复核：回执的 `check_order` **不含空洞守卫那一道** ⇒ **拒推 rc=7**",
           rc_ng == 7, f"rc={rc_ng}")
        ck("反向自检：顺序缺道被拒时本地也已回滚", local_head() == head_b8d,
           f"本地 {local_head()[:8]} vs {head_b8d[:8]}")

        # ---- ⑭ 反向自检：把**诚实的**桩放回去 → 两阶段都放行 ----
        #     （证明上面那些不是「什么都拒」的恒真守卫）
        put_stub(_STUB_OK)
        rc_ok2, _o2, _rc2 = run_preflight()
        ck("反向自检：带标记的桩放回去 → 提交前预检放行（证明拒推不是恒真）",
           rc_ok2 == 0, f"rc={rc_ok2}")
        _wt, _wt_err = make_worktree("HEAD")
        ck("能建出**临时工作树**（权威复核的对象 = 提交树；建不出来就该拒推）",
           _wt is not None, _wt_err)
        if _wt is not None:
            try:
                rc_ok3, _o3, rcp3 = run_preflight(authoritative=True, workdir=_wt)
            finally:
                drop_worktree(_wt)
            ck("反向自检：**诚实的**桩（真算 tree sha 并交回执）→ 权威复核放行",
               rc_ok3 == 0 and rcp3.get("tree_sha") == tree_sha("HEAD"),
               f"rc={rc_ok3} tree={str(rcp3.get('tree_sha'))[:12]}")
            ck("反向自检：临时工作树用完即清（不留 git worktree 登记，否则会累积）",
               not _wt.exists(), str(_wt))
        ck("反向自检：`git worktree list` 里只剩主工作树（没有演练残留）",
           len([x for x in git("worktree", "list").stdout.splitlines() if x.strip()]) == 1,
           git("worktree", "list").stdout.strip())

        # ---- ⑮ 运行锁：串行化（第九轮 · 混元#2）----
        LOCK = root / "locktest.lock"
        _ok1, _w1 = _real_acquire()
        ck("运行锁：首次取锁成功并落盘（并发推送会与「拒绝后回滚」打架）",
           _ok1 and LOCK.exists(), str(_w1))
        _ok2, _w2 = _real_acquire()
        ck("反向自检：**已持有**时再取 ⇒ 拒绝（不并列跑）", not _ok2, str(_w2))
        _real_release()
        ck("反向自检：释放后锁文件消失（不会把下一次备份挡在门外）", not LOCK.exists())
        # ⚠ 过期锁必须能被接管，但**只在该进程确实不在时**（第十轮 · GLM-4）：
        #   否则"进程挂起"会被误当成"崩溃残留"⇒ 两个推送同时改 HEAD/索引。
        _dead = json.dumps({"pid": 999999, "at": "2000-01-01T00:00:00"})
        LOCK.write_text(_dead, encoding="utf-8")
        _old_t = time.time() - (LOCK_MAX_AGE + 60)
        os.utime(LOCK, (_old_t, _old_t))
        _ok3, _w3 = _real_acquire()
        ck("反向自检：**过期**锁且持锁进程已不在 ⇒ 被接管（否则一次崩溃 = 备份长期停摆）",
           _ok3, str(_w3))
        _real_release()
        # 反例配对：同一条"过期"，但持锁进程**还活着** ⇒ 不得接管
        LOCK.write_text(json.dumps({"pid": os.getpid(), "at": "2000-01-01T00:00:00"}),
                        encoding="utf-8")
        os.utime(LOCK, (_old_t, _old_t))
        _ok4, _w4 = _real_acquire()
        ck("反向自检：过期但**持锁进程仍在** ⇒ 拒绝接管（证明上条不是「凡是过期都接管」）",
           not _ok4 and "仍在运行" in str(_w4), str(_w4)[:90])
        # 反向自检：持锁者判不出 ⇒ 也不接管（判不定不得读作可以接管）
        LOCK.write_text("{}", encoding="utf-8")
        os.utime(LOCK, (_old_t, _old_t))
        _ok5, _w5 = _real_acquire()
        ck("反向自检：持锁者**判不出** ⇒ 也不接管（判不定不得读作可以接管）",
           not _ok5 and "判不出" in str(_w5), str(_w5)[:90])
        _real_release()

        # ---- ⑯ 回滚语义：**返回值必须可核对**（第九轮 · DeepSeek#5 / GLM#2）----
        _head_now = local_head()
        _rb_ok, _rb_why = rollback_commit("0000000000000000000000000000000000000000")
        ck("回滚：目标 sha **不存在** ⇒ 明确返回失败（不许把失败报成成功）",
           not _rb_ok and bool(_rb_why), f"{_rb_ok} / {_rb_why}")
        ck("反向自检：回滚失败后 HEAD **没有被改坏**", local_head() == _head_now,
           f"{local_head()[:8]} vs {_head_now[:8]}")
        # ⭐ 第十轮抓出的真缺陷：回滚目标若是**当前 HEAD**，`git reset` 返回 0 却
        #   什么都没退 —— 报"已回滚"就是伪成功（内容留在本地历史，下次照推）。
        _rb2_ok, _rb2_why = rollback_commit(_head_now)
        ck("反向自检：回滚目标 = 当前 HEAD（空操作）⇒ **必须判失败**"
           "（否则「已回滚」是伪成功：内容没退、下次照样推上去）",
           not _rb2_ok and "空操作" in _rb2_why, f"{_rb2_ok} / {_rb2_why}")
        ck("反向自检：空操作被拒后 HEAD 仍未变（拒绝是干净的）",
           local_head() == _head_now, local_head()[:8])

        # ---- ⑰ 停线：回滚**失败**必须阻断后续运行（第九轮 · DeepSeek#5 / GLM#2）----
        #     受控注入：**只**替换 `rollback_commit`（其余全走真流程），
        #     且断言靠"外部可观测"（远端 sha / 提交数 / HEAD / 锁有没有被取）而非返回值。
        put_stub(_STUB_MARK_NO_RCPT)        # 必然被权威层拒绝的那个桩
        mm7 = work / "later7.md"
        mm7.write_text("v9\n", encoding="utf-8")
        os.utime(mm7, (old, old))
        _real_rb = rollback_commit
        rollback_commit = lambda target: (False, "注入的失败（演练）")   # noqa: E731
        head_b9 = local_head()
        cnt_b9 = _bare_count(bare)
        sys.argv = ["push.py"]
        rc_bl = main()
        rollback_commit = _real_rb
        ck("回滚失败时仍然拒推 rc=7（不是静默继续）", rc_bl == 7, f"rc={rc_bl}")
        ck("反向自检：回滚失败时**远端没动**（内容没出站）",
           remote_head() == head_b9 and _bare_count(bare) == cnt_b9,
           f"{remote_head()[:8]} / {_bare_count(bare)} vs {cnt_b9}")
        _st9 = read_state()
        ck("回滚失败 ⇒ **置位停线标记**（否则只是「持续失败」，没人会注意到）",
           bool(_st9.get("blocked")) and bool(_st9.get("blocked_at"))
           and "回滚失败" in str(_st9.get("blocked_reason") or ""),
           f"blocked={_st9.get('blocked')!r} reason={str(_st9.get('blocked_reason'))[:50]}")

        # 停线必须**真的阻断下一次**（不是只写个标记好看）——
        # 用锁的调用次数当外部观测：停线应早于**一切**动作。
        _lock_calls = {"n": 0}
        _prev_acq = acquire_lock

        def _acq_counted():
            _lock_calls["n"] += 1
            return _prev_acq()

        acquire_lock = _acq_counted
        mm8 = work / "later8.md"
        mm8.write_text("v10\n", encoding="utf-8")
        os.utime(mm8, (old, old))
        head_b10 = local_head()
        rc_8 = main()
        acquire_lock = _prev_acq
        ck("停线生效：下一次运行**直接被阻断** rc=8（不再每晚重复失败一遍）",
           rc_8 == 8, f"rc={rc_8}")
        ck("反向自检：停线期间**连运行锁都没取**、HEAD 未变、远端未动"
           "（停线应挡在一切动作之前）",
           _lock_calls["n"] == 0 and local_head() == head_b10
           and remote_head() == head_b9 and _bare_count(bare) == cnt_b9,
           f"取锁 {_lock_calls['n']} 次 / 本地 {local_head()[:8]} / 远端 {remote_head()[:8]}")
        sys.argv = ["push.py", "--health"]
        _rc_h_bl = cmd_health(3.0)
        sys.argv = ["push.py"]
        ck("停线时 `--health` 报**单独一档** rc=4"
           "（与「断供」分得开 —— 混在一起会让人去查网络，真正要做的是一条 reset）",
           _rc_h_bl == 4, f"rc={_rc_h_bl}")

        # 解除停线：`--unblock` 只清标记，并**核对真的清掉了**
        sys.argv = ["push.py", "--unblock"]
        _rc_ub = main()
        sys.argv = ["push.py"]
        ck("`--unblock` 解除停线并从状态里真的落掉标记（返回成功 != 真的清了）",
           _rc_ub == 0 and not read_state().get("blocked"), f"rc={_rc_ub}")

        # 反向自检：解除后必须**能恢复推送**（证明停线不是"再也起不来"的恒真守卫）
        put_stub(_STUB_OK)
        mm9 = work / "later9.md"
        mm9.write_text("v11\n", encoding="utf-8")
        os.utime(mm9, (old, old))
        rc_ok5 = main()
        ck("反向自检：解除停线后能恢复推送 rc=0（停线不是恒真守卫）",
           rc_ok5 == 0, f"rc={rc_ok5}")
    finally:
        REPO, REMOTE, BRANCH, STATE, LOCATED, LOCATE_SOURCE, ALLOW_LOCAL_REMOTE = real
        log, rotate_log, ensure_remote = real_log, real_rotate, real_ensure
        LOCK = real_lock
        acquire_lock, release_lock = _real_acquire, _real_release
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

        # ---- 回执新鲜度上限：**可调 ≠ 可任意放宽**（第十一轮复检 · GLM-3 低）----
        _d, _n = _resolve_receipt_max_age("")
        ck("回执上限：未覆盖 ⇒ 默认值、无留痕说明",
           _d == RECEIPT_MAX_AGE_DEFAULT and _n == "", f"{_d} / {_n!r}")
        _c, _n = _resolve_receipt_max_age("999999999")
        ck("回执上限：覆盖**越过硬上限** ⇒ 夹紧到硬上限（不被环境变量突破）",
           _c == RECEIPT_MAX_AGE_CEILING, f"{_c}")
        ck("回执上限：夹紧时**必须留痕**（静默放宽 = 架空守卫）", bool(_n.strip()), repr(_n[:70]))
        _w, _n = _resolve_receipt_max_age("1800")
        ck("回执上限：合法调宽 ⇒ 采纳并留痕",
           _w == 1800.0 and "调宽" in _n, f"{_w} / {_n!r}")
        _b, _n = _resolve_receipt_max_age("abc")
        ck("反向自检：非数字 ⇒ 不采纳、回落默认（并说明原因）",
           _b == RECEIPT_MAX_AGE_DEFAULT and "不是数字" in _n, f"{_b} / {_n!r}")
        _z, _n = _resolve_receipt_max_age("-1")
        ck("反向自检：非正数 ⇒ 不采纳、回落默认",
           _z == RECEIPT_MAX_AGE_DEFAULT and "非正数" in _n, f"{_z} / {_n!r}")
        ck("反例配对：硬上限**确实小于**那个荒谬覆盖值（证明夹紧不是恒等变换）",
           RECEIPT_MAX_AGE_CEILING < 999999999,
           f"ceiling={RECEIPT_MAX_AGE_CEILING}")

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
    ap.add_argument("--unblock", action="store_true",
                    help="人工处置完（已把坏提交 reset 掉）后解除**停线标记**")
    args = ap.parse_args()

    # ⚠ 自检必须在**写真实状态之前**返回 —— 否则它会把生产用的 push_state.json 覆盖掉。
    if args.selftest:
        return cmd_selftest()

    rotate_log()
    if args.unblock:
        # ⚠ 只清标记，**不**替人做 `reset` —— 停线的成因必须由人确认已处置。
        #   清完立刻重读一次并核对（"返回成功"不等于"真的清了"）。
        _b = read_state()
        if not _b.get("blocked"):
            print("· 当前没有停线标记，无需解除。")
            return 0
        print(f"解除停线（原因曾是：{_b.get('blocked_reason') or '(未记录)'}）")
        write_state(blocked=False, blocked_reason="", blocked_at="")
        if read_state().get("blocked"):
            print("✗ 标记**没被真正清掉**（状态文件可能只读或被占用）")
            return 4
        print("✓ 已解除：下次运行不再被 0.0 段阻断")
        return 0
    if args.status:
        return cmd_status()
    if args.health:
        return cmd_health(args.max_days)

    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    write_state(last_attempt=stamp)
    # ⭐ 回执新鲜度上限**被覆盖必留痕**（第十一轮复检 · GLM-3 低）：
    #   既要打给人看（日志），也要落成机器可读的事实（状态文件）——
    #   "放宽了守卫"这件事本身如果只存在于某次会话的记忆里，就等于没有。
    if RECEIPT_AGE_NOTE:
        log(RECEIPT_AGE_NOTE)
        write_state(receipt_max_age=RECEIPT_MAX_AGE,
                    receipt_age_note=RECEIPT_AGE_NOTE)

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

    # ---- 0.0) 停线检查：**回滚失败后必须阻断后续运行** ----
    # ⭐ 由来（第九轮复检 · DeepSeek#5 / GLM#2，中）：
    #   权威层拒绝时会回滚本次提交；若**回滚本身失败**，那段没过闸的内容就留在本地历史里
    #   → 之后**每一次**权威复核都必拒。此时若链路继续跑，只是每晚重复失败一次，
    #   而 `last_success` 不再刷新这件事**只在有人主动看 --health 时才可见** ——
    #   这就是"看起来还在备份、其实早已停摆"。
    #   ⇒ 置位停线标记并**阻断后续运行**：把"持续静默失败"变成"显式停线 + 人工处置"。
    #   ⚠ 放在最前面（早于联网与预检）：停线期间不该再触发任何出站动作。
    _st0 = read_state()
    if _st0.get("blocked"):
        log("!" * 62)
        log(f"✗ **线路已停**（{_st0.get('blocked_at') or '时间未知'}）")
        log(f"     原因：{_st0.get('blocked_reason') or '(未记录)'}")
        log("     含义：上一次权威复核拒绝后**回滚失败** ⇒ 那段没过闸的内容仍在本地历史里，")
        log("           之后每次复核都会再拒。继续跑只会每晚重复失败（而且很难被注意到）。")
        log("     处置：① 人工 `git log --oneline` 找到那个坏提交；")
        log("           ② `git reset --mixed <上一个干净提交>`；")
        log("           ③ `python push.py --unblock` 解除停线，再重跑。")
        log("!" * 62)
        write_state(last_error=f"已停线（{_st0.get('blocked_reason') or ''}）")
        return 8
    log("· 未停线（`push_state.json` 无 blocked 标记）")

    # ---- 0) egress 守卫：**先确认"要推到哪儿"，再碰网络** ----
    # ⚠ 位置很关键：必须在**任何联网的 git 操作之前**（`ls-remote` 就在下面几行），
    #   否则守卫变成"事后再看"，而 `ls-remote` 已经拿着一个可疑 URL 出过网了。
    url = effective_remote_url()
    verdict = guard_remote_url(url)
    if verdict:
        log("!" * 62)
        log(f"✗ egress 守卫拒绝：{verdict}")
        log(f"     实际远端：{url or '(空)'}")
        log(f"     预期远端：{REMOTE_URL}")
        log("!" * 62)
        write_state(last_error=f"egress 拒绝：{verdict}")
        return 3
    kind, host, _ = parse_remote(url)
    if kind != "local":
        verdict = guard_ssh_setup()
        if verdict:
            log("!" * 62)
            log(f"✗ SSH 通道守卫拒绝：{verdict}")
            log("!" * 62)
            write_state(last_error=f"SSH 通道守卫拒绝：{verdict}")
            return 3
        log(f"· egress 守卫通过：{host} ← {SSH_ALIAS}（SSH 别名/主机密钥/身份均已落定）")
    else:
        log(f"· egress 守卫通过（本地远端，演练模式）：{url}")

    # ---- 0.5) 推送前预检（**快速反馈**层）：语法 / 断链 / 内容解耦 / 内容泄漏 ----
    # ⚠ 位置与 egress 守卫同理：必须在**提交与推送之前**。放后面等于"先推了再看"。
    # ⚠ 这一层跑在 `git add` 之前（看的是"索引 ∪ 未跟踪"），**结论强度有限** ——
    #   它只是"早失败、少做无用功"；**权威判定在 3.5**（扫提交树 + 回执独立重算）。
    rc_pf, out_pf, _ = run_preflight()
    if rc_pf != 0:
        log("!" * 62)
        log(f"✗ 推送前预检未通过 ⇒ **本次不推送**")
        for _line in (out_pf or "").splitlines():
            log("     " + _line)
        log("!" * 62)
        write_state(last_error=f"预处理拒绝（rc={rc_pf}）：{out_pf.splitlines()[-1][:120] if out_pf else '无输出'}",
                    preflight="fail")
        return rc_pf
    log("· 推送前预检通过（语法/断链/内容解耦/内容泄漏 全绿）")
    write_state(preflight="pass")

    # ---- 0.9) 运行锁：**串行化**（第九轮复检 · 混元#2）----
    # ⚠ 为什么必须：权威复核失败时会 `git reset` —— 若两个进程同时在跑
    #   （计划任务 + 人工手动），两边都在改 HEAD/索引，判断就都基于一个已经变了的仓库。
    #   取不到锁即**不推送**（fail-closed）；崩溃残留的锁超过 1 小时会被带警告接管。
    _got, _why = acquire_lock()
    if not _got:
        log("!" * 62)
        log(f"✗ 未取到运行锁：{_why}")
        log("  ⇒ **本次不推送**（并发推送会与「拒绝后回滚」打架）")
        log("!" * 62)
        write_state(last_error=f"未取到运行锁：{_why}")
        return 9
    log("· 已取到运行锁（本次备份独占）")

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
    # ⚠⚠ 必须在**提交之前**记下 HEAD：3.5 的回滚目标是它（见那里）。
    #   曾经取的是"提交之后"的 HEAD，于是 `reset` 把自己退回自己 = **空操作却报成功**
    #   ——被自检抓出来（第十轮）。这正是本项目最忌讳的「伪成功」。
    head_pre_commit = local_head()
    if files:
        msg = f"chore(自动备份): {datetime.now():%Y-%m-%d %H:%M} · {len(files)} 个文件"
        c = git("commit", "-q", "-m", msg)
        if c.returncode != 0:
            log(f"✗ 提交失败 rc={c.returncode}\n{c.stdout}\n{c.stderr}")
            write_state(last_error=f"提交失败 rc={c.returncode}")
            return 4
        log(f"✓ 已提交：{msg}")

    # ---- 3.5) **权威复核**：对「最终会被推送的那个提交树」再扫一次 ----
    # ⭐⭐ 由来（第八轮复检 · 混元#1 / DeepSeek#2 / GLM#3，三家一致）：
    #   0.5 的预检跑在 `git add` **之前** —— 它看的"索引 ∪ 未跟踪"并不是
    #   "提交之后真正要推的那棵树"，中间隔着 add / unstage / commit（TOCTOU）。
    #   ⇒ 提交之后、推送之前，把**那棵提交树检出到临时工作树**（`make_worktree`），
    #     让预检以它为对象再跑一遍（并拷入项目侧配置，使 P4 能取到词表）；
    #     并且**不采信**它自报的任何东西：回执里的 tree sha 要与本进程自己算的比对，
    #     口径必须是 `authority`（= 闸门当场证明了"受检目录是一次干净检出"）。
    #   ⚠ 位置必须在 commit 之后：`HEAD` 一旦确定，扫的就是**将要推上去的那一份**。
    #   ⚠⚠ 因此**失败时必须回滚本次提交**：权威层跑在 commit 之后，
    #      若不撤销，那段没过闸的内容就**进了本地历史**，下次推送照样带上去 ——
    #      闸门会变成"只拖一晚"。回滚用 `--mixed`：**工作树内容不动**（不丢东西），
    #      只是把这次提交退回暂存/未暂存状态。
    committed_now = bool(files)
    # ⚠ `head_scanned` = **提交之后**的 HEAD = 将要被推送的那棵树（TOCTOU 比对的基准）。
    #   回滚目标**不是**它，而是 `head_pre_commit`（提交之前）—— 两者必须分开，
    #   混用就会造出"reset 到自己、却报已回滚"的伪成功。
    head_scanned = local_head()
    if not head_scanned:
        log("✗ 取不到本地 HEAD ⇒ 无法确定「将要推送的那棵树」⇒ 不推送")
        write_state(last_error="取不到 HEAD（权威复核无法执行）")
        return 4
    # ⭐ 在**临时工作树**里跑：此时预检的五项检查**全部**作用在这棵提交树上
    #   （第九轮三家一致要求"唯一权威扫描对象 = 提交树"，靠换 ROOT 兑现，不靠分项模式）。
    wt, wt_err = make_worktree("HEAD")
    if wt is None:
        log("!" * 62)
        log(f"✗ **建不出临时工作树**（{wt_err}）⇒ 无法对提交树做权威复核 ⇒ 不推送")
        log("!" * 62)
        write_state(last_error=f"权威复核无法执行：建临时工作树失败（{wt_err}）",
                    preflight="fail-authoritative")
        return 4
    try:
        rc_a, out_a, receipt = run_preflight(authoritative=True, workdir=wt)
    finally:
        drop_worktree(wt)
    if rc_a == 0:
        head_after = local_head()
        # ⚠ 复核期间 HEAD 不得变，否则「我扫的那棵树」≠「我要推的那棵树」。
        if head_after != head_scanned:
            log(f"✗ 权威复核期间 HEAD 变了（{head_scanned[:8]} → {head_after[:8]}）"
                f" ⇒ 扫描对象与推送对象不一致，**不推送**")
            write_state(last_error="权威复核期间 HEAD 变化（TOCTOU）")
            return 4
    else:
        log("!" * 62)
        log(f"✗ 权威复核未通过（rc={rc_a}）⇒ **本次不推送**")
        for _line in (out_a or "").splitlines():
            log("     " + _line)
        rb_state = "n/a"
        if committed_now:
            # ⚠ 回滚到**提交之前**那个 sha（不是 `head_scanned` —— 那就成了 reset 到自己）。
            ok, detail = rollback_commit(head_pre_commit)
            if ok:
                rb_state = "ok"
                log(f"· 已回滚本次提交（`--mixed`，**工作树内容保留**）：{detail}")
            else:
                rb_state = "FAILED"
                log("!" * 62)
                log(f"✗ **回滚失败**（{detail}）")
                log("  ⚠ 后果不止「留在本地历史」：那段内容会一直留在树上，于是之后")
                log("    **每一次**权威复核都会拒绝 ⇒ 无人值守备份会**长期停摆**。")
                log("  ⇒ 已**置位停线标记**：后续运行会直接被阻断，不再每晚重复失败一遍。")
                log("    处置：人工介入 —— `git reset --mixed <上一个干净提交>`，")
                log("          然后 `python push.py --unblock` 解除停线，再重跑。")
                log("    在那之前 `--health` 会持续报不健康（`last_success` 不刷新）。")
                log("!" * 62)
        log("!" * 62)
        # ⚠ 回滚失败 ⇒ **同时置位停线标记**（否则后续每次运行都会走到这里重复失败，
        #   而"持续失败"与"已经停摆"在状态文件里必须能分开 —— 见 0.0 段）。
        _state_kw = {}
        if rb_state == "FAILED":
            _state_kw = {"blocked": True,
                         "blocked_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                         "blocked_reason": f"权威复核拒绝后回滚失败（{detail}）"}
        write_state(last_error=(f"权威复核拒绝（rc={rc_a}）："
                                f"{out_a.splitlines()[-1][:120] if out_a else '无输出'}"),
                    preflight="fail-authoritative", rollback=rb_state, **_state_kw)
        return rc_a
    log(f"· 权威复核通过：提交树 {str(receipt.get('tree_sha'))[:12]} / "
        f"受检文本文件 {receipt.get('files_scanned')} 个"
        f"（tree sha 由本进程独立重算比对，非采信自报）")
    write_state(preflight="pass-authoritative")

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
