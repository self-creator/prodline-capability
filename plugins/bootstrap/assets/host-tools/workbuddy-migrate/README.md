# WorkBuddy 换电脑不丢记忆：备份 / 恢复方案

## 一、先说结论：什么会自动同步，什么不会

WorkBuddy 是三层记忆（官方口径 + 本次实测，2026-09-28 查证）：

| 层 | 位置 | 换电脑 | 说明 |
|---|---|---|---|
| 云端档案 | 服务端，跟账号 | ✅ 自动同步 | 服务端生成的个人画像、对话/任务记录、历史检索。**我不能手写这一层** |
| 用户级记忆 | `~/.workbuddy/MEMORY.md` | ❌ **不会** | 我们写的全部全局规则（三模型复检、GPU 禁私自重启、素材联网查、git 权限清单…）都在这里 |
| 工作区记忆 | `<项目>/.workbuddy/memory/` | ❌ 跟项目走 | 项目日志与项目约定；项目在 git 下会跟着仓库走 |

**实测结论**：本机云端档案目前是**空的**（`memoryBlock: ""`），所以目前所有规则**只存在于本机 `<HOME>\.workbuddy\MEMORY.md`**。
手机端 / 另一台电脑登录同一账号，**看不到这些内容**。所以必须靠本方案手动备份迁移。

> 来源：WorkBuddy 官方文档站 https://www.workbuddy.cn/docs/workbuddy/Overview （总览页未涉及记忆同步细节）；三层记忆与迁移清单参考公开教程（ima.qq.com 知识库《Workbuddy 入门到精通 06_记忆系统》、云巴巴《WorkBuddy 换电脑迁移》）。查证时间 2026-09-28。

## 二、本方案做什么

目录：`<CODE>\workbuddy-migrate`

- `backup.ps1` / `backup.bat` —— 一键备份（双击 bat 即可）
- `restore.ps1` / `restore.bat` —— 一键恢复（新电脑上用）
- 备份输出**双写**（两条命）：
  1. `<CODE>\workbuddy-migrate\backup`（**本地 D 盘**）
  2. `F:\WorkBuddy-Backup`（**U 盘**，就是你说的那块移动盘）

> 云端方案已放弃（2026-09-28 用户拍板：不用云盘，用 U 盘）。腾讯文档连接器虽然存在但需要额外授权，没必要。

### 备份内容

| 项 | 为什么重要 |
|---|---|
| `MEMORY.md` | **用户级长期记忆**，所有全局规则都在这，丢了等于从头开始 |
| `SOUL.md` / `IDENTITY.md` / `USER.md` / `BOOTSTRAP.md` | AI 人格、角色、用户画像、启动引导 |
| `settings.json` | 沙箱与命令权限规则（git allow 清单、免询问配置），丢了要重配 |
| `mcp.json` / `mcp-tool-list.json` | MCP 服务器与连接器配置（本机暂无 mcp.json） |
| `skills\` | 已装技能（**数量持续增长，不写死**；2026-09-30 实测 17 个 —— H3 链路 / 配音 / 口型 / 擦字 / 门禁 / UAT / 托管运维 / 能力仓库结构 / 装机 / 本地 LLM / 环境坑 …） |
| `connectors\` | 连接器配置 |
| `workspace-memory\` | 工作区记忆（默认 `D:\soft\.workbuddy\memory`） |
| `projects\<名>.bundle` | **项目 git 全量**（`-Projects` 指定时）：把有版本控制的项目打成单文件 bundle。2026-09-29 新增 —— 起因：短剧项目 1.4G 源码**既无 git 也无备份**，磁盘故障即不可逆。⚠ **体积取决于 git 历史**：`.gitignore` 只挡未来，历史里已提交的媒体照样进 bundle（本项目实测 `.git` 508MB → bundle 约 507MB，**不带 `-Projects` 时每份快照仅 ~560KB**）。恢复用 `git clone <bundle> <目录>` |

### 产出结构

```
<目标>\
  latest\            最新一份，恢复默认读这里
  snapshots\时间戳\   按次留存的历史快照
  latest\projects\   项目 git bundle（-Projects 指定时）
  manifest.txt       本次备份清单 + MD5 校验结果
```

## 三、MD5 校验（重要）

这块移动盘**实测存在偶发写入损坏**（同源两次拷贝结果不一致，见 F 盘根目录 `backup-20260928-README.txt`）。
所以 `backup.ps1` 每次写完都会：

1. 对全部备份文件做 **MD5 逐个比对**（源 vs 目标）；
2. 发现不一致 → **自动重拷一次**再校验；
3. 仍然失败 → 屏幕上红字报警，告诉你哪几个文件不可信。

**拷到新电脑后也建议再校验一次**（`restore.ps1` 恢复完成时会自动跑一轮校验）。

## 四、怎么用

### 备份（本机，随时跑）

```
双击 <CODE>\workbuddy-migrate\backup.bat
```

脚本会自动找 U 盘（按"哪个盘符下有 `WorkBuddy-Backup`"认盘，不依赖盘符是 F 还是 G）。命令行可选：

```powershell
.\backup.ps1                          # 本地 + 自动找 U 盘
.\backup.ps1 -Removable "F:\"         # 显式指定 U 盘盘符
.\backup.ps1 -NoRemovable             # 只备份到本地
.\backup.ps1 -Workspace "D:\soft" -Workspace2 "<PROJECTS>"   # 多备份几个工作区记忆
.\backup.ps1 -Projects "<PROJECTS>\<PROJECT>"   # 项目 git 打成 bundle 一并备份（可逗号分隔多值）
```

### 恢复（新电脑）

1. 新电脑装好 WorkBuddy，**先完全退出一次**（确保 `~/.workbuddy` 已生成）。
2. 插上 U 盘，把 `workbuddy-migrate` 目录也拷过去（或直接只用 U 盘那份）。
3. 双击 `restore.bat`，或：

```powershell
.\restore.ps1 -Source "F:\WorkBuddy-Backup\latest" -DryRun    # 先只看不写
.\restore.ps1 -Source "F:\WorkBuddy-Backup\latest"            # 真恢复
```

4. 恢复后**重启 WorkBuddy**，让 `MEMORY.md` 与 `settings.json` 重新加载。

恢复行为：
- 单文件：本机已有同名文件的，先另存一份 `<文件名>.pre-restore.bak` 再覆盖，不会直接抹掉。
- 目录：`robocopy /E` 合并，**不 PURGE**，不会删新电脑上已有的其他内容。
- 恢复完成自动做一轮 MD5 校验并报告结果。

## 五、本机环境的坑（已处理）

- **PowerShell 执行策略**原本是 `Restricted`，脚本跑不起来。已设
  `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned -Force`（仅当前用户，可随时改回）。
- **`.ps1` 必须是 UTF-8 with BOM**，否则 PS 5.1 按 GBK 解码、中文乱码。
  ⚠️ 注意别搞成**双层 BOM**（编辑时很容易重复加），否则 `<#` 注释块失效、整个脚本解析报错。
- **U 盘被 Windows 识别为 `DriveType=3`（固定盘）**，不是可移动盘，
  所以脚本不用 `DriveType=2` 去找它，而是认"哪个盘下有 `WorkBuddy-Backup`"——换电脑换盘符也能自动找到。
- `.bat` 用 `-ExecutionPolicy Bypass` 调用，即使策略被重置也能双击运行。

## 六、建议的维护节奏

- 每加一批全局规则 / 装了新技能 / 改了权限规则 → 跑一次 `backup.bat`（约 10 秒）。
- **换新电脑前必跑一次**，并确认屏幕上是"两个目标都校验通过"。
- U 盘是会坏的：**本地 D 盘 + U 盘**这两份要同时在，不要只留 U 盘。
- 可选：把 `<CODE>\workbuddy-migrate` 建成 git 仓库，规则修改就有版本历史可回溯。

## 六·补、换新电脑时的「装软件」清单（⚠️ 不在本备份内）

重装软件清单与一键安装脚本在 **`<HOME>\WorkBuddy\soft\`**：
`新电脑软件清单.md` + `install-software.ps1`。

⚠️ **注意它在 C 盘，本备份脚本默认不包含 C 盘内容** → 换机前必须**单独拷走**这两份，
否则会随旧机一起归还/清空。建议顺手复制一份到 `<CODE>\workbuddy-migrate\upload\`，
让它跟着本备份一起走。

## 七、想在手机上看一眼怎么办（临时办法）

U 盘方案不适合手机。临时要手机看，就把 `backup\latest\MEMORY.md`（或 `upload\` 里的副本）
拖到微信「文件传输助手」发给自己，手机上点开即可。腾讯文档 / 微云连接器虽然能做成自动的，
但需要你在连接器管理里授权一次，目前没启用（`connector_disabled`），需要的话再说。

## 八、最新一次备份结果（2026-09-29 更新）

**2026-09-29 20:59 一次备份（当前状态）**：

```
==> 备份到 <CODE>\workbuddy-migrate\backup  (本地盘)   校验通过
==> 备份到 F:\WorkBuddy-Backup                       (U盘 F:\)  校验失败

LOCAL OK   MEMORY.md (19.0 KB) / SOUL.md / IDENTITY.md / USER.md / BOOTSTRAP.md
LOCAL OK   settings.json (39.7 KB) / mcp-tool-list.json (11.5 KB)
LOCAL OK   skills\  /  connectors\   ·   SKIP experts\ / teams\ (本机不存在)
LOCAL OK   D:\soft\.workbuddy\memory
USB FAIL -> MEMORY.md, SOUL.md, IDENTITY.md, USER.md, BOOTSTRAP.md, settings.json, mcp-tool-list.json
```

### ⚠️ U 盘 `F:` 已实质性损坏，当前不可作备份目标（2026-09-29 查明）

- `F:\WorkBuddy-Backup` 呈**幽灵目录**：`mkdir` 报 `File exists`，但 `find`/`ls` **枚举不到任何条目**（目录项损坏）。
- 盘上 09-28 那份备份经 `od` 查看**头部全是 `0xFF`**，连 gzip 魔数 `1f 8b` 都没有 → **数据已丢失**（闪存坏块/擦除态）。
- 对照实验：往 **F 盘根目录**写小文件**成功** → 即"根目录能写、旧目录与旧文件全废"。
- 与 `_bk_last.txt` 日志吻合：`对路径"…\latest\MEMORY.md"的访问被拒绝` + `Set-Content : 文件或目录损坏且无法读取`。
- **结论**：与脚本、权限、盘符都无关，是**介质失效**。
- **待办**：① 停止往该盘写；② 抢救盘上其它数据（`/f/project`、`ITHEIMA`）；③ **换一块盘补第二份**——目前**唯一可信副本是本地 `<CODE>\workbuddy-migrate\backup`**；④ 若还要用该盘先 `chkdsk F: /f` 或格式化，且只当临时盘、绝不存唯一副本。

<details>
<summary>历史：2026-09-28 19:02 那次（U 盘当时还正常）</summary>

```
==> 备份到 <CODE>\workbuddy-migrate\backup  (本地盘)   校验通过
==> 备份到 F:\WorkBuddy-Backup                       (U盘 F:\)  校验通过

FILE  OK   MEMORY.md (16.3 KB) / SOUL.md / IDENTITY.md / USER.md / BOOTSTRAP.md
FILE  OK   settings.json (39.7 KB) / mcp-tool-list.json (11.5 KB)
FILE  SKIP mcp.json (本机不存在)
DIR   OK   skills\  /  connectors\         SKIP experts\ / teams\ (本机不存在)
WS    OK   D:\soft\.workbuddy\memory
```

</details>

敏感检查：`settings.json` 顶层只有 `sandbox / autoLaunchDesired / officeFileAssociationsRepairMarker / claw / enabledPlugins`，`env` 为空，粗扫无 apiKey/token/secret/password。以后若往 `settings.json` 或 `mcp.json` 里写了密钥，备份介质要重新评估。
