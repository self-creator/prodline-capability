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
- `_mk_manifest.py`
- `_test_derived_stale.py`
- `_test_style_missed.py`
- `_test_style_precheck.py`
- `_test_content_decoupled.py`
- `_test_lipsync_naming.py`

> `assemble_e1.py` 是装配主体（**逻辑通用**，内容在项目侧数据包）
> `_mk_manifest.py` 从队列生成段→预期角色/类型/台词清单
> 其余五个是**随能力走的守卫**（回归 / 内容解耦 / 口型命名单一来源），全 CPU、秒级，**改完必跑**

> **剧集专用的一次性构建脚本不在本仓库**（镜头 prompt 生成、字幕、
> 队列接续、分镜补场景号）。它们是**项目内容**而非能力，已归位到
> 项目侧 `<项目根>/产线/_project_scripts/` —— 能力仓库只留"**怎么做**"，
> "**做什么**"（哪一集、哪些镜头、什么台词）留在项目里。

## 要点与坑

**装配前五道门禁全部 fail-closed**（rc≠0 不放行）：空槽 · 素材过短 · 派生物新鲜度 · 画风 · **口型**。
（第五道是"口型对不上"事故后补的 —— **前四道全绿照样把片子交出去了**。）

- **派生物溯源**：取用版（如 `<段>-trim_红果规格.mp4`）必须登记 `DERIVED` 表，
  生成时把**源 md5** 写进 `_derived_state.json`；装配前比对，不一致即拒收 ⇒
  源素材重出后忘刷派生物**不会再静默用旧的**（曾因此出过"假绿"）。
- 取用版命名纪律：**ASCII 后缀且置于 `_红果规格` 之前**（门禁段名正则只吃 ASCII），否则 UNCOVERED。
- 裁切三约束：**带音轨 / 码率 ≥5500 / 不可 `-c copy`**（H3 关键帧稀疏会退回片头）。
