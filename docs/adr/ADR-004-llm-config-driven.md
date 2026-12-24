# ADR-004：大模型配置驱动与版本升级方式

- 状态：已采纳
- 日期：2026-09（依据 README 与配置现状回溯记录）
- 相关文档：`README.md`、`conf/llm_config.yaml`、`app/core/llm/`、`app/config/`

## 背景

模型版本迭代频繁，硬编码模型名会导致升级需要改动业务代码，且不利于前端展示与旧会话兼容。

## 决策

1. 模型列表、API Model ID、展示名、启用状态、顺序与默认模型统一维护在 `conf/llm_config.yaml`。
2. Provider 通过 `app/core/llm/factory.py` 注册；API Key 与 Base URL 等敏感/环境配置保存在 `.env`。
3. 能力标记（streaming / tool calling / structured output）随模型配置声明。
4. 旧模型标识通过 `legacy_aliases` 显式兼容；未配置且不存在的标识直接报错，不静默切换。
5. 禁用模型在请求时明确报错；默认模型必须存在且启用；启动时用 Pydantic 校验配置唯一性与非空。
6. 模型调用日志记录 Provider、模型 key、真实 API Model ID 与结果，不输出 API Key。

## 后果

- 同系列升级、下线、默认切换、新增模型均可通过改配置 + 重启完成。
- 模型配置变更属于高影响操作，需要人工确认并在 `PROJECT_STATUS.md` 记录评测或验证结果。
- 当前配置默认 `deepseek/flash`；V2 Baseline 使用的模型与环境记录见 `run_meta.json`。
