# 粗剪装配

按分镜时间轴把素材铺进槽位（缺槽用「待补卡」显式标注）+ 铺台词轨与 BGM，产出节奏预览版与纯净版。

## 元数据

- 插件名：`assemble`
- 产线阶段：60
- 依赖插件：无
- 依赖服务：paths, logging, cli
- 状态：active

## 命令

- `capability.py run assemble -- <参数>` — 装配第 1 集（可重跑，自动并入新出的段）（`assemble_e1.py`）
- `capability.py run manifest -- <参数>` — 从队列生成 shots_manifest.json（质检的身份/台词真值源）（`_mk_manifest.py`）

## 文件

- `assemble_e1.py`
- `_build_e1_v3.py`
- `_build_subs.py`
- `_chain_e1_finish.py`
- `_patch_boards.py`
- `_mk_manifest.py`
- `_test_derived_stale.py`
- `_test_style_missed.py`
- `_test_style_precheck.py`

## 要点与坑

**装配前四道门禁全部 fail-closed**（rc≠0 不放行）：空槽 · 素材过短 · 派生物新鲜度 · 画风。

- **派生物溯源**：取用版（如 `1-9a-trim_红果规格.mp4`）必须登记 `DERIVED` 表，
  生成时把**源 md5** 写进 `_derived_state.json`；装配前比对，不一致即拒收 ⇒
  源素材重出后忘刷派生物**不会再静默用旧的**（曾因此出过"假绿"）。
- 取用版命名纪律：**ASCII 后缀且置于 `_红果规格` 之前**（门禁段名正则只吃 ASCII），否则 UNCOVERED。
- 裁切三约束：**带音轨 / 码率 ≥5500 / 不可 `-c copy`**（H3 关键帧稀疏会退回片头）。
