# Data-Agent Schema Linking V2.0 定向评测报告

- Run ID：`directed_schema_v2_20261224_01`
- 模型：`deepseek/flash`（`deepseek-flash` / DeepSeek-V4.1-Flash-1214）
- Git Commit：`83c4508de32ec068781734d2616efc9fa7f43aef`（当前工作树含未提交的 Schema Linking V2.0 与文档改动，未执行 git commit/push）
- 实际执行 Graph：`data_query_graph`（`app.agent.data_agent.query_graph`）
- Graph 选择方式：Runner 运行期将 app.agent.orchestrator.nodes.run_data_agent.data_agent_graph 替换为 InnerGraphProxy(app.agent.data_agent.query_graph.data_query_graph)
- 并发：配置 3，运行期最大并发 3；总墙钟 128.6s；429 次数 0；基础设施重试 0
- 定向用例范围：10 例（10 个V3定向用例；未运行其余 20 例，未重复已完成冒烟用例）
- 污染检查（运行后）：`{"golden_sql_count": 0, "qdrant_sql_examples_points": 0, "clean": true}`
- 未改动原始 V3 Baseline 目录与 V1/V2 评测资产；未向生产 golden_sql / Qdrant SQL 示例写入任何标准答案。

## 1. 执行摘要

- 10/10 用例完成真实模型调用与 SQL 执行；技术执行成功 10/10。
- 所有用例实际节点 trace 均来自 `data_query_graph`，完整 Graph 展示节点（chart_decision/chart_generate/insight_generation/followup_suggestions/present_result/result_analysis/join_final_outputs）执行次数为 0。
- 全部用例必需字段压缩后保留率 100%，必需 JOIN 路径完整；无 `SchemaCompletenessError` 或所需 Schema 恢复降级失败。
- 状态分布：RESOLVED 5，PARTIALLY_RESOLVED 3，REVIEW_REQUIRED 2，NOT_RESOLVED 0，REGRESSION 0。
- 结论：Schema Linking V2.0 解决了 V3 发现的字段遗漏/错误字段选择/错误提示文本/无效空结果/多轮类目继承问题；剩余问题集中在类目/商品销售额的业务指标粒度选择（SQL 业务语义/指标治理领域），不属于 Schema Linking 召回或压缩范围。

## 2. 研发实现摘要

- 关键词与召回证据：`extract_keywords.py` 权重排序+首现去重稳定顺序；`column_recall.py` 以 `table_name.column_name` 为唯一字段 ID 聚合多检索词命中，保留 search_term/score/rank/max_score/hit_count/source；`value_recall.py`/`metric_recall.py`/`example_recall.py` 同样聚合多命中证据，不增加 Embedding/LLM 调用次数。
- 多源证据融合：新增 `app/agent/data_agent/schema_evidence.py`，在 `merge_retrieved_info.py` 中融合字段语义、Meta 名称/业务别名/描述、枚举值、已发布指标依赖、表关系、金标 SQL 弱证据与展示/城市意图；金标 SQL 不升级为必需字段；无关指标不再因向量 top1 被选中保护字段。
- 动态压缩：重写 `filter_table_info.py`，实现动态必需字段集合、非必需字段相关度排序、按候选 Schema 规模动态预算（<=24 列不破坏性压缩；中等/大 Schema 分别按 0.8/0.6 预算裁剪）、必需 JOIN 路径补齐、压缩后完整性检查、从压缩前候选恢复与不可恢复显式抛错 `SchemaCompletenessError`。
- 可观测性：State 新增 `schema_evidence`、`schema_compression_info`、压缩比/完整性/恢复状态/缺失必需字段；记录压缩前后表字段快照、字段证据、必需原因、保留/删除原因、恢复与降级状态。
- 完整与 Lean Graph 复用同一批查询节点，本次评测通过运行期替换 Orchestrator 子图引用强制执行 `query_graph.py:data_query_graph`，保留 Orchestrator 问题改写、会话与多轮历史。

## 3. 离线测试结果

- 新增离线测试文件：`app/tests/test_schema_linking_v2_unit.py`，共 10 个测试方法全部通过（运行命令：`python -m unittest app.tests.test_schema_linking_v2_unit -v`）。
- 覆盖：多关键词证据聚合/唯一字段ID、跨表同名字段隔离、显式业务别名低分字段保护、指标与枚举字段保护、多表 JOIN 路径与关联字段补齐、小/大 Schema 动态压缩与必需字段完整性、不可恢复缺失显式异常、证据冲突/缺失元数据/无关指标隔离、确定性输出、完整与 Lean Graph 共享节点。
- 原始输出见 `offline_test_results.txt`。

## 4. 逐用例定向评测结果

| 用例 | 原始缺陷 | 字段召回 | 压缩后保留 | SQL 语义 | 结果对账 | 缺陷是否解决 | 状态 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| v3_005 | 优惠金额字段丢失，返回 NULL 占位 | fact_order.discount_amount(✓必需) | fact_order.discount_amount(✓) | 通过：按订单粒度 SUM(discount_amount)，仅统计 2025 已完成订单。 | 一致：实际结果 75,485,741.27 与独立参考查询完全一致。 | 已解决：discount_amount 经显式业务别名保护并进入 SQL，无 NULL 占位。 | RESOLVED |
| v3_007 | 商品件数错误使用明细行数 | fact_order.total_item_quantity(✓必需) | fact_order.total_item_quantity(✓) | 通过：按订单粒度 SUM(total_item_quantity)，未误用明细行数或 join 后重复累加。 | 一致：实际结果 436,614 与独立参考查询完全一致。 | 已解决：total_item_quantity 经显式业务别名保护，模型正确选字段。 | RESOLVED |
| v3_011 | 促销类型错误使用促销名称 | dim_promotion.promo_type(✓必需) | dim_promotion.promo_type(✓) | 通过：按 dim_promotion.promo_type 分组，未使用 promo_name，订单金额与状态/时间过滤正确。 | 一致：4 个促销类型及金额与独立参考查询全部一致。 | 已解决：promo_type 经业务别名保护且实际被 SQL 使用。 | RESOLVED |
| v3_012 | 一级类目字段缺失 | dim_product.category_level1(✓必需)；fact_order_detail.total_sales_amount(✓排序) | dim_product.category_level1(✓)；fact_order_detail.total_sales_amount(✓) | 未通过：category_level1 已保留并使用，但 SQL 在 JOIN 明细表后仍 SUM(o.pay_amount)，造成 1:N 重复累计，未按类目口径使用 total_sales_amount。 | 不一致：5 个类目键一致，但每个类目金额均显著高于独立参考 SUM(detail.total_sales_amount)。 | 部分解决：原字段缺失/校验失败已解决；事实粒度与指标口径错误仍存在（属业务语义/指标治理，不属于 Schema Linking）。 | PARTIALLY_RESOLVED |
| v3_019 | 会员等级字段缺失 | dim_store.region(✓必需)；dim_user.user_level(✓必需) | dim_store.region(✓)；dim_user.user_level(✓) | 通过：按 region、user_level 分组，SUM(fo.pay_amount)，多表 JOIN 与已完成/时间过滤正确。 | 一致：20 个（大区,会员等级）组合及金额与独立参考查询全部一致。 | 已解决：user_level 经业务别名保护并实际用于 GROUP BY，无 NULL 占位。 | RESOLVED |
| v3_020 | 促销类型分组错误 | dim_store.channel_type(✓必需)；dim_promotion.promo_type(✓必需) | dim_store.channel_type(✓)；dim_promotion.promo_type(✓) | 通过：按 channel_type、promo_type 分组，销售额 SUM(pay_amount) 与订单数 COUNT(DISTINCT order_sn) 正确。 | 一致：16 个组合的销售额与订单数量均与独立参考查询一致。 | 已解决：promo_type 与 channel_type 均正确进入分组。 | RESOLVED |
| v3_026 | 类目分析返回错误提示文本 | dim_product.category_level1(✓必需)；dim_store.region(✓必需)；fact_order_detail.total_sales_amount(✓排序) | dim_product.category_level1(✓)；dim_store.region(✓)；fact_order_detail.total_sales_amount(✓) | 部分通过：不再返回错误文本，category_level1/region/total_sales_amount 均已使用；但 SQL 将订单 pay_amount 按明细占比分摊，未直接使用规范公式 SUM(detail.total_sales_amount)。 | 数值一致：5 个类目金额与独立参考完全一致（当前数据每单明细销售额合计等于 pay_amount，故分摊等价）。 | 部分解决：错误提示文本问题已解决；口径实现存在非规范分摊写法，建议后续由 SQL 语义校验/指标治理规范。 | PARTIALLY_RESOLVED |
| v3_028 | 返回无效空结果 | dim_product.category_level1(✓必需)；dim_store.region(✓必需)；fact_order_detail.total_sales_amount(✓排序) | dim_product.category_level1(✓)；dim_store.region(✓)；fact_order_detail.total_sales_amount(✓) | 部分通过：返回 180 行真实结果，类目/大区/月份与占比均有值；但金额由 pay_amount 分摊得到而非直接 SUM(total_sales_amount)，且 Top3 并列规则使用 ROW_NUMBER 属未发布业务口径。 | 数值一致（按选定 ROW_NUMBER 并列规则）：180 行金额、占比、排名与独立参考全部一致。 | REVIEW_REQUIRED：原无效空结果已解决；Top3 并列及口径仍为业务复核项，同时保留非规范分摊风险。 | REVIEW_REQUIRED |
| v3_029 | 多轮类目继承与金额粒度错误 | dim_product.category_level1(✓排序)；dim_store.region(✓必需)；fact_order_detail.total_sales_amount(✓排序) | dim_product.category_level1(✓)；dim_store.region(✓)；fact_order_detail.total_sales_amount(✓) | 通过（Schema Linking/金额粒度）：多轮改写继承“2026年大区Top3商品类目”与“2025年同期”，追问 SQL 直接 SUM(total_sales_amount)，按大区取 Top3；但“2026年”采用系统日期 2026-12-24 的 YTD 窗口（<2026-12-25 / <2025-12-25）。 | 与 YTD 参考一致：15 个（大区,类目）增长额/增长率全部一致；若改为完整自然年参考，增长额一致但增长率不同，存在口径歧义。 | REVIEW_REQUIRED：字段继承和金额粒度缺陷已解决；YTD vs 全年及 Top3 并列/基期口径需业务复核。 | REVIEW_REQUIRED |
| v3_030 | 六表分析维度与指标粒度错误 | dim_product.category_level1(✓排序)；dim_store.region(✓必需)；dim_user.user_level(✓必需)；dim_promotion.promo_type(✓必需)；fact_order_detail.total_sales_amount(✓排序) | dim_product.category_level1(✓)；dim_store.region(✓)；dim_user.user_level(✓)；dim_promotion.promo_type(✓)；fact_order_detail.total_sales_amount(✓) | 部分通过：六表 JOIN、region/promo_type/category_level1 分组、user_level='钻石会员' 过滤与 100 个组合全部正确；但最终销售额使用 pay_amount 按明细占比分摊，未直接 SUM(total_sales_amount)。 | 数值一致：100 个组合金额与独立参考全部一致（当前数据分摊结果等价）。 | 部分解决：六表维度与 100 行结构已修复；金额口径实现仍为分摊而非规范明细口径。 | PARTIALLY_RESOLVED |

## 5. 性能、Token、Schema 与调用统计

| 用例 | 状态 | 行数 | LLM调用 | 输入Token | 输出Token | 总Token | SQL纠错 | 延迟(ms) | 压缩前字段 | 压缩后字段 | 压缩比 | 必需字段保留率 | 必需JOIN完整 | 展示节点执行 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: |
| v3_005 | RESOLVED | 1 | 2 | 3514 | 270 | 3784 | 0 | 5690.89 | 24 | 24 | 1 | 1 | 是 | 0 |
| v3_007 | RESOLVED | 1 | 2 | 3179 | 338 | 3517 | 0 | 5505.58 | 25 | 20 | 0.8 | 1 | 是 | 0 |
| v3_011 | RESOLVED | 4 | 2 | 4583 | 659 | 5242 | 0 | 8463.47 | 37 | 30 | 0.8108 | 1 | 是 | 0 |
| v3_012 | PARTIALLY_RESOLVED | 5 | 2 | 4085 | 609 | 4694 | 0 | 8297.14 | 30 | 24 | 0.8 | 1 | 是 | 0 |
| v3_019 | RESOLVED | 20 | 2 | 4423 | 908 | 5331 | 0 | 10185.23 | 34 | 28 | 0.8235 | 1 | 是 | 0 |
| v3_020 | RESOLVED | 16 | 2 | 4831 | 986 | 5817 | 0 | 11065.28 | 38 | 31 | 0.8158 | 1 | 是 | 0 |
| v3_026 | PARTIALLY_RESOLVED | 5 | 2 | 4448 | 3979 | 8427 | 0 | 19111.06 | 34 | 28 | 0.8235 | 1 | 是 | 0 |
| v3_028 | REVIEW_REQUIRED | 180 | 2 | 4825 | 7345 | 12170 | 0 | 60870.62 | 39 | 32 | 0.8205 | 1 | 是 | 0 |
| v3_029 | REVIEW_REQUIRED | 15 | 5 | 9086 | 13617 | 22703 | 0 | 107210.35 | 34 | 28 | 0.8235 | 1 | 是 | 0 |
| v3_030 | PARTIALLY_RESOLVED | 100 | 2 | 5249 | 5096 | 10345 | 0 | 24515.89 | 43 | 35 | 0.814 | 1 | 是 | 0 |
| **合计/均值** | - | - | **23** | **48223** | **33807** | **82030** | **0** | 平均 **26091.55** | - | - | - | 全 100% | 全通过 | 全 0 |

口径说明：以上 Token/延迟为 Lean Graph 定向评测实际观测值；项目没有同管线同范围的完整 Graph 公平基线，不能将完整图与 Lean 图的端到端延迟/Token 差异归结为 Schema Linking 的性能收益。

## 6. 逐用例详情与 Schema 压缩

### v3_005（RESOLVED）

- 问题：2025年已完成订单的优惠金额合计是多少？
- 改写后问题：2025年已完成订单的优惠金额合计是多少？
- 实际 Graph：`data_query_graph`；执行节点 trace：`['extract_keywords', 'value_recall', 'column_recall', 'example_recall', 'metric_recall', 'merge_retrieved_info', 'resolve_table_relations', 'filter_table_info', 'add_context', 'generate_sql', 'validate_sql', 'execute_sql']`
- 展示节点执行：`[]`；LLM 调用 2 次；SQL 纠错 0 次；延迟 5690.89 ms
- Schema 压缩：mode=`unchanged_small_schema`，24 字段/4 表 -> 24 字段/4 表，压缩比 1.0；必需字段保留率 1.0；JOIN 完整=True
- 压缩前表结构：`[{"table": "dim_product", "column_count": 2, "columns": ["market_price", "product_id"]}, {"table": "dim_promotion", "column_count": 2, "columns": ["discount_rate", "promo_id"]}, {"table": "fact_order", "column_count": 12, "columns": ["cancel_time", "discount_amount", "order_sn", "order_status", "original_amount", "pay_amount", "pay_time", "promo_id", "store_id", "total_item_quantity", "total_sku_count", "user_id"]}, {"table": "fact_order_detail", "column_count": 8, "columns": ["detail_id", "gross_profit", "order_sn", "product_id", "total_cost_amount", "total_sales_amount", "unit_cost", "unit_price"]}]`
- 压缩后表结构：`[{"table": "dim_product", "column_count": 2, "columns": ["market_price", "product_id"]}, {"table": "dim_promotion", "column_count": 2, "columns": ["discount_rate", "promo_id"]}, {"table": "fact_order", "column_count": 12, "columns": ["cancel_time", "discount_amount", "order_sn", "order_status", "original_amount", "pay_amount", "pay_time", "promo_id", "store_id", "total_item_quantity", "total_sku_count", "user_id"]}, {"table": "fact_order_detail", "column_count": 8, "columns": ["detail_id", "gross_profit", "order_sn", "product_id", "total_cost_amount", "total_sales_amount", "unit_cost", "unit_price"]}]`
- 关键字段证据：`{"fact_order.discount_amount": {"recalled": true, "semantic_max_score": 0.5578, "semantic_hit_count": 3, "search_terms": ["优惠", "金额", "2025年已完成订单的优惠金额合计是多少？"], "sources": ["column_semantic", "meta_alias", "meta_description"], "required_by_evidence": true, "required_reasons": ["business_alias:优惠金额"], "relevance_score": 1.0, "retained_after_compression": true}}`
- 最终 SQL：
```sql
SELECT COALESCE(SUM(discount_amount), 0) AS total_discount_amount
FROM fact_order
WHERE order_status = '已完成'
  AND pay_time >= '2025-01-01 00:00:00'
  AND pay_time < '2026-01-01 00:00:00'
```
- 结果行数：1；前 3 行：`[{"total_discount_amount": 75485741.27}]`
- 结果对账：一致：实际结果 75,485,741.27 与独立参考查询完全一致。

### v3_007（RESOLVED）

- 问题：2025年已完成订单的商品总件数是多少？
- 改写后问题：2025年已完成订单的商品总件数是多少？
- 实际 Graph：`data_query_graph`；执行节点 trace：`['extract_keywords', 'value_recall', 'metric_recall', 'example_recall', 'column_recall', 'merge_retrieved_info', 'resolve_table_relations', 'filter_table_info', 'add_context', 'generate_sql', 'validate_sql', 'execute_sql']`
- 展示节点执行：`[]`；LLM 调用 2 次；SQL 纠错 0 次；延迟 5505.58 ms
- Schema 压缩：mode=`dynamic_trim`，25 字段/3 表 -> 20 字段/3 表，压缩比 0.8；必需字段保留率 1.0；JOIN 完整=True
- 压缩前表结构：`[{"table": "dim_product", "column_count": 7, "columns": ["brand", "category_level1", "category_level2", "cost_price", "market_price", "product_id", "product_name"]}, {"table": "fact_order", "column_count": 10, "columns": ["cancel_time", "order_sn", "order_status", "original_amount", "pay_time", "promo_id", "store_id", "total_item_quantity", "total_sku_count", "user_id"]}, {"table": "fact_order_detail", "column_count": 8, "columns": ["buy_quantity", "detail_id", "order_sn", "product_id", "total_cost_amount", "total_sales_amount", "unit_cost", "unit_price"]}]`
- 压缩后表结构：`[{"table": "dim_product", "column_count": 3, "columns": ["market_price", "product_id", "product_name"]}, {"table": "fact_order", "column_count": 10, "columns": ["cancel_time", "order_sn", "order_status", "original_amount", "pay_time", "promo_id", "store_id", "total_item_quantity", "total_sku_count", "user_id"]}, {"table": "fact_order_detail", "column_count": 7, "columns": ["buy_quantity", "order_sn", "product_id", "total_cost_amount", "total_sales_amount", "unit_cost", "unit_price"]}]`
- 关键字段证据：`{"fact_order.total_item_quantity": {"recalled": true, "semantic_max_score": 0.577, "semantic_hit_count": 4, "search_terms": ["件数", "订单", "商品", "2025年已完成订单的商品总件数是多少？"], "sources": ["column_semantic", "meta_alias", "meta_description"], "required_by_evidence": true, "required_reasons": ["business_alias:商品总件数"], "relevance_score": 1.0, "retained_after_compression": true}}`
- 最终 SQL：
```sql
SELECT COALESCE(SUM(total_item_quantity), 0) AS total_item_quantity
FROM fact_order
WHERE order_status = '已完成'
  AND pay_time >= '2025-01-01 00:00:00'
  AND pay_time < '2026-01-01 00:00:00'
```
- 结果行数：1；前 3 行：`[{"total_item_quantity": 436614.0}]`
- 结果对账：一致：实际结果 436,614 与独立参考查询完全一致。

### v3_011（RESOLVED）

- 问题：2026年各促销类型的已完成订单销售额分别是多少？请按销售额从高到低排序。
- 改写后问题：2026年各促销类型的已完成订单销售额分别是多少？请按销售额从高到低排序。
- 实际 Graph：`data_query_graph`；执行节点 trace：`['extract_keywords', 'value_recall', 'column_recall', 'metric_recall', 'example_recall', 'merge_retrieved_info', 'resolve_table_relations', 'filter_table_info', 'add_context', 'generate_sql', 'validate_sql', 'execute_sql']`
- 展示节点执行：`[]`；LLM 调用 2 次；SQL 纠错 0 次；延迟 8463.47 ms
- Schema 压缩：mode=`dynamic_trim`，37 字段/6 表 -> 30 字段/6 表，压缩比 0.8108；必需字段保留率 1.0；JOIN 完整=True
- 压缩前表结构：`[{"table": "dim_product", "column_count": 5, "columns": ["brand", "category_level1", "category_level2", "market_price", "product_id"]}, {"table": "dim_promotion", "column_count": 4, "columns": ["discount_rate", "promo_id", "promo_name", "promo_type"]}, {"table": "dim_store", "column_count": 5, "columns": ["channel_type", "city", "region", "store_id", "store_name"]}, {"table": "dim_user", "column_count": 4, "columns": ["gender", "register_channel", "user_id", "user_level"]}, {"table": "fact_order", "column_count": 11, "columns": ["cancel_time", "order_sn", "order_status", "original_amount", "pay_amount", "pay_time", "promo_id", "store_id", "total_item_quantity", "total_sku_count", "user_id"]}, {"table": "fact_order_detail", "column_count": 8, "columns": ["buy_quantity", "detail_id", "gross_profit", "order_sn", "product_id", "total_cost_amount", "total_sales_amount", "unit_price"]}]`
- 压缩后表结构：`[{"table": "dim_product", "column_count": 4, "columns": ["category_level1", "category_level2", "market_price", "product_id"]}, {"table": "dim_promotion", "column_count": 4, "columns": ["discount_rate", "promo_id", "promo_name", "promo_type"]}, {"table": "dim_store", "column_count": 2, "columns": ["channel_type", "store_id"]}, {"table": "dim_user", "column_count": 1, "columns": ["user_id"]}, {"table": "fact_order", "column_count": 11, "columns": ["cancel_time", "order_sn", "order_status", "original_amount", "pay_amount", "pay_time", "promo_id", "store_id", "total_item_quantity", "total_sku_count", "user_id"]}, {"table": "fact_order_detail", "column_count": 8, "columns": ["buy_quantity", "detail_id", "gross_profit", "order_sn", "product_id", "total_cost_amount", "total_sales_amount", "unit_price"]}]`
- 关键字段证据：`{"dim_promotion.promo_type": {"recalled": true, "semantic_max_score": 0.5419, "semantic_hit_count": 2, "search_terms": ["促销", "类型"], "sources": ["column_semantic", "meta_alias", "meta_description"], "required_by_evidence": true, "required_reasons": ["business_alias:促销类型"], "relevance_score": 0.998, "retained_after_compression": true}}`
- 最终 SQL：
```sql
SELECT
    p.promo_type,
    SUM(o.pay_amount) AS sales_amount
FROM fact_order o
LEFT JOIN dim_promotion p
    ON o.promo_id = p.promo_id
WHERE o.order_status = '已完成'
  AND o.pay_time >= '2026-01-01 00:00:00'
  AND o.pay_time < '2027-01-01 00:00:00'
GROUP BY p.promo_type
ORDER BY sales_amount DESC, p.promo_type ASC
```
- 结果行数：4；前 3 行：`[{"promo_type": "满减券", "sales_amount": 130072635.64}, {"promo_type": "直降打折", "sales_amount": 123667563.73}, {"promo_type": "无优惠", "sales_amount": 49808671.94}]`
- 结果对账：一致：4 个促销类型及金额与独立参考查询全部一致。

### v3_012（PARTIALLY_RESOLVED）

- 问题：2025年各一级类目商品的销售额分别是多少？请按销售额从高到低排序。
- 改写后问题：2025年各一级类目商品的销售额分别是多少？请按销售额从高到低排序。
- 实际 Graph：`data_query_graph`；执行节点 trace：`['extract_keywords', 'value_recall', 'metric_recall', 'example_recall', 'column_recall', 'merge_retrieved_info', 'resolve_table_relations', 'filter_table_info', 'add_context', 'generate_sql', 'validate_sql', 'execute_sql']`
- 展示节点执行：`[]`；LLM 调用 2 次；SQL 纠错 0 次；延迟 8297.14 ms
- Schema 压缩：mode=`dynamic_trim`，30 字段/4 表 -> 24 字段/4 表，压缩比 0.8；必需字段保留率 1.0；JOIN 完整=True
- 压缩前表结构：`[{"table": "dim_product", "column_count": 7, "columns": ["brand", "category_level1", "category_level2", "cost_price", "market_price", "product_id", "product_name"]}, {"table": "dim_store", "column_count": 5, "columns": ["channel_type", "city", "region", "store_id", "store_name"]}, {"table": "fact_order", "column_count": 10, "columns": ["order_sn", "order_status", "original_amount", "pay_amount", "pay_time", "promo_id", "store_id", "total_item_quantity", "total_sku_count", "user_id"]}, {"table": "fact_order_detail", "column_count": 8, "columns": ["buy_quantity", "detail_id", "gross_profit", "order_sn", "product_id", "total_cost_amount", "total_sales_amount", "unit_price"]}]`
- 压缩后表结构：`[{"table": "dim_product", "column_count": 7, "columns": ["brand", "category_level1", "category_level2", "cost_price", "market_price", "product_id", "product_name"]}, {"table": "dim_store", "column_count": 1, "columns": ["channel_type"]}, {"table": "fact_order", "column_count": 10, "columns": ["order_sn", "order_status", "original_amount", "pay_amount", "pay_time", "promo_id", "store_id", "total_item_quantity", "total_sku_count", "user_id"]}, {"table": "fact_order_detail", "column_count": 6, "columns": ["buy_quantity", "detail_id", "order_sn", "product_id", "total_sales_amount", "unit_price"]}]`
- 关键字段证据：`{"dim_product.category_level1": {"recalled": true, "semantic_max_score": 0.5926, "semantic_hit_count": 3, "search_terms": ["类目", "商品", "2025年各一级类目商品的销售额分别是多少？请按销售额从高到低排序。"], "sources": ["column_semantic", "meta_alias", "meta_description"], "required_by_evidence": true, "required_reasons": ["business_alias:一级类目"], "relevance_score": 1.0, "retained_after_compression": true}, "fact_order_detail.total_sales_amount": {"recalled": true, "semantic_max_score": 0.5778, "semantic_hit_count": 2, "search_terms": ["销售额", "2025年各一级类目商品的销售额分别是多少？请按销售额从高到低排序。"], "sources": ["column_semantic", "meta_description"], "required_by_evidence": false, "required_reasons": [], "relevance_score": 0.5178, "retained_after_compression": true}}`
- 最终 SQL：
```sql
SELECT
  p.category_level1,
  SUM(o.pay_amount) AS sales_amount
FROM fact_order o
JOIN fact_order_detail d ON o.order_sn = d.order_sn
JOIN dim_product p ON d.product_id = p.product_id
WHERE o.order_status = '已完成'
  AND o.pay_time >= '2025-01-01 00:00:00'
  AND o.pay_time < '2026-01-01 00:00:00'
GROUP BY p.category_level1
ORDER BY sales_amount DESC, p.category_level1 ASC
```
- 结果行数：5；前 3 行：`[{"category_level1": "手机数码", "sales_amount": 239946279.09}, {"category_level1": "家用电器", "sales_amount": 196380906.88}, {"category_level1": "运动户外", "sales_amount": 113476669.6}]`
- 结果对账：不一致：5 个类目键一致，但每个类目金额均显著高于独立参考 SUM(detail.total_sales_amount)。
- 对账差异样例：`[{"key": ["家用电器"], "measure": "sales_amount", "actual": 196380906.88, "reference": 119663165.0, "abs_diff": 76717741.88}, {"key": ["手机数码"], "measure": "sales_amount", "actual": 239946279.09, "reference": 164378803.36, "abs_diff": 75567475.73}, {"key": ["服装服饰"], "measure": "sales_amount", "actual": 105863264.35, "reference": 28881861.86, "abs_diff": 76981402.49}, {"key": ["运动户外"], "measure": "sales_amount", "actual": 113476669.6, "reference": 36505173.74, "abs_diff": 76971495.86}, {"key": ["食品饮料"], "measure": "sales_amount", "actual": 84068104.24, "reference": 6020196.27, "abs_diff": 78047907.97}]`

### v3_019（RESOLVED）

- 问题：2025年各大区不同会员等级的销售额分别是多少？请按大区和会员等级升序排列。
- 改写后问题：2025年各大区不同会员等级的销售额分别是多少？请按大区和会员等级升序排列。
- 实际 Graph：`data_query_graph`；执行节点 trace：`['extract_keywords', 'value_recall', 'example_recall', 'metric_recall', 'column_recall', 'merge_retrieved_info', 'resolve_table_relations', 'filter_table_info', 'add_context', 'generate_sql', 'validate_sql', 'execute_sql']`
- 展示节点执行：`[]`；LLM 调用 2 次；SQL 纠错 0 次；延迟 10185.23 ms
- Schema 压缩：mode=`dynamic_trim`，34 字段/5 表 -> 28 字段/5 表，压缩比 0.8235；必需字段保留率 1.0；JOIN 完整=True
- 压缩前表结构：`[{"table": "dim_product", "column_count": 4, "columns": ["category_level1", "category_level2", "market_price", "product_id"]}, {"table": "dim_store", "column_count": 5, "columns": ["channel_type", "city", "region", "store_id", "store_name"]}, {"table": "dim_user", "column_count": 6, "columns": ["city", "created_time", "province", "register_channel", "user_id", "user_level"]}, {"table": "fact_order", "column_count": 11, "columns": ["discount_amount", "order_sn", "order_status", "original_amount", "pay_amount", "pay_time", "promo_id", "store_id", "total_item_quantity", "total_sku_count", "user_id"]}, {"table": "fact_order_detail", "column_count": 8, "columns": ["buy_quantity", "detail_id", "gross_profit", "order_sn", "product_id", "total_cost_amount", "total_sales_amount", "unit_price"]}]`
- 压缩后表结构：`[{"table": "dim_product", "column_count": 4, "columns": ["category_level1", "category_level2", "market_price", "product_id"]}, {"table": "dim_store", "column_count": 2, "columns": ["region", "store_id"]}, {"table": "dim_user", "column_count": 4, "columns": ["city", "register_channel", "user_id", "user_level"]}, {"table": "fact_order", "column_count": 11, "columns": ["discount_amount", "order_sn", "order_status", "original_amount", "pay_amount", "pay_time", "promo_id", "store_id", "total_item_quantity", "total_sku_count", "user_id"]}, {"table": "fact_order_detail", "column_count": 7, "columns": ["buy_quantity", "gross_profit", "order_sn", "product_id", "total_cost_amount", "total_sales_amount", "unit_price"]}]`
- 关键字段证据：`{"dim_store.region": {"recalled": true, "semantic_max_score": 0.568, "semantic_hit_count": 2, "search_terms": ["大区", "2025年各大区不同会员等级的销售额分别是多少？请按大区和会员等级升序排列。"], "sources": ["column_semantic", "meta_alias", "meta_description", "metric_dimension"], "required_by_evidence": true, "required_reasons": ["business_alias:大区", "metric_dimension:销售额:大区"], "relevance_score": 1.0, "retained_after_compression": true}, "dim_user.user_level": {"recalled": true, "semantic_max_score": 0.5623, "semantic_hit_count": 2, "search_terms": ["会员", "2025年各大区不同会员等级的销售额分别是多少？请按大区和会员等级升序排列。"], "sources": ["column_semantic", "meta_alias", "meta_description"], "required_by_evidence": true, "required_reasons": ["business_alias:会员等级"], "relevance_score": 1.0, "retained_after_compression": true}}`
- 最终 SQL：
```sql
SELECT
  ds.region AS 大区,
  du.user_level AS 会员等级,
  SUM(fo.pay_amount) AS 销售额
FROM fact_order fo
LEFT JOIN dim_store ds ON fo.store_id = ds.store_id
LEFT JOIN dim_user du ON fo.user_id = du.user_id
WHERE fo.order_status = '已完成'
  AND fo.pay_time >= '2025-01-01 00:00:00'
  AND fo.pay_time < '2026-01-01 00:00:00'
GROUP BY ds.region, du.user_level
ORDER BY ds.region ASC, du.user_level ASC
```
- 结果行数：20；前 3 行：`[{"大区": "华东", "会员等级": "普通会员", "销售额": 40973178.02}, {"大区": "华东", "会员等级": "白金会员", "销售额": 9907178.82}, {"大区": "华东", "会员等级": "钻石会员", "销售额": 2200066.46}]`
- 结果对账：一致：20 个（大区,会员等级）组合及金额与独立参考查询全部一致。

### v3_020（RESOLVED）

- 问题：2026年各渠道类型、各促销类型的销售额和订单数量分别是多少？请按渠道类型、促销类型升序排列。
- 改写后问题：2026年各渠道类型、各促销类型的销售额和订单数量分别是多少？请按渠道类型、促销类型升序排列。
- 实际 Graph：`data_query_graph`；执行节点 trace：`['extract_keywords', 'value_recall', 'column_recall', 'example_recall', 'metric_recall', 'merge_retrieved_info', 'resolve_table_relations', 'filter_table_info', 'add_context', 'generate_sql', 'validate_sql', 'execute_sql']`
- 展示节点执行：`[]`；LLM 调用 2 次；SQL 纠错 0 次；延迟 11065.28 ms
- Schema 压缩：mode=`dynamic_trim`，38 字段/6 表 -> 31 字段/6 表，压缩比 0.8158；必需字段保留率 1.0；JOIN 完整=True
- 压缩前表结构：`[{"table": "dim_product", "column_count": 5, "columns": ["brand", "category_level1", "category_level2", "market_price", "product_id"]}, {"table": "dim_promotion", "column_count": 4, "columns": ["discount_rate", "promo_id", "promo_name", "promo_type"]}, {"table": "dim_store", "column_count": 5, "columns": ["channel_type", "city", "region", "store_id", "store_name"]}, {"table": "dim_user", "column_count": 4, "columns": ["gender", "register_channel", "user_id", "user_level"]}, {"table": "fact_order", "column_count": 11, "columns": ["cancel_time", "order_sn", "order_status", "original_amount", "pay_amount", "pay_time", "promo_id", "store_id", "total_item_quantity", "total_sku_count", "user_id"]}, {"table": "fact_order_detail", "column_count": 9, "columns": ["buy_quantity", "detail_id", "gross_profit", "order_sn", "product_id", "total_cost_amount", "total_sales_amount", "unit_cost", "unit_price"]}]`
- 压缩后表结构：`[{"table": "dim_product", "column_count": 2, "columns": ["market_price", "product_id"]}, {"table": "dim_promotion", "column_count": 4, "columns": ["discount_rate", "promo_id", "promo_name", "promo_type"]}, {"table": "dim_store", "column_count": 4, "columns": ["channel_type", "region", "store_id", "store_name"]}, {"table": "dim_user", "column_count": 2, "columns": ["register_channel", "user_id"]}, {"table": "fact_order", "column_count": 11, "columns": ["cancel_time", "order_sn", "order_status", "original_amount", "pay_amount", "pay_time", "promo_id", "store_id", "total_item_quantity", "total_sku_count", "user_id"]}, {"table": "fact_order_detail", "column_count": 8, "columns": ["buy_quantity", "detail_id", "gross_profit", "order_sn", "product_id", "total_cost_amount", "total_sales_amount", "unit_price"]}]`
- 关键字段证据：`{"dim_store.channel_type": {"recalled": true, "semantic_max_score": 0.568, "semantic_hit_count": 3, "search_terms": ["类型", "渠道", "2026年各渠道类型、各促销类型的销售额和订单数量分别是多少？请按渠道类型、促销类型升序排列。"], "sources": ["column_semantic", "meta_alias", "meta_description", "metric_dimension"], "required_by_evidence": true, "required_reasons": ["business_alias:渠道类型", "metric_dimension:销售额:渠道", "metric_dimension:订单数量:渠道"], "relevance_score": 1.0, "retained_after_compression": true}, "dim_promotion.promo_type": {"recalled": true, "semantic_max_score": 0.5495, "semantic_hit_count": 3, "search_terms": ["类型", "促销", "2026年各渠道类型、各促销类型的销售额和订单数量分别是多少？请按渠道类型、促销类型升序排列。"], "sources": ["column_semantic", "meta_alias", "meta_description"], "required_by_evidence": true, "required_reasons": ["business_alias:促销类型"], "relevance_score": 1.0, "retained_after_compression": true}}`
- 最终 SQL：
```sql
SELECT
  ds.channel_type AS `渠道类型`,
  dp.promo_type AS `促销类型`,
  SUM(fo.pay_amount) AS `销售额`,
  COUNT(DISTINCT fo.order_sn) AS `订单数量`
FROM fact_order fo
LEFT JOIN dim_store ds ON fo.store_id = ds.store_id
LEFT JOIN dim_promotion dp ON fo.promo_id = dp.promo_id
WHERE fo.order_status = '已完成'
  AND fo.pay_time >= '2026-01-01 00:00:00'
  AND fo.pay_time < '2027-01-01 00:00:00'
GROUP BY ds.channel_type, dp.promo_type
ORDER BY ds.channel_type ASC, dp.promo_type ASC
```
- 结果行数：16；前 3 行：`[{"渠道类型": "线上商城", "促销类型": "无优惠", "销售额": 14647510.86, "订单数量": 7093}, {"渠道类型": "线上商城", "促销类型": "满减券", "销售额": 38224167.67, "订单数量": 21288}, {"渠道类型": "线上商城", "促销类型": "直降打折", "销售额": 35758719.99, "订单数量": 21089}]`
- 结果对账：一致：16 个组合的销售额与订单数量均与独立参考查询一致。

### v3_026（PARTIALLY_RESOLVED）

- 问题：2025年华北地区各一级商品类目的销售额是多少？请按销售额从高到低排序。
- 改写后问题：2025年华北地区各一级商品类目的销售额是多少？请按销售额从高到低排序。
- 实际 Graph：`data_query_graph`；执行节点 trace：`['extract_keywords', 'value_recall', 'column_recall', 'example_recall', 'metric_recall', 'merge_retrieved_info', 'resolve_table_relations', 'filter_table_info', 'add_context', 'generate_sql', 'validate_sql', 'execute_sql']`
- 展示节点执行：`[]`；LLM 调用 2 次；SQL 纠错 0 次；延迟 19111.06 ms
- Schema 压缩：mode=`dynamic_trim`，34 字段/5 表 -> 28 字段/5 表，压缩比 0.8235；必需字段保留率 1.0；JOIN 完整=True
- 压缩前表结构：`[{"table": "dim_product", "column_count": 7, "columns": ["brand", "category_level1", "category_level2", "cost_price", "market_price", "product_id", "product_name"]}, {"table": "dim_store", "column_count": 5, "columns": ["channel_type", "city", "region", "store_id", "store_name"]}, {"table": "dim_user", "column_count": 3, "columns": ["created_time", "register_channel", "user_id"]}, {"table": "fact_order", "column_count": 11, "columns": ["cancel_time", "order_sn", "order_status", "original_amount", "pay_amount", "pay_time", "promo_id", "store_id", "total_item_quantity", "total_sku_count", "user_id"]}, {"table": "fact_order_detail", "column_count": 8, "columns": ["buy_quantity", "detail_id", "gross_profit", "order_sn", "product_id", "total_cost_amount", "total_sales_amount", "unit_price"]}]`
- 压缩后表结构：`[{"table": "dim_product", "column_count": 7, "columns": ["brand", "category_level1", "category_level2", "cost_price", "market_price", "product_id", "product_name"]}, {"table": "dim_store", "column_count": 2, "columns": ["region", "store_id"]}, {"table": "dim_user", "column_count": 1, "columns": ["user_id"]}, {"table": "fact_order", "column_count": 10, "columns": ["order_sn", "order_status", "original_amount", "pay_amount", "pay_time", "promo_id", "store_id", "total_item_quantity", "total_sku_count", "user_id"]}, {"table": "fact_order_detail", "column_count": 8, "columns": ["buy_quantity", "detail_id", "gross_profit", "order_sn", "product_id", "total_cost_amount", "total_sales_amount", "unit_price"]}]`
- 关键字段证据：`{"dim_product.category_level1": {"recalled": true, "semantic_max_score": 0.558, "semantic_hit_count": 2, "search_terms": ["商品", "2025年华北地区各一级商品类目的销售额是多少？请按销售额从高到低排序。"], "sources": ["column_semantic", "meta_alias", "meta_description"], "required_by_evidence": true, "required_reasons": ["business_alias:一级类目"], "relevance_score": 1.0, "retained_after_compression": true}, "dim_store.region": {"recalled": true, "semantic_max_score": 0.4986, "semantic_hit_count": 1, "search_terms": ["华北地区"], "sources": ["column_semantic", "enum_value", "metric_dimension"], "required_by_evidence": true, "required_reasons": ["enum_value:华北"], "relevance_score": 0.9242, "retained_after_compression": true}, "fact_order_detail.total_sales_amount": {"recalled": true, "semantic_max_score": 0.5778, "semantic_hit_count": 2, "search_terms": ["销售额", "2025年华北地区各一级商品类目的销售额是多少？请按销售额从高到低排序。"], "sources": ["column_semantic", "meta_description"], "required_by_evidence": false, "required_reasons": [], "relevance_score": 0.5178, "retained_after_compression": true}}`
- 最终 SQL：
```sql
WITH filtered_order AS (
    SELECT
        fo.order_sn,
        fo.pay_amount
    FROM fact_order fo
    INNER JOIN dim_store ds
        ON fo.store_id = ds.store_id
    WHERE fo.order_status = '已完成'
      AND fo.pay_time >= '2025-01-01 00:00:00'
      AND fo.pay_time < '2026-01-01 00:00:00'
      AND ds.region = '华北'
),
order_category_detail AS (
    SELECT
        fod.order_sn,
        dp.category_level1,
        SUM(COALESCE(fod.total_sales_amount, 0)) AS category_amount
    FROM fact_order_detail fod
    INNER JOIN dim_product dp
        ON fod.product_id = dp.product_id
    INNER JOIN filtered_order fo
        ON fod.order_sn = fo.order_sn
    GROUP BY fod.order_sn, dp.category_level1
),
order_total_detail AS (
    SELECT
        order_sn,
        SUM(category_amount) AS total_amount
    FROM order_category_detail
    GROUP BY order_sn
)
SELECT
    ocd.category_level1 AS 一级商品类目,
    ROUND(
        SUM(
            CASE
                WHEN ot.total_amount IS NULL OR ot.total_amount = 0 THEN 0
                ELSE fo.pay_amount * ocd.category_amount / ot.total_amount
            END
        ),
        2
    ) AS 销售额
FROM order_category_detail ocd
INNER JOIN order_total_detail ot
    ON ocd.order_sn = ot.order_sn
INNER JOIN filtered_order fo
    ON ocd.order_sn = fo.order_sn
GROUP BY ocd.category_level1
ORDER BY 销售额 DESC, 一级商品类目 ASC
```
- 结果行数：5；前 3 行：`[{"一级商品类目": "手机数码", "销售额": 34013816.06}, {"一级商品类目": "家用电器", "销售额": 25117488.49}, {"一级商品类目": "运动户外", "销售额": 7563375.44}]`
- 结果对账：数值一致：5 个类目金额与独立参考完全一致（当前数据每单明细销售额合计等于 pay_amount，故分摊等价）。

### v3_028（REVIEW_REQUIRED）

- 问题：计算2026年各大区每个自然月商品销售额排名前三的一级类目，以及这些类目占该大区当月全部商品销售额的比例。
- 改写后问题：计算2026年各大区每个自然月商品销售额排名前三的一级类目，以及这些类目占该大区当月全部商品销售额的比例。
- 实际 Graph：`data_query_graph`；执行节点 trace：`['extract_keywords', 'value_recall', 'column_recall', 'metric_recall', 'example_recall', 'merge_retrieved_info', 'resolve_table_relations', 'filter_table_info', 'add_context', 'generate_sql', 'validate_sql', 'execute_sql']`
- 展示节点执行：`[]`；LLM 调用 2 次；SQL 纠错 0 次；延迟 60870.62 ms
- Schema 压缩：mode=`dynamic_trim`，39 字段/6 表 -> 32 字段/6 表，压缩比 0.8205；必需字段保留率 1.0；JOIN 完整=True
- 压缩前表结构：`[{"table": "dim_product", "column_count": 7, "columns": ["brand", "category_level1", "category_level2", "cost_price", "market_price", "product_id", "product_name"]}, {"table": "dim_promotion", "column_count": 3, "columns": ["discount_rate", "promo_id", "promo_name"]}, {"table": "dim_store", "column_count": 5, "columns": ["channel_type", "city", "region", "store_id", "store_name"]}, {"table": "dim_user", "column_count": 4, "columns": ["city", "province", "user_id", "user_level"]}, {"table": "fact_order", "column_count": 11, "columns": ["discount_amount", "order_sn", "order_status", "original_amount", "pay_amount", "pay_time", "promo_id", "store_id", "total_item_quantity", "total_sku_count", "user_id"]}, {"table": "fact_order_detail", "column_count": 9, "columns": ["buy_quantity", "detail_id", "gross_profit", "order_sn", "product_id", "total_cost_amount", "total_sales_amount", "unit_cost", "unit_price"]}]`
- 压缩后表结构：`[{"table": "dim_product", "column_count": 7, "columns": ["brand", "category_level1", "category_level2", "cost_price", "market_price", "product_id", "product_name"]}, {"table": "dim_promotion", "column_count": 2, "columns": ["discount_rate", "promo_id"]}, {"table": "dim_store", "column_count": 3, "columns": ["channel_type", "region", "store_id"]}, {"table": "dim_user", "column_count": 1, "columns": ["user_id"]}, {"table": "fact_order", "column_count": 10, "columns": ["order_sn", "order_status", "original_amount", "pay_amount", "pay_time", "promo_id", "store_id", "total_item_quantity", "total_sku_count", "user_id"]}, {"table": "fact_order_detail", "column_count": 9, "columns": ["buy_quantity", "detail_id", "gross_profit", "order_sn", "product_id", "total_cost_amount", "total_sales_amount", "unit_cost", "unit_price"]}]`
- 关键字段证据：`{"dim_product.category_level1": {"recalled": true, "semantic_max_score": 0.6184, "semantic_hit_count": 4, "search_terms": ["类目", "大区", "商品", "计算2026年各大区每个自然月商品销售额排名前三的一级类目，以及这些类目占该大区当月全部商品销售额的比例。"], "sources": ["column_semantic", "meta_alias", "meta_description"], "required_by_evidence": true, "required_reasons": ["business_alias:一级类目"], "relevance_score": 1.0, "retained_after_compression": true}, "dim_store.region": {"recalled": true, "semantic_max_score": 0.568, "semantic_hit_count": 2, "search_terms": ["大区", "计算2026年各大区每个自然月商品销售额排名前三的一级类目，以及这些类目占该大区当月全部商品销售额的比例。"], "sources": ["column_semantic", "meta_alias", "meta_description", "metric_dimension"], "required_by_evidence": true, "required_reasons": ["business_alias:大区", "metric_dimension:销售额:大区"], "relevance_score": 1.0, "retained_after_compression": true}, "fact_order_detail.total_sales_amount": {"recalled": true, "semantic_max_score": 0.5778, "semantic_hit_count": 4, "search_terms": ["销售额", "计算", "全部", "计算2026年各大区每个自然月商品销售额排名前三的一级类目，以及这些类目占该大区当月全部商品销售额的比例。"], "sources": ["column_semantic", "meta_description"], "required_by_evidence": false, "required_reasons": [], "relevance_score": 0.5678, "retained_after_compression": true}}`
- 最终 SQL：
```sql
WITH order_category_sales AS (
    SELECT
        o.order_sn,
        o.pay_amount,
        s.region,
        DATE_FORMAT(o.pay_time, '%Y-%m') AS month,
        p.category_level1,
        SUM(d.total_sales_amount) AS detail_sales_amount
    FROM fact_order_detail d
    INNER JOIN fact_order o ON d.order_sn = o.order_sn
    LEFT JOIN dim_product p ON d.product_id = p.product_id
    LEFT JOIN dim_store s ON o.store_id = s.store_id
    WHERE o.order_status = '已完成'
      AND o.pay_time >= '2026-01-01 00:00:00'
      AND o.pay_time < '2027-01-01 00:00:00'
    GROUP BY
        o.order_sn,
        o.pay_amount,
        s.region,
        DATE_FORMAT(o.pay_time, '%Y-%m'),
        p.category_level1
),
order_total_detail AS (
    SELECT
        order_sn,
        SUM(detail_sales_amount) AS order_detail_sales_amount
    FROM order_category_sales
    GROUP BY order_sn
),
category_sales AS (
    SELECT
        oc.region,
        oc.month,
        oc.category_level1,
        SUM(
            CASE
                WHEN ot.order_detail_sales_amount IS NULL OR ot.order_detail_sales_amount = 0 THEN 0
                ELSE oc.pay_amount * oc.detail_sales_amount / ot.order_detail_sales_amount
            END
        ) AS category_sales_amount
    FROM order_category_sales oc
    INNER JOIN order_total_detail ot ON oc.order_sn = ot.order_sn
    GROUP BY oc.region, oc.month, oc.category_level1
),
ranked AS (
    SELECT
        region,
        month,
        category_level1,
        category_sales_amount,
        SUM(category_sales_amount) OVER (PARTITION BY region, month) AS total_region_month_sales,
        ROW_NUMBER() OVER (
            PARTITION BY region, month
            ORDER BY category_sales_amount DESC, category_level1 ASC
        ) AS rn
    FROM category_sales
)
SELECT
    region AS 大区,
    month AS 自然月,
    category_level1 AS 一级类目,
    ROUND(category_sales_amount, 2) AS 销售额,
    ROUND(category_sales_amount * 100 / NULLIF(total_region_month_sales, 0), 2) AS 销售额占比百分比,
    rn AS 排名
FROM ranked
WHERE rn <= 3
ORDER BY region, month, rn
```
- 结果行数：180；前 3 行：`[{"大区": "华东", "自然月": "2026-01", "一级类目": "手机数码", "销售额": 1940602.71, "销售额占比百分比": 48.0, "排名": 1}, {"大区": "华东", "自然月": "2026-01", "一级类目": "家用电器", "销售额": 1291491.69, "销售额占比百分比": 31.94, "排名": 2}, {"大区": "华东", "自然月": "2026-01", "一级类目": "运动户外", "销售额": 410128.18, "销售额占比百分比": 10.14, "排名": 3}]`
- 结果对账：数值一致（按选定 ROW_NUMBER 并列规则）：180 行金额、占比、排名与独立参考全部一致。

### v3_029（REVIEW_REQUIRED）

- 问题：那这些类目相比2025年同期增长了多少？
- 改写后问题：2026年各大区销售额排名前三的商品类目分别相比2025年同期增长了多少？
- 实际 Graph：`data_query_graph`；执行节点 trace：`['extract_keywords', 'value_recall', 'column_recall', 'example_recall', 'metric_recall', 'merge_retrieved_info', 'resolve_table_relations', 'filter_table_info', 'add_context', 'generate_sql', 'validate_sql', 'execute_sql']`
- 展示节点执行：`[]`；LLM 调用 5 次；SQL 纠错 0 次；延迟 107210.35 ms
- Schema 压缩：mode=`dynamic_trim`，34 字段/5 表 -> 28 字段/5 表，压缩比 0.8235；必需字段保留率 1.0；JOIN 完整=True
- 压缩前表结构：`[{"table": "dim_product", "column_count": 7, "columns": ["brand", "category_level1", "category_level2", "cost_price", "market_price", "product_id", "product_name"]}, {"table": "dim_store", "column_count": 5, "columns": ["channel_type", "city", "region", "store_id", "store_name"]}, {"table": "dim_user", "column_count": 4, "columns": ["city", "province", "user_id", "user_level"]}, {"table": "fact_order", "column_count": 10, "columns": ["order_sn", "order_status", "original_amount", "pay_amount", "pay_time", "promo_id", "store_id", "total_item_quantity", "total_sku_count", "user_id"]}, {"table": "fact_order_detail", "column_count": 8, "columns": ["buy_quantity", "detail_id", "gross_profit", "order_sn", "product_id", "total_cost_amount", "total_sales_amount", "unit_price"]}]`
- 压缩后表结构：`[{"table": "dim_product", "column_count": 7, "columns": ["brand", "category_level1", "category_level2", "cost_price", "market_price", "product_id", "product_name"]}, {"table": "dim_store", "column_count": 3, "columns": ["channel_type", "region", "store_id"]}, {"table": "dim_user", "column_count": 1, "columns": ["user_id"]}, {"table": "fact_order", "column_count": 10, "columns": ["order_sn", "order_status", "original_amount", "pay_amount", "pay_time", "promo_id", "store_id", "total_item_quantity", "total_sku_count", "user_id"]}, {"table": "fact_order_detail", "column_count": 7, "columns": ["buy_quantity", "gross_profit", "order_sn", "product_id", "total_cost_amount", "total_sales_amount", "unit_price"]}]`
- 关键字段证据：`{"dim_product.category_level1": {"recalled": true, "semantic_max_score": 0.5926, "semantic_hit_count": 4, "search_terms": ["类目", "大区", "商品", "2026年各大区销售额排名前三的商品类目分别相比2025年同期增长了多少？"], "sources": ["column_semantic", "meta_description"], "required_by_evidence": false, "required_reasons": [], "relevance_score": 0.5759, "retained_after_compression": true}, "dim_store.region": {"recalled": true, "semantic_max_score": 0.568, "semantic_hit_count": 2, "search_terms": ["大区", "2026年各大区销售额排名前三的商品类目分别相比2025年同期增长了多少？"], "sources": ["column_semantic", "meta_alias", "meta_description", "metric_dimension"], "required_by_evidence": true, "required_reasons": ["business_alias:大区", "metric_dimension:销售额:大区"], "relevance_score": 1.0, "retained_after_compression": true}, "fact_order_detail.total_sales_amount": {"recalled": true, "semantic_max_score": 0.5778, "semantic_hit_count": 2, "search_terms": ["销售额", "2026年各大区销售额排名前三的商品类目分别相比2025年同期增长了多少？"], "sources": ["column_semantic", "meta_description"], "required_by_evidence": false, "required_reasons": [], "relevance_score": 0.5178, "retained_after_compression": true}}`
- 最终 SQL：
```sql
WITH yearly_sales AS (
    SELECT
        s.region,
        p.category_level1,
        SUM(CASE WHEN o.pay_time >= '2026-01-01' AND o.pay_time < '2026-12-25' THEN d.total_sales_amount ELSE 0 END) AS sales_2026,
        SUM(CASE WHEN o.pay_time >= '2025-01-01' AND o.pay_time < '2025-12-25' THEN d.total_sales_amount ELSE 0 END) AS sales_2025
    FROM fact_order o
    JOIN fact_order_detail d ON o.order_sn = d.order_sn
    LEFT JOIN dim_store s ON o.store_id = s.store_id
    LEFT JOIN dim_product p ON d.product_id = p.product_id
    WHERE o.order_status = '已完成'
      AND (
          (o.pay_time >= '2026-01-01' AND o.pay_time < '2026-12-25')
          OR (o.pay_time >= '2025-01-01' AND o.pay_time < '2025-12-25')
      )
      AND s.region IS NOT NULL
      AND p.category_level1 IS NOT NULL
    GROUP BY s.region, p.category_level1
),
ranked AS (
    SELECT
        region,
        category_level1,
        sales_2026,
        sales_2025,
        ROW_NUMBER() OVER (
            PARTITION BY region
            ORDER BY sales_2026 DESC, category_level1 ASC
        ) AS rn
    FROM yearly_sales
    WHERE sales_2026 > 0
)
SELECT
    region AS `大区`,
    category_level1 AS `商品类目`,
    sales_2026 - sales_2025 AS `增长额`,
    ROUND((sales_2026 - sales_2025) / NULLIF(sales_2025, 0) * 100, 2) AS `增长率(%)`
FROM ranked
WHERE rn <= 3
ORDER BY region, rn
```
- 结果行数：15；前 3 行：`[{"大区": "华东", "商品类目": "手机数码", "增长额": -3548390.67, "增长率(%)": -10.64}, {"大区": "华东", "商品类目": "家用电器", "增长额": -2601429.87, "增长率(%)": -10.81}, {"大区": "华东", "商品类目": "运动户外", "增长额": -790843.47, "增长率(%)": -10.83}]`
- 结果对账：与 YTD 参考一致：15 个（大区,类目）增长额/增长率全部一致；若改为完整自然年参考，增长额一致但增长率不同，存在口径歧义。

### v3_030（PARTIALLY_RESOLVED）

- 问题：2026年各大区钻石会员参与不同促销类型购买各一级商品的销售额分别是多少？请按大区、促销类型、销售额从高到低排列。
- 改写后问题：2026年各大区钻石会员参与不同促销类型购买各一级商品的销售额分别是多少？请按大区、促销类型、销售额从高到低排列。
- 实际 Graph：`data_query_graph`；执行节点 trace：`['extract_keywords', 'value_recall', 'column_recall', 'example_recall', 'metric_recall', 'merge_retrieved_info', 'resolve_table_relations', 'filter_table_info', 'add_context', 'generate_sql', 'validate_sql', 'execute_sql']`
- 展示节点执行：`[]`；LLM 调用 2 次；SQL 纠错 0 次；延迟 24515.89 ms
- Schema 压缩：mode=`dynamic_trim`，43 字段/6 表 -> 35 字段/6 表，压缩比 0.814；必需字段保留率 1.0；JOIN 完整=True
- 压缩前表结构：`[{"table": "dim_product", "column_count": 7, "columns": ["brand", "category_level1", "category_level2", "cost_price", "market_price", "product_id", "product_name"]}, {"table": "dim_promotion", "column_count": 4, "columns": ["discount_rate", "promo_id", "promo_name", "promo_type"]}, {"table": "dim_store", "column_count": 5, "columns": ["channel_type", "city", "region", "store_id", "store_name"]}, {"table": "dim_user", "column_count": 7, "columns": ["city", "created_time", "gender", "province", "register_channel", "user_id", "user_level"]}, {"table": "fact_order", "column_count": 11, "columns": ["discount_amount", "order_sn", "order_status", "original_amount", "pay_amount", "pay_time", "promo_id", "store_id", "total_item_quantity", "total_sku_count", "user_id"]}, {"table": "fact_order_detail", "column_count": 9, "columns": ["buy_quantity", "detail_id", "gross_profit", "order_sn", "product_id", "total_cost_amount", "total_sales_amount", "unit_cost", "unit_price"]}]`
- 压缩后表结构：`[{"table": "dim_product", "column_count": 7, "columns": ["brand", "category_level1", "category_level2", "cost_price", "market_price", "product_id", "product_name"]}, {"table": "dim_promotion", "column_count": 4, "columns": ["discount_rate", "promo_id", "promo_name", "promo_type"]}, {"table": "dim_store", "column_count": 3, "columns": ["channel_type", "region", "store_id"]}, {"table": "dim_user", "column_count": 3, "columns": ["register_channel", "user_id", "user_level"]}, {"table": "fact_order", "column_count": 11, "columns": ["discount_amount", "order_sn", "order_status", "original_amount", "pay_amount", "pay_time", "promo_id", "store_id", "total_item_quantity", "total_sku_count", "user_id"]}, {"table": "fact_order_detail", "column_count": 7, "columns": ["buy_quantity", "order_sn", "product_id", "total_cost_amount", "total_sales_amount", "unit_cost", "unit_price"]}]`
- 关键字段证据：`{"dim_product.category_level1": {"recalled": true, "semantic_max_score": 0.5558, "semantic_hit_count": 4, "search_terms": ["大区", "类型", "商品", "2026年各大区钻石会员参与不同促销类型购买各一级商品的销售额分别是多少？请按大区、促销类型、销售额从高到低排列。"], "sources": ["column_semantic", "meta_description"], "required_by_evidence": false, "required_reasons": [], "relevance_score": 0.5557, "retained_after_compression": true}, "dim_store.region": {"recalled": true, "semantic_max_score": 0.568, "semantic_hit_count": 2, "search_terms": ["大区", "2026年各大区钻石会员参与不同促销类型购买各一级商品的销售额分别是多少？请按大区、促销类型、销售额从高到低排列。"], "sources": ["column_semantic", "meta_alias", "meta_description", "metric_dimension"], "required_by_evidence": true, "required_reasons": ["business_alias:大区", "metric_dimension:销售额:大区"], "relevance_score": 1.0, "retained_after_compression": true}, "dim_user.user_level": {"recalled": true, "semantic_max_score": 0.5428, "semantic_hit_count": 4, "search_terms": ["类型", "钻石", "会员", "2026年各大区钻石会员参与不同促销类型购买各一级商品的销售额分别是多少？请按大区、促销类型、销售额从高到低排列。"], "sources": ["column_semantic", "meta_description", "enum_value"], "required_by_evidence": true, "required_reasons": ["enum_value:钻石会员"], "relevance_score": 1.0, "retained_after_compression": true}, "dim_promotion.promo_type": {"recalled": true, "semantic_max_score": 0.5639, "semantic_hit_count": 3, "search_terms": ["促销", "类型", "2026年各大区钻石会员参与不同促销类型购买各一级商品的销售额分别是多少？请按大区、促销类型、销售额从高到低排列。"], "sources": ["column_semantic", "meta_alias", "meta_description"], "required_by_evidence": true, "required_reasons": ["business_alias:促销类型"], "relevance_score": 1.0, "retained_after_compression": true}, "fact_order_detail.total_sales_amount": {"recalled": true, "semantic_max_score": 0.5778, "semantic_hit_count": 2, "search_terms": ["销售额", "2026年各大区钻石会员参与不同促销类型购买各一级商品的销售额分别是多少？请按大区、促销类型、销售额从高到低排列。"], "sources": ["column_semantic", "meta_description"], "required_by_evidence": false, "required_reasons": [], "relevance_score": 0.5178, "retained_after_compression": true}}`
- 最终 SQL：
```sql
WITH order_category_sales AS (
    SELECT
        fo.order_sn,
        ds.region,
        dp.promo_type,
        dprod.category_level1,
        fo.pay_amount,
        SUM(fod.total_sales_amount) AS category_sales_amount
    FROM fact_order fo
    INNER JOIN fact_order_detail fod ON fod.order_sn = fo.order_sn
    INNER JOIN dim_product dprod ON dprod.product_id = fod.product_id
    INNER JOIN dim_store ds ON ds.store_id = fo.store_id
    INNER JOIN dim_user du ON du.user_id = fo.user_id
    LEFT JOIN dim_promotion dp ON dp.promo_id = fo.promo_id
    WHERE fo.pay_time >= '2026-01-01'
      AND fo.pay_time < '2027-01-01'
      AND fo.order_status = '已完成'
      AND du.user_level = '钻石会员'
    GROUP BY fo.order_sn, ds.region, dp.promo_type, dprod.category_level1, fo.pay_amount
),
order_total_sales AS (
    SELECT
        order_sn,
        SUM(category_sales_amount) AS total_sales_amount
    FROM order_category_sales
    GROUP BY order_sn
)
SELECT
    ocs.region AS `大区`,
    ocs.promo_type AS `促销类型`,
    ocs.category_level1 AS `一级类目`,
    SUM(
        CASE
            WHEN ots.total_sales_amount = 0 THEN 0
            ELSE ocs.pay_amount * ocs.category_sales_amount / ots.total_sales_amount
        END
    ) AS `销售额`
FROM order_category_sales ocs
INNER JOIN order_total_sales ots ON ots.order_sn = ocs.order_sn
GROUP BY ocs.region, ocs.promo_type, ocs.category_level1
ORDER BY ocs.region ASC, ocs.promo_type ASC, `销售额` DESC
```
- 结果行数：100；前 3 行：`[{"大区": "华东", "促销类型": "无优惠", "一级类目": "手机数码", "销售额": 168663.12}, {"大区": "华东", "促销类型": "无优惠", "一级类目": "家用电器", "销售额": 99073.83}, {"大区": "华东", "促销类型": "无优惠", "一级类目": "运动户外", "销售额": 34417.64}]`
- 结果对账：数值一致：100 个组合金额与独立参考全部一致（当前数据分摊结果等价）。

## 7. 未解决根因、优先级与建议

1. **P1｜类目/商品销售额口径选择（SQL 业务语义/指标治理，非 Schema Linking）**：`sales_amount` 已发布公式仅覆盖订单粒度 `SUM(fact_order.pay_amount)`；当问题按一级类目/商品分析时，模型仍受该指标牵引：`v3_012` 在 JOIN 明细后直接 SUM(pay_amount) 造成重复累计；`v3_026`/`v3_028`/`v3_030` 采用订单金额按明细占比分摊，虽当前数据对账一致，但偏离业务规则“商品/类目口径用 SUM(fact_order_detail.total_sales_amount)”。建议在 SQL 语义校验或指标治理/提示词层增加“商品/类目事实粒度切换与禁止明细JOIN后直接sum订单金额”的规则，或发布商品销售额指标/维度路由；不纳入本次 Schema Linking 范围。
2. **P2｜业务期间与 TopN 并列口径（业务复核）**：`v3_029` 的 YTD（系统日期 2026-12-24）与完整自然年口径下增长率不同；`v3_028` Top3 并列使用 ROW_NUMBER 属未发布规则。建议业务确认“2026年”是否按 YTD 截断及并列排名规则，并同步口径文档；本次标记 REVIEW_REQUIRED。
3. **P2｜Schema Linking 可继续优化（非本次阻塞缺陷）**：查询“一级商品”未直接命中已发布别名“一级类目”，`category_level1` 依赖高语义相关度排序保留（在本次预算内保留）；建议后续增加多 token 业务词匹配或将高相关语义字段纳入更稳健的必需保护策略；同时当前预算下仍会保留较多跨表候选字段（如单表问题保留 3-4 张候选表），可进一步按必需表连通分量做表级裁剪，以降低 Prompt 噪音。
4. **已存在文档口径差异（未在本次修改范围）**：`docs/BUSINESS_RULES.md` 等旧说明中“2025-12 无经营数据”与真实库存在 2025-12 订单数据不一致，建议单独修订。

## 8. 复测与验收结论

- 本次为 1 轮定向真实模型评测（冒烟 3 例 + 其余 7 例），10/10 完成；由于剩余问题不属于 Schema Linking 召回/压缩/完整性范围，未进行 Schema Linking 追加修复，也未消耗追加定向复测轮次。
- 验收项：动态 Schema 压缩已实现；未新增独立 LLM 调用（仅既有改写/意图/生成/纠错节点）；必需字段压缩后保留率 100%；必需 JOIN 路径完整；离线测试 10/10 通过；10 例定向真实评测全部完成；确认完整 Graph 展示节点执行次数为 0；未覆盖原 V3 Baseline，未 git commit/push。
- 最终回答：Schema Linking V2.0 已解决本次 V3 定向评测中由字段召回/压缩导致的原始缺陷；对字段问题均已 RESOLVED 或在部分解决中明确区分外部 SQL 业务口径问题。

## 9. 交付文件

- `directed_evaluation_report.md`：本报告
- `implementation_report.md`：研发实现报告
- `offline_test_results.txt`：离线测试原始输出
- `directed_actual_results.jsonl`：10 例原始运行结果（含 SQL、结果、LLM 调用、节点 trace、Schema 信息）
- `baseline_actual_results.jsonl`：Runner 原生写入的原始结果（同 directed_actual_results.jsonl 来源）
- `directed_review.csv`：逐用例复核表
- `schema_snapshots.json`：逐用例/逐轮 Schema 压缩前后快照与字段证据
- `reference_queries.json`：独立只读参考查询 SQL
- `reference_results.json`：独立参考查询执行结果
- `reference_checks.json`：实际结果 vs 独立参考查询对账明细
- `directed_metrics_summary.json`：逐用例性能/Token/Schema 指标汇总
- `run_meta.json`：Run 元数据（环境、污染检查、Graph 选择）
- `execution_graph_meta.json`：实际执行 Graph 与展示节点禁用信息
- `post_run_pollution_check.json`：运行后污染检查
