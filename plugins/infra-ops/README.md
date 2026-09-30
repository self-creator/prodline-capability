# 托管运维（launcher / 自愈 / 体检）

让长跑 GPU 生产进程真正活得下来的那一层：计划任务托管的 launcher、幂等自愈 keeper、锁与进程身份校验、只读体检。

## 元数据

- 插件名：`infra-ops`
- 产线阶段：5
- 依赖插件：无
- 依赖服务：paths, logging, cli
- 状态：active

## 命令

- `capability.py run infra-status -- <参数>` — 出片托管只读体检（WebUI / 三类锁 / 队列 / launcher 一致性）（`_restart_service.py`）
- `capability.py run infra-ensure -- <参数>` — 幂等自愈：队列活着就什么都不做，死了才恢复（`_restart_service.py`）
- `capability.py run infra-dry-run -- <参数>` — 把恢复流程的判据跑一遍但不动任何文件（`_restart_service.py`）

## 文件

- `_restart_service.py`
- `boot_launcher_replica.py`
- `_test_gpu_lock.py`
- `_test_stall.py`

## 要点与坑

本插件是全项目的**生命线入口**。两条踩出来的硬规则：

- **launcher 是单点**：真身在 `<CODE>\h3-service-boot\boot.py`（纯 ASCII 路径，因为
  `schtasks /TR` 只能吃 ASCII）。它**不在任何 git 仓库、也不在项目备份范围内**
  ⇒ 本目录的 `boot_launcher_replica.py` 是字节级副本，`--status` 每次校验一致性。
  **改完真身必须同步副本**，否则体检报"已漂移"。
  ⚠ 2026-10-01 起它是**通用件**：项目根由 `project.txt`/`PRODLINE_PROJECT` 给出、
  默认启动参数由 `<项目根>/产线/_project_data/boot.json` 给出，**两处缺一就拒绝启动**
  （此前项目根与队列/剧本/画风写死在文件里 —— 既是内容耦合，也是一条每晚都往
  远端送本机路径的外泄面）。恢复是**三步**，见 `bootstrap/PATCHES.md`。
- **锁必须校验进程身份**，不能只校验 pid 存活：Windows 会复用 PID，只判存活会让
  "另一实例在跑"恒为真 → 自愈**永久静默停摆而外表毫无异常**。
