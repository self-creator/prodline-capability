# -*- coding: utf-8 -*-
"""pipeline-flow —— 插件入口（Cordis `apply`）。

把「七阶段工作流」做成**事件驱动的验证流水线**：阶段产物一完成，订阅者**立即**验证；
产物送到人面前之前，`flow-ready` 总闸要求**全阶段新鲜 PASS**。

本插件与 `stage-gates` 的分工（**别混**）：
  · `stage-gates` = **门禁本体**（怎么判：I/II/III… 各关的实现）；
  · `pipeline-flow` = **流转与放行**（什么时候判、判完能不能往下走、能不能交给人）。
    它**不重复实现任何判据** —— 复用 `pipeline_gate.py` 的 `--from/--to` 区间跑门禁。

事件契约（`services/events`）：
  `stage.done`  payload: {stage: "6", ep: 1, target: "…", note: "…"}
      发布方 = 任何产出阶段的脚本（队列 / 装配 / 交付）。
      订阅方 = 本插件 → 跑该阶段门禁 → 写验证台账。

⚠ **为什么"订阅"是进程内、而"发布"走文件**：
  插件脚本跑在**子进程**（`_runner` 里是 `subprocess.run`），拿不到内核 `ctx`。
  所以产出方调 `flow.on_product()` —— **同一进程内直接同步验证**（最可靠，
  不依赖任何常驻进程）；事件日志则是**留痕与事后审计**的载体。
  另在 `capability.py run` 返回后补一次"泵"，兜住"只发事件、没同步验证"的场景。
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

PLUGIN_NAME = "pipeline-flow"
PLUGIN_DIR = Path(__file__).resolve().parent

# ⚠ `flow` 是同目录的兄弟模块，不是包 —— 必须显式把插件目录放进 sys.path，
#    否则 `import flow` 只在 cwd 恰好是插件目录时成功（换 cwd 就 ImportError）。
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

COMMANDS = [
    ("flow-stages", "flow.py", ["--list"], "列出七阶段与各自的关卡区间/产物"),
    ("flow-verify", "flow.py", [], "跑某阶段的验证并写台账（例：run flow-verify -- --ep 1 --stage 6）"),
    ("flow-ready", "flow.py", ["--ready"], "**总闸**：这一集能不能进「待用户确认」"),
    ("flow-log", "flow.py", ["--log"], "看最近的事件与验证台账"),
]


def _runner(script: str, preset: list[str]):
    def run(argv: list[str]) -> int:
        # ⚠ 强制 UTF-8：计划任务重定向下 stdout 退化为 cp936，脚本里的 ⚠/✓/✗ 会让
        #   整个子进程 UnicodeEncodeError 崩掉（2026-09-30 实锤）。宁可字形难看，绝不能崩。
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
        cmd = [sys.executable, str(PLUGIN_DIR / script), *preset, *argv]
        return subprocess.run(cmd, cwd=str(PLUGIN_DIR), env=env).returncode
    return run


def apply(ctx, config):
    import flow as _flow

    cli = ctx.get("cli")
    paths = ctx.get("paths")

    for name, script, preset, summary in COMMANDS:
        cli.command(name, summary, _runner(script, preset),
                    plugin=PLUGIN_NAME,
                    example=f"capability.py run {name} -- <参数>")

    # ---- 事件订阅：任何 "stage.done" → 跑该阶段验证 ----
    def _on_stage_done(row: dict) -> None:
        """⚠ 订阅者异常**不能拖垮发布方**（events 服务已兜住并记 verify.error）。
        这里只做"派发"，真正的判据在 flow.verify_stage 里。"""
        stage = str(row.get("stage") or "")
        ep = int(row.get("ep") or 1)
        st = _flow.STAGE_BY_ID.get(stage)
        if st is None:
            return
        r = _flow.verify_stage(st, ep)
        print(f"  ↳ [flow] 阶段 {stage} 验证：{r['status']}　{str(r.get('note') or '')[:120]}")

    ctx.on("stage.done", _on_stage_done)
    ctx.set("plugin.scripts", [s for _, s, _, _ in COMMANDS])
    ctx.set("plugin.pipeline_flow", {"stages": len(_flow.STAGES)})
