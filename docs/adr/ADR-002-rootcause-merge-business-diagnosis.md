# ADR-002：BusinessDiagnosisAgent 并入 Main RootCause Agent

- 状态：已采纳
- 日期：2026-11
- 相关文档：`docs/business_diagnosis_migration.md`、`docs/business_diagnosis_incremental_audit.md`、`docs/anomaly_react_architecture.md`

## 背景

原异动归因包含独立 BusinessDiagnosisAgent（准备证据 → 独立 LLM 决策 → scoped 工具 → 汇总），审计发现其决策层与主 Agent 重复，唯有“真实成员范围内的 scoped 指标拆解”具有增量价值。

## 决策

1. 移除独立 BusinessDiagnosis Graph/State/文件夹，将 Schema、范围拆解工具与纯证据函数迁入 `Main_RootCause_Agent/diagnosis_support/`。
2. 由主 Supervisor 统一读取已验证 Observation，决定维度归因、指标拆解或 `scoped_metric_decomposition`；Action Executor 统一做权限、去重、预算与 Observation。
3. 诊断工具必须基于同 request_id、变化核实 Ready 的父证据；失败时保留已验证证据并把完成状态降为 partial。
4. 不实现独立 Report Agent；下游通过 `materialize_report_input(state)` 展开结构化结果。
5. 补查沿用累计下降覆盖率 80% 的多成员计划，而非只取最大成员。

## 后果

- 减少重复决策与状态分叉，Evidence ID 与 Observation 引用成为统一事实源。
- 诊断内仍会复用受控数据查询（可能触发 Text-to-SQL 调用），成本与耗时需持续观测。
- SQL 预算聚合依赖各 Action 返回的查询计数，异常中断可能少计真实 SQL；后续应在共享 SQL 执行层增加统一计数器。
- 迁移文档记录当时环境未成功执行 pytest；后续真实数据库/LLM 验收与测试覆盖仍需持续补齐。
