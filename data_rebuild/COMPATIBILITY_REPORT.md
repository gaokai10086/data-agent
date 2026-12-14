# 兼容性检查报告

## 已核对

- 生成器只使用现有六张物理表和现有字段，未新增表、列或修改 `meta`。
- `fact_order` 的销售额口径使用 `pay_amount` 和 `order_status = '已完成'`。
- `fact_order_detail` 仅用于商品、品牌、品类和毛利分析，避免把明细行数当成订单数。
- `fact_order → dim_store` 支持渠道、大区、城市、门店四级归因，`dim_store.city` 已在 Meta 的销售额维度中发布并标记由大区决定。
- `fact_order → dim_user`、`dim_promotion` 和 `fact_order_detail → dim_product` 关系保持不变。
- 订单数量和客单价拆解使用同一时间范围、筛选条件和已完成订单过滤，零订单基期输出 `unavailable`。
- 订单明细销售小计与订单实付金额在生成器内强制对账，避免多表 JOIN 后重复累计。

## 外部组件状态

只读探针显示 Qdrant 当前可达集合为 `podcast_knowledge`，ES 当前可达索引为 `data_agent`。环境配置中的默认 Qdrant 集合名为 `data_agent_metric` 和 `data_agent_column`，存在配置与运行环境命名差异。此次不修复、不删除、不重建这些组件。新数据中的枚举值如城市、品牌和门店，要被 Agent 召回仍需后续经过用户确认后运行现有索引重建流程。

## Agent 端到端测试边界

本阶段可独立完成 CSV/SQL 数据层验收。真实 Text-to-SQL 和异动 Agent 测试还依赖可用的模型、Qdrant、ES 和目标隔离 MySQL。`meta`、应用库、向量集合和索引均未写入。正式切换前应分别记录 SQL 执行失败、口径失败、召回失败、推理失败、调度失败和工具失败。
