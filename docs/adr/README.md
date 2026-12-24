# 架构决策记录（ADR）索引

ADR 用于记录影响架构、依赖、数据隔离或关键业务边界的决策。新决策按 `ADR-NNN-短标题.md` 命名，包含：背景、决策、后果、状态。

| 编号 | 标题 | 状态 | 日期 |
| --- | --- | --- | --- |
| [ADR-001](ADR-001-mcp-connector-v1.md) | MCP Connector V1.0：配置驱动、默认拒绝与版本钉扎 | 已采纳 | 2026-12-22/23 |
| [ADR-002](ADR-002-rootcause-merge-business-diagnosis.md) | BusinessDiagnosisAgent 并入 Main RootCause Agent | 已采纳 | 2026-11 |
| [ADR-003](ADR-003-evaluation-gold-v1-v2.md) | 评测体系演进：旧框架 → 金标 V1.0 → V2.0 基线 | 阶段推进中 | 2026-12-23 |
| [ADR-004](ADR-004-llm-config-driven.md) | 大模型配置驱动与版本升级方式 | 已采纳 | 2026-09 |

## 约定

- 记录“为什么”和边界，而不是重复代码细节；当前架构事实见 `docs/ARCHITECTURE.md`。
- 已被取代的决定保留历史并标注状态，不删除原记录。
- 涉及指标口径的变更同时更新 `docs/BUSINESS_RULES.md`。
