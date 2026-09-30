# repo-backup —— 能力仓库每晚自动备份

把**能力仓库**（`<能力仓库根>`）
**每晚 21:00** 提交并推送到 GitHub 私有库 `self-creator/prodline-capability`。

> **只推能力，不推内容。** 成片 / 参考图 / 参考音 / BGM，以及队列 / 日志 / 锁 / 质检结果，
> 一律不进这个仓库 —— 能力要能复用到别的项目，内容与运行记录跟着项目走。
> 这条由 `guard_capability_repo()` 硬守卫保证（标记缺失或暂存区含媒体 → 拒推 rc=3）。
>
> ⚠ 2026-10-01 起：能力仓库已从 `<项目根>/<旧目录名>/` 迁到独立位置（`<能力仓库根>/`），
> 并改为**不带项目名的通用名**（旧仓库名、旧 SSH 别名一律弃用）。
> 旧名 → 新名的具体对照见项目侧记忆日志，不在本仓库留存（本仓库要能公开且不带项目特征）。

## 文件

| 文件 | 作用 |
|---|---|
| `push.py` | 备份主体：`git add -A` → 摘掉在写文件 → `commit` → `push`，日志写 `push.log` |
| `run_backup.cmd` | 由计划任务调用；**动态定位 python** 后跑 `push.py`（见下"为什么"） |
| `install_task.cmd` | 双击即注册/卸载计划任务（需当面运行，沙箱内 schtasks 被拉黑） |
| `push.log` | 运行日志（追加，自动截断保留尾部 4000 行） |
| `repo_path.txt` | **本机指针，不进 git**：一行 = 能力仓库根。工具装在仓库**外**时必须要有（见下） |

### 为什么需要 `repo_path.txt`

`push.py` 定位能力仓库的顺序：① 环境变量 `PRODLINE_CAPABILITY`
→ ② **同目录的 `repo_path.txt`** → ③ 向上逐级找"同时含 `capability.py` 与 `cordis.toml`"的那一级。

第 ③ 条只在工具**住在仓库内**时才成立。本机工具装在 `{CODE}/repo-backup/`（**仓库外**），
所以**第 ② 条是唯一必需的本机配置** —— 装机时把它写出来，内容就是**能力仓库根的绝对路径一行**
（本机实际值见项目侧记忆日志，刻意不在本仓库留存：本仓库要能公开且不带本机/项目特征）。

三条都落空时，`guard_capability_repo()` 会**拒绝推送（rc=3）**：
宁可今晚不备份，也不把内容推到错的地方。

## 首次设置（三件事，只有第 1、2 步需要人工）

1. **建空私有库**：GitHub → New repository → 名称 `prodline-capability` → **Private**
   → **不要**勾 Add README / .gitignore / license（保持空库）
2. **加 Deploy Key**：仓库 → Settings → Deploy keys → Add deploy key →
   粘贴本机 `~/.ssh/id_ed25519_prodline.pub` 的内容 → **勾选 Allow write access**
3. **注册计划任务**：右键 `install_task.cmd` →（若提示权限不足则「以管理员身份运行」）→ 回车

第 3 步之后，每晚 21:00 自动备份；也可在 `install_task.cmd` 里选 `R` 立即试跑。

## 为什么这样设计（每条对应一个真实踩过的坑）

- **必须走 SSH + 443 端口**：本机 `github.com:22` 不通；`ssh.github.com:443` 实测可达。
  `~/.ssh/config` 里的别名 `github-prodline` 封装了 `Port 443` 与指定密钥，
  于是远端地址写作 `github-prodline:self-creator/prodline-capability.git`。
- **密钥无口令**：无人值守的定时任务不能等输入；补偿手段是**这把密钥只授权这一个仓库**
  （Deploy Key 是仓库级、非账号级），泄露影响面最小，且不需要像 PAT 那样定期轮换。
- **不用 PAT**：PAT 会过期需轮换，`repo` 作用域的 classic token 还能访问你名下**所有**仓库，
  影响面大得多。
- **脚本放纯 ASCII 路径**：`schtasks /TR` 按 **GBK** 解析 argv，中文路径必乱码 →
  中文路径只出现在 `push.py` 源码里。
- **`run_backup.cmd` 动态找 python**：托管运行时路径带版本号
  （`...\python\versions\<版本>\python.exe`），运行时升级后写死的路径会失效。
- **跳过 mtime < 180s 的文件**：出片队列用 ffmpeg **直写目标路径**，没有"先写临时再改名"，
  若在写盘中途提交会把半截 mp4 写进历史；这类文件本次跳过、下一晚再收。
- **`.cmd` 必须存 CRLF**：LF-only 的批处理在含 `for`/括号块时 cmd 会逐行误解析
  （实测报 `'delims=' 不是内部或外部命令`）。
- **日志绝不接 `DEVNULL`**：「诊断信息比日志干净更重要」——本项目 08:42 那次队列死因
  就是被黑洞吞掉、只剩一句"已退出"。

## 已知边界

- **本机 Deploy Key 尚未在 GitHub 授权**（`Permission denied (publickey)`）→ push 目前不通。
  待办：在 GitHub 仓库 Settings → Deploy keys 粘贴 `~/.ssh/id_ed25519_prodline.pub`。
- 计划任务只在**机器开机且用户已登录**时触发（默认配置）。
- 本工具的目录名仍叫 `repo-backup`（它服务的是这个项目，改动会牵动计划任务的 `/TR`，
  故暂未改）；能力仓库那份副本在 `plugins/bootstrap/assets/host-tools/repo-backup/`。
