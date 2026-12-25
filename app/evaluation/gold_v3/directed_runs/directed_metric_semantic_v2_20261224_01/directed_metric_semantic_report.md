# Data-Agent 指标语义层 V2.0 定向评测报告

- Run ID：`directed_metric_semantic_v2_20261224_01`
- 对比基准：`directed_schema_v2_20261224_01`
- 模型：`deepseek/flash`（`deepseek-flash` / DeepSeek-V4.1-Flash-1214）；温度/重试沿用生产节点参数（generate_sql temperature=0.1, max_retries=0；correct_sql temperature=0.1；Orchestrator 改写/意图同生产配置）
- Git Commit：`83c4508de32ec068781734d2616efc9fa7f43aef`（当前工作树含未提交的指标语义层 V2.0 与文档改动；未执行 git commit/push）
- 实际执行 Graph：`data_query_graph`（`app.agent.data_agent.query_graph`）；强制方式：Runner 运行期将 app.agent.orchestrator.nodes.run_data_agent.data_agent_graph 替换为 InnerGraphProxy(app.agent.data_agent.query_graph.data_query_graph)
- 并发：配置 3，运行期最大并发 3；总墙钟 81.41s；429 次数 0；基础设施重试 0
- 定向用例：10/10（重点 v3_012/v3_026/v3_028/v3_029/v3_030；回归 v3_005/v3_007/v3_011/v3_019/v3_020）；未运行其余 20 例，未重复已完成基线
- 污染检查：运行前 `{"golden_sql_count": 0, "qdrant_sql_examples_points": 0, "clean": true}`；运行后 `{"golden_sql_count": 0, "qdrant_sql_examples_points": 0, "clean": true}`
- 未改动 `gold_v1`、`gold_v2`、`baseline_v3_20261224_01`、`directed_schema_v2_20261224_01` 原产物；未向生产 golden_sql/Qdrant SQL 示例写入标准答案。
- 独立参考查询/结果：只读复用同一 DW 数据快照的 `directed_schema_v2_20261224_01/reference_queries.json` 与 `reference_results.json` 到本独立 Run，并基于本轮真实 SQL 结果重新对账；未修改参考 SQL 或参考结果。

## 1. 执行摘要

- **技术执行成功率**：10/10（全部 `EXECUTED`）；无 SQL 生成/执行失败、无基础设施失败。
- **口径选择正确率**：10/10；销售额问题按“显式意图/维度兼容/默认口径”选择，v3_012/v3_026/v3_028/v3_029/v3_030 全部 `product_level`，v3_011/v3_019/v3_020 为 `order_level`（v3_020 订单数量兼容 legacy 单口径），v3_005/v3_007 为 `no_metric`。
- **SQL 业务语义校验**：passed 8，not_applicable 2（无指标口径的 v3_005/v3_007），failed 0，not_verified 0。
- **独立参考对账**：9 例直接/经显式列别名或百分比单位归一化后与参考一致；`v3_029` 与完整自然年参考一致（15/15 行），与系统日期 YTD 参考存在时间窗口差异（业务待复核）。未发现金额/分组键/行数错误。
- **Schema 完整性**：全部用例必需字段保留率 100%；必需 JOIN 路径完整；无 `SchemaCompletenessError`。
- **纠错与调用**：SQL 纠错 0 次；LLM 调用 23 次（与上一轮相同）；全部实际节点 trace 为 Lean Graph 查询节点，完整 Graph 展示节点执行 0 次。
- **缺陷状态分布**：已完全修复 8，部分修复 0，未解决 0，业务待复核 2，回归 0。
- **口径选择修复结果**：上一轮 `v3_012` 订单金额重复累计、`v3_026/v3_028/v3_030` 非规范分摊已改为注册的 `SUM(fact_order_detail.total_sales_amount)`；`v3_029` 两轮均采用商品明细口径并正确继承 Top3 集合。

## 2. 研发实现摘要

- **Meta 指标多口径**：`metric_info` 新增 `implementations`（JSON）与 `default_implementation`；销售额 `sales_amount` 已发布两个物理口径 `order_level`（`SUM(fact_order.pay_amount)`）与 `product_level`（`SUM(fact_order_detail.total_sales_amount)`），默认 `order_level`；旧指标 `order_count` 无 `implementations` 时走 legacy 单口径兼容。
- **非破坏性迁移**：`app/scripts/sync_metric_semantic_layer.py` 默认只读预览、`--apply` 前快照；已在本地 Meta 幂等补列并更新销售额 version=5（保留原 id/历史）；Qdrant 仅同步 payload，未新增 embedding/模型调用。
- **Metric Resolver**：`app/core/meta/metric_resolver.py` 在 `merge_retrieved_info` 内部确定性解析，不新增 Graph Node/LLM；输出 `resolved_metrics`（选定口径、Candidate 与排除原因、选择规则/原因、维度、必需字段与关系等），并在解析后补齐尚未召回的事实表与字段。
- **合并 Schema 构建节点**：Graph 从 `merge_retrieved_info → resolve_table_relations → filter_table_info → add_context` 改为 `merge_retrieved_info → build_schema_context → add_context`，保留原独立模块与测试能力；查询核心节点净减少 1，完整与 Lean Graph 共享。
- **表关系基数**：支持 `ONE_TO_ONE/ONE_TO_MANY/MANY_TO_ONE/MANY_TO_MANY/UNKNOWN`；优先依据已确认 PK/唯一键/FK 与业务元数据判定，无法确认保持 `UNKNOWN`；当前 5 条已发布关系均 `MANY_TO_ONE`。
- **SQL 生成与纠错契约**：`generate_sql`/`correct_sql` 只注入同一 `resolved_metrics` 选定口径及约束；禁止替换度量事实表、非规范分摊、更改口径；纠错复用既有失败上限（不新增无限重试/LLM）。
- **SQL 业务语义校验**：`app/service/sql_semantic_validator.py` 采用确定性词法/结构化解析（非正则字段包含判断），集成 `SQLValidationService` 与 `validate_sql`，不新增 Node/LLM；覆盖度量/聚合/粒度/JOIN 基数/重复聚合/固定过滤/时间字段/非规范分摊/`SUM(DISTINCT)` 通用去重；复杂结构或 `UNKNOWN` 显式 `not_verified`。
- **离线测试**：`app/tests/test_metric_semantic_v2_unit.py` 28 个测试（Resolver、基数、Schema Context/合并节点/Graph 兼容、语义校验、validate_sql 集成）；与本轮相关回归模块共 **85 tests OK**（原始输出见 `offline_test_results.txt`）。

## 3. 逐用例指标解析、语义校验与对账总览

| 用例 | 指标解析/选定口径 | 执行 | 语义校验 | SQL纠错 | 对账 | 必需字段保留率 | JOIN完整 | LLM | 总Token | 延迟(ms) | 缺陷状态 |
| --- | --- | --- | --- | ---: | --- | ---: | --- | ---: | ---: | ---: | --- |
| v3_005 | no_metric | EXECUTED | not_applicable | 0 | 一致：实际 75485741.27 vs 参考 75485741.27 (abs_diff=0.0) | 1.0 | True | 2 | 4281 | 9453.97 | 已完全修复 |
| v3_007 | no_metric | EXECUTED | not_applicable | 0 | 一致：实际 436614.0 vs 参考 436614.0 (abs_diff=0.0) | 1.0 | True | 2 | 3792 | 6826 | 已完全修复 |
| v3_011 | sales_amount:order_level | EXECUTED | passed | 0 | match=True；行数 4/4；键一致=True；measure_diff_count=0；max_abs_diff=0.0 | 1.0 | True | 2 | 5392 | 10061.25 | 已完全修复 |
| v3_012 | sales_amount:product_level | EXECUTED | passed | 0 | match=True；行数 5/5；键一致=True；measure_diff_count=0；max_abs_diff=0.0 | 1.0 | True | 2 | 5172 | 12395.04 | 已完全修复 |
| v3_019 | sales_amount:order_level | EXECUTED | passed | 0 | match=True；行数 20/20；键一致=True；measure_diff_count=0；max_abs_diff=0.0 | 1.0 | True | 2 | 5199 | 14423.26 | 已完全修复 |
| v3_020 | sales_amount:order_level,order_count:legacy_default | EXECUTED | passed | 0 | match=True；行数 16/16；键一致=True；measure_diff_count=0；max_abs_diff=0.0 | 1.0 | True | 2 | 6799 | 15344.79 | 已完全修复 |
| v3_026 | sales_amount:product_level | EXECUTED | passed | 0 | match=True；行数 5/5；键一致=True；measure_diff_count=0；max_abs_diff=0.0 | 1.0 | True | 2 | 5591 | 11728.72 | 已完全修复 |
| v3_028 | sales_amount:product_level | EXECUTED | passed | 0 | match=True；行数 180/180；键一致=True；measure_diff_count=0；max_abs_diff=0.0 | 1.0 | True | 2 | 7408 | 23613.71 | 业务待复核 |
| v3_029 | sales_amount:product_level | EXECUTED | passed | 0 | 完整自然年参考 match=True；系统日期 YTD 参考 match=False。full_year: keys_equal=True, diff_count=0, max_abs_diff=0.0045；ytd: keys_equal=True, diff_count=17 | 1.0 | True | 5 | 14712 | 51620.88 | 业务待复核 |
| v3_030 | sales_amount:product_level | EXECUTED | passed | 0 | match=True；行数 100/100；键一致=True；measure_diff_count=0；max_abs_diff=0.0 | 1.0 | True | 2 | 6793 | 11783.88 | 已完全修复 |

## 4. 性能、Token、调用统计与执行节点

| 用例 | 行数 | LLM调用 | 输入Token | 输出Token | 缓存Token | 总Token | SQL纠错 | 延迟(ms) | 压缩前字段 | 压缩后字段 | 压缩比 | 必需字段保留率 | 必需JOIN路径完整 | 实际Graph | 展示节点执行 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- | ---: |
| v3_005 | 1 | 2 | 3812 | 469 | 128 | 4281 | 0 | 9453.97 | 24 | 24 | 1 | 1 | True | data_query_graph | 0 |
| v3_007 | 1 | 2 | 3460 | 332 | 128 | 3792 | 0 | 6826 | 25 | 20 | 0.8 | 1 | True | data_query_graph | 0 |
| v3_011 | 4 | 2 | 4824 | 568 | 128 | 5392 | 0 | 10061.25 | 34 | 28 | 0.8235 | 1 | True | data_query_graph | 0 |
| v3_012 | 5 | 2 | 4601 | 571 | 896 | 5172 | 0 | 12395.04 | 27 | 22 | 0.8148 | 1 | True | data_query_graph | 0 |
| v3_019 | 20 | 2 | 4577 | 622 | 512 | 5199 | 0 | 14423.26 | 31 | 25 | 0.8065 | 1 | True | data_query_graph | 0 |
| v3_020 | 16 | 2 | 5717 | 1082 | 256 | 6799 | 0 | 15344.79 | 38 | 31 | 0.8158 | 1 | True | data_query_graph | 0 |
| v3_026 | 5 | 2 | 4955 | 636 | 896 | 5591 | 0 | 11728.72 | 31 | 25 | 0.8065 | 1 | True | data_query_graph | 0 |
| v3_028 | 180 | 2 | 5380 | 2028 | 1020 | 7408 | 0 | 23613.71 | 36 | 29 | 0.8056 | 1 | True | data_query_graph | 0 |
| v3_029 | 15 | 5 | 10341 | 4371 | 2048 | 14712 | 0 | 51620.88 | 32 | 26 | 0.8125 | 1 | True | data_query_graph | 0 |
| v3_030 | 100 | 2 | 5979 | 814 | 1022 | 6793 | 0 | 11783.88 | 41 | 33 | 0.8049 | 1 | True | data_query_graph | 0 |
| **合计/均值** | - | **23** | **53646** | **11493** | **7034** | **65139** | **0** | 平均 **16725.15** / P95 **39017.65** | - | - | - | 全 100% | 全通过 | data_query_graph | 全 0 |

- 实际执行节点（所有用例一致）：`extract_keywords → (column_recall/value_recall/metric_recall/example_recall 并行) → merge_retrieved_info → build_schema_context → add_context → generate_sql → validate_sql → execute_sql`；`v3_029` 为 2 轮、每轮均执行同查询链，LLM 调用合计 5 次。
- 所有用例实际 Graph 均为 `app.agent.data_agent.query_graph:data_query_graph`，未出现 `resolve_table_relations`、`filter_table_info` 或任何展示节点（chart_decision/chart_generate/insight_generation/followup_suggestions/present_result/result_analysis/join_final_outputs）。
- Token/延迟为 Lean Graph 定向评测真实观测值；项目没有同范围完整 Graph 公平性能基线，不能将差异全部归因于指标语义层。

## 5. 逐用例详情

### v3_005（已完全修复）

- 问题：2025年已完成订单的优惠金额合计是多少？
- 改写后问题：2025年已完成订单的优惠金额合计是多少？
- 原始缺陷：V3 基线优惠金额字段丢失/返回 NULL 占位；上一轮 Schema Linking 已修复
- 召回指标/候选口径：召回指标：order_count(score=0.5534), sales_amount(score=0.5522)；无匹配已发布指标口径
- 最终选定口径及原因：未选定（no_metric）
- 指标解析状态：`metric_resolution_status=no_metric`；口径选择正确：是
- SQL 语义校验：not_applicable（未触发已解析指标，不适用）
- SQL 纠错：0 次；记录：无
- Schema：mode=`unchanged_small_schema`，24→24 字段，压缩比 1.0，必需字段保留率 1.0，JOIN完整=True
- 最终 SQL：
```sql
SELECT COALESCE(SUM(discount_amount), 0) AS total_discount_amount
FROM fact_order
WHERE order_status = '已完成'
  AND pay_time >= '2025-01-01 00:00:00'
  AND pay_time < '2026-01-01 00:00:00'
```
- 实际结果行数：1；前 3 行：`[{"total_discount_amount": 75485741.27}]`
- 独立参考行数：1；前 3 行：`[{"total_discount_amount": 75485741.27}]`
- 对账结果：一致：实际 75485741.27 vs 参考 75485741.27 (abs_diff=0.0)
- 修复与验收：本轮回归通过：discount_amount 经 SUM 聚合，过滤与时间正确；无指标口径触发（no_metric）。
- 新增/回归：无新增/回归；结果与 directed_schema_v2 完全一致。

### v3_007（已完全修复）

- 问题：2025年已完成订单的商品总件数是多少？
- 改写后问题：2025年已完成订单的商品总件数是多少？
- 原始缺陷：V3 基线商品件数误用明细行数；上一轮 Schema Linking 已修复
- 召回指标/候选口径：召回指标：order_count(score=0.5585), sales_amount(score=0.5319)；无匹配已发布指标口径
- 最终选定口径及原因：未选定（no_metric）
- 指标解析状态：`metric_resolution_status=no_metric`；口径选择正确：是
- SQL 语义校验：not_applicable（未触发已解析指标，不适用）
- SQL 纠错：0 次；记录：无
- Schema：mode=`dynamic_trim`，25→20 字段，压缩比 0.8，必需字段保留率 1.0，JOIN完整=True
- 最终 SQL：
```sql
SELECT SUM(total_item_quantity) AS total_item_quantity
FROM fact_order
WHERE order_status = '已完成'
  AND pay_time >= '2025-01-01 00:00:00'
  AND pay_time < '2026-01-01 00:00:00'
```
- 实际结果行数：1；前 3 行：`[{"total_item_quantity": 436614.0}]`
- 独立参考行数：1；前 3 行：`[{"total_item_quantity": 436614.0}]`
- 对账结果：一致：实际 436614.0 vs 参考 436614.0 (abs_diff=0.0)
- 修复与验收：本轮回归通过：订单粒度 SUM(total_item_quantity)，未误用明细行数；无指标口径触发（no_metric）。
- 新增/回归：无新增/回归；结果与 directed_schema_v2 完全一致。

### v3_011（已完全修复）

- 问题：2026年各促销类型的已完成订单销售额分别是多少？请按销售额从高到低排序。
- 改写后问题：2026年各促销类型的已完成订单销售额分别是多少？请按销售额从高到低排序。
- 原始缺陷：V3 基线促销类型误用促销名称；上一轮 Schema Linking 已修复
- 召回指标/候选口径：sales_amount: order_level[fact_order.fact_order.pay_amount;选中]；product_level[fact_order_detail.fact_order_detail.total_sales_amount;排除:explicit_order_level_intent]
- 最终选定口径及原因：sales_amount→order_level (SUM(fact_order.pay_amount), 粒度=order, 维度=['dim_promotion.promo_type']; 规则=single_compatible_implementation; 原因=用户显式订单粒度意图；分析维度=dim_promotion.promo_type)
- 指标解析状态：`metric_resolution_status=resolved`；口径选择正确：是
- SQL 语义校验：status=passed；verified=[{"metric_key": "sales_amount", "implementation_key": "order_level", "expected_measure": "fact_order.pay_amount", "matched_measures": ["fact_order.pay_amount"]}]
- SQL 纠错：0 次；记录：无
- Schema：mode=`dynamic_trim`，34→28 字段，压缩比 0.8235，必需字段保留率 1.0，JOIN完整=True
- 最终 SQL：
```sql
SELECT
  dim_promotion.promo_type AS promo_type,
  SUM(fact_order.pay_amount) AS sales_amount
FROM fact_order
LEFT JOIN dim_promotion
  ON fact_order.promo_id = dim_promotion.promo_id
WHERE fact_order.order_status = '已完成'
  AND fact_order.pay_time >= '2026-01-01 00:00:00'
  AND fact_order.pay_time < '2027-01-01 00:00:00'
GROUP BY dim_promotion.promo_type
ORDER BY sales_amount DESC
```
- 实际结果行数：4；前 3 行：`[{"promo_type": "满减券", "sales_amount": 130072635.64}, {"promo_type": "直降打折", "sales_amount": 123667563.73}, {"promo_type": "无优惠", "sales_amount": 49808671.94}]`
- 独立参考行数：4；前 3 行：`[{"promo_type": "满减券", "sales_amount": 130072635.64}, {"promo_type": "直降打折", "sales_amount": 123667563.73}, {"promo_type": "无优惠", "sales_amount": 49808671.94}]`
- 对账结果：match=True；行数 4/4；键一致=True；measure_diff_count=0；max_abs_diff=0.0
- 修复与验收：本轮回归通过：sales_amount 选定 order_level，按 promo_type 分组，结果与参考一致。
- 新增/回归：无新增/回归；结果与 directed_schema_v2 完全一致。

### v3_012（已完全修复）

- 问题：2025年各一级类目商品的销售额分别是多少？请按销售额从高到低排序。
- 改写后问题：2025年各一级类目商品的销售额分别是多少？请按销售额从高到低排序。
- 原始缺陷：一级类目字段缺失 + JOIN 明细后 SUM(pay_amount) 重复累计/未按商品明细口径（上一轮部分修复）
- 召回指标/候选口径：sales_amount: order_level[fact_order.fact_order.pay_amount;排除:unsupported_dimension:dim_product.category_level1;explicit_product_level_intent]；product_level[fact_order_detail.fact_order_detail.total_sales_amount;选中]
- 最终选定口径及原因：sales_amount→product_level (SUM(fact_order_detail.total_sales_amount), 粒度=order_detail, 维度=['dim_product.category_level1']; 规则=single_compatible_implementation; 原因=用户显式商品/类目粒度意图；分析维度=dim_product.category_level1)
- 指标解析状态：`metric_resolution_status=resolved`；口径选择正确：是
- SQL 语义校验：status=passed；verified=[{"metric_key": "sales_amount", "implementation_key": "product_level", "expected_measure": "fact_order_detail.total_sales_amount", "matched_measures": ["fact_order_detail.total_sales_amount"]}]
- SQL 纠错：0 次；记录：无
- Schema：mode=`dynamic_trim`，27→22 字段，压缩比 0.8148，必需字段保留率 1.0，JOIN完整=True
- 最终 SQL：
```sql
SELECT
  dim_product.category_level1 AS 一级类目,
  SUM(fact_order_detail.total_sales_amount) AS 销售额
FROM fact_order_detail
INNER JOIN fact_order
  ON fact_order_detail.order_sn = fact_order.order_sn
INNER JOIN dim_product
  ON fact_order_detail.product_id = dim_product.product_id
WHERE fact_order.order_status = '已完成'
  AND fact_order.pay_time >= '2025-01-01 00:00:00'
  AND fact_order.pay_time < '2026-01-01 00:00:00'
GROUP BY dim_product.category_level1
ORDER BY 销售额 DESC, dim_product.category_level1 ASC
```
- 实际结果行数：5；前 3 行：`[{"一级类目": "手机数码", "销售额": 164378803.36}, {"一级类目": "家用电器", "销售额": 119663165.0}, {"一级类目": "运动户外", "销售额": 36505173.74}]`
- 独立参考行数：5；前 3 行：`[{"category_level1": "手机数码", "sales_amount": 164378803.36}, {"category_level1": "家用电器", "sales_amount": 119663165.0}, {"category_level1": "运动户外", "sales_amount": 36505173.74}]`
- 对账结果：match=True；行数 5/5；键一致=True；measure_diff_count=0；max_abs_diff=0.0
- 归一化说明：实际列 一级类目/销售额 ↔ 参考列 category_level1/sales_amount；仅列别名映射。
- 修复与验收：Metric Resolver 选定 sales_amount.product_level，补齐 fact_order_detail.total_sales_amount 与必要表；SQL 按明细口径聚合，5 个类目金额与参考一致。
- 新增/回归：原口径/重复累计缺陷已修复；无新增/回归。

### v3_019（已完全修复）

- 问题：2025年各大区不同会员等级的销售额分别是多少？请按大区和会员等级升序排列。
- 改写后问题：2025年各大区不同会员等级的销售额分别是多少？请按大区和会员等级升序排列。
- 原始缺陷：V3 基线会员等级维度遗漏；上一轮 Schema Linking 已修复
- 召回指标/候选口径：sales_amount: order_level[fact_order.fact_order.pay_amount;选中]；product_level[fact_order_detail.fact_order_detail.total_sales_amount;排除:不兼容]
- 最终选定口径及原因：sales_amount→order_level (SUM(fact_order.pay_amount), 粒度=order, 维度=['dim_store.region', 'dim_user.user_level']; 规则=default_implementation; 原因=多个口径兼容，按已发布默认口径 order_level 选择)
- 指标解析状态：`metric_resolution_status=resolved`；口径选择正确：是
- SQL 语义校验：status=passed；verified=[{"metric_key": "sales_amount", "implementation_key": "order_level", "expected_measure": "fact_order.pay_amount", "matched_measures": ["fact_order.pay_amount"]}]
- SQL 纠错：0 次；记录：无
- Schema：mode=`dynamic_trim`，31→25 字段，压缩比 0.8065，必需字段保留率 1.0，JOIN完整=True
- 最终 SQL：
```sql
SELECT
  dim_store.region AS 大区,
  dim_user.user_level AS 会员等级,
  SUM(fact_order.pay_amount) AS 销售额
FROM fact_order
LEFT JOIN dim_store
  ON fact_order.store_id = dim_store.store_id
LEFT JOIN dim_user
  ON fact_order.user_id = dim_user.user_id
WHERE fact_order.order_status = '已完成'
  AND fact_order.pay_time >= '2025-01-01 00:00:00'
  AND fact_order.pay_time < '2026-01-01 00:00:00'
GROUP BY
  dim_store.region,
  dim_user.user_level
ORDER BY
  dim_store.region ASC,
  dim_user.user_level ASC
```
- 实际结果行数：20；前 3 行：`[{"大区": "华东", "会员等级": "普通会员", "销售额": 40973178.02}, {"大区": "华东", "会员等级": "白金会员", "销售额": 9907178.82}, {"大区": "华东", "会员等级": "钻石会员", "销售额": 2200066.46}]`
- 独立参考行数：20；前 3 行：`[{"大区": "华东", "会员等级": "普通会员", "销售额": 40973178.02}, {"大区": "华东", "会员等级": "白金会员", "销售额": 9907178.82}, {"大区": "华东", "会员等级": "钻石会员", "销售额": 2200066.46}]`
- 对账结果：match=True；行数 20/20；键一致=True；measure_diff_count=0；max_abs_diff=0.0
- 修复与验收：本轮回归通过：sales_amount 兼容口径按默认 order_level 选择，region×user_level 20 行与参考一致。
- 新增/回归：无新增/回归；结果与 directed_schema_v2 完全一致。

### v3_020（已完全修复）

- 问题：2026年各渠道类型、各促销类型的销售额和订单数量分别是多少？请按渠道类型、促销类型升序排列。
- 改写后问题：2026年各渠道类型、各促销类型的销售额和订单数量分别是多少？请按渠道类型、促销类型升序排列。
- 原始缺陷：V3 基线促销类型/促销名称混淆；上一轮 Schema Linking 已修复
- 召回指标/候选口径：sales_amount: order_level[fact_order.fact_order.pay_amount;选中]；product_level[fact_order_detail.fact_order_detail.total_sales_amount;排除:不兼容]；order_count: legacy_default[fact_order.fact_order.order_sn;选中]
- 最终选定口径及原因：sales_amount→order_level (SUM(fact_order.pay_amount), 粒度=order, 维度=['dim_promotion.promo_type', 'dim_store.channel_type']; 规则=default_implementation; 原因=多个口径兼容，按已发布默认口径 order_level 选择)；order_count→legacy_default (COUNT_DISTINCT(fact_order.order_sn), 粒度=legacy, 维度=['dim_store.channel_type']; 规则=legacy_single_implementation; 原因=旧指标无 implementations，按原有单口径执行)
- 指标解析状态：`metric_resolution_status=resolved`；口径选择正确：是
- SQL 语义校验：status=passed；verified=[{"metric_key": "sales_amount", "implementation_key": "order_level", "expected_measure": "fact_order.pay_amount", "matched_measures": ["fact_order.pay_amount"]}, {"metric_key": "order_count", "implementation_key": "legacy_default", "expected_measure": "fact_order.order_sn", "matched_measures": ["fact_order.order_sn"]}]
- SQL 纠错：0 次；记录：无
- Schema：mode=`dynamic_trim`，38→31 字段，压缩比 0.8158，必需字段保留率 1.0，JOIN完整=True
- 最终 SQL：
```sql
SELECT
  dim_store.channel_type AS 渠道类型,
  dim_promotion.promo_type AS 促销类型,
  SUM(fact_order.pay_amount) AS 销售额,
  COUNT(DISTINCT fact_order.order_sn) AS 订单数量
FROM fact_order
LEFT JOIN dim_store
  ON fact_order.store_id = dim_store.store_id
LEFT JOIN dim_promotion
  ON fact_order.promo_id = dim_promotion.promo_id
WHERE fact_order.order_status = '已完成'
  AND fact_order.pay_time >= '2026-01-01 00:00:00'
  AND fact_order.pay_time < '2027-01-01 00:00:00'
GROUP BY dim_store.channel_type, dim_promotion.promo_type
ORDER BY dim_store.channel_type ASC, dim_promotion.promo_type ASC
```
- 实际结果行数：16；前 3 行：`[{"渠道类型": "线上商城", "促销类型": "无优惠", "销售额": 14647510.86, "订单数量": 7093}, {"渠道类型": "线上商城", "促销类型": "满减券", "销售额": 38224167.67, "订单数量": 21288}, {"渠道类型": "线上商城", "促销类型": "直降打折", "销售额": 35758719.99, "订单数量": 21089}]`
- 独立参考行数：16；前 3 行：`[{"渠道类型": "线上商城", "促销类型": "无优惠", "销售额": 14647510.86, "订单数量": 7093.0}, {"渠道类型": "线上商城", "促销类型": "满减券", "销售额": 38224167.67, "订单数量": 21288.0}, {"渠道类型": "线上商城", "促销类型": "直降打折", "销售额": 35758719.99, "订单数量": 21089.0}]`
- 对账结果：match=True；行数 16/16；键一致=True；measure_diff_count=0；max_abs_diff=0.0
- 修复与验收：本轮回归通过：sales_amount=order_level，order_count 走 legacy 单口径，渠道×促销 16 行销售额/订单数均一致。
- 新增/回归：无新增/回归；结果与 directed_schema_v2 完全一致。

### v3_026（已完全修复）

- 问题：2025年华北地区各一级商品类目的销售额是多少？请按销售额从高到低排序。
- 改写后问题：2025年华北地区各一级商品类目的销售额是多少？请按销售额从高到低排序。
- 原始缺陷：类目分析返回错误提示文本 + 订单金额按明细占比分摊（上一轮部分修复）
- 召回指标/候选口径：sales_amount: order_level[fact_order.fact_order.pay_amount;排除:unsupported_dimension:dim_product.category_level1;explicit_product_level_intent]；product_level[fact_order_detail.fact_order_detail.total_sales_amount;选中]
- 最终选定口径及原因：sales_amount→product_level (SUM(fact_order_detail.total_sales_amount), 粒度=order_detail, 维度=['dim_product.category_level1']; 规则=single_compatible_implementation; 原因=用户显式商品/类目粒度意图；分析维度=dim_product.category_level1)
- 指标解析状态：`metric_resolution_status=resolved`；口径选择正确：是
- SQL 语义校验：status=passed；verified=[{"metric_key": "sales_amount", "implementation_key": "product_level", "expected_measure": "fact_order_detail.total_sales_amount", "matched_measures": ["fact_order_detail.total_sales_amount"]}]
- SQL 纠错：0 次；记录：无
- Schema：mode=`dynamic_trim`，31→25 字段，压缩比 0.8065，必需字段保留率 1.0，JOIN完整=True
- 最终 SQL：
```sql
SELECT
    dp.category_level1 AS 一级类目,
    SUM(fod.total_sales_amount) AS 销售额
FROM fact_order_detail fod
JOIN fact_order fo
    ON fod.order_sn = fo.order_sn
JOIN dim_product dp
    ON fod.product_id = dp.product_id
JOIN dim_store ds
    ON fo.store_id = ds.store_id
WHERE fo.order_status = '已完成'
  AND fo.pay_time >= '2025-01-01 00:00:00'
  AND fo.pay_time < '2026-01-01 00:00:00'
  AND ds.region = '华北'
GROUP BY dp.category_level1
ORDER BY 销售额 DESC, dp.category_level1 ASC
```
- 实际结果行数：5；前 3 行：`[{"一级类目": "手机数码", "销售额": 34013816.06}, {"一级类目": "家用电器", "销售额": 25117488.49}, {"一级类目": "运动户外", "销售额": 7563375.44}]`
- 独立参考行数：5；前 3 行：`[{"一级商品类目": "手机数码", "销售额": 34013816.06}, {"一级商品类目": "家用电器", "销售额": 25117488.49}, {"一级商品类目": "运动户外", "销售额": 7563375.44}]`
- 对账结果：match=True；行数 5/5；键一致=True；measure_diff_count=0；max_abs_diff=0.0
- 归一化说明：实际列 一级类目 ↔ 参考列 一级商品类目；仅列别名映射。
- 修复与验收：Metric Resolver 选定 product_level；SQL 直接 SUM(fact_order_detail.total_sales_amount)，华北 5 个类目与参考一致，不再是分摊写法。
- 新增/回归：原业务口径/分摊缺陷已修复；无新增/回归。

### v3_028（业务待复核）

- 问题：计算2026年各大区每个自然月商品销售额排名前三的一级类目，以及这些类目占该大区当月全部商品销售额的比例。
- 改写后问题：计算2026年各大区每个自然月商品销售额排名前三的一级类目，以及这些类目占该大区当月全部商品销售额的比例。
- 原始缺陷：返回无效空结果 + 订单金额按明细占比分摊 + Top3 并列排名规则未发布（上一轮业务待复核）
- 召回指标/候选口径：sales_amount: order_level[fact_order.fact_order.pay_amount;排除:unsupported_dimension:dim_product.category_level1;explicit_product_level_intent]；product_level[fact_order_detail.fact_order_detail.total_sales_amount;选中]
- 最终选定口径及原因：sales_amount→product_level (SUM(fact_order_detail.total_sales_amount), 粒度=order_detail, 维度=['dim_product.category_level1', 'dim_store.region']; 规则=single_compatible_implementation; 原因=用户显式商品/类目粒度意图；分析维度=dim_product.category_level1,dim_store.region)
- 指标解析状态：`metric_resolution_status=resolved`；口径选择正确：是
- SQL 语义校验：status=passed；boundary_notes=['cte_or_subquery_parsed_by_ast']；verified=[{"metric_key": "sales_amount", "implementation_key": "product_level", "expected_measure": "fact_order_detail.total_sales_amount", "matched_measures": ["fact_order_detail.total_sales_amount"]}]
- SQL 纠错：0 次；记录：无
- Schema：mode=`dynamic_trim`，36→29 字段，压缩比 0.8056，必需字段保留率 1.0，JOIN完整=True
- 最终 SQL：
```sql
WITH category_month_sales AS (
    SELECT
        ds.region AS region,
        DATE_FORMAT(fo.pay_time, '%Y-%m') AS sales_month,
        dp.category_level1 AS category_level1,
        SUM(fod.total_sales_amount) AS category_sales
    FROM fact_order_detail fod
    INNER JOIN fact_order fo
        ON fod.order_sn = fo.order_sn
    INNER JOIN dim_product dp
        ON fod.product_id = dp.product_id
    INNER JOIN dim_store ds
        ON fo.store_id = ds.store_id
    WHERE fo.order_status = '已完成'
      AND fo.pay_time >= '2026-01-01 00:00:00'
      AND fo.pay_time < '2027-01-01 00:00:00'
    GROUP BY
        ds.region,
        DATE_FORMAT(fo.pay_time, '%Y-%m'),
        dp.category_level1
),
ranked_category AS (
    SELECT
        region,
        sales_month,
        category_level1,
        category_sales,
        ROW_NUMBER() OVER (
            PARTITION BY region, sales_month
            ORDER BY category_sales DESC, category_level1 ASC
        ) AS rn,
        SUM(category_sales) OVER (
            PARTITION BY region, sales_month
        ) AS region_month_total_sales
    FROM category_month_sales
)
SELECT
    region AS 大区,
    sales_month AS 自然月,
    category_level1 AS 一级类目,
    category_sales AS 销售额,
    rn AS 排名,
    ROUND(category_sales / NULLIF(region_month_total_sales, 0), 4) AS 销售额占比
FROM ranked_category
WHERE rn <= 3
ORDER BY region, sales_month, rn
```
- 实际结果行数：180；前 3 行：`[{"大区": "华东", "自然月": "2026-01", "一级类目": "手机数码", "销售额": 1940602.71, "排名": 1, "销售额占比": 0.48}, {"大区": "华东", "自然月": "2026-01", "一级类目": "家用电器", "销售额": 1291491.69, "排名": 2, "销售额占比": 0.3194}, {"大区": "华东", "自然月": "2026-01", "一级类目": "运动户外", "销售额": 410128.18, "排名": 3, "销售额占比": 0.1014}]`
- 独立参考行数：180；前 3 行：`[{"大区": "华东", "自然月": "2026-01", "一级类目": "手机数码", "销售额": 1940602.71, "销售额占比百分比": 48.0, "排名": 1.0}, {"大区": "华东", "自然月": "2026-01", "一级类目": "家用电器", "销售额": 1291491.69, "销售额占比百分比": 31.94, "排名": 2.0}, {"大区": "华东", "自然月": "2026-01", "一级类目": "运动户外", "销售额": 410128.18, "销售额占比百分比": 10.14, "排名": 3.0}]`
- 对账结果：match=True；行数 180/180；键一致=True；measure_diff_count=0；max_abs_diff=0.0
- 归一化说明：实际 销售额占比 返回小数比例（如 0.48），参考为百分比（48.0），按 ×100 统一后对账；实际列名与参考列名不同。
- 业务/对账备注：TOP3 并列排名：数据检查显示 2026 年大区×月 Top3 边界无并列（0 组），ROW_NUMBER 与 DENSE_RANK 当前结果一致；但并列排名规则仍未发布业务确认；比例单位（小数比例 vs 百分比）为展示口径复核项。
- 修复与验收：技术缺陷已修复：product_level 直接 SUM(total_sales_amount)，180 行金额/占比/排名经单位归一化后与参考一致，SQL 语义校验 passed。
- 新增/回归：业务待复核：1) 销售额占比返回小数比例（0.48）而非参考百分比（48.0），列名/展示口径与上一轮不同；2) Top3 并列使用 ROW_NUMBER 仍未发布业务确认（本次数据 Top3 边界并列 0 组，结果不受影响）。无技术回归。

### v3_029（业务待复核）

- 问题：那这些类目相比2025年同期增长了多少？
- 改写后问题：2026年各大区销售额排名前三的商品类目，相比2025年同期增长了多少？
- 原始缺陷：多轮类目继承与金额粒度错误 + 时间窗口/Top3 规则待业务确认（上一轮业务待复核）
- 召回指标/候选口径：sales_amount: order_level[fact_order.fact_order.pay_amount;排除:unsupported_dimension:dim_product.category_level1;explicit_product_level_intent]；product_level[fact_order_detail.fact_order_detail.total_sales_amount;选中]
- 最终选定口径及原因：sales_amount→product_level (SUM(fact_order_detail.total_sales_amount), 粒度=order_detail, 维度=['dim_product.category_level1', 'dim_store.region']; 规则=single_compatible_implementation; 原因=用户显式商品/类目粒度意图；分析维度=dim_product.category_level1,dim_store.region)
- 指标解析状态：`metric_resolution_status=resolved`；口径选择正确：是
- SQL 语义校验：status=passed；boundary_notes=['cte_or_subquery_parsed_by_ast']；verified=[{"metric_key": "sales_amount", "implementation_key": "product_level", "expected_measure": "fact_order_detail.total_sales_amount", "matched_measures": ["fact_order_detail.total_sales_amount"]}]
- SQL 纠错：0 次；记录：无
- Schema：mode=`dynamic_trim`，32→26 字段，压缩比 0.8125，必需字段保留率 1.0，JOIN完整=True
- 最终 SQL：
```sql
WITH annual_sales AS (
    SELECT
        ds.region,
        dp.category_level1,
        YEAR(fo.pay_time) AS sales_year,
        SUM(fod.total_sales_amount) AS sales_amount
    FROM fact_order_detail fod
    INNER JOIN fact_order fo
        ON fod.order_sn = fo.order_sn
    INNER JOIN dim_product dp
        ON fod.product_id = dp.product_id
    INNER JOIN dim_store ds
        ON fo.store_id = ds.store_id
    WHERE fo.order_status = '已完成'
      AND fo.pay_time >= '2025-01-01 00:00:00'
      AND fo.pay_time < '2027-01-01 00:00:00'
    GROUP BY
        ds.region,
        dp.category_level1,
        YEAR(fo.pay_time)
),
ranked_2026 AS (
    SELECT
        region,
        category_level1,
        sales_amount AS sales_2026,
        ROW_NUMBER() OVER (
            PARTITION BY region
            ORDER BY sales_amount DESC, category_level1 ASC
        ) AS rn
    FROM annual_sales
    WHERE sales_year = 2026
),
sales_compare AS (
    SELECT
        r.region,
        r.category_level1,
        r.sales_2026,
        COALESCE(s25.sales_amount, 0) AS sales_2025
    FROM ranked_2026 r
    LEFT JOIN annual_sales s25
        ON r.region = s25.region
       AND r.category_level1 = s25.category_level1
       AND s25.sales_year = 2025
    WHERE r.rn <= 3
)
SELECT
    region AS `大区`,
    category_level1 AS `商品类目`,
    sales_2026 AS `2026年销售额`,
    sales_2025 AS `2025年同期销售额`,
    sales_2026 - sales_2025 AS `同比增长额`,
    (sales_2026 - sales_2025) / NULLIF(sales_2025, 0) AS `同比增长率`
FROM sales_compare
ORDER BY
    region ASC,
    sales_2026 DESC,
    category_level1 ASC
```
- 多轮记录：共 2 轮；首轮执行状态 EXECUTED，首轮行数 15；追问改写：2026年各大区销售额排名前三的商品类目，相比2025年同期增长了多少？
  - 第 1 轮：执行=EXECUTED，语义=passed，口径=[('sales_amount', 'product_level')]，改写=2026年各大区销售额排名前三的商品类目分别是什么？
  - 第 2 轮：执行=EXECUTED，语义=passed，口径=[('sales_amount', 'product_level')]，改写=2026年各大区销售额排名前三的商品类目，相比2025年同期增长了多少？
- 首轮 SQL：
```sql
WITH category_sales AS (
  SELECT
    ds.region AS region,
    dp.category_level1 AS category_level1,
    SUM(fod.total_sales_amount) AS sales_amount
  FROM fact_order_detail fod
  INNER JOIN fact_order fo
    ON fod.order_sn = fo.order_sn
  LEFT JOIN dim_product dp
    ON fod.product_id = dp.product_id
  LEFT JOIN dim_store ds
    ON fo.store_id = ds.store_id
  WHERE fo.order_status = '已完成'
    AND fo.pay_time >= '2026-01-01'
    AND fo.pay_time < '2027-01-01'
  GROUP BY
    ds.region,
    dp.category_level1
),
ranked_sales AS (
  SELECT
    region,
    category_level1,
    sales_amount,
    ROW_NUMBER() OVER (
      PARTITION BY region
      ORDER BY sales_amount DESC, category_level1 ASC
    ) AS rn
  FROM category_sales
)
SELECT
  region AS 大区,
  category_level1 AS 商品类目,
  sales_amount AS 销售额,
  rn AS 排名
FROM ranked_sales
WHERE rn <= 3
ORDER BY region ASC, rn ASC
```
- 实际结果行数：15；前 3 行：`[{"大区": "华东", "商品类目": "手机数码", "2026年销售额": 30746874.04, "2025年同期销售额": 34295264.71, "同比增长额": -3548390.67, "同比增长率": -0.103466}, {"大区": "华东", "商品类目": "家用电器", "2026年销售额": 22013827.1, "2025年同期销售额": 24615256.97, "同比增长额": -2601429.87, "同比增长率": -0.105684}, {"大区": "华东", "商品类目": "运动户外", "2026年销售额": 6678636.66, "2025年同期销售额": 7469480.13, "同比增长额": -790843.47, "同比增长率": -0.105877}]`
- 独立参考行数：15；前 3 行：`[{"大区": "华东", "商品类目": "手机数码", "增长额": -3548390.67, "增长率(%)": -10.64}, {"大区": "华东", "商品类目": "家用电器", "增长额": -2601429.87, "增长率(%)": -10.81}, {"大区": "华东", "商品类目": "运动户外", "增长额": -790843.47, "增长率(%)": -10.83}]`
- 对账结果：完整自然年参考 match=True；系统日期 YTD 参考 match=False。full_year: keys_equal=True, diff_count=0, max_abs_diff=0.0045；ytd: keys_equal=True, diff_count=17, max_abs_diff=137096.91
- 归一化说明：实际列 同比增长额/同比增长率(小数) ↔ 参考列 增长额/增长率(%)(百分比)，按 ×100 统一；实际额外输出两期销售额；仅口径/单位归一化。
- 业务/对账备注：实际 SQL 使用完整自然年 2026 与 2025 全年窗口，与 full_year 参考一致；与系统日期 2026-12-24 的 YTD 参考在增长额/增长率上不同。两轮均继承商品明细口径与 Top3 集合；业务期间口径（全年 vs YTD）与并列排名规则待业务确认。
- 修复与验收：两轮均解析为 product_level 并直接 SUM(total_sales_amount)，轮次改写保留 Top3 集合与大区-类目绑定；15 行增长额/增长率与完整自然年参考一致。
- 新增/回归：业务待复核：本轮最终 SQL 采用完整自然年 2026/2025（匹配 full_year 参考），上一轮采用系统日期 2026-12-24 的 YTD 窗口；与 YTD 参考增长率/增长额不同。时间窗口规则需业务确认；无技术回归。

### v3_030（已完全修复）

- 问题：2026年各大区钻石会员参与不同促销类型购买各一级商品的销售额分别是多少？请按大区、促销类型、销售额从高到低排列。
- 改写后问题：2026年各大区钻石会员参与不同促销类型购买各一级商品的销售额分别是多少？请按大区、促销类型、销售额从高到低排列。
- 原始缺陷：六表维度/指标粒度错误 + 订单金额按明细占比分摊（上一轮部分修复）
- 召回指标/候选口径：sales_amount: order_level[fact_order.fact_order.pay_amount;排除:unsupported_dimension:dim_product.category_level1;explicit_product_level_intent]；product_level[fact_order_detail.fact_order_detail.total_sales_amount;选中]
- 最终选定口径及原因：sales_amount→product_level (SUM(fact_order_detail.total_sales_amount), 粒度=order_detail, 维度=['dim_product.category_level1', 'dim_promotion.promo_type', 'dim_store.region']; 规则=single_compatible_implementation; 原因=用户显式商品/类目粒度意图；分析维度=dim_product.category_level1,dim_promotion.promo_type,dim_store.region)
- 指标解析状态：`metric_resolution_status=resolved`；口径选择正确：是
- SQL 语义校验：status=passed；verified=[{"metric_key": "sales_amount", "implementation_key": "product_level", "expected_measure": "fact_order_detail.total_sales_amount", "matched_measures": ["fact_order_detail.total_sales_amount"]}]
- SQL 纠错：0 次；记录：无
- Schema：mode=`dynamic_trim`，41→33 字段，压缩比 0.8049，必需字段保留率 1.0，JOIN完整=True
- 最终 SQL：
```sql
SELECT
    s.region AS 大区,
    p.promo_type AS 促销类型,
    pr.category_level1 AS 一级类目,
    SUM(d.total_sales_amount) AS 销售额
FROM fact_order_detail d
JOIN fact_order o ON d.order_sn = o.order_sn
JOIN dim_product pr ON d.product_id = pr.product_id
JOIN dim_promotion p ON o.promo_id = p.promo_id
JOIN dim_store s ON o.store_id = s.store_id
JOIN dim_user u ON o.user_id = u.user_id
WHERE o.order_status = '已完成'
  AND u.user_level = '钻石会员'
  AND o.pay_time >= '2026-01-01 00:00:00'
  AND o.pay_time < '2027-01-01 00:00:00'
GROUP BY s.region, p.promo_type, pr.category_level1
ORDER BY s.region ASC, p.promo_type ASC, 销售额 DESC, pr.category_level1 ASC
```
- 实际结果行数：100；前 3 行：`[{"大区": "华东", "促销类型": "无优惠", "一级类目": "手机数码", "销售额": 168663.12}, {"大区": "华东", "促销类型": "无优惠", "一级类目": "家用电器", "销售额": 99073.83}, {"大区": "华东", "促销类型": "无优惠", "一级类目": "运动户外", "销售额": 34417.64}]`
- 独立参考行数：100；前 3 行：`[{"大区": "华东", "促销类型": "无优惠", "一级类目": "手机数码", "销售额": 168663.12}, {"大区": "华东", "促销类型": "无优惠", "一级类目": "家用电器", "销售额": 99073.83}, {"大区": "华东", "促销类型": "无优惠", "一级类目": "运动户外", "销售额": 34417.64}]`
- 对账结果：match=True；行数 100/100；键一致=True；measure_diff_count=0；max_abs_diff=0.0
- 修复与验收：product_level 直接 SUM(fact_order_detail.total_sales_amount)，六表 JOIN、钻石会员过滤与三维分组 100 行与参考一致。
- 新增/回归：原业务口径/分摊缺陷已修复；无新增/回归（当前数据分摊与明细金额结果相等，但 SQL 已改为规范公式）。

## 6. 与 Schema Linking V2 定向 Run（`directed_schema_v2_20261224_01`）对比

| 用例 | 上一轮状态（Schema Linking 复核） | 本轮缺陷状态 | 上一轮行数 | 本轮行数 | 上一轮纠错 | 本轮纠错 | 上一轮总Token | 本轮总Token | 上一轮延迟(ms) | 本轮延迟(ms) | 变化说明 |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| v3_005 | RESOLVED | 已完全修复 | 1 | 1 | 0 | 0 | 3784 | 4281 | 5690.89 | 9453.97 | 无新增/回归；结果与 directed_schema_v2 完全一致。 |
| v3_007 | RESOLVED | 已完全修复 | 1 | 1 | 0 | 0 | 3517 | 3792 | 5505.58 | 6826 | 无新增/回归；结果与 directed_schema_v2 完全一致。 |
| v3_011 | RESOLVED | 已完全修复 | 4 | 4 | 0 | 0 | 5242 | 5392 | 8463.47 | 10061.25 | 无新增/回归；结果与 directed_schema_v2 完全一致。 |
| v3_012 | PARTIALLY_RESOLVED | 已完全修复 | 5 | 5 | 0 | 0 | 4694 | 5172 | 8297.14 | 12395.04 | 原口径/重复累计缺陷已修复；无新增/回归。 |
| v3_019 | RESOLVED | 已完全修复 | 20 | 20 | 0 | 0 | 5331 | 5199 | 10185.23 | 14423.26 | 无新增/回归；结果与 directed_schema_v2 完全一致。 |
| v3_020 | RESOLVED | 已完全修复 | 16 | 16 | 0 | 0 | 5817 | 6799 | 11065.28 | 15344.79 | 无新增/回归；结果与 directed_schema_v2 完全一致。 |
| v3_026 | PARTIALLY_RESOLVED | 已完全修复 | 5 | 5 | 0 | 0 | 8427 | 5591 | 19111.06 | 11728.72 | 原业务口径/分摊缺陷已修复；无新增/回归。 |
| v3_028 | REVIEW_REQUIRED | 业务待复核 | 180 | 180 | 0 | 0 | 12170 | 7408 | 60870.62 | 23613.71 | 业务待复核：1) 销售额占比返回小数比例（0.48）而非参考百分比（48.0），列名/展示口径与上一轮不同；2) Top3 并列使用 ROW_NUMBER 仍未发布业务确认（本次数据 Top3 边界并列 0 组，结果不受影响）。无技术回归。 |
| v3_029 | REVIEW_REQUIRED | 业务待复核 | 15 | 15 | 0 | 0 | 22703 | 14712 | 107210.35 | 51620.88 | 业务待复核：本轮最终 SQL 采用完整自然年 2026/2025（匹配 full_year 参考），上一轮采用系统日期 2026-12-24 的 YTD 窗口；与 YTD 参考增长率/增长额不同。时间窗口规则需业务确认；无技术回归。 |
| v3_030 | PARTIALLY_RESOLVED | 已完全修复 | 100 | 100 | 0 | 0 | 10345 | 6793 | 24515.89 | 11783.88 | 原业务口径/分摊缺陷已修复；无新增/回归（当前数据分摊与明细金额结果相等，但 SQL 已改为规范公式）。 |

- 汇总真实观测：执行成功 10/10 → 10/10；纠错 0 → 0；LLM 调用 23 → 23；输入 Token 48223 → 53646；输出 Token 33807 → 11493；总 Token 82030 → 65139；平均延迟 26091.55 → 16725.15 ms；P95 延迟 86357.47 → 39017.65 ms。
- 注意：两轮均为真实 `deepseek/flash` Lean Graph 定向运行，但模型生成具有随机性，且本轮新增 resolved_metrics 提示与语义校验路径；上述 Token/延迟变化是实际观测差异，不能作为受控性能收益或因果结论。

## 7. 缺陷状态、新增/回归问题与边界

- **已完全修复（8）**：v3_005、v3_007、v3_011、v3_012、v3_019、v3_020、v3_026、v3_030。其中 v3_012/v3_026/v3_030 为上一轮部分修复项，本轮均完成口径修复；v3_005/v3_007/v3_011/v3_019/v3_020 回归通过。
- **部分修复（0）**：无。
- **未解决（0）**：无。
- **业务待复核（2）**：v3_028、v3_029。两者技术口径/金额缺陷已修复且结果对账一致，但业务规则仍需确认。
- **回归（0）**：无。5 个回归用例结果与上一轮完全一致；重点用例金额/行/分组键均与独立参考一致。

新增/待复核事项：
1. **v3_028 展示比例单位与 TOP3 并列规则（业务待复核，非金额错误）**：SQL 返回 `销售额占比` 为小数比例（约 0.48），参考为百分比列（48.0）；按 ×100 归一化后 180 行数值完全一致。当前数据 2026 年各大区×自然月 Top3 边界并列组数为 0，`ROW_NUMBER` 与 `DENSE_RANK` 结果一致，但并列规则仍未发布业务确认。
2. **v3_029 时间窗口在两次运行间不同（业务待复核）**：本轮使用 2026/2025 完整自然年（匹配 `v3_029__full_year` 参考），上一轮使用系统日期 2026-12-24 的 YTD 窗口（`<2026-12-25/<2025-12-25`）；本轮与 YTD 参考增长额/增长率不一致。多轮继承与 `product_level` 口径已修复；‘2026年’是否按 YTD 截断需业务规则确认。
3. **v3_030 分摊与规范公式在当前数据等价**：上一轮非规范分摊结果数值碰巧与明细口径一致；本轮 SQL 已直接使用 `SUM(fact_order_detail.total_sales_amount)`，不依赖分摊。

实现与验证边界：
- 语义校验第一版是确定性词法/结构化解析器而非完整 SQL 编译器；UNION/递归 CTE、复杂派生血缘或 `UNKNOWN` 基数会标记 `not_verified`，不会被当作语义正确。
- 本次 10 例未出现纠错触发；离线测试验证了 `METRIC_GRAIN_MISMATCH`、`NON_STANDARD_AMOUNT_ALLOCATION`、`METRIC_ORDER_DUPLICATION_RISK`、`METRIC_FILTER_MISSING`/`METRIC_TIME_COLUMN_MISMATCH`、`FORBIDDEN_DISTINCT_AMOUNT_DEDUP` 等进入现有有限纠错闭环；未通过真实模型故障注入验证。
- 未扩大范围：未新增 Graph Node/LLM/Embedding；未改 V1/V2/V3 金标数据或原 Baseline；未执行 git commit/push。

## 8. STAR 框架总结

- **S（Situation）**：V3 定向基线暴露 `sales_amount` 只有订单粒度单一口径，导致类目/商品查询出现 1:N JOIN 后重复累计（v3_012）或订单金额按明细占比非规范分摊（v3_026/028/030），且缺少 SQL 业务语义校验。
- **T（Task）**：在不新增 Graph Node/LLM/Embedding、不破坏旧指标与异动分析、不硬编码 Case 的前提下，扩展 Meta 多口径、实现确定性 Metric Resolver、合并 Schema 构建节点、补齐关系基数与 SQL 生成/纠错契约、新增 SQL 业务语义校验，并完成离线测试与 10 例真实定向评测。
- **A（Action）**：`metric_info` 多口径与非破坏迁移；`metric_resolver.py` 确定性解析与候选排除追踪；`merge_retrieved_info` 补齐未召回事实表/字段；`build_schema_context` 合并两节点（净减 1）；关系基数推断与 `UNKNOWN` 保底；`resolved_metrics` 统一注入生成/纠错；`sql_semantic_validator.py` 结构化校验并接入 `validate_sql`；28 个新测试 + 相关回归 85 tests OK；真实 `deepseek/flash` Lean Graph 并发 3 定向 10 例。
- **R（Result）**：10/10 技术执行、10/10 口径选择正确、语义校验 8 passed + 2 not_applicable、0 纠错、必需字段保留率 100%、JOIN 路径完整；重点用例 v3_012/v3_026/v3_030 从部分修复转为已完全修复，v3_028/v3_029 技术口径/对账已修复但保留业务待复核；5 个回归用例无回归；完整 Graph 展示节点 0 次。观测汇总总 Token 82,030 → 65,139、平均延迟 26,091.55 → 16,725.15 ms（非受控性能结论）。
- **剩余与边界**：v3_028 占比单位/并列排名规则、v3_029 全年 vs YTD 时间范围需业务确认；语义校验对复杂结构保守标注 `not_verified`；未跑全量 30 题，也未做真实模型多轮故障注入。
- **下一阶段建议**：建议先由业务确认 v3_028/v3_029 两条规则并固化为指标/业务元数据或校验规则，再扩大定向集或进入正式金标 SQL 建设；不建议在规则未确认前为单题硬编码。

## 9. 交付文件

- `directed_metric_semantic_report.md`：本定向评测报告（含 STAR、对账、缺陷状态）
- `directed_review.csv`：逐用例复核表（候选/选定口径、SQL、语义校验、结果、缺陷状态）
- `implementation_report.md`：指标语义层 V2.0 研发实现报告
- `star_report.md`：STAR 框架报告（与主报告第 8 节一致）
- `directed_actual_results.jsonl`：10 例原始运行结果（含每轮 SQL、解析契约、语义校验事件、trace）
- `baseline_actual_results.jsonl`：Runner 原生写入的原始结果
- `metric_semantic_summary.json / directed_metrics_summary.json`：客观统计与逐用例指标
- `metric_semantic_selection_and_validation.json`：口径选择与 SQL 语义校验明细
- `reference_queries.json / reference_results.json / reference_checks.json`：独立参考 SQL、参考执行结果与归一化对账明细
- `schema_snapshots.json`：逐用例/逐轮 Schema 压缩前后快照、字段证据与必需保留信息
- `offline_test_results.txt`：离线测试原始输出（85 tests OK）
- `run_meta.json / execution_graph_meta.json / post_run_pollution_check.json`：Run 元数据、实际 Graph 与运行前后污染检查
- `business_review_data_checks.json`：并列组数数据核查
- `metric_meta_migration_snapshot.json`：Meta 迁移前快照（审计用）
