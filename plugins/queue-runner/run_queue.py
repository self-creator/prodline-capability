"""E1 出片串行队列守护（GPU 不留空档）

职责：
  1) 等当前 WebUI 里正在跑的任务结束
  2) 对它的产物补做「红果规格后处理」（若尚未做）
  3) 依次跑队列里的镜头（完整链路：生成 → lanczos 放大 → 规整）
  4) 全程写日志到 产线/queue.log

用法：
  python run_queue.py --queue <队列>.json
  python run_queue.py --queue <队列>.json --skip-finish   # 不补做在跑任务的后处理

队列 JSON 格式（相对项目根目录或绝对路径）：
  [{"shot": "1-6a", "prompt": "成片/E1/prompt_1-6a.txt", "steps": 4}, ...]

Ref2VA（锁角色形态）队列项扩展字段：
  ref      : ["角色库/小兽主角/参考图/00-定妆照.png", ".../06-角部形态特写.png"]  # → --ref-image，自动切 native + 5s
  duration : 15            # 秒（Ref2VA 要求 5-15）
  native   : true          # 标记 native 任务（停滞判据/硬上限按 native 放宽）

注意：队列项带 ref 时，h3_shot.py 会强制 temporal_mode=native、duration≥5s
（接口硬约束）。native 单段实测 5726s~>7200s（受参考图数/时长影响），
**不能用绝对耗时判假活**（会误杀）——run_shot 改用「进度停滞」判定，
停滞阈值 native 30min / segmented 10min，另设宽松硬上限兜底。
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
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

# ---------- 控制台编码自愈（2026-09-30 事故，重要）----------
# 由**计划任务 / 重定向**启动时，子进程 stdout 会退化成 GBK(cp936)。而本文件（及它调起的
# h3_shot.py）print 了大量**非 GBK 字形**：⚠ U+26A0 / ✓ U+2713 / ✗ U+2717 / ⏳ U+23F3 /
# ▶ U+25B6 / · U+00B7。→ 打到第一条 WARN 就 `UnicodeEncodeError` **直接崩掉整个队列**。
# 实测：08:42 与 09:00 两次「队列启动后 <20s 即退出」全是这个原因（rc=1），
# 且错误文本进了重定向文件才能看见 —— 日志里只剩「已退出」，极难定位。
# 修法：强制 stdout/stderr 走 UTF-8 + errors="replace"（宁可字形难看，**绝不能崩**）。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

BASE = "http://127.0.0.1:7860"
H3_ROOT = Path(str(_proj_mod().H3_ROOT))
PROJ = Path(str(_proj_mod().PROJ))
_PKG = Path(__file__).resolve().parent.parent        # plugins/ 目录
SHOT_PY = _PKG / "shot-h3" / "h3_shot.py"          # 搬迁后：走能力仓库，见 _PKG 定义
# 本集工作目录：代号由**队列 JSON 的 `ep` 字段**决定（main 读完队列后 `_set_ep()` 覆盖）。
# ⚠ 不要把某一集的代号写死在代码里 —— 那是**内容回流**（换集/换剧就要改代码）。
#    模块级先给默认值，是为了让 `--finish-shot` 这类**早于读队列**的路径也有目录可用。
DEFAULT_EP = 1
OUT = PROJ / "成片" / f"E{DEFAULT_EP}"


def _set_ep(ep) -> None:
    """按队列声明的集号切换本集工作目录（`main` 读到队列 JSON 后立即调用）。"""
    global OUT
    OUT = PROJ / "成片" / f"E{int(ep or DEFAULT_EP)}"


def _set_outdir(od) -> None:
    """队列级 `outdir`（相对项目根）：非数字目录名（预告片 / 番外 / 特别篇）用。

    给定时**优先于** ep 推导。项目不该为目录名差异写专属驱动脚本——
    换目录名是配置，不是代码（2026-10-03《吃了吗》预告片 Etrailer 实需）。
    """
    global OUT
    if od:
        OUT = PROJ / str(od)
LOG = PROJ / "产线" / "queue.log"

# ---------- 质检钩子（2026-09-29）----------
# 每段出片完成 → 自动跑 qc_gate.py（L1规格/L2完整性/L3身份/L4口型/L5文字，全 CPU）。
# 不合格 → **换 seed 重出**，最多 QC_MAX_ROUNDS 轮（与「防漂移终止条件」的轮次上限一致：
# 2 轮后仍不合格就记录待办、继续下一段，绝不无限迭代）。
# 质检环境与出片环境分离，避免动到 H3 的 venv；质检进程与出片串行执行（不并发抢 CPU）。
QC_PY = Path(_proj_mod().LATENTSYNC_ROOT.as_posix() + r"/.venv/Scripts/python.exe")
QC_GATE = _PKG / "qc-gate" / "qc_gate.py"
QC_MANIFEST = PROJ / "产线" / "shots_manifest.json"
QC_MAX_ROUNDS = 2

# ---------- 前置门禁（2026-09-29）----------
# 与质检钩子是**两件不同的事**，别混：
#   · 质检钩子（run_qc）治「生成随机性」—— 同输入换个 seed 可能就好了 → 换 seed 重出 ≤2 轮
#   · 前置门禁（这里）治「输入错误」—— prompt/时长/段名错了，换 100 个 seed 一样废
#     → 必须**拒绝出片、退回上游改输入**，否则白烧 1.8–2.5h GPU/段
# 实现：gate_prompt.py（第 5.5 关），纯规则纯 CPU <0.1s，与出片队列同进程内联调用。
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(_PKG / "stage-gates"))  # 跨插件：前置门禁 gate_prompt 在 stage-gates
try:
    import gate_prompt as GP  # noqa: E402
except Exception as _exc:  # noqa: BLE001
    GP = None
    print(f"[warn] 前置门禁不可用（{_exc}），将以 --no-pre-gate 行为运行", flush=True)
PRE_GATE_ON = True

OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def api(path: str, timeout: int = 20) -> dict:
    return json.load(OPENER.open(BASE + path, timeout=timeout))


def running_jobs() -> list[dict]:
    d = api("/api/jobs?limit=30")
    js = d if isinstance(d, list) else d.get("jobs", [])
    return [j for j in js if str(j.get("status")) in {"running", "queued", "pending"}]


# ---------- WebUI 自愈（2026-09-28 实测 WebUI 会无征兆退出，重启后可继续）----------
WEBUI_ENV = {
    "H3_PERSISTENT_WEIGHTS": "0",
    "H3_DEVICE_RESIDENT_HIDDEN": "0",
    "H3_VALIDATE_FINITE": "1",
}


def health_ok() -> bool:
    try:
        api("/api/health", timeout=5)
        return True
    except Exception:
        return False


def ensure_webui(timeout: int = 300, force: bool = False) -> bool:
    """WebUI 挂了就拉起来。返回是否可用。force=True 时无条件重启。"""
    if not force and health_ok():
        return True
    log("⚠ 重启 WebUI（清端口占用 → 重拉服务）...")
    # 1) 杀启动器
    subprocess.run(["taskkill", "/F", "/IM", "h3-workbench.exe"],
                   capture_output=True, text=True)
    # 2) 杀真正占用 7860 的进程（实测 h3-workbench.exe 只是启动器，
    #    实际服务是 <SOFT>\python311\python.exe，只杀启动器杀不干净）
    try:
        r = subprocess.run(["netstat", "-ano"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        for line in (r.stdout or "").splitlines():
            if ":7860" in line and "LISTENING" in line:
                pid = line.split()[-1]
                subprocess.run(["taskkill", "/F", "/PID", pid], capture_output=True)
                log(f"  已结束占用 7860 的进程 PID={pid}")
    except Exception as exc:
        log(f"  取端口占用失败（忽略）: {exc}")
    time.sleep(8)
    env = {**os.environ, **WEBUI_ENV}
    env["PYTHONPATH"] = str(H3_ROOT / "src")
    env["PATH"] = str(H3_ROOT / ".h3-workbench" / "bin") + os.pathsep + env.get("PATH", "")
    exe = H3_ROOT / ".venv" / "Scripts" / "h3-workbench.exe"
    # CREATE_NO_WINDOW：h3-workbench.exe 是控制台程序，只加 NEW_PROCESS_GROUP
    # 会继承父控制台弹黑窗（2026-10-10 用户实测弹窗）。NO_WINDOW 才真正无窗。
    subprocess.Popen([str(exe), "--host", "127.0.0.1", "--port", "7860",
                      "--workspace", str(H3_ROOT)],
                     cwd=str(H3_ROOT), env=env,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                                    | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)))
    for i in range(max(1, timeout // 6)):
        time.sleep(6)
        if health_ok():
            log(f"✓ WebUI 已重启（等待 {i * 6 + 6}s）")
            return True
    log("✗ WebUI 重启失败，请人工介入")
    return False


def port_up(port: int) -> bool:
    """检测某端口是否被监听（用于避让音频守护占用的 SoVITS）。"""
    try:
        r = subprocess.run(["netstat", "-ano"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        return any(f":{port}" in ln and "LISTEN" in ln.upper()
                   for ln in (r.stdout or "").splitlines())
    except Exception:  # noqa: BLE001
        return False


def wait_port_free(port: int = 9880, tag: str = "", max_wait_s: int = 1800) -> None:
    """等待 SoVITS(9880) 释放——audio_guard 会用同一块 GPU 跑音频，必须避让，
    否则 H3 视频任务与 SoVITS 同时占显存会 OOM（native 尤其吃显存）。

    超时保护：正常音频试听 5–10 分钟即结束；若占用超 max_wait_s（默认 30min）
    仍不释放，判定无活跃音频任务（audio_guard 可能已挂）→ 强制停端口进程放行。
    """
    t0 = time.time()
    while port_up(port):
        if time.time() - t0 > max_wait_s:
            log(f"  ⚠ 音频端口 {port} 占用超 {max_wait_s // 60} 分钟（判定无活跃音频任务）→ 强制释放")
            try:
                r = subprocess.run(["netstat", "-ano"], capture_output=True, text=True,
                                   encoding="utf-8", errors="replace")
                for ln in (r.stdout or "").splitlines():
                    if f":{port}" in ln and "LISTEN" in ln.upper():
                        pid = ln.split()[-1]
                        subprocess.run(["taskkill", "/F", "/PID", pid], capture_output=True)
                        log(f"    已停端口 {port} 进程 PID={pid}")
            except Exception as exc:  # noqa: BLE001
                log(f"    强制释放失败（忽略）: {exc}")
            time.sleep(5)
            return
        log(f"  音频端口 {port} 占用中（SoVITS 在跑），避让… {tag}")
        time.sleep(20)


# ---------- GPU 出片互斥锁（2026-09-30）----------
# 根因：wait_idle 只查 WebUI 任务队列，**没有跨进程互斥**。两个队列进程各自
# poll 到「空闲」（轮询间隔 20-30s + 提交后 WebUI 有注册延迟）就会**同时提交**
# → 真并发抢同一张卡 → 互相拖慢 → 停滞判据（segmented 600s）把正常的慢任务掐死。
#
# 实踩：queue7/queue8 并发跑 1-7a，任务困在 35.6% 纹丝不动 600s，被判定
# 「WebUI 异常」，白跑 ~2h；且两进程共写同一个 shot_1-7a.out 导致日志错乱。
#
# 处置：**整队列持锁**（一个进程跑完整个队列才轮到下一个）。GPU 只有一张，
# 串行总耗时不变，但彻底消除「同时 poll 到空闲」的竞争窗口。
# 释放：atexit 兜底（含 Ctrl+C）；被 SIGKILL 杀掉则靠 PID 存活检测 + 24h 兜底接管。
GPU_LOCK = PROJ / "产线" / ".gpu_lock"
GPU_LOCK_STALE = 24 * 3600          # PID 判定失效时的兜底（防 PID 复用导致永久阻塞）
_gpu_hold = 0                        # 同进程可重入计数

def _cap_root() -> Path:
    """定位能力仓库根 —— 兼容「产线/ 下的 runpy 垫片」这种跑法。

    ⚠ 垫片的 __file__ 在 产线/ 下，向上找不到 能力仓库根的 proj.py，故需第二条路径。
    """
    here = Path(__file__).resolve()
    for p in here.parents:                          # 真身在能力仓库下
        if (p / "proj.py").exists():
            return p
    for p in here.parents:                          # 垫片：产线/x.py → 项目根下的能力仓库
        cand = p / "产线能力"
        if (cand / "proj.py").exists():
            return cand
    raise RuntimeError("找不到 能力仓库根的 proj.py —— 路径真相源缺失")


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



def _pid_alive(pid: int) -> bool:
    """PID 是否存活。**不能用 os.kill(pid,0)** —— Windows 上 Python 会把
    任意信号走 TerminateProcess，sig=0 真的会杀掉目标进程。"""
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not h:
            return False
        k32.CloseHandle(h)
        return True
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def release_gpu_lock() -> None:
    """**强制**彻底释放（供 atexit / 异常退出兜底用，忽略重入计数）。"""
    global _gpu_hold
    if _gpu_hold > 0:
        _gpu_hold = 0
        try:
            GPU_LOCK.unlink()
        except OSError:
            pass


class GpuMutex:
    """跨进程 GPU 出片互斥（同进程可重入）。"""

    def __init__(self, tag: str = "", poll: int = 15):
        self.tag = tag
        self.poll = poll

    def acquire(self) -> None:
        global _gpu_hold
        if _gpu_hold:                      # 同进程已持有 → 重入
            _gpu_hold += 1
            return
        waited = False
        while True:
            try:
                fd = os.open(GPU_LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, _lock_body(os.getpid()).encode())
                os.close(fd)
                _gpu_hold = 1
                if waited:
                    log(f"✓ 取得 GPU 出片锁{('（' + self.tag + '）') if self.tag else ''}")
                else:
                    log(f"· 已持 GPU 出片锁{('（' + self.tag + '）') if self.tag else ''} pid={os.getpid()}")
                return
            except FileExistsError:
                pass
            holder, token = 0, None
            try:
                txt = GPU_LOCK.read_text(encoding="utf-8", errors="replace").split()
                holder = int(txt[0]) if txt else 0
                token = txt[1] if len(txt) > 1 else None
            except Exception:  # noqa: BLE001
                pass                    # 读不到 → 判据落 unknown（**不抢**，见下）
            try:                        # 锁龄**独立**取：内容读不出来时它仍是唯一线索
                age = time.time() - GPU_LOCK.stat().st_mtime
            except OSError:
                age = None
            # ⭐⭐ 顺序不可颠倒：**先做身份分类**，age 只作兜底。
            #   旧实现先判 `age > 24h ⇒ dead`，**无条件覆盖** classify_lock 的结论。
            #   而多段串行队列持锁 >24h 完全正常（一晚跑十几个镜头）⇒ 第二个队列进程
            #   会把**活锁**当残留清掉并直接抢卡 —— 这是 fail-open（显存直接爆）。
            #   ⇒ `same`（就是那个进程）/ `unknown`（判不出）**一律不动锁**；
            #     只有 `dead` / `stale` 才清；age 仅在"连身份都读不出"时兜底。
            state, why = classify_lock(holder, token)
            if state == "unknown" and age is not None and age > GPU_LOCK_STALE:
                state, why = "dead", (f"{why}；且锁龄 {age / 3600:.1f}h > "
                                      f"{GPU_LOCK_STALE / 3600:.0f}h ⇒ 兜底按残留处理")
            if state in ("dead", "stale"):
                log(f"· 清理残留 GPU 锁（{why}）")
                try:
                    GPU_LOCK.unlink()
                except OSError:
                    pass
                continue
            # same / unknown → 一律等待。
            # ⚠ 原实现把"读不到"当成"残留"直接抢 —— 那是 fail-open：
            #   「读不到」≠「没有持有者」，抢跑会让两个队列同时占卡。
            if not waited:
                log(f"⏳ 另一队列正持有 GPU 出片锁（pid={holder}）→ 排队等待，不抢卡…")
                waited = True
            time.sleep(self.poll)

    def release(self) -> None:
        """按重入计数递减释放；归零才真正放锁。"""
        global _gpu_hold
        if _gpu_hold <= 0:
            return
        _gpu_hold -= 1
        if _gpu_hold == 0:
            try:
                GPU_LOCK.unlink()
            except OSError:
                pass


# ---------- 阶段指纹（停滞判据的辅助信号，2026-09-30）----------
# WebUI 的 message 形如：
#   「仍在运行 · Ref2VA / main_block_27_mlp · 已耗时 2874 秒 · GPU 100% · CPU 105%」
# 其中「已耗时 / GPU% / CPU%」每次都变 → **不能直接比对 message**（会永远判为"在推进"，
# 使停滞检测失效，退化成只靠硬上限）。故提取**阶段标识**：block 编号保留（它是真信号），
# 动态数字丢弃。指纹不变 = 卡在同一算子 → 真停滞；指纹在变 = 在推进（进度条粒度粗）。
_PHASE_RE = re.compile(
    r"(main_token_refiner_block_\d+_\w+|main_block_\d+_\w+|Segment \d+/\d+[^·]*|"
    r"Video VAE[^·]*|VAE decode[^·]*|VAE encode[^·]*)"
)


def _phase_fingerprint(msg: str) -> str:
    """提取阶段指纹；匹配不到返回 ''（安全退化 → 退回只看 progress，不会误杀）。"""
    hits = _PHASE_RE.findall(msg or "")
    return "|".join(h.strip() for h in hits) if hits else ""


def wait_idle(tag: str = "") -> None:
    """阻塞直到 WebUI 没有任何在跑/排队的任务，且音频端口空闲。"""
    wait_port_free(tag=tag)
    fails = 0
    while True:
        try:
            rj = running_jobs()
            fails = 0
        except Exception as exc:  # WebUI 抖动不算失败；连续 3 次就自愈
            fails += 1
            log(f"轮询异常 {fails}/3（继续）: {exc}")
            if fails >= 3:
                ensure_webui()
                fails = 0
            time.sleep(20)
            continue
        if not rj:
            return
        j = rj[0]
        try:
            pct = float(j.get("progress") or 0) * 100
        except (TypeError, ValueError):
            pct = 0
        log(f"GPU 忙：{j.get('id')} {j.get('status')} {pct:.1f}% {j.get('message') or ''} {tag}")
        time.sleep(30)


def run_shot(shot: str, prompt_file: Path, steps: int = 4, extra: list[str] | None = None,
             max_sec: int = 3600, retry: bool = True, stall_sec: int = 900) -> bool:
    """出一段。用「进度停滞」判定 WebUI 假活，而不是绝对耗时。

    2026-09-28 两次教训：
      ① WebUI 会进入"假活"状态——job 一直 running、进度几乎不动，健康检查却仍 ok。
      ② 但**绝对耗时超时会误杀跑得慢的正常任务**：native Ref2VA 的 1-9a 跑到
         7146s 时进度还在 79.5%→82.0% 正常推进，却被 7200s 绝对上限杀掉，
         白跑 ~2 小时。native 单段耗时在 5726s(1-5a) ~ 6600s(1-6a) ~ >7200s(1-9a)
         之间浮动，**没有稳定的"正常耗时"可作判据**。

    故改为：
      · 每 30s 轮询进度；**进度停滞 stall_sec 秒无推进** → 判定假活（准确信号）
      · 另设宽松硬上限 max_sec 兜底（native 4h / segmented 1h），防"每次只涨 0.01%"
      · 取不到进度值（job 已结束但子进程在做放大/后处理）时不计时，避免误判
    """
    cmd = [sys.executable, str(SHOT_PY), "--shot", shot,
           "--prompt-file", str(prompt_file), "--steps", str(steps), "--outdir", str(OUT)]
    if extra:
        cmd += extra
    log(f"▶ 开始出片 {shot}（{prompt_file.name}）" + ("" if retry else " [重试]"))
    t0 = time.time()
    cap = PROJ / "产线" / f"shot_{shot}.out"
    reason: str | None = None
    # 子进程输出写文件（不用 PIPE：轮询期间不读会撑满管道阻塞子进程）
    with cap.open("w", encoding="utf-8", errors="replace") as fh:
        p = subprocess.Popen(cmd, stdout=fh, stderr=subprocess.STDOUT,
                             text=True, encoding="utf-8", errors="replace")
        last_pct = -1.0
        last_phase = ""
        last_change = t0
        while True:
            try:
                p.wait(timeout=30)
                break  # 子进程正常退出
            except subprocess.TimeoutExpired:
                pass
            now = time.time()
            try:
                rj = running_jobs()
                pct = float(rj[0].get("progress") or 0) * 100 if rj else None
                phase = _phase_fingerprint(rj[0].get("message") or "") if rj else ""
            except Exception:  # noqa: BLE001
                pct, phase = None, ""
            if pct is None:
                # 无在跑 job：子进程大概在做超分/后处理，视为活跃（不判停滞）
                last_change = now
            elif pct > last_pct + 0.05 or phase != last_phase:
                # progress **或** 阶段指纹任一推进 → 视为活着（2026-09-30 修复）。
                # 实踩：1-7a 困在 35.6% 纹丝不动 600s 被判「WebUI 异常」掐死，白跑 ~2h；
                # 但同期 message 一直在推进（main_block_04→09→14→…→35）——
                # H3 的 VAE/refiner 阶段进度条粒度粗（整段只算一步），
                # **progress 冻住 ≠ 任务死了**。真「假活」的特征是两者同时冻住。
                if pct is not None and last_pct >= 0 and int(pct) > int(last_pct):
                    log(f"    [生成] {int(now - t0)}s {pct:.1f}%")
                if pct is not None:
                    last_pct = pct
                last_phase = phase
                last_change = now
            if now - last_change > stall_sec:
                reason = f"进度停滞 {stall_sec}s（停在 {last_pct:.1f}%，阶段 {last_phase or '未知'}）"
                break
            if now - t0 > max_sec:
                reason = f"超硬上限 {max_sec}s（当前 {last_pct:.1f}%）"
                break
        if reason:
            p.kill()
            p.wait()

    if reason:
        log(f"⚠ {shot} {reason} —— 判定 WebUI 异常")
        for ln in cap.read_text(encoding="utf-8", errors="replace").splitlines()[-6:]:
            if ln.strip():
                log("    " + ln.strip())
        if retry:
            ensure_webui(force=True)
            return run_shot(shot, prompt_file, steps, extra, max_sec,
                            retry=False, stall_sec=stall_sec)
        return False

    for ln in cap.read_text(encoding="utf-8", errors="replace").splitlines()[-40:]:
        if ln.strip():
            log("    " + ln.strip())
    if p.returncode != 0:
        log(f"✗ {shot} 失败 rc={p.returncode}")
        ensure_webui()
        return False
    log(f"✓ {shot} 完成，用时 {int(time.time() - t0)}s")
    return True


def finish_pending(shot: str) -> None:
    """对刚跑完的 WebUI 手动作业产物，补做红果规格后处理。"""
    deliver = OUT / f"{shot}_红果规格.mp4"
    if deliver.exists():
        log(f"· {shot} 交付版已存在，跳过后处理")
        return
    outs = H3_ROOT / ".h3-workbench" / "outputs"
    cands = sorted(outs.rglob("*.mp4"), key=lambda p: p.stat().st_mtime)
    if not cands:
        log(f"· 未找到 {shot} 的原始产物，跳过后处理")
        return
    raw = cands[-1]
    log(f"· {shot} 补做后处理：{raw.name}")
    p = subprocess.run([sys.executable, str(SHOT_PY), "--shot", shot, "--sr-only",
                        str(raw), "--outdir", str(OUT)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    for ln in (p.stdout or "").splitlines():
        if ln.strip():
            log("    " + ln.strip())
    if p.returncode != 0:
        log(f"✗ {shot} 后处理失败：{(p.stderr or '')[-500:]}")


def set_seed(extra: list[str] | None, seed: int) -> list[str]:
    """替换/追加 --seed（质检不合格重出时换种子：同 seed 会复现同一种崩坏与幻觉）。"""
    ex = list(extra or [])
    if "--seed" in ex:
        ex[ex.index("--seed") + 1] = str(seed)
    else:
        ex += ["--seed", str(seed)]
    return ex


# 质检结论**种类** —— 与 `qc_gate.py` 的退出码契约一一对应。
#   ⚠ 为什么必须分得出「质检自身故障」：旧实现把 rc=1（质检进程自己崩了）与
#     rc=2（片子真的不合格）**一律当 FAIL** ⇒ 触发换 seed 重出。而"质检脚本挂了"
#     重出一百遍也挂，只会白烧 GPU（一段 native 出片 ≈ 30~40 分钟）。
#     「片子不合格」与「没检成」必须走不同的处置路径。
QC_PASS = "pass"                # rc=0 检了，合格
QC_UNVERIFIED = "unverified"    # rc=3 有未验证项（盲区，不重出）
QC_FAIL = "fail"                # rc=2 检了，不合格 → **可以**换 seed 重出
QC_ERROR = "qc_error"           # rc=1 及其他非零 ⇒ **质检自身故障**，绝不重出


def run_qc(shot: str) -> tuple[bool, dict, str]:
    """对刚出的段跑 qc_gate.py（L1–L5，全 CPU）。

    返回 (是否通过, 结论 dict, 结论种类)。**质检自身故障不阻断队列**（显式记日志并
    跳过本段，绝不触发重出）—— 否则一个质检脚本的 bug 会让整条产线白烧 GPU。
    """
    if not QC_GATE.exists() or not QC_PY.exists():
        log(f"  · 质检环境缺失，跳过 QC（{QC_GATE.name} / {QC_PY.name}）")
        return True, {}, QC_UNVERIFIED
    cmd = [str(QC_PY), str(QC_GATE), "--shot", shot, "--manifest", str(QC_MANIFEST),
           "--strict-unverified"]     # 让「未验证」以 rc=3 显式返回，而不是被当成"通过"
    try:
        p = subprocess.run(cmd, cwd=str(PROJ / "产线"), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=1800)
    except Exception as exc:  # noqa: BLE001
        log(f"  ⚠ 质检进程异常（不阻断队列、**不重出**）：{exc}")
        return False, {}, QC_ERROR
    qf = OUT / "_qc" / f"{shot}_qc.json"
    res: dict = {}
    if qf.exists():
        try:
            res = json.loads(qf.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            res = {}
    if p.returncode == 0:
        log(f"  ✓ 质检 PASS  {shot}")
        return True, res, QC_PASS
    if p.returncode == 3:
        # QC_UNVERIFIED：**不是失败，是盲区**（缺输入 / 门禁自身异常）。
        # 换 seed 重出解决不了"根本没检成"，故不触发重出；但必须显式记入待检清单，
        # 否则这一段会被后续读汇总的人当成"通过"（「没检查」≠「通过」）。
        ug = res.get("unverified_gates") or []
        log(f"  ⚠ 质检 UNVERIFIED  {shot}  gates={ug or '（详见 _qc）'}"
            f" ← 未验证 ≠ 通过，已记入 _qc/_qc_todo.md")
        return True, res, QC_UNVERIFIED
    if p.returncode != 2:
        # ⭐ 质检进程**自身**故障（rc=1 / 4 / 127 / 被信号杀 …）：
        #   片子合不合格**根本没判出来**。此时换 seed 重出 = 用 GPU 重试一个 CPU 侧
        #   的脚本 bug，纯浪费；必须记"质检自身故障"并**停止本段迭代**。
        tail = ((p.stderr or p.stdout or "").strip().splitlines() or ["（无输出）"])[-1]
        log(f"  ✗ 质检自身故障（rc={p.returncode}，**不是片子不合格**）{shot}"
            f" ← 不换 seed 重出（重出解决不了质检进程的问题，只会白烧 GPU）"
            f" ｜ 末行：{tail[:160]}")
        return False, res, QC_ERROR
    log(f"  ✗ 质检 FAIL  {shot}  gates={res.get('failed_gates') or '（详见 _qc）'}")
    for g in (res.get("failed_gates") or []):
        for why in (res.get(g, {}).get("reasons") or []):
            log(f"      ↳ {g}: {why}")
    return False, res, QC_FAIL


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--queue", required=True, help="队列 JSON")
    ap.add_argument("--finish-shot", default=None, help="先等这个镜头（正在跑）结束并补后处理")
    ap.add_argument("--skip-finish", action="store_true")
    ap.add_argument("--force", action="store_true",
                    help="强制重跑（默认续跑：交付版已出则跳过该镜头）")
    ap.add_argument("--then-ref-probe", action="store_true",
                    help="队列全部成功后，自动接着跑 ref_probe.py（Ref2VA 角形态验证）")
    ap.add_argument("--no-qc", action="store_true",
                    help="关闭「出片即质检 + 不合格自动换 seed 重出」（默认开启，见 run_qc()）")
    ap.add_argument("--script", default=None,
                    help="剧本 md —— 第 5.5 关的槽时长真值源（强烈建议给，缺了 F3 槽覆盖检查失效）")
    ap.add_argument("--style-hint", default=None,
                    help="画风前缀关键词（如「3D卡通」）—— 缺了记 WARN，保全剧画风统一")
    ap.add_argument("--no-pre-gate", action="store_true",
                    help="关闭前置门禁（默认开启）。前置 FAIL 时**拒绝启动队列**，"
                         "不给 --force 覆盖 —— 输入错重试无用，只会白烧 GPU")
    ap.add_argument("--pre-gate-only", action="store_true",
                    help="只跑前置门禁做体检，不启动队列（不会等 GPU、不会出片）")
    args = ap.parse_args()

    qpath = Path(args.queue)
    if not qpath.is_absolute():
        qpath = PROJ / "产线" / qpath
    # ⭐ 队列 JSON 读不出来 ⇒ **可读报错 + rc=1**，而不是裸 traceback。
    #   裸栈把"文件不存在"和"JSON 少个逗号"混成同一种不可读输出，排查时只能靠猜；
    #   且队列是整个出片的入口，入口就该说人话（本项目把「静默/不可读」列为同一类坑）。
    try:
        raw = json.loads(qpath.read_text(encoding="utf-8"))
    except FileNotFoundError:
        log("=" * 60)
        log(f"✗ 队列文件不存在：{qpath}")
        log("  → 检查 --queue 参数（相对路径按 <项目根>/产线/ 解析）")
        return 1
    except json.JSONDecodeError as exc:
        log("=" * 60)
        log(f"✗ 队列 JSON 解析失败：{qpath}")
        log(f"  → 第 {exc.lineno} 行第 {exc.colno} 列：{exc.msg}")
        log("  → 常见原因：多了一个尾逗号 / 注释 / 用了中文引号")
        return 1
    except OSError as exc:
        log("=" * 60)
        log(f"✗ 队列文件读不了：{qpath}  （{type(exc).__name__}: {exc}）")
        return 1
    # 集号随队列走：**立刻**切换本集工作目录 —— 其后所有 `OUT` 的使用都依赖它。
    _set_ep(raw.get("ep") if isinstance(raw, dict) else DEFAULT_EP)
    # 队列级 outdir 覆盖（相对项目根）：非数字目录名用，优先于 ep 推导。
    if isinstance(raw, dict):
        _set_outdir(raw.get("outdir"))
    # 队列 JSON 两种形态都支持：
    #   旧： [ {...}, {...} ]
    #   新： { "shots":[...], "script":"...", "style_hint":"...", "ep":1 }   ← 集级字段随队列走，少漏参
    if isinstance(raw, dict) and (raw.get("superseded_by") or raw.get("retired")):
        succ = raw.get("superseded_by")
        why = raw.get("retired_reason") or raw.get("superseded_reason") or "已退役"
        log("=" * 60)
        log(f"✗ 队列已退役（{'superseded' if succ else 'retired'}）→ **拒绝启动**：{qpath.name}")
        log(f"  原因：{why}")
        if succ:
            log(f"  → 请改用后继队列 {succ}；退役队列保留仅供追溯")
        else:
            log("  → 该队列已执行完毕；如需重跑，请复制为新队列（勿复活历史队列）")
        return 3

    if isinstance(raw, dict):
        queue = raw.get("shots") or raw.get("queue") or []
        args.script = args.script or raw.get("script")
        args.style_hint = args.style_hint or raw.get("style_hint")
        # 队列 JSON 可声明 force（**补拍 / 重做队列必须声明**）：
        # run_queue 默认是「续跑」模式 —— 交付版已存在就整段跳过，这是为长任务被回收后
        # 能接着跑设计的。但对「重做」意图的队列，跳过 = 意图落空。
        # 2026-09-30 实踩：补拍 1-4A 的队列 purpose 写明「修复墨镜」，但漏加 --force，
        # 该队列等 GPU 3h38m 后直接「跳过 1-4A：交付版已存在」→ 白等，缺陷未修。
        # 教训：「队列意图」与「跳过机制」必须由队列自身声明耦合，不能靠人记得敲参数。
        if raw.get("force") and not args.force:
            args.force = True
            log("· 队列 JSON 声明 force=true → 强制重出（不因「交付版已存在」跳过）")
        # 队列 JSON 声明 qc=false → 关质检钩子。质检 manifest 未配的项目必须声明，
        # 否则每段全 UNVERIFIED → 换 seed 重出 2 轮 = 白烧 GPU（与 force 同类的队列意图字段）。
        if raw.get("qc") is False and not args.no_qc:
            args.no_qc = True
            log("· 队列 JSON 声明 qc=false → 关闭质检钩子（manifest 未配置）")
    else:
        queue = raw
    if not isinstance(queue, list) or not queue:
        log(f"✗ 队列为空或格式不对：{qpath.name}")
        return 1

    log("=" * 60)
    log(f"队列启动：{len(queue)} 段 | 队列文件 {qpath.name}")

    # ---------- 集级前置门禁：跨段判据（槽覆盖 / 重复段）——启动前一次 ----------
    if PRE_GATE_ON and not args.no_pre_gate and GP is not None:
        script_p = None
        if args.script:
            script_p = Path(args.script)
            if not script_p.is_absolute():
                script_p = PROJ / script_p
            if not script_p.exists():
                log(f"⚠ --script 指向的文件不存在，F3 检查将失效：{script_p}")
                script_p = None
        pf_res = GP.check_queue(queue, script_p, args.style_hint)
        pf_fail = [r for r in pf_res if r["level"] == "FAIL"]
        pf_warn = [r for r in pf_res if r["level"] == "WARN"]
        log(f"── 前置门禁 gate_prompt.py：FAIL {len(pf_fail)} / WARN {len(pf_warn)}")
        for r in pf_fail:
            log(f"   ✗ [{r['rule']}] {r['msg']}")
        for r in pf_warn[:12]:
            log(f"   ⚠ [{r['rule']}] {r['msg']}")
        if pf_fail:
            log("✗ 前置门禁 FAIL → **拒绝启动队列**（输入错换 seed 无用，只会白烧 GPU）")
            log("  → 修好上面标 ✗ 的输入后重跑；确需绕过请显式加 --no-pre-gate")
            return 2
        if args.pre_gate_only:
            log("✓ --pre-gate-only：体检通过，不启动队列")
            return 0
    elif args.pre_gate_only:
        log("· --pre-gate-only 但前置门禁被关闭（--no-pre-gate），无检查可做")
        return 0

    if not args.skip_finish:
        wait_idle("(等待在跑任务结束)")
        if args.finish_shot:
            finish_pending(args.finish_shot)

    # ---------- 整队列持锁（2026-09-30）----------
    # 见文件上方 GpuMutex 说明：杜绝多队列「同时 poll 到空闲 → 同时提交 → 并发抢卡」。
    # 释放走 release() + atexit 兜底（Ctrl+C / 异常退出也能放锁）。
    atexit.register(release_gpu_lock)
    GpuMutex(tag=f"队列 {len(queue)} 段").acquire()

    ok = 0
    skipped = 0
    for i, item in enumerate(queue, 1):
        shot = item["shot"]
        # 续跑：交付版已存在则跳过。
        # 2026-09-28 实踩——长任务会被外部回收（某后台服务任务 ~4h 后消失），
        # 而 native 单段要 2h+，一旦被回收，重启必须能"接着跑"而不是从头再来。
        deliver = OUT / f"{shot}_红果规格.mp4"
        if deliver.exists() and not args.force:
            log(f"· {i}/{len(queue)} 跳过 {shot}：交付版已存在（{deliver.name}）")
            ok += 1
            skipped += 1
            continue
        pf = Path(item["prompt"])
        if not pf.is_absolute():
            pf = PROJ / pf
        if not pf.exists():
            log(f"✗ 跳过 {shot}：找不到 {pf}")
            continue
        # ---------- 段级前置门禁：出片前最后一道（防队列启动后 prompt 被改动）----------
        if PRE_GATE_ON and not args.no_pre_gate and GP is not None:
            item_res = GP.check_item(shot, pf, item.get("duration"), args.style_hint)
            item_res += GP.check_refs(shot, item.get("ref"))
            item_fail = [r for r in item_res if r["level"] == "FAIL"]
            if item_fail:
                for r in item_fail:
                    log(f"  ✗ [前置·{r['rule']}] {r['msg']}")
                log(f"✗ 跳过 {shot}：前置门禁 FAIL（改输入，不要重试）")
                continue
            for r in item_res:
                if r["level"] == "WARN":
                    log(f"  ⚠ [前置·{r['rule']}] {r['msg']}")
        # Ref2VA / native 参数透传：队列项可带 ref(参考图列表) / duration / native
        # ref 元素兼容两种写法：裸路径字符串，或带标注对象 {"path":…, "role":…, "name":…, "order":…}
        # （标注版由 gate_prompt.check_refs 的 F8/F9 校验；顺序 = 数组顺序，即 Ref2VA 的吃图顺序）
        extra: list[str] = []
        # 首帧图（图生视频起始帧）：队列项可带 `image`（相对项目根或绝对路径）。
        # 预告片 / 品牌短片类队列每段都有首帧，此前只能自写驱动脚本传 —— 现纳入通用契约。
        if item.get("image"):
            im_p = Path(item["image"])
            extra += ["--start-image", str(im_p if im_p.is_absolute() else PROJ / item["image"])]
        for rp in (item.get("ref") or []):
            rp_s = rp.get("path") if isinstance(rp, dict) else rp
            if not rp_s:
                continue
            rp_p = Path(rp_s)
            extra += ["--ref-image", str(rp_p if rp_p.is_absolute() else PROJ / rp_s)]
        if item.get("duration"):
            extra += ["--duration", str(item["duration"])]
        # 2026-09-29：seed 透传。此前队列不传 seed，全队列共用 h3_shot.py 默认 42，
        # 导致"同模板 → 同帧段幻觉"（四镜乱码文字都落在 f28-54）。逐镜给不同 seed 去相关。
        if item.get("seed") is not None:
            extra += ["--seed", str(item["seed"])]
        use_ref = "--ref-image" in extra
        is_native = bool(item.get("native") or use_ref)
        # 2026-09-28：绝对超时会误杀正常但慢的 native 任务（1-9a 在 82% 被杀）。
        # 改为「停滞判定」为主：native 30min 无进度 / segmented 10min 无进度 → 假活；
        # 硬上限只作兜底，给得宽松（native 4h / segmented 1h）。
        max_sec = 14400 if is_native else 3600
        stall_sec = 1800 if is_native else 600
        wait_idle(f"(准备第 {i}/{len(queue)} 段)")
        # 出片 → 质检 → 不合格换 seed 重出（上限 QC_MAX_ROUNDS 轮，杜绝无限迭代）
        good = False
        base_seed = item.get("seed")
        ex = list(extra)
        for rnd in range(QC_MAX_ROUNDS + 1):
            if rnd > 0:
                base_seed = int(base_seed if base_seed is not None else 7100) + 1000 * rnd
                ex = set_seed(extra, base_seed)
                log(f"↻ {i}/{len(queue)} {shot} 第 {rnd} 轮重出（换 seed={base_seed}）")
                wait_idle(f"(重出 {shot})")
            if not run_shot(shot, pf, int(item.get("steps", 4)), ex or None,
                            max_sec, stall_sec=stall_sec):
                break
            if args.no_qc:
                good = True
                break
            good, qres, qkind = run_qc(shot)
            if good:
                break
            if qkind == QC_ERROR:
                # 质检进程自己挂了 ⇒ 这一段**没被判过**。换 seed 重出只会重复烧 GPU，
                # 而故障原因在 CPU 侧的质检脚本里 ⇒ 停止本段迭代，转下一段。
                log(f"⚠ {shot} 因**质检自身故障**停止迭代（产物保留，待人工补检）"
                    f"；本段不计入成功")
                break
            if rnd == QC_MAX_ROUNDS:
                log(f"⚠ {shot} 质检 {QC_MAX_ROUNDS} 轮仍不合格 → 记入待办，停止迭代"
                    f"（{qres.get('failed_gates')}）；产物保留在 成片/E1/_qc/")
        if good and qkind == QC_PASS:
            # ⚠ 只有「检了且合格」才计入成功（V3 复核 GLM 抓出的 fail-open）：
            #   UNVERIFIED（该检没检成）与 QC_ERROR（质检自身故障）在 run_qc 里也返回
            #   good=True——那只是"别再重出烧 GPU"的意思，**不是"这段可以交付"**。
            #   旧写法 `if good: ok += 1` 会把没检成/检不了的段算进"成功 N/M"，
            #   上线总闸按台账放行时就把盲区当成了已验收。
            ok += 1

    release_gpu_lock()
    log(f"队列结束：成功 {ok}/{len(queue)}（跳过已出 {skipped}）")

    # ---- 队列收尾即验证（2026-10-01）----
    # ⭐ 队列**全部成功** → 立刻跑阶段 6（接缝 / 画风台账 / 外观锚点漂移），
    #    不等"交给人确认"才发现画面级缺陷。全 CPU，不与出片抢资源。
    # ⚠ 只有**全部成功**才触发验证：有失败时跑门禁只会刷出一堆"缺素材 UNVERIFIED"，
    #    把真问题淹掉（本项目反复踩过的"假红灯把真问题埋掉"）。
    # ⚠ 通知失败**绝不影响队列结果**（flowhook 内部兜住一切异常，退出码不变）。
    # ep 允许非数字（预告片等）：flowhook 通知只是剧集语义的附件，判不出就用缺省。
    try:
        _ep = int((raw.get("ep") if isinstance(raw, dict) else 1) or 1)
    except (TypeError, ValueError):
        _ep = 1
    try:
        from services import flowhook
        if ok == len(queue):
            flowhook.notify("6", _ep, target=qpath.name, note=f"队列完成 {ok}/{len(queue)}")
        else:
            log(f"· 队列有失败（{ok}/{len(queue)}）→ 不触发阶段 6 验证（避免缺素材的假红淹掉真问题）")
    except Exception as _e:                    # noqa: BLE001
        log(f"⚠ 工作流通知不可用（不影响队列）：{type(_e).__name__}: {_e}")

    if args.then_ref_probe and ok == len(queue):
        log("队列全部成功 → 自动启动 ref_probe.py（Ref2VA 角形态验证）")
        subprocess.Popen([sys.executable, str(_PKG / "refs" / "ref_probe.py")],
                         cwd=str(PROJ / "产线"),
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    return 0 if ok == len(queue) else 1


if __name__ == "__main__":
    sys.exit(main())
