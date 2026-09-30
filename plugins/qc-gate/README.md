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
- `gate_lipsync.py`
- `gate_appearance.py`
- `_diag_L3.py`
- `_lip_check.py`
- `_lip_metric.py`
- `_scan_band.py`
- `_test_L3_swap.py`
- `_identity_anchors.json`
- `_beast_anchors.json`
- `_qc_beast_calib.json`
- `_qc_identity_实测.json`

## 随插件走的标定/台账

⚠ 这些是**判据参数**，不是运行结果。它们必须和代码同目录：门禁用 `HERE / <文件名>` 定位，分开就找不到（改了阈值却没人知道自己改了）。

- `_identity_anchors.json`
- `_beast_anchors.json`
- `_qc_beast_calib.json`
- `_qc_identity_实测.json`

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
- **拟人小兽（团子/年糕）ArcFace 不适用**（0.40–0.51 噪声，常检不出脸）。
- `blackdetect` **抓不到本项目的空槽占位**（占位是深灰蓝底 + 字幕，不是纯黑）→
  靠 L2b 灰度标准差判据才抓得出（实测 E1 预览版含 24.0s 空槽 = 全片 28%）。
