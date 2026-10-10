#!/usr/bin/env python3
"""一键重启出片服务（H3 WebUI + 出片队列）。

⚠️ 从 agent 工具链里调用时，**必须经计划任务中转**（见 <CODE>\\h3-service-boot\\boot.py）：
  2026-09-30 08:19 实测——即使加了 DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP，
  WebUI 与 run_queue **仍随调用所在进程树一起被回收**（08:19:03 起 → 08:21:44 全灭，只活 2m41s，
  GPU 回到 361MiB / 4%，queue.log 无新行、无 traceback）。
  ⇒ 结论：**DETACHED 只能脱离控制台，脱不开上层的 Windows Job 对象**。
  只有把进程挂到**计划任务**（宿主是 Task Scheduler 服务）才真正活得下去。

为什么 WebUI 要先起、先验健康，再投队列：
  run_queue 启动流程里会 wait_idle() 轮询 WebUI；服务没起来它会连报 3 次"轮询异常"
  才走自愈分支，慢且日志难看。先起、先验 /api/health，再投队列最干净。

用法（在 产线/ 目录下）：
  python _restart_service.py --status                        # 只看状态，不动任何东西
  python _restart_service.py --queue <队列>.json              # 队列名取自项目侧 pipeline.json
  python _restart_service.py --queue ... --no-queue           # 只起 WebUI
  python _restart_service.py --queue ... --dry-run            # 只体检，不启任何进程
  python _restart_service.py --queue ... --ensure             # 幂等自愈（计划任务周期调用）
"""
from __future__ import annotations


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

import argparse
import atexit
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

PROJ = Path(str(_proj_mod().PROJ))
_HERE = Path(__file__).resolve().parent              # 本插件目录
_PKG = _HERE.parent                                  # plugins/ 目录
LINE = PROJ / "产线"
RUNQ = _PKG / "queue-runner" / "run_queue.py"
LOGP = LINE / "queue.log"
def _cap_root() -> Path:
    """定位能力仓库根 —— 靠"哪一级有 `proj.py`"，**不写死仓库目录名**。

    ⚠ 旧实现的兜底会在 `here.parents` 里找一个**名为 `产线能力` 的目录**。
      2026-10-01 仓库改名 `prodline-capability/` 后，那条兜底**成了死代码**，
      而且它抛的错还指着已经不存在的旧名 —— 排查时会被带到完全错误的方向。
      **正确判据是"这一级有没有 proj.py"，不是"这一级叫什么名字"。**
    """
    here = Path(__file__).resolve()
    for p in here.parents:                                # plugins/infra-ops → … → 仓库根
        if (p / "proj.py").exists():
            return p
    env = os.environ.get("PRODLINE_CAPABILITY")            # 显式覆盖（换机 / 软链 / 别处一份）
    if env and (Path(env) / "proj.py").exists():
        return Path(env).resolve()
    raise RuntimeError(
        f"能力仓库根定位失败：{here} 的各级父目录下都没有 proj.py —— 请设 PRODLINE_CAPABILITY")


_CAP = _cap_root()
if str(_CAP) not in sys.path:
    sys.path.insert(0, str(_CAP))
from services.process import classify_lock, start_token  # noqa: E402


def _lock_body(pid: int) -> str:
    """锁内容 = pid + **出生指纹** + 人可读时间（第三行仅供人看）。

    第二行必须是出生指纹：只有「号码 + 出生时刻」才能回答"是不是同一个进程"。
    旧格式（第二行是人可读时间）会被 classify_lock 判 unknown → 保守不动（不抢跑）。
    """
    tok = start_token(pid)
    return f"{pid}\n{tok if tok is not None else '-'}\n{time.strftime('%Y-%m-%d %H:%M:%S')}\n"

GPULOCK = LINE / ".gpu_lock"
GUARDLOCK = LINE / ".guard_lock"
KEEPLOCK = LINE / ".keeper_lock"
QCONSOLE = LINE / "_queue_console.log"
KEEPLOG = LINE / "_keeper.log"
STATE = LINE / "_service_state.json"
# 第 5.5 关（槽时长真值）用的剧本：**默认值属项目内容**，从
# `<项目根>/产线/_project_data/pipeline.json` 的 `default_episode_script` 读。
# 取不到就是空串 → 下游按"文件不存在"跳过 F3 槽覆盖检查（并留日志），不猜。
SCRIPT = str(_proj_mod().project_data("pipeline").get("default_episode_script") or "")

# boot.py 真身（纯 ASCII 路径 = 计划任务 /TR 能安全解析）与它在项目内的副本。
# 副本存在的唯一理由：真身**既不在 git 仓库、也不在 backup.ps1 的备份范围**里
# （2026-09-30 体检发现，此前"靠 backup.ps1 留存"的记录是错的）——
# 而它是整条产线的**单点**，丢了自愈就彻底失效。副本随 git 走 = 唯一能异地恢复的凭据。
BOOT_LIVE = Path(str(_proj_mod().CODE_ROOT) + r"\h3-service-boot\boot.py")
BOOT_REPLICA = _HERE / "boot_launcher_replica.py"

# 「假活」告警阈值（分钟）。run_queue 的进度行是**每 30 秒**一条，
# 所以宁可选一个宽容值，也不要把"某个段恰好慢"误报成故障。
STALL_WARN_MIN = 30

# DETACHED_PROCESS：不继承控制台 → 脱离父进程的控制台/生命周期
# CREATE_NEW_PROCESS_GROUP：自成进程组 → 不受父进程组 Ctrl+C / 组级终止影响
DETACHED = (getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200))


def log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] [重启] {msg}"
    print(line, flush=True)
    try:
        with LOGP.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def log_keeper(msg: str) -> None:
    """keeper 的「无事发生」类日志 —— 单独一个文件，**不写 queue.log**。

    两个原因，都不是洁癖：
      ① queue.log 的 mtime 是「队列是否还在推进」的判据（见 log_stall_minutes）。
         keeper 每 10 分钟往 queue.log 塞一行，会让 mtime 永远新鲜 → 假活告警永不触发。
      ② 2026-09-30 的教训是「正常路径不留痕」导致查不出问题（见 boot.py）。
         这里反过来：**该留的痕要留，但不该污染别的判据**。
    """
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    try:
        with KEEPLOG.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def log_stall_minutes():
    """最后一条**真实进度行**距今多少分钟。返回 None = 判不出来。

    ⚠ 不能用 queue.log 的 mtime —— 那是个会自我污染的判据：
    keeper 的 `log()`、以及任何人手工跑一次 `--dry-run`，都会往 queue.log 追加一行，
    mtime 立刻变"刚刚"，于是"假活告警"永远显示健康。
    （2026-09-30 实测：跑完 `--status` + `--dry-run` 后，停滞时间从 5.5 分钟缩成 3.0 分钟。
      判据被自己的日志刷新 —— 跟"回读实测值当声明"是同一类错误的变体。）
    所以取**最后一条非 [重启] 行**的时间戳来算。
    ⚠ 日志里只有 HH:MM:SS，跨天要往回绕（算出来在未来 → 减一天）。
    """
    try:
        lines = LOGP.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    now = time.time()
    for ln in reversed(lines):
        if "[重启]" in ln:
            continue
        m = re.match(r"^\[(\d{2}):(\d{2}):(\d{2})\]", ln.strip())
        if not m:
            continue
        h, mi, s = (int(x) for x in m.groups())
        lt = time.localtime(now)
        cand = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, h, mi, s, 0, 0, -1))
        if cand > now:          # 时间戳在未来 → 它其实是昨天的
            cand -= 86400
        return (now - cand) / 60.0
    return None


def _legacy_proc_start_token(pid: int):
    """取进程创建时间（Windows FILETIME 整数），用于识别"是不是同一个进程"。

    ⚠ 为什么需要它（2026-09-30 定位）：`_pid_alive(pid)` 只回答"这个号码有没有被占用"，
    **不回答"占用它的是不是我原来那个进程"**。Windows 会复用 PID —— 于是
    `.keeper_lock` 里残留的旧 pid 一旦被任意新进程占上，"另一 keeper 实例在跑"就恒为真，
    keeper 每次触发都静默 return 0，**自愈永久停摆而外表毫无异常**。
    `.gpu_lock` 有 `age > GPU_LOCK_STALE` 兜底（run_queue.py），`.keeper_lock` 当时没有，
    而它的持有者是**长驻**的（前台监督跑队列，可能数小时），又不适合用"锁龄"判残留
    —— 所以正解是校验**进程身份**：号码一样 + 出生时刻一样，才认定是同一进程。

    纯 ctypes，不依赖 psutil/wmic（wmic 在本机沙箱被禁用）。取不到返回 None。
    """
    if os.name != "nt" or pid <= 0:
        return None
    import ctypes
    from ctypes import wintypes

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    k32 = ctypes.windll.kernel32
    h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return None
    try:
        created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
        ok = k32.GetProcessTimes(h, ctypes.byref(created), ctypes.byref(exited),
                                 ctypes.byref(kernel), ctypes.byref(user))
        if not ok:
            return None
        return (created.dwHighDateTime << 32) | created.dwLowDateTime
    except Exception:  # noqa: BLE001
        return None
    finally:
        k32.CloseHandle(h)


def read_lock(path: Path) -> tuple[int, str | None]:
    """读锁文件 → (pid, token)。token 为 None 表示旧格式（只有 pid 一行）。"""
    try:
        parts = path.read_text(encoding="utf-8", errors="replace").split()
    except OSError:
        return 0, None
    if not parts:
        return 0, None
    try:
        pid = int(parts[0])
    except ValueError:
        return 0, None
    return pid, (parts[1] if len(parts) > 1 else None)


def write_lock(path: Path, pid: int) -> None:
    """写锁：pid + 出生时刻。出生时刻取不到时写 "-"，读回视为"无法校验"。

    ⚠ 调用的是本模块自备的 `_legacy_proc_start_token`（2026-10-01 stopline_patches.py
      把 keeper 自备的 `proc_start_token` 改名为 `_legacy_*`、判据真源迁到 services/process.py）。
      此处必须用改名后的名字，否则 NameError 让整个 --ensure 崩在写锁之前。
    """
    tok = _legacy_proc_start_token(pid)
    path.write_text(f"{pid}\n{tok if tok is not None else '-'}\n", encoding="utf-8")


def lock_holder_is_same(path: Path) -> tuple[bool, str]:
    """判断锁的持有者是"原来那个进程"还是"PID 被复用/已死"。

    返回 (是否同一进程, 说明)。**判不出身份时返回 False** —— 宁可重入一次恢复流程
    （它自己会先查 .gpu_lock，不会真的抢跑），也不能把陌生进程当成 keeper 而永久停摆。
    """
    pid, tok = read_lock(path)
    if not pid:
        return False, "锁内容为空或不可解析"
    if not _legacy_pid_alive_any(pid):
        return False, f"pid={pid} 已不存活"
    if tok in (None, "-"):
        return False, f"pid={pid} 存活但锁内无出生时刻（旧格式）→ 无法确认身份"
    now = _legacy_proc_start_token(pid)
    if now is None:
        return False, f"pid={pid} 存活但读不到其出生时刻 → 无法确认身份"
    if str(now) == tok:
        return True, f"pid={pid} 存活且出生时刻一致"
    return False, f"pid={pid} 存活但出生时刻不符（PID 已被复用，锁是残留）"


def _legacy_pid_alive_any(pid: int) -> bool:
    """本模块内的存活判定。run_queue 的同名函数在 main() 里才加载，
    锁的校验发生在 `--status` 之类不加载 run_queue 的路径上也可能被调用，故自备一份。
    ⚠ 不用 os.kill(pid, 0) —— Windows 上 Python 会把任意信号走 TerminateProcess。"""
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    import ctypes
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    k32 = ctypes.windll.kernel32
    h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return False
    k32.CloseHandle(h)
    return True


def queue_alive_by_gpu_lock() -> tuple[bool, str]:
    """用 .gpu_lock（真相源）判断"是否真有队列在跑"。用于 keeper 锁身份存疑时的交叉验证。"""
    if not GPULOCK.exists():
        return False, ".gpu_lock 不存在"
    pid, tok = read_lock(GPULOCK)
    state, why = classify_lock(pid, tok)
    if state == "same":
        return True, f".gpu_lock {why}"
    if state == "unknown":
        # 「判不出身份」**不等于**「没有生产」—— 判据方向刻意保守：
        # 宁可不重启（Keeper 每轮都会再看），也不能在不确定时抢跑。
        return True, f".gpu_lock {why} → 按「可能有生产」保守处理"
    return False, f".gpu_lock 残留（{why}）"


def boot_launcher_sync() -> str:
    """校验 boot.py 真身与项目内副本是否一致 —— 防止这个**单点**悄悄漂移。

    真身不在 git、也不在任何备份里；副本随 git 走。
    两个文件的代价是"会漂移"，所以每次 `--status` 都验一次（靠纪律不如靠体检）。
    """
    if not BOOT_LIVE.exists():
        return f"✗ 真身不存在（{BOOT_LIVE}）→ 可从副本恢复"
    if not BOOT_REPLICA.exists():
        return "⚠ 项目内副本缺失 → launcher 已无异地备份"
    try:
        if BOOT_LIVE.read_bytes() == BOOT_REPLICA.read_bytes():
            return "✓ 与项目内副本一致"
    except OSError as exc:
        return f"⚠ 读取失败（{exc}）"
    return "⚠ 已漂移（真身改过、副本未同步）→ 用真身覆盖副本后再提交"



def load_runq():
    """复用 run_queue 的常量与探活函数（单一事实源，避免两处抄端口/环境变量）。"""
    spec = importlib.util.spec_from_file_location("run_queue_rs", RUNQ)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def gpu_brief() -> str:
    try:
        r = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used,memory.total,utilization.gpu",
             "--format=csv,noheader"],
            capture_output=True, text=True, timeout=15)
        return (r.stdout or "").strip() or "nvidia-smi 无输出"
    except Exception as exc:  # noqa: BLE001
        return f"nvidia-smi 不可用（NVML 本机常误报，非致命）: {exc}"


def py_procs() -> list[str]:
    """列出 python 进程（tasklist 在本机可用；wmic 被沙箱禁用）。"""
    try:
        r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq python.exe", "/FO", "CSV", "/NH"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        return [ln for ln in (r.stdout or "").splitlines() if "python" in ln.lower()]
    except Exception:  # noqa: BLE001
        return []


def clear_stale_locks(mod) -> None:
    """清理死进程留下的锁（活着的锁一律不动 —— 那是别的生产在跑）。"""
    if GPULOCK.exists():
        pid, tok = read_lock(GPULOCK)
        state, why = classify_lock(pid, tok)
        if state in ("same", "unknown"):
            log(f"· .gpu_lock {why} → 不动（判不出身份时保守不动）")
        else:
            log(f"· 清理残留 .gpu_lock（{why}）")
            GPULOCK.unlink(missing_ok=True)
    if GUARDLOCK.exists():
        try:
            pid = int(GUARDLOCK.read_text(encoding="utf-8", errors="replace").split()[0])
        except Exception:  # noqa: BLE001
            pid = 0
        if pid and mod._pid_alive(pid):
            log(f"· .guard_lock 持有者 pid={pid} 存活 → 不动")
        else:
            log(f"· 清理残留 .guard_lock（pid={pid} 已不存活）")
            GUARDLOCK.unlink(missing_ok=True)


def start_webui(mod, timeout: int) -> int:
    """确保 WebUI 就绪；返回其 pid（复用时为 0）。失败返回 -1。"""
    if mod.health_ok():
        log("· WebUI 已在运行（/api/health OK）→ 复用，不重启")
        return 0
    log("WebUI 未运行 → 清残留 → detached 启动")
    # ⚠ 不要加 text=True：中文 Windows 下 taskkill 输出是 GBK，Python 3.13 按 UTF-8 解码
    #   会在 _readerthread 里抛 UnicodeDecodeError（不致命但刷栈很脏）。收字节即可。
    subprocess.run(["taskkill", "/F", "/IM", "h3-workbench.exe"], capture_output=True)
    try:
        r = subprocess.run(["netstat", "-ano"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        for ln in (r.stdout or "").splitlines():
            if ":7860" in ln and "LISTENING" in ln:
                pid = ln.split()[-1]
                subprocess.run(["taskkill", "/F", "/PID", pid], capture_output=True)
                log(f"  已结束占用 7860 的进程 PID={pid}")
    except Exception as exc:  # noqa: BLE001
        log(f"  端口清理异常（忽略）: {exc}")
    time.sleep(3)

    env = {**os.environ, **mod.WEBUI_ENV}
    env["PYTHONPATH"] = str(mod.H3_ROOT / "src")
    env["PATH"] = str(mod.H3_ROOT / ".h3-workbench" / "bin") + os.pathsep + env.get("PATH", "")
    exe = mod.H3_ROOT / ".venv" / "Scripts" / "h3-workbench.exe"
    if not exe.exists():
        log(f"✗ 找不到 {exe} → 人工介入")
        return -1
    p = subprocess.Popen(
        [str(exe), "--host", "127.0.0.1", "--port", "7860", "--workspace", str(mod.H3_ROOT)],
        cwd=str(mod.H3_ROOT), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        # CREATE_NO_WINDOW 双保险：h3-workbench.exe 是控制台程序，个别拉起路径下
        # 即使 DETACHED 也会出控制台黑窗（2026-10-10 用户实测弹窗）
        creationflags=DETACHED | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
    log(f"  WebUI 已 detached 启动 pid={p.pid} → 等待 /api/health（上限 {timeout}s）")
    for i in range(max(1, timeout // 5)):
        time.sleep(5)
        if mod.health_ok():
            log(f"✓ WebUI 就绪（用时约 {i * 5 + 5}s）")
            return p.pid
    log("✗ WebUI 未在超时内就绪 → 人工介入（查 <SOFT>\\MinimaxH3-ONNX\\_webui.log）")
    return -1


def start_queue(qf: Path, extra_args: list[str], supervise: bool = False,
                on_pid=None) -> int:
    """投队列。supervise=True 时**前台阻塞**（本进程即队列父进程，必须一直活着）。

    ⚠ 输出绝不接 DEVNULL。2026-09-30 事故：队列在「前置门禁之后、持锁之前」被终止，
    错误文本全进了黑洞，只剩一句"已退出"，无法定位 —— 诊断信息比干净更重要。

    `on_pid(pid)`：拿到子进程 pid 后立刻回调。**supervise 模式必须用它** ——
    早先这里用 `subprocess.run`（阻塞且不暴露 pid），导致 `_service_state.json`
    里 `queue_pid` 恒为 null：那不是"没数据"，那是**写了一个错的值**，
    比缺字段更容易骗过后来人（2026-09-30 体检发现）。
    """
    cmd = [sys.executable, str(RUNQ), "--queue", str(qf), "--skip-finish"] + extra_args
    mode = "监督模式（前台，父进程存活 = 队列存活）" if supervise else "detached"
    # ⭐ 强制子进程 stdout 走 UTF-8：计划任务/重定向下默认是 GBK(cp936)，
    #   而 run_queue 会 print ⚠/✓/✗/▶ 等非 GBK 字形 → UnicodeEncodeError 直接崩队列。
    #   2026-09-30 实锤（08:42 / 09:00 两次 <20s 退出）。run_queue 内部也做了 reconfigure 兜底，
    #   这里设环境变量是"根上"的一层（对它所调起的 h3_shot.py 等下游同样生效）。
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
    # 子进程自己持有句柄，父进程退出后仍可继续写；用行缓冲避免尾部丢失
    fh = QCONSOLE.open("a", encoding="utf-8", errors="replace")
    fh.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} 队列启动（{mode}）"
             f" pid={os.getpid()} =====\n")
    fh.flush()
    if supervise:
        log(f"✓ [{mode}] 运行 run_queue（{qf.name}）"
            f"｜args: {' '.join(extra_args) or '(无)'}｜控制台 → {QCONSOLE.name}")
        # 用 Popen + wait 而不是 subprocess.run：同样阻塞，但能拿到 pid 落盘。
        p = subprocess.Popen(cmd, cwd=str(LINE), stdout=fh, stderr=subprocess.STDOUT, env=env)
        if on_pid is not None:
            try:
                on_pid(p.pid)
            except Exception as exc:  # noqa: BLE001
                log(f"  （pid 落盘失败，忽略：{exc}）")
        log(f"  run_queue pid={p.pid}（前台监督中，本进程退出前不会放手）")
        rc = p.wait()
        fh.flush()
        fh.write(f"===== {time.strftime('%H:%M:%S')} 队列退出 rc={rc} =====\n")
        fh.close()
        return rc
    p = subprocess.Popen(cmd, cwd=str(LINE), stdout=fh, stderr=subprocess.STDOUT,
                         creationflags=DETACHED, env=env)
    log(f"✓ 队列已 {mode} 启动 pid={p.pid}（{qf.name}）"
        f"｜args: {' '.join(extra_args) or '(无)'}｜控制台 → {QCONSOLE.name}")
    if on_pid is not None:
        try:
            on_pid(p.pid)
        except Exception as exc:  # noqa: BLE001
            log(f"  （pid 落盘失败，忽略：{exc}）")
    return p.pid


def queue_pending(mod, qf: Path):
    """算「还没出的段」。返回 None = **判不出来**（调用方必须按"有活干"处理）。

    ⚠ 判据必须与 run_queue 的续跑跳过**同源**（`OUT/{shot}_红果规格.mp4` 存在即完成），
    否则会出现"自愈以为没活干、但队列以为还有活"的分歧。
    ⚠ 任何不确定路径一律返回 None 而不是空列表 —— **"判不出来"绝不能被当成"不用干活"**，
    那会变成"自愈悄悄停摆"这种最坏的失败模式。
    """
    try:
        raw = json.loads(qf.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        log(f"⚠ 读队列失败（{exc}）→ 按「有活干」处理")
        return None
    if isinstance(raw, dict):
        items, forced = (raw.get("shots") or raw.get("queue") or []), bool(raw.get("force"))
    else:
        items, forced = raw, False          # 旧形态：裸数组
    if not items or not isinstance(items, list):
        return None
    if forced:
        return None                         # force 队列 = 一律重出 → 无法用文件存在性判完成
    try:
        # outdir 判据与 run_queue main 同源：队列级 outdir（相对项目根）优先于 ep 推导
        out = ((mod.PROJ / str(raw["outdir"])) if isinstance(raw, dict) and raw.get("outdir")
               else getattr(mod, "OUT", None) or (mod.PROJ / "成片" / "E1"))
        return [i["shot"] for i in items if not (out / f"{i['shot']}_红果规格.mp4").exists()]
    except Exception as exc:  # noqa: BLE001
        log(f"⚠ 判定待出段失败（{exc}）→ 按「有活干」处理")
        return None


def save_state(d: dict) -> None:
    d["at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        STATE.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as exc:
        log(f"  状态落盘失败（忽略）: {exc}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--queue", default=None, help="队列 JSON（相对 产线/ 或绝对路径）")
    ap.add_argument("--script", default=SCRIPT, help="剧本 md（第 5.5 关槽时长真值源）")
    ap.add_argument("--style-hint", default="3D卡通", help="画风前缀关键词")
    ap.add_argument("--webui-timeout", type=int, default=420, help="WebUI 就绪等待上限（秒）")
    ap.add_argument("--no-queue", action="store_true", help="只起 WebUI，不投队列")
    ap.add_argument("--no-script", action="store_true", help="不传 --script（关闭 F3 槽覆盖检查）")
    ap.add_argument("--no-qc", action="store_true",
                    help="透传 run_queue --no-qc：关质检钩子（manifest 未配的项目必须关，"
                         "否则全 UNVERIFIED → 换 seed 白烧 GPU 重出 2 轮）")
    ap.add_argument("--status", action="store_true", help="只打印状态后退出")
    ap.add_argument("--dry-run", action="store_true", help="只体检，不启动任何进程")
    ap.add_argument("--ensure", action="store_true",

                    help="幂等自愈：队列在跑则什么都不做；不在则恢复（供计划任务周期调用）")
    args = ap.parse_args()

    mod = load_runq()

    if args.status:
        print("=" * 62)
        print(f"时间       : {time.strftime('%Y-%m-%d %H:%M:%S')}")
        print(f"GPU        : {gpu_brief()}")
        print(f"WebUI健康  : {'OK' if mod.health_ok() else 'DOWN'}  (http://127.0.0.1:7860)")
        gp, _ = read_lock(GPULOCK)
        print(f".gpu_lock  : {gp if gp else '(不存在)'}")
        gd, _ = read_lock(GUARDLOCK)
        print(f".guard_lock: {gd if gd else '(不存在)'}")
        # .keeper_lock 要看**进程身份**而不是 pid 存活 —— 否则 PID 复用会被报成
        # "keeper 在跑"，而实际是自愈停摆（2026-09-30 体检发现）。
        print(f".keeper_lock: {lock_holder_is_same(KEEPLOCK)[1] if KEEPLOCK.exists() else '(不存在)'}")
        # 「假活」自查：.gpu_lock 声称队列在跑时，queue.log 是否真的在推进。
        # 这是唯一能在**不打断生产**的前提下发现"守卫还站着、其实早没人干活"的判据。
        stale = log_stall_minutes()
        if stale is None:
            print("queue.log  : 读不到")
        else:
            flag = ""
            if gp and mod._pid_alive(gp) and stale >= STALL_WARN_MIN:
                flag = f"  ⚠ 声称有队列却 {stale:.0f} 分钟无进展 → 疑似假活"
            print(f"queue.log  : {stale:.1f} 分钟前更新{flag}")
        print(f"python 进程: {len(py_procs())} 个")
        print(f"boot 真身  : {boot_launcher_sync()}")
        if STATE.exists():
            try:
                st = json.loads(STATE.read_text(encoding="utf-8"))
                print(f"服务状态   : mode={st.get('mode')} queue={st.get('queue')} "
                      f"queue_pid={st.get('queue_pid')} "
                      f"supervisor={st.get('supervisor_pid')} @{st.get('at')}")
            except Exception as exc:  # noqa: BLE001
                print(f"服务状态   : 读取失败（{exc}）")
        try:
            rj = mod.running_jobs()
            print(f"WebUI 在跑 : "
                  f"{[(j.get('id'), str(j.get('status')), j.get('progress')) for j in rj] or '无'}")
        except Exception as exc:  # noqa: BLE001
            print(f"WebUI 在跑 : 查询失败（{exc}）")
        if KEEPLOG.exists():
            try:
                tail = KEEPLOG.read_text(encoding="utf-8", errors="replace").splitlines()[-5:]
                print("keeper 近况:")
                for ln in tail:
                    print("    " + ln)
            except OSError:
                pass
        print("=" * 62)
        return 0

    if args.ensure:
        # 幂等：队列已在跑 → 什么都不做（绝不与进行中的生产抢 GPU）
        #
        # ⚠ 这里的判断刻意**保守**：只看 pid 存活，不做身份校验。
        # 因为两个方向的错代价极不对称 ——
        #   误判"队列在跑"：自愈不干活（停摆，可发现、可恢复）
        #   误判"队列不在"：起来第二个队列 → **抢 GPU，破坏正在跑的生产**（不可逆）
        # 所以宁可停摆也不冒险。停摆靠下面的「进度停滞告警」兜底暴露出来，不靠这里的激进判断。
        if GPULOCK.exists():
            pid, _ = read_lock(GPULOCK)
            if pid and mod._pid_alive(pid):
                stale = log_stall_minutes()
                if stale is not None and stale >= STALL_WARN_MIN:
                    log_keeper(f"⚠ --ensure：.gpu_lock 称队列存活 pid={pid}，但 queue.log 已 "
                               f"{stale:.0f} 分钟无新行（阈值 {STALL_WARN_MIN}）"
                               f"→ 疑似「假活」，需人工确认")
                else:
                    log_keeper(f"· --ensure：队列存活 pid={pid} → 无需动作")
                return 0
        # 防两个 keeper 实例叠加（例如上一轮还在等 WebUI 健康检查）
        # ⚠ 判"另有一个 keeper 在跑"必须校验**进程身份**，不能只看 pid 存活：
        #   Windows 会复用 PID，残留锁里的旧 pid 一旦被任意新进程占上，
        #   这个判断就恒为真 → keeper 每次触发都静默 return 0 → **自愈永久停摆**，
        #   而且外表完全正常（队列没了、没人报错、只有日志里少了几行）。
        #   `.keeper_lock` 的持有者是**长驻**的（前台监督跑队列，可能数小时），
        #   不能像 `.gpu_lock` 那样用"锁龄"判残留 → 只能校验进程出生时刻。
        if KEEPLOCK.exists():
            same, why = lock_holder_is_same(KEEPLOCK)
            if same:
                log_keeper(f"· --ensure：另一 keeper 实例在跑（{why}）→ 退出")
                return 0
            qa, qwhy = queue_alive_by_gpu_lock()
            if qa:
                # 身份存疑、但确有队列在跑 → 不接手（第二条前面已 return，这里兜住竞态）
                log_keeper(f"· --ensure：keeper 锁身份存疑（{why}），但 {qwhy} → 不介入，退出")
                return 0
            log(f"· --ensure：keeper 锁可接管（{why}；{qwhy}）→ 清理后继续恢复")
            KEEPLOCK.unlink(missing_ok=True)
        write_lock(KEEPLOCK, os.getpid())
        atexit.register(lambda: KEEPLOCK.unlink(missing_ok=True))
        # 队列已全部出片 → 不重启（否则每 10 min 白重启一次 WebUI）
        if args.queue:
            probe = Path(args.queue)
            if not probe.is_absolute():
                probe = LINE / probe
            if probe.exists():
                pend = queue_pending(mod, probe)
                if pend is not None and not pend:
                    log_keeper(f"· --ensure：队列 {probe.name} 已全部出片 → 无活可干，不重启")
                    return 0
        log("· --ensure：队列不在 → 进入恢复流程")

    log("=" * 62)
    log("重启出片服务（用户指令：主项目停不得）")
    log(f"GPU 现状：{gpu_brief()}")

    if args.dry_run:
        # ⚠ clear_stale_locks 曾经写在 dry-run 判断**之前** —— 于是
        # 「只体检，不启动任何进程」这句承诺是假的：它照样会删锁（写文件系统）。
        # 体检必须是纯只读的，否则"先 dry-run 看看"就成了一句危险的话。
        log(f"· --dry-run：WebUI {'已就绪' if mod.health_ok() else '需启动'}；"
            f"不启任何进程、不改任何文件")
        # 报告用的判据必须与 clear_stale_locks **同源**，否则"体检说会清理、真跑却不清理"
        # （.gpu_lock 是「看 pid 存活」，.keeper_lock 是「看进程身份」，两者不能混用）
        for lk, name, strict in ((GPULOCK, ".gpu_lock", False),
                                 (GUARDLOCK, ".guard_lock", False),
                                 (KEEPLOCK, ".keeper_lock", True)):
            if not lk.exists():
                log(f"· --dry-run：{name} 不存在")
                continue
            lp, _ = read_lock(lk)
            if strict:
                same, why = lock_holder_is_same(lk)
                # 别把"判不出身份"翻译成"已死" —— 第一版就是这么写的，报告自相矛盾
                # （同一行里既说"存活"又说"已死"）。而且 clear_stale_locks 根本不碰这个锁。
                verdict = ("持有者确认是同一进程 → 不动" if same else
                           "非本进程持有 → 仅 --ensure 分支会按「与 .gpu_lock 交叉验证」"
                           "决定是否接管（clear_stale_locks 不处理此锁）")
            else:
                same = bool(lp) and mod._pid_alive(lp)
                why = f"pid={lp} {'存活' if same else '已不存活'}"
                verdict = "持有者活着 → 不动" if same else "持有者已死 → 恢复流程会清理"
            log(f"· --dry-run：{name}（{why}）→ {verdict}")
        return 0

    clear_stale_locks(mod)

    wpid = start_webui(mod, args.webui_timeout)
    if wpid < 0:
        return 4
    if args.no_queue or not args.queue:
        log("· 未指定 --queue（或 --no-queue）→ 仅 WebUI 已就绪，结束")
        save_state({"webui_pid": wpid, "queue": None})
        return 0

    qf = Path(args.queue)
    if not qf.is_absolute():
        qf = LINE / qf
    if not qf.exists():
        log(f"✗ 队列文件不存在：{qf}")
        return 2

    extra: list[str] = []
    if not args.no_script and args.script:
        sp = Path(args.script)
        if not sp.is_absolute():
            sp = PROJ / args.script
        if sp.exists():
            extra += ["--script", args.script]
        else:
            log(f"⚠ --script 指向的文件不存在，跳过：{sp}")
    if args.style_hint:
        extra += ["--style-hint", args.style_hint]
    if args.no_qc:
        extra += ["--no-qc"]

    if args.ensure:
        # ⭐ 监督模式：本进程必须**一直活着**当队列的父进程。
        # 两次事故（08:19 / 08:42）都是「启动者一退出，队列随即消失」——
        # 所以自愈入口不能启完就走，得自己坐进队列里。
        st = {"webui_pid": wpid, "queue": qf.name, "queue_pid": None,
              "args": extra, "mode": "supervise", "supervisor_pid": os.getpid()}
        save_state(st)
        rc = start_queue(qf, extra, supervise=True,
                         on_pid=lambda p: save_state({**st, "queue_pid": p}))
        log(f"· [监督模式] 队列已退出 rc={rc}（控制台 → {QCONSOLE.name}）")
        tail = []
        try:
            tail = LOGP.read_text(encoding="utf-8", errors="replace").splitlines()[-8:]
        except OSError:
            pass
        for ln in tail:
            print("    " + ln)
        return 0 if rc == 0 else 6

    qpid = start_queue(qf, extra)
    save_state({"webui_pid": wpid, "queue": qf.name, "queue_pid": qpid, "args": extra})

    # 给队列 20s 起来，回读 queue.log 尾部做即时确认（前置门禁/启动失败会立刻写日志）
    time.sleep(20)
    alive = mod._pid_alive(qpid)
    log(f"· 队列进程存活检查：{'存活 pid=' + str(qpid) if alive else '✗ 已退出（见下方 queue.log 尾部）'}")
    try:
        tail = LOGP.read_text(encoding="utf-8", errors="replace").splitlines()[-10:]
        for ln in tail:
            print("    " + ln)
    except OSError:
        pass
    return 0 if alive else 5


if __name__ == "__main__":
    sys.exit(main())
