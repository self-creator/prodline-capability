# prodline-backup —— 《<PROJECT>》每晚自动备份

把项目仓库（`<PROJECTS>\<PROJECT>`）**每晚 21:00** 提交并推送到 GitHub 私有库
`self-creator/nian-shou-drama-pipeline`。

## 文件

| 文件 | 作用 |
|---|---|
| `push.py` | 备份主体：`git add -A` → 摘掉在写文件 → `commit` → `push`，日志写 `push.log` |
| `run_backup.cmd` | 由计划任务调用；**动态定位 python** 后跑 `push.py`（见下"为什么"） |
| `install_task.cmd` | 双击即注册/卸载计划任务（需当面运行，沙箱内 schtasks 被拉黑） |
| `push.log` | 运行日志（追加，自动截断保留尾部 4000 行） |

## 首次设置（三件事，只有第 1、2 步需要人工）

1. **建空私有库**：GitHub → New repository → 名称 `nian-shou-drama-pipeline` → **Private**
   → **不要**勾 Add README / .gitignore / license（保持空库）
2. **加 Deploy Key**：仓库 → Settings → Deploy keys → Add deploy key →
   粘贴本机 `~/.ssh/id_ed25519_prodline.pub` 的内容 → **勾选 Allow write access**
3. **注册计划任务**：右键 `install_task.cmd` →（若提示权限不足则「以管理员身份运行」）→ 回车

第 3 步之后，每晚 21:00 自动备份；也可在 `install_task.cmd` 里选 `R` 立即试跑。

## 为什么这样设计（每条对应一个真实踩过的坑）

- **必须走 SSH + 443 端口**：本机 `github.com:22` 不通；`ssh.github.com:443` 实测可达。
  `~/.ssh/config` 里的别名 `github-prodline` 封装了 `Port 443` 与指定密钥，
  于是远端地址写作 `github-prodline:self-creator/nian-shou-drama-pipeline.git`。
- **密钥无口令**：无人值守的定时任务不能等输入；补偿手段是**这把密钥只授权这一个仓库**
  （Deploy Key 是仓库级、非账号级），泄露影响面最小，且不需要像 PAT 那样定期轮换。
- **不用 PAT**：PAT 会过期需轮换，`repo` 作用域的 classic token 还能访问你名下**所有**仓库，
  影响面大得多。
- **脚本放纯 ASCII 路径**：`schtasks /TR` 按 **GBK** 解析 argv，中文路径必乱码 →
  中文路径只出现在 `push.py` 源码里。
- **`run_backup.cmd` 动态找 python**：托管运行时路径带版本号
  （`...\python\versions\3.13.12\python.exe`），运行时升级后写死的路径会失效。
- **跳过 mtime < 180s 的文件**：出片队列用 ffmpeg **直写目标路径**，没有"先写临时再改名"，
  若在写盘中途提交会把半截 mp4 写进历史；这类文件本次跳过、下一晚再收。
- **`.cmd` 必须存 CRLF**：LF-only 的批处理在含 `for`/括号块时 cmd 会逐行误解析
  （实测报 `'delims=' 不是内部或外部命令`）。
- **日志绝不接 `DEVNULL`**：「诊断信息比日志干净更重要」——本项目 08:42 那次队列死因
  就是被黑洞吞掉、只剩一句"已退出"。

## 已知边界

- 仓库体积会随集数增长（`成片/` 每集约 +154MB）。GitHub 仓库上限约 5GB，
  按当前口径 60 集会到 **≈10GB**，**中途必然需要换介质或重置历史**（届时再议）。
- 计划任务只在**机器开机且用户已登录**时触发（默认配置）。
