#!/usr/bin/env python3
"""H3 出片服务引导器 —— 供 Windows 计划任务调用。

为什么需要这一层（两个坑，都是实测踩出来的）：
  ① schtasks /TR 的字符串会经 CRT 按 **ANSI 代码页（GBK）** 解析；本项目路径含中文
     （<PROJECTS>\\<PROJECT>），从 UTF-8 的 shell 传进去必然乱码 → 任务起不来。
     故把中文路径 / 中文队列名**全部固化在本文件内部**（UTF-8 源码，Python 默认按 UTF-8 读），
     /TR 里只留纯 ASCII 的可执行文件与脚本路径。
  ② 直接从 agent 工具链起服务时，即使加 DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP，
     进程仍随调用的进程树被整体回收（2026-09-30 08:19 实测只活 2m41s）。
     只有把进程挂到**计划任务**（宿主是 Task Scheduler 服务）才真正脱离。
     ⇒ 所以本文件必须由计划任务调用，别直接在 shell 里跑后指望它长期活着。

用法：
  boot.py                 # 全量启动：WebUI + 队列（用下面的默认队列）
  boot.py --ensure        # 幂等自愈：队列活着就什么都不做，死了才恢复
  其余参数原样透传给 产线/_restart_service.py（--status / --dry-run / --no-queue …）
"""
from __future__ import annotations

import importlib.util
import os
import sys
import traceback
from pathlib import Path

LINE = Path(r"<PROJECTS>\<PROJECT>\产线")
SERVICE = LINE / "_restart_service.py"
ERRLOG = LINE / "_boot_error.log"

# 计划任务下 stdout 常退化成 GBK；本链路的日志含 ✓/⚠ 等非 GBK 字形 → 强制 UTF-8 防崩。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

# 默认启动参数（含中文，只能放这里，不能放进 schtasks /TR）
DEFAULTS = [
    "--queue", "e1_queue8_全量卡通重做.json",
    "--script", "编剧/分集剧本/第01集_再吃一碗就旺了_完整剧本.md",
    "--style-hint", "3D卡通",
]


def main() -> int:
    spec = importlib.util.spec_from_file_location("restart_service", SERVICE)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["restart_service"] = mod  # 供被导入模块内部自引用
    spec.loader.exec_module(mod)

    args = list(sys.argv[1:])
    # 默认参数要**与调用方参数合并**，不能二选一 ——
    # 计划任务传的是 `--ensure`，早期写成 `argv[1:] or DEFAULTS` 会让默认队列被整体丢掉，
    # 结果 08:50 那次自愈空转成"未指定 --queue"（只见 WebUI 就绪，队列根本没起）。
    #
    # ⚠ 第二轮修正（2026-09-30 体检）：**整表判断仍有洞**。
    #   原写法是「args 里没有 --queue/--no-queue/--status 才把 DEFAULTS 整表追加」，
    #   于是只要调用方传了 `--queue`，`--script` 与 `--style-hint` 会**一起**被丢掉
    #   —— 部分覆盖 = 静默丢默认值。丢 `--script` 的后果尤其隐蔽：
    #   第 5.5 关的「静帧声明」失去剧本真值源，退化成"检测到什么就声明什么"，
    #   而后者正是本项目明令禁止的伪声明（见产线通用规律 ③）。
    #   ⇒ 改成**按参数名逐个补**：谁没传就补谁，互不牵连。
    no_queue = any(a in args for a in ("--no-queue", "--status"))
    for i in range(0, len(DEFAULTS), 2):
        flag = DEFAULTS[i]
        if flag == "--queue" and no_queue:
            continue
        if flag not in args:
            args += [flag, DEFAULTS[i + 1]]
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
