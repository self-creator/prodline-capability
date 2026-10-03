#!/usr/bin/env python3
"""H3 出片服务引导器 —— 供 Windows 计划任务调用。**通用件，不含任何项目内容。**

为什么需要这一层（两个坑，都是实测踩出来的）：
  ① schtasks /TR 的字符串会经 CRT 按 **ANSI 代码页（GBK）** 解析；项目路径若含中文，
     从 UTF-8 的 shell 传进去必然乱码 → 任务起不来。
     故把**非 ASCII 的内容全部留在文件/配置文件里**（UTF-8 源码与 UTF-8 配置，
     Python 与 json 都按 UTF-8 读），/TR 里只留纯 ASCII 的可执行文件与脚本路径。
  ② 直接从 agent 工具链起服务时，即使加 DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP，
     进程仍随调用的进程树被整体回收（2026-09-30 08:19 实测只活 2m41s）。
     只有把进程挂到**计划任务**（宿主是 Task Scheduler 服务）才真正脱离。
     ⇒ 所以本文件必须由计划任务调用，别直接在 shell 里跑后指望它长期活着。

用法：
  boot.py                 # 全量启动：WebUI + 队列（用下面解析出的默认队列）
  boot.py --ensure        # 幂等自愈：队列活着就什么都不做，死了才恢复
  其余参数原样透传给 <项目根>/产线/_restart_service.py（--status / --dry-run / --no-queue …）

── 外部输入：项目根与默认参数（**本文件不含任何项目特有字面量**）──────────────
本仓库是**通用产品**：它不知道自己住在哪个项目里，也不该知道。
所以"项目根"与"默认启动参数"都由使用方显式给定：

  项目根（按优先级）：
    ① 环境变量 `PRODLINE_PROJECT`
    ② 与本文件**同目录**的 `project.txt`（一行纯文本，UTF-8）
    ③ 都没有 ⇒ **报错退出**（fail-closed）

  默认启动参数：`<项目根>/产线/_project_data/boot.json` 的 `defaults`，形如
    {"defaults": [["--queue", "…队列文件名…"], ["--script", "…剧本相对路径…"]]}
  文件缺失或格式不对 ⇒ **报错退出**（不静默用空默认值 —— 那会让"队列根本没起"
  看起来像"起了但队列为空"，正是本项目反复警惕的静默失败）。

⚠ 为什么"缺就报错"而不是"给个空默认值继续跑"：
  默认值一旦静默消失，第 5.5 关的「静帧声明」就失去剧本真值源，退化成
  "检测到什么就声明什么" —— 后者是本项目明令禁止的伪声明。
  **宁可不启动，也不带着一个看不出来的缺失启动。**
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import traceback
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_ENV_PROJECT = "PRODLINE_PROJECT"
_ERRLOG = _HERE / "_boot_error.log"


def _die(msg: str) -> "SystemExit":
    """通用件的失败路径：**吵、且落到一个文件**（计划任务下 stderr 常常没人看）。

    ⚠ 落文件只在 `__main__` 下做（= 计划任务的真实调用方式）：本文件同时也是
      bootstrap 的**异地恢复凭据**，被别的工具 import 时不该往仓库里写日志
      （那会凭空造出一个未跟踪文件，污染仓库状态）。
    """
    text = f"✗ boot.py 无法启动：{msg}"
    if __name__ == "__main__":
        try:
            _ERRLOG.write_text(text + "\n", encoding="utf-8")
        except OSError:
            pass
    return SystemExit(text)


def resolve_project_root() -> Path:
    """项目根 —— **显式优先于推断**；给不出就报错（见模块文档）。"""
    env = (os.environ.get(_ENV_PROJECT) or "").strip()
    if env:
        p = Path(env).expanduser()
        if not p.is_dir():
            raise _die(f"{_ENV_PROJECT} 指向的路径不是目录：{p}")
        return p
    f = _HERE / "project.txt"
    try:
        raw = f.read_text(encoding="utf-8")
    except OSError as exc:
        raise _die(
            f"项目根未定（读不到 {f}：{exc}）。\n"
            f"  任选其一：① 设环境变量 {_ENV_PROJECT}=<项目根>；"
            f"② 往 {f} 写一行项目根的绝对路径（UTF-8）。"
        ) from exc
    first = (raw.splitlines() or [""])[0].strip()
    if not first:
        raise _die(f"{f} 是空的 —— 它应当只有一行：项目根的绝对路径。")
    p = Path(first).expanduser()
    if not p.is_dir():
        raise _die(f"{f} 里写的路径不是目录：{p}")
    return p


def load_defaults(project: Path) -> list[tuple[str, str]]:
    """读 `<项目根>/产线/_project_data/boot.json` 的 `defaults`。**读不到就报错。**"""
    f = project / "产线" / "_project_data" / "boot.json"
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except OSError as exc:
        raise _die(f"读不到默认参数文件 {f}（{exc}）") from exc
    except ValueError as exc:
        raise _die(f"默认参数文件不是合法 JSON：{f}（{exc}）") from exc
    raw = (data or {}).get("defaults")
    if not isinstance(raw, list) or not raw:
        raise _die(f"{f} 里的 `defaults` 必须是非空数组，实际是 {type(raw).__name__}")
    out: list[tuple[str, str]] = []
    for i, item in enumerate(raw):
        if (not isinstance(item, list) or len(item) != 2
                or not all(isinstance(x, str) and x for x in item)):
            raise _die(f"{f} 的 `defaults[{i}]` 必须是两个非空字符串的数组（参数名, 值）")
        out.append((item[0], item[1]))
    return out


def merge_defaults(args: list[str], defaults: list[tuple[str, str]],
                   no_queue: bool) -> list[str]:
    """把默认参数**按参数名逐个补**进 `args`，返回新列表（**纯函数，便于自检**）。

    ⚠ 为什么不是"整表追加"（2026-09-30 体检抓出的洞）：
      原写法是「args 里没有 --queue/--no-queue/--status 才把 DEFAULTS 整表追加」，
      于是只要调用方传了 `--queue`，`--script` 与 `--style-hint` 会**一起**被丢掉
      —— **部分覆盖 = 静默丢默认值**。丢 `--script` 的后果尤其隐蔽（见模块文档）。
      ⇒ 改成逐个补：谁没传就补谁，互不牵连。
    ⚠ `--no-queue` / `--status` 出现时**不补** `--queue`（那是"这次别起队列"的意思）。
    """
    out = list(args)
    for flag, value in defaults:
        if flag == "--queue" and no_queue:
            continue
        if flag not in out:
            out += [flag, value]
    return out


# 计划任务下 stdout 常退化成 GBK；本链路的日志含 ✓/⚠ 等非 GBK 字形 → 强制 UTF-8 防崩。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

PROJECT = resolve_project_root()
LINE = PROJECT / "产线"
SERVICE = LINE / "_restart_service.py"
ERRLOG = _ERRLOG


def ensure_comfyui() -> str:
    """ComfyUI 服务保活（2026-10-02 新增，配置驱动，无配置=零行为变化）。

    读取同目录 `comfyui_keepalive.json`（UTF-8）：
      {"enabled": true, "url": "http://127.0.0.1:8188/system_stats",
       "python": "D:/soft/ComfyUI/venv/Scripts/python.exe",
       "workdir": "D:/soft/ComfyUI",
       "args": ["main.py", "--port", "8188"]}
    逻辑：GET url（5s 超时）→ 200 视为存活，写一行日志收工；
          探活失败 → 以 DETACHED_PROCESS 拉起服务（输出重定向到日志文件，禁 DEVNULL），
          等 30s 复检一次并留痕。守护只保服务，不重跑任何业务队列
          （业务驱动是有限作业，自动重启会在完工后死循环）。
    """
    import subprocess
    import time
    import urllib.request

    cfgf = _HERE / "comfyui_keepalive.json"
    logf = _HERE / "_comfyui_keepalive.log"
    try:
        cfg = json.loads(cfgf.read_text(encoding="utf-8"))
    except OSError:
        return "comfyui: 无配置文件 → 跳过（零行为变化）"
    except ValueError as exc:
        return f"comfyui: 配置不是合法 JSON（{exc}）→ 跳过"
    if not (cfg or {}).get("enabled"):
        return "comfyui: enabled=false → 跳过"

    url = cfg.get("url", "http://127.0.0.1:8188/system_stats")
    alive = False
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            alive = (r.status == 200)
    except Exception:  # noqa: BLE001
        alive = False

    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    if alive:
        line = f"[{stamp}] comfyui 存活 → 无需动作"
    else:
        py, wd = cfg.get("python"), cfg.get("workdir")
        argv = [py] + list(cfg.get("args", []))
        outlog = _HERE / "_comfyui_service.log"
        if not (py and wd and Path(py).is_file() and Path(wd).is_dir()):
            line = f"[{stamp}] ✗ comfyui 探活失败且启动配置不完整（python={py}）"
        else:
            try:
                flags = 0x00000008 | 0x00000200          # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
                with open(outlog, "ab") as lf:
                    subprocess.Popen(argv, cwd=wd, stdout=lf, stderr=lf,
                                     creationflags=flags)
                time.sleep(30)
                ok2 = False
                try:
                    with urllib.request.urlopen(url, timeout=5) as r:
                        ok2 = (r.status == 200)
                except Exception:  # noqa: BLE001
                    ok2 = False
                line = (f"[{stamp}] comfyui 探活失败 → 已拉起（pid 未知），"
                        f"30s 复检 {'✓ 存活' if ok2 else '✗ 仍未就绪（可能还在加载）'}")
            except OSError as exc:
                line = f"[{stamp}] ✗ comfyui 拉起失败：{exc!r}"
    try:
        with open(logf, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass
    return line


def main() -> int:
    # ComfyUI 保活先于业务队列守护（它挂了所有依赖 8188 的队列都白搭）
    ensure_comfyui()

    if not SERVICE.exists():
        raise _die(f"找不到 {SERVICE} —— 项目根的解析结果可能是错的：{PROJECT}")

    spec = importlib.util.spec_from_file_location("restart_service", SERVICE)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["restart_service"] = mod  # 供被导入模块内部自引用
    spec.loader.exec_module(mod)

    args = list(sys.argv[1:])
    no_queue = any(a in args for a in ("--no-queue", "--status"))
    args = merge_defaults(args, load_defaults(PROJECT), no_queue)
    sys.argv = ["_restart_service.py"] + args

    # 「正常路径不留痕」是本项目已经踩过两次的坑（08:42 队列死因进了 DEVNULL；
    # 09:00 之后 keeper 每次触发到底做了什么，只能靠猜 —— 连 rc=2147946720 都无从查起）。
    # 这里至少给每次触发留一行：谁触发、什么参数、什么结果。
    mod.log_keeper(f"boot.py 触发 argv={sys.argv[1:]} pid={os.getpid()}")
    try:
        rc = mod.main()
    except SystemExit as exc:  # argparse 之类的正常退出也留痕
        mod.log_keeper(f"boot.py 早退 SystemExit({exc.code})")
        raise
    except BaseException as exc:  # noqa: BLE001
        mod.log_keeper(f"✗ boot.py 异常：{exc!r}")
        raise
    mod.log_keeper(f"boot.py 结束 rc={rc}")
    return rc


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except BaseException:  # noqa: BLE001
        try:
            ERRLOG.write_text(traceback.format_exc(), encoding="utf-8")
        except OSError:
            pass
        sys.exit(1)
