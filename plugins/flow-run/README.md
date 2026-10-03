# flow-run —— 全流程通用编排器

> ⚠️ **编排正源已上移（2026-10-03）**：通用工作流编排（编排结构／必经阶段／依赖／顺序的强制约束）
> 由 `prodline-java` 承担——标准编排作为系统资产放在 `prodline-java/flows/*.json`，
> **项目不得自带 DAG 改写**（改顺序、删必经阶段、绕过依赖都会被 `flow.lint` 拒跑）。
> 本插件进入**维护态**：仍可用于已有 `workflow.json` 项目，但**新项目请走 Java 标准流**。

> **一句话**：给一份项目侧 `workflow.json`，从创意内容包检查开始，把既有能力命令
>（refs / queue / postprocess / qc / assemble / voice / deliver）按顺序跑成端到端。
> 任何项目、任何剧都适用——『跑哪一份』全部在项目侧清单里，能力仓库零内容。

## 命令

| 命令 | 干什么 |
|---|---|
| `flow-run` | 按 workflow.json 顺序驱动：内容包检查 → 能力命令 → 台账 |

```bash
capability.py run flow-run -- --manifest <项目根>/产线/_project_data/workflow.json
capability.py run flow-run -- --manifest ... --from postprocess     # 断点续跑
capability.py run flow-run -- --manifest ... --only qc              # 只跑一段
capability.py run flow-run -- --manifest ... --dry-run              # 演练（检查+回显，不执行）
```

## 工作流清单（项目侧数据包，`_schema: prodline-flow-run/v1`）

```json
{
  "_schema": "prodline-flow-run/v1",
  "vars": { "seg_dir": "<相对项目根的段目录>" },
  "state": "<相对项目根的台账路径，缺省 产线/flow_run_state.json>",
  "stages": [
    { "id": "creative", "kind": "check",
      "requires": ["<分镜/脚本路径>", "<产线/_project_data/角色表>"] },
    { "id": "refs", "kind": "cmd", "cmd": "refs-build", "args": "--config <...>" },
    { "id": "shots", "kind": "cmd", "cmd": "queue", "args": "--queue {proj}/产线/<队列>.json", "timeout": 7200 },
    { "id": "postprocess", "kind": "cmd", "cmd": "postprocess", "args": "--raw-dir {proj}/<段目录> --segments <段号...>" },
    { "id": "qc", "kind": "cmd", "cmd": "qc", "args": "--all" },
    { "id": "assemble", "kind": "script", "script": "<插件或项目脚本相对路径>", "args": ["<...>"] }
  ]
}
```

- `kind = "check"`：**创意阶段的标准形态**——清单里 `requires` 的每一项
  （剧本 / 分镜 / 角色表 / 配音数据包）必须存在，缺任何一项就**列出缺什么并拒跑后续**
  （fail-closed）。这就是"从创意开始"的落地形式：**内容没就绪，机器不动**。
- `kind = "cmd"`：驱动 `capability.py run <cmd> -- <args>`；args 支持
  `{proj}`（项目根）与 `vars` 变量模板，建议 JSON 数组形式（免引号转义）。
- `kind = "script"`：直接执行脚本（相对路径 = 仓库根相对，跨插件脚本用
  `proj.plugin_file()` 解析过的绝对路径最稳）。
- 台账：每阶段 `status / kind / ts / rc` 写入项目侧状态文件；`--from` / `--only` 断点续跑；
  已 done 的阶段自动跳过（单段重跑用 `--only`）。

## 要点与坑

- **编排器只做"按契约串联"**，不复制任何能力逻辑——环节能力各自属于
  refs / queue-runner / upscale / erase-text / qc-gate / assemble / deliver 等插件。
- **内容包缺失必须 fail-closed**：缺了就报缺什么，绝不"跳过继续"——
  那会把"创意没就绪"静默变成"糊片交付"（2026-10-03 实锤：首发跳过超分与擦字）。
- **标准后处理链已固化为 `upscale` 插件的 `postprocess` 命令**
  （超分 → sr-check 验收 → 擦字 → 规整），工作流里引用它，**不要手搓插值放大**。
- provider 环境变量（`UPSCALE_PROVIDER/UPSCALE_BIN/UPSCALE_MODEL`）由调用方
  （shell / 计划任务 / manifest 之外的层）配置，编排器透传。
- 阶段失败即停（rc=4），台账记 `fail`——修好后 `--from <失败段>` 续跑。
