# STAR 框架总结

- **S（Situation）**：V3 定向基线暴露 `sales_amount` 只有订单粒度单一口径，导致类目/商品查询出现 1:N JOIN 后重复累计（v3_012）或订单金额按明细占比非规范分摊（v3_026/028/030），且缺少 SQL 业务语义校验。
- **T（Task）**：在不新增 Graph Node/LLM/Embedding、不破坏旧指标与异动分析、不硬编码 Case 的前提下，扩展 Meta 多口径、实现确定性 Metric Resolver、合并 Schema 构建节点、补齐关系基数与 SQL 生成/纠错契约、新增 SQL 业务语义校验，并完成离线测试与 10 例真实定向评测。
- **A（Action）**：`metric_info` 多口径与非破坏迁移；`metric_resolver.py` 确定性解析与候选排除追踪；`merge_retrieved_info` 补齐未召回事实表/字段；`build_schema_context` 合并两节点（净减 1）；关系基数推断与 `UNKNOWN` 保底；`resolved_metrics` 统一注入生成/纠错；`sql_semantic_validator.py` 结构化校验并接入 `validate_sql`；28 个新测试 + 相关回归 85 tests OK；真实 `deepseek/flash` Lean Graph 并发 3 定向 10 例。
- **R（Result）**：10/10 技术执行、10/10 口径选择正确、语义校验 8 passed + 2 not_applicable、0 纠错、必需字段保留率 100%、JOIN 路径完整；重点用例 v3_012/v3_026/v3_030 从部分修复转为已完全修复，v3_028/v3_029 技术口径/对账已修复但保留业务待复核；5 个回归用例无回归；完整 Graph 展示节点 0 次。观测汇总总 Token 82,030 → 65,139、平均延迟 26,091.55 → 16,725.15 ms（非受控性能结论）。
- **剩余与边界**：v3_028 占比单位/并列排名规则、v3_029 全年 vs YTD 时间范围需业务确认；语义校验对复杂结构保守标注 `not_verified`；未跑全量 30 题，也未做真实模型多轮故障注入。
- **下一阶段建议**：建议先由业务确认 v3_028/v3_029 两条规则并固化为指标/业务元数据或校验规则，再扩大定向集或进入正式金标 SQL 建设；不建议在规则未确认前为单题硬编码。
