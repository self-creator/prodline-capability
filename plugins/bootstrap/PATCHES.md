# 外部软件改动台账（PATCHES）

> 本文件回答第二个问题：**我们对哪些外部软件动过手、动了什么、为什么。**
>
> ⚠ 换机装配时最容易出错的地方就在这里 —— `git clone` 回来的是**上游原版**，
> 我们的改动**不在里面**。改过上游代码的（下表 `源码修改`）**必须重打，漏一处就崩或联网挂**；
> 只是"用法/配置"的（`用法约束`/`配置`）按文档用即可，不用改文件。
>
> 核查时间：2026-09-30（本节所有条目**均在本机实测确认存在**，非照抄文档）
> 关联：`manifest.toml` 每条 `patches = [...]` 指向本文件的小节 ID。

## 一览

| ID | 目标 | 类型 | 上游文件 | 不打的后果 |
|---|---|---|---|---|
| `latentsync-vae-offline` | LatentSync | **源码修改** | `scripts/inference.py` | 必联网拉 VAE，离线/被墙**直接挂** |
| `latentsync-rmtree` | LatentSync | **源码修改** | `latentsync/utils/util.py`<br>`latentsync/pipelines/lipsync_pipeline.py` | 撞本机沙箱删除守卫，10s 超时后构建失败 |
| `latentsync-insightface-optional` | insightface<br>(site-packages) | **源码修改** | `insightface/app/__init__.py`<br>`insightface/__init__.py` | import 崩（albumentations 顶 numpy 到 2.x） |
| `latentsync-checkenv-cuda` | LatentSync | 本机自建脚本 | `_check_env.py` | 误占 200–400MB 显存，可能挤爆在跑任务 |
| `vsr-import-order` | VSR | 用法约束 | —— | `WinError 127: shm.dll` 必崩 |
| `vsr-mkldnn-flag` | VSR | 运行环境变量 | —— | `NotImplementedError: ConvertPirAttribute2RuntimeAttribute` |
| `comfyui-h3-quant` | ComfyUI | 配置（工作流） | 工作流 JSON | 内存多占 ≈10.7 GiB → 32GB 机器上更频繁 swap |
| `boot-launcher-replica` | 本项目自研 | 副本机制 | —— | launcher 单点丢失，产线无法自愈 |

---

## `latentsync-vae-offline` ｜把 VAE 从联网改为本地

**文件**：`<SOFT>/LatentSync/scripts/inference.py`（约第 57 行）
**实测现状**：
```python
# 离线本地加载（原为 "stabilityai/sd-vae-ft-mse"，需联网；已改为本地目录，见 checkpoints/sd-vae-ft-mse）
_vae_local = "checkpoints/sd-vae-ft-mse"
_vae_src = _vae_local if os.path.isdir(_vae_local) else "stabilityai/sd-vae-ft-mse"
```

**为什么**：上游用 `AutoencoderKL.from_pretrained("stabilityai/sd-vae-ft-mse")` **每次联网**拉。
本机对 HF 直连不稳，且商用产线不该依赖外网可用性。

**复现**：把 `from_pretrained(<HF id>)` 换成"本地目录优先、缺失才回落 HF"的两行式。
**验证**：断开网络跑一次单镜口型，应正常出片（不再有 HF 下载日志）。
**回退**：改回 `from_pretrained("stabilityai/sd-vae-ft-mse")` 即可（但会重新依赖网络）。

---

## `latentsync-rmtree` ｜去掉两处 `shutil.rmtree(temp_dir)`

**文件**（两处，缺一不可）：
- `latentsync/utils/util.py` —— `read_video()` 内（约第 48 行）
- `latentsync/pipelines/lipsync_pipeline.py` —— 尾部（约第 470 行）

**实测现状**：`util.py:49` 只留下注释
```
# 本机沙箱：shutil.rmtree 会触发 SAFE_DELETE_BULK_GUARD 被拦（实测 10s 超时后构建失败），
```
`grep -n "shutil.rmtree"` 在两文件中**均无实际调用**。

**为什么**：本机沙箱有**批量删除守卫**，`rmtree` 会被拦并超时（实测 10s 后失败）。
**安全性论证（去掉无风险）**：两处都是**覆盖写**（ffmpeg 带 `-y`、`imageio.get_writer` 覆盖、`sf.write` 覆盖），
不依赖"先删再写"，故去掉不残留、不脏。

**复现**：注释掉两处 `shutil.rmtree(temp_dir)`（保留注释说明原因）。
**验证**：跑单镜口型连续两次（验证覆盖写正常），输出时长/帧数一致。
**回退**：恢复调用即可（但在本机沙箱会重新失败）。

---

## `latentsync-insightface-optional` ｜insightface 可选导入

**文件**（在 **venv 的 site-packages 里，不在项目目录**）：
- `.venv/Lib/site-packages/insightface/app/__init__.py`
- `.venv/Lib/site-packages/insightface/__init__.py`

**实测现状**：`app/__init__.py` 第 2 行起已加注释与 try/except
```
# 补丁：mask_renderer 依赖 albumentations（会把 numpy 顶到 2.x），
...
    from .mask_renderer import *
```

**为什么**：`mask_renderer.py` 是 insightface 里**唯一** import `albumentations` 的地方，
而 albumentations 2.x 会把 numpy 顶到 2.x，进而踩坏整条链。改成可选导入后**根本不需要装 albumentations**。
`insightface/__init__.py` 里的 `data` / `thirdparty` 同样处理。

**复现**：`python assets/latentsync_patch_insightface.py`（已收进仓库）。

> 🔴 **重装注意**：这是改 **site-packages**，**重装/升级 insightface 会被覆盖**。
> 每次重装 insightface 后**必须重跑该补丁脚本**，否则 import 直接崩。

**验证**：`.venv/Scripts/python.exe -c "import insightface; print('ok')"` 不报错。
**回退**：恢复原 `from .mask_renderer import *`（需同时装 albumentations，不推荐）。

---

## `latentsync-checkenv-cuda` ｜自检脚本加 `--cuda` 开关

**文件**：`<SOFT>/LatentSync/_check_env.py`（**本机自建**，非上游文件）
**实测现状**：第 60–66 行
```
# 注意：torch.cuda.is_available() 会初始化 CUDA 上下文（约 200-400MB 显存）。
# H3 等任务正在跑、显存吃紧时不要执行——加 --cuda 才检测。
if "--cuda" in sys.argv:
```

**为什么**：`torch.cuda.is_available()` 会**初始化 CUDA 上下文（约 200–400MB 显存）**。
出片队列在跑时执行它，可能把跑了 2 小时的任务挤 OOM。默认不碰 CUDA 才安全。

**复现**：见 `assets/latentsync_check_env.py`（原样收进仓库）。
**验证**：不带 `--cuda` 时输出"全部就绪 ✅"且 `nvidia-smi` 显存无变化。

---

## `vsr-import-order` ｜torch 必须先于 paddle 导入

**类型：用法约束（未修改上游代码）**
**症状**：`OSError [WinError 127] Error loading torch\lib\shm.dll`
**原因**：`import paddle` 后再 import torch（经 modelscope）必崩 —— paddle 先加载会**污染 DLL 搜索路径**。
**正确顺序**：`import torch` → 再 `import paddle` / `paddleocr`。
（单独 import torch = OK；torch→paddleocr = OK；paddle→torch = 崩）

**落地位置**：`plugins/erase-text/erase_text.py` 的导入段（**顺序本身是契约，改顺序会崩**）。

---

## `vsr-mkldnn-flag` ｜paddle 3.3.1 的 PIR + oneDNN bug

**类型：运行环境变量（未修改上游代码）**
**症状**：
```
NotImplementedError: ConvertPirAttribute2RuntimeAttribute not support
[pir::ArrayAttribute<pir::DoubleAttribute>] (onednn_instruction.cc:118)
```
**无效解法**（实测全部无效，别浪费时间）：
`FLAGS_use_mkldnn=0` / `FLAGS_enable_pir_api=0` / `FLAGS_use_onednn=0`
**有效解法**：paddlex 自己的开关
```bash
PADDLE_PDX_ENABLE_MKLDNN_BYDEFAULT=0
```
（由 `paddlex/utils/flags.py` 读取，默认 `True` → CPU 下 `run_mode` 由 `mkldnn` 回落 `paddle`）
顺手加 `PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK=True` 跳过联网探测，省 10–30s。

**落地位置**：`plugins/erase-text/erase_text.py` 在 import paddlex 之前设 `os.environ`。
**验证**：跑一次 `--detect-only`，应无 NotImplementedError。

---

## `comfyui-h3-quant` ｜换 nvfp4 AWQ 文本编码器（内存优化）

**类型：配置（改工作流，未修改 ComfyUI 源码）**
**改动**：工作流 `CLIPLoader.clip_name` 由 `qwen3vl_32b_minimax_h3_int8_convrot.safetensors`
改为 `qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors`（`type` 仍 `minimax`，`device` 保持 `default`）。

**实测收益**（ComfyUI 服务端日志原话）：
| 项 | 数值 |
|---|---|
| 原 int8_convrot | 25.28 GiB（实际载入 ≈25 800 MB） |
| 新 nvfp4_awq | **14.61 GiB**（`loaded completely; 14960.20 MB loaded, full load: True`） |
| **净省** | **≈ 10.7 GiB** |

**复现**：下载 nvfp4 权重（ModelScope `Comfy-Org/MiniMax-H3`，15.7G 约 11 分钟 @28MB/s）→ 改工作流 clip_name。
**验证（量化 checkpoint 验收三连，可复用于任何量化模型）**：
1. 载入日志出现 `Found quantization metadata version 1`
2. `full load: True`（不是部分卸载）
3. 实测载入 MB 与预期匹配（此处 14 960 MB）
**回退**：clip_name 改回 int8 文件名。

**注**：内存清理节点 `Comfyui-Memory_Cleanup`（走 gh-proxy 镜像装的）**只压时序峰值**，
**不能替代换小模型**：整条 H3 链权重合计 ≈55 GB > 32 GB 内存，单靠节点无法脱离 swap。

---

## `boot-launcher-replica` ｜launcher 副本机制（本项目自研）

**不是对第三方软件的补丁**，列在这里是因为它同样是"换机必须重建"的东西。

**问题**：`<CODE>/h3-service-boot/boot.py` 是**产线生命线的唯一入口**，但它
**不在任何 git 仓库、也不在工作区备份范围**（2026-09-30 体检发现；此前文档里"靠 backup.ps1 留存"是错的）。

**处置**：项目内留**字节级相同**副本 `plugins/infra-ops/boot_launcher_replica.py`（随 git 走 = 唯一异地恢复凭据），
`infra-status` 每次校验两者一致性。

**换机复现**（⚠ 2026-10-01 起是**三步**，漏第 2 步引导器会拒绝启动）：
1. 把副本 `cp` 到 `<CODE>/h3-service-boot/boot.py`（**纯 ASCII 路径**，
   `schtasks /TR` 按 GBK 解析 argv，中文路径必乱码）。
2. 在同一目录写 `project.txt`（一行 = 项目根绝对路径，UTF-8）；
   或给计划任务设环境变量 `PRODLINE_PROJECT`。
3. 项目侧建 `<项目根>/产线/_project_data/boot.json`（默认启动参数）。
**纪律**：**改完真身必须同步副本**，否则体检报漂移。

⭐ **2026-10-01 通用化（改动类型 = 源码修改，重装必须重打）**
原版把**项目根**与**默认启动参数**（队列名 / 剧本相对路径 / 画风）写死在文件里。
两重后果：① 能力仓库（本应通用）带着某部剧的项目路径与业务参数 —— 内容耦合；
② 每次推送都会把这段本机路径送到远端 —— 一条**实测存在的外泄面**。
现在项目根与默认参数**全部外置**（见上面第 2、3 步），文件内零项目字面量。
回归判据：`plugins/bootstrap/_test_boot_launcher.py`（27 条，含
「资产里的字符串常量不含项目业务值」的 AST 反向自检 + 「配置缺失必须吵着不启动」的 fail-closed 三连）。

⚠ 这**不是**对第三方软件的改动，沿用本节的分类口径即「**源码修改**」：
换机重装时必须重打，且**必须与真身一起改**（两边字节级相同才成立）。

---

## 未列入的"改动"

以下**不算对外部软件的改动**，列出来是为了避免误判为遗漏：
- 各软件目录下的 `_xxx.py` / `_xxx.sh` 自建脚本（如 ComfyUI 的 `_setup_h3_opt.py`、
  H3 的 `fast_download.py`）—— 属**独立工具**，不修改上游文件；能收进仓库的已收进 `assets/`。
- 环境变量（`PYTHONIOENCODING` / `PYTHONUTF8` / `PADDLE_PDX_*`）—— 属**运行时注入**，不落盘。
- 计划任务配置 —— 属**系统装配**，见 `manifest.toml` 的 `scheduled-tasks`。
