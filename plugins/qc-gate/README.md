# 质检门禁（SIT：造对了吗）

成片量化质检 L1–L5：规格 / 完整性 / 空槽占位 / 身份 / 口型 / 文字，全 CPU、20–40s 一段，可与出片并行。

## 元数据

- 插件名：`qc-gate`
- 产线阶段：40
- 依赖插件：stage-gates
- 依赖服务：paths, logging, cli
- 状态：active

## 命令

- `capability.py run qc -- <参数>` — 跑成片质检（例：run qc -- --all --manifest 产线/shots_manifest.json）（`qc_gate.py`）
- `capability.py run qc-identity -- <参数>` — 只跑 L3 身份门（ArcFace 人脸通道）（`gate_identity.py`）
- `capability.py run qc-beast -- <参数>` — 只跑拟人小兽的身份门（DINOv2，只报 WARN）（`gate_beast.py`）

## 文件

- `qc_gate.py`
- `gate_identity.py`
- `gate_beast.py`
- `gate_lipsync.py`（**口型判据唯一真身** —— SyncNet，判据 `|offset| ≤ 1 帧`）
- `gate_appearance.py`
- `_diag_L3.py`
- `_scan_band.py`
- `_test_L3_swap.py`

> **身份/小兽门禁的锚点与标定不在本仓库** —— 它们是用**成片实测**标出来的阈值，
> 属某一部剧的判定基准（换剧必须重标）。运行期落在
> 项目侧 `<项目根>/产线/_anchors/`（`identity_anchors.json` / `beast_anchors.json` /
> `beast_calib.json`），由本插件按项目根定位并读；目录不存在时自动建。
> ⚠ 阈值**只能用成片实测定**，不能用"参考图自比"（自比恒为 1.000，会得出 0.879 这类不实际的值）。

## 文档

- `docs/_L3判据_待决清单.md`
- `docs/_8c漏扫判据_待决清单.md`

## 要点与坑

**五态互不等价**，混为一谈是质检体系最常见的自欺：
`PASS` / `WARN` / `FAIL` / `SKIP`（对该段不适用，合法）/ `UNVERIFIED`（该检却没检成）。
段级优先级 `FAIL > UNVERIFIED > WARN > PASS`。**判不定的事不报 FAIL，但必须报 UNVERIFIED**。

两条实测坑：
- **只有人脸通道（ArcFace）判 FAIL**（PASS 0.60 / IMPOSTOR 0.35 / INTRA 0.85）。
  **DINOv2 整体嵌入判别力弱**（同角色 min 0.263 < 跨角色 max 0.681，两分布重叠）→ 最高只报 WARN；
  且两者维度不同（512/384），**绝不能混 stack**。
- **拟人小兽角色**的 ArcFace 不适用（0.40–0.51 噪声，常检不出脸）。
- **口型判据只有一条** = `gate_lipsync.py`（SyncNet）。历史上的手搓「MAR ↔ 音频包络互相关」
  口径（`_lip_check.py` / `_lip_metric.py` / `lip_metric.py`）**已于 2026-10-01 全部删除**：
  同一件事三份实现，且都比 SyncNet 弱，留着就是"判据有两个答案"。
  要复算历史数字请从 git 历史取（`git log --all -- plugins/qc-gate/_lip_metric.py`）。
- `blackdetect` **抓不到本项目的空槽占位**（占位是深灰蓝底 + 字幕，不是纯黑）→
  靠 L2b 灰度标准差判据才抓得出（实测 E1 预览版含 24.0s 空槽 = 全片 28%）。
