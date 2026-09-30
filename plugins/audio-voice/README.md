# 配音 / 音色 / BGM

角色音色生产与选用：Qwen3-TTS 情绪种子 → GPT-SoVITS v2Pro 零样本克隆，参考音修剪、音轨守卫、BGM 取用。

## 元数据

- 插件名：`audio-voice`
- 产线阶段：25
- 依赖插件：无
- 依赖服务：paths, logging, cli
- 状态：active

## 命令

- `capability.py run voice-seed -- <参数>` — 用 Qwen3-TTS VoiceDesign 生成角色「情绪种子」参考音（`make_seed_voice.py`）
- `capability.py run voice-cast -- <参数>` — 建立角色定角表（`cast_roles.py`）
- `capability.py run trim-seeds -- <参数>` — 把参考音修剪到 ≤9.5s（**必做**，见下）（`trim_seeds.py`）
- `capability.py run voice-audit -- <参数>` — 音轨守卫：抽查角色音色是否串味（`audio_guard.py`）
- `capability.py run seed-guard -- <参数>` — 种子音守卫（`seed_voice_guard.py`）
- `capability.py run bgm -- <参数>` — 取用 BGM（`fetch_bgm.py`）
- `capability.py run tts-models -- <参数>` — 拉取 TTS 模型（`fetch_tts_models.py`）

## 文件

- `make_seed_voice.py`
- `audition_captain.py`
- `audition_cast.py`
- `audition_cast_v2.py`
- `cast_roles.py`
- `audio_guard.py`
- `seed_voice_guard.py`
- `fetch_tts_models.py`
- `trim_seeds.py`
- `probe_audio.py`
- `fetch_bgm.py`
- `_test_voice_decoupled.py`

## 要点与坑

音色链路：**10 角色全走 Qwen3-TTS 情绪种子 → GPT-SoVITS v2Pro 零样本克隆**
（AISHELL-3 真人语音库仅作 fallback）。声线真值表在项目侧 `配音/voice_map.json`。

⚠ **参考音硬上限 10 秒**：SoVITS 的 ref_audio 超 10s 一律判 400 Bad Request
（实测 10.09s/10.40s 全挂，3.6–7.72s 全过）⇒ **生成后必须跑 `trim-seeds` 剪到 ≤9.5s**。
