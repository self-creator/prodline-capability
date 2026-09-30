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
"""

import argparse
import os
import subprocess
import sys
import time
from datetime import datetime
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
#   ⇒ 三条都落空时返回哨兵路径，`guard_capability_repo()` 会**拒绝推送**（rc=3）
#     —— 宁可今晚不备份，也不把内容推到错的地方。
def _default_repo() -> Path:
    env = os.environ.get("PRODLINE_CAPABILITY")
    if env:
        return Path(env).expanduser()
    pointer = Path(__file__).resolve().parent / "repo_path.txt"
    if pointer.exists():
        text = pointer.read_text(encoding="utf-8", errors="replace").strip()
        if text:
            return Path(text.splitlines()[0].strip()).expanduser()
    for p in Path(__file__).resolve().parents:
        if (p / "capability.py").exists() and (p / "cordis.toml").exists():
            return p
    return Path("<未定位：请设 PRODLINE_CAPABILITY 或在本目录放 repo_path.txt>")


REPO = _default_repo()
HERE = Path(__file__).resolve().parent
LOG = HERE / "push.log"
STATE = HERE / "push_state.json"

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
    env["GIT_SSH_COMMAND"] = "ssh -F " + str(Path.home() / ".ssh" / "config")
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


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="只报告，不提交不推送")
    ap.add_argument("--status", action="store_true", help="只打印状态")
    args = ap.parse_args()

    rotate_log()
    if args.status:
        return cmd_status()

    if not (REPO / ".git").exists():
        log(f"✗ 不是 git 仓库：{REPO}")
        return 2

    log("=" * 60)
    log("开始每晚备份" + ("（dry-run）" if args.dry_run else ""))
    ensure_remote()

    # ---- 1) 暂存全部改动 ----
    git("add", "-A", check=True)
    files = staged_files()
    if not files:
        log("· 无变更，跳过")
        return 0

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
    if not files:
        log("· 摘掉在写文件后无变更，跳过")
        return 0

    size = staged_size(files)
    log(f"· 待提交 {len(files)} 个文件 / {human(size)}")

    # ---- 2.5) 硬守卫：确认推的是能力仓库、且不含媒体 ----
    verdict = guard_capability_repo(files)
    if verdict:
        log(f"✗ 守卫拒绝：{verdict}")
        unstage(files)                      # 把暂存区退回，别让错误状态留在仓库里
        return 3
    log("· 守卫通过：这是能力仓库，暂存区无媒体")

    if args.dry_run:
        for rel in files[:20]:
            log("     " + rel)
        if len(files) > 20:
            log(f"     …另 {len(files) - 20} 个")
        return 0

    # ---- 3) 提交 ----
    msg = f"chore(自动备份): {datetime.now():%Y-%m-%d %H:%M} · {len(files)} 个文件"
    c = git("commit", "-q", "-m", msg)
    if c.returncode != 0:
        log(f"✗ 提交失败 rc={c.returncode}\n{c.stdout}\n{c.stderr}")
        return 4
    log(f"✓ 已提交：{msg}")

    # ---- 4) 推送 ----
    push = git("push", REMOTE, BRANCH)
    if push.returncode != 0:
        log(f"⚠ 常规 push 失败，尝试建立上游追踪…\n{push.stderr.strip()[:400]}")
        push = git("push", "-u", REMOTE, BRANCH)
    if push.returncode != 0:
        log(f"✗ 推送失败 rc={push.returncode}\n{push.stderr.strip()[:800]}")
        return 5
    for line in (push.stderr or push.stdout).splitlines():
        if line.strip():
            log("   " + line.strip())

    head = git("log", "-1", "--format=%h")
    log(f"✓ 推送完成，远端 {OWNER}/{REPO_NAME}#{BRANCH} 现为 {head.stdout.strip()}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:                      # 任何异常都要留痕，绝不静默
        log(f"✗ 未捕获异常：{type(exc).__name__}: {exc}")
        sys.exit(1)
