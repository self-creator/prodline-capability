# 参考图 / 角色库

角色参考图生产与探查：从 AISHELL-3 等素材合成参考音/参考图，参考图归位，Ref2VA 前的可用性探查。

## 元数据

- 插件名：`refs`
- 产线阶段：15
- 依赖插件：无
- 依赖服务：paths, logging, cli
- 状态：active

## 命令

- `capability.py run refs-build -- <参数>` — 构建参考素材（参考音 v2 等）（`build_refs_v2.py`）
- `capability.py run refs-probe -- <参数>` — 探查参考图/参考音可用性（Ref2VA 前置）（`ref_probe.py`）

## 文件

- `build_refs_v2.py`
- `_ref_build_cartoon.py`
- `_ref_fix_v2.py`
- `ref_probe.py`

## 要点与坑

参考图是**身份一致性的唯一上游**：下游 L3 身份门禁、Ref2VA 形态锁定都依赖它。
参考图本身错了，后面所有门禁都只是在测一个错的基准。
