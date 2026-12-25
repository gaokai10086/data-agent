# SQL Semantic Validation V2.0 定向真实评测报告（六例 Lean Graph）

- Run ID：`directed_sql_semantic_v2_20261224_01`
- 实际执行 Graph：`app.agent.data_agent.query_graph:data_query_graph`（Lean Graph）
- 运行器：`app/evaluation/gold_v3/directed_sql_semantic_runner_v3.py`
- 模型：`deepseek/flash`（DeepSeek-V4.1-Flash-1214）；并发 3；未运行 30 题，仅六例 v3_007/012/026/028/029/030（共 7 轮，v3_029 两轮）
- 日期：2026-12-24；运行元数据：`run_meta.json`；实际执行记录：`directed_actual_results.jsonl`
- 污染检查：`golden_sql_count=0`，`qdrant_sql_examples_points=0`，未向生产检索库注入参考答案；未修改原始金标资产。

## 1. 结论与阶段验收

- 六例全部执行：6/6 EXECUTED；无失败、无超时、无基础设施重试。
- 真实查询语义状态：passed 6 / failed 0 / not_verified 1 / ambiguous 0（按轮次）。
- 真实运行未出现错误拦截：0 例被语义校验判 failed，纠错触发 0 次（因此真实纠错成功数 0；纠错链路通过离线 Graph 集成测试验证）。
- 离线显式标注测试集（不依赖 SQL 执行成功）：语义错误检出率 **20/20 = 100%**；正确 SQL 误拦截率 **0/10 = 0%**；有效用例中 4 例按设计标 not_verified（多周期同比、秒级闭区间、引用实体多周期），其余 6 例 passed。
- 约束覆盖率：已解析轮次中查询语义约束类别 **19/19 验证通过**；按全部轮次必需约束类别计 **19/21**，差额来自 v3_029 第二轮 SQL 含 `UNION ALL`，当前结构化解析器不支持集合操作而保守标 not_verified。
- 阶段验收结论：**通过阶段验收（带 1 项已披露边界与 2 项业务复核项）**。5/6 用例查询语义与指标语义完整验证；v3_029 已实际完成多轮结果继承与正确执行，但 SQL 因 `UNION ALL` 无法被第一版解析器验证，报告明确不将其标为完整语义通过，后续需扩展集合操作 AST 解析（或用 OR/UNION 展开）后再实现完整验证。
- 能力边界披露：未支持/未完全验证的 SQL 结构包括 UNION/INTERSECT/EXCEPT、递归 CTE、部分复杂窗口/子查询/表达式血缘；复杂同比/环比/多周期时间第一版保守 not_verified；TopN 并列规则未发布，不擅自认定单一写法；JSON 元组/复杂布尔无法归一化时返回 not_verified/ambiguous，不伪报通过。

## 2. 逐用例结果与独立参考对账

| 用例 | 执行 | 行数 | Query 状态 | 指标状态 | 统一状态 | 约束验证 | 独立参考对账 | LLM/Token/耗时 | 备注 |
|---|---|---|---|---|---|---|---|---|---|
| v3_007 | EXECUTED | 1 | passed | not_applicable | passed | 2/2 | match=True actual=436614.0 reference=436614.0 abs_diff=0.0 | 2/4386/4008.0ms |  |
| v3_012 | EXECUTED | 5 | passed | passed | passed | 3/3 | match=True keys_equal=True rows=5/5 diffs=0 max_abs_diff=0.0 | 2/5742/6116.0ms |  |
| v3_026 | EXECUTED | 5 | passed | passed | passed | 4/4 | match=True keys_equal=True rows=5/5 diffs=0 max_abs_diff=0.0 | 2/6550/6882.0ms | 额外稳定次级排序允许 |
| v3_028 | EXECUTED | 180 | passed | passed | passed | 3/3 | 业务指标一致(180/180, diff=0；比例×100归一化) | 2/8702/15756.0ms | 占比为小数比例未×100、未单独输出排名列；并列规则未发布标边界 |
| v3_029 | EXECUTED | 15 | T1:passed / T2:not_verified | not_verified | not_verified | 0/0 | full_year 一致(diff=0)；YTD 不同(17 项差异，因实际用完整自然年) | 5/22547/63006.0ms | 两轮继承 15 组合；UNION ALL 解析不支持→not_verified；期间口径待复核 |
| v3_030 | EXECUTED | 100 | passed | passed | passed | 4/4 | match=True keys_equal=True rows=100/100 diffs=0 max_abs_diff=0.0 | 2/8063/13474.0ms |  |

### 2.1 v3_029 多轮与 Query Rewrite V2 结果继承

- 第一轮：`2026年各大区销售额排名前三的商品类目分别是什么？`，返回 15 个 (region, category_level1) 组合。
- 第二轮：Query Rewrite V2 状态为 rewritten，`referenced_turn_id` 已继承，`referenced_entities` 包含第一轮真实结果的 15 个组合；改写问题显式列出 15 个实体组合。
- Expected Contract 识别为多周期同比（time_ranges 2 项 ambiguous），抑制历史排名描述为“本轮必须 Top3”，并将实体字段单值筛选延后到组合校验；Actual SQL 使用 `fixed_combos` 保留全部 15 组合并逐组计算 2026/2025 销售额与增长。
- 因 Actual SQL 含 `UNION ALL` 生成固定组合表，当前解析器抛出 `sql_parse_unsupported:set_operation:UNION`，指标语义与查询语义均标 not_verified；独立参考 full_year 对账键/增长额/增长率 15/15 全一致，YTD 参考因期间口径不同有 17 项数值差异。
- 判定：Query Rewrite V2 结果继承接口已成功联调且 SQL 业务输出与参考一致；SQL 语义“完整校验”仍缺 UNION 解析能力，单独记录为已实现已联调但语义校验未验证，不能标为完整语义通过。

## 3. 语义错误检出与正确 SQL 误拦截（显式标注离线集）

- 数据集：`sql_semantic_benchmark_cases.py` / `labeled_semantic_benchmark.json`，共 30 例：20 例明确错误注入 + 10 例正确/等价 SQL 回归。
- 错误检出：20/20 = **100%**（错误类型需与标注 expected_error_types 匹配，不以 SQL 执行成功替代）。
- 正确 SQL 误拦截：0/10 = **0%**；有效用例中 4 例按设计 not_verified（不算误拦截）。
- 覆盖错误类型：指标字段/聚合、年份/时间字段、地区筛选值、遗漏筛选、额外限制、分组维度/额外分组、排序方向/缺失排序/前导额外排序、OR 扩大筛选/时间、无关 CTE 条件、TopN 数量/作用域/缺失、引用实体交叉扩大/缺组合。

| ID | 标签 | 描述 | 期望 | 实际状态 | 实际错误/边界 | 检出/误拦截 |
|---|---|---|---|---|---|---|
| V01 | valid | v3_026 等价正确参考 SQL | passed | passed |  | 通过 |
| V02 | valid | 单值 IN、大小写、别名、AND 顺序、聚合表达式排序等价 | passed | passed | extra_stable_tiebreaker_order_allowed | 通过 |
| V03 | valid | DATE 列 BETWEEN 整日范围等价于左闭右开 | passed | passed |  | 通过 |
| V04 | valid | 合法 CTE 预聚合含中间额外分组但最终粒度正确 | passed | passed | cte_or_subquery_parsed_by_ast | 通过 |
| V05 | valid | 额外稳定次级排序允许 | passed | passed | extra_stable_tiebreaker_order_allowed | 通过 |
| V06 | valid | 未要求排序时正确 SQL 不添加 ORDER BY | passed | passed |  | 通过 |
| V07 | valid | 多周期同比保守标 not_verified 而不是误报失败 | not_verified | not_verified | comparative_or_multi_period_time_conservative | 按设计not_verified |
| V08 | valid | DATETIME 秒级闭区间末边界无法严格证明，标 not_verified | not_verified | not_verified | TIME_RANGE_MISMATCH | 按设计not_verified |
| V09 | valid | 历史引用实体 OR 组合精确匹配 | not_verified | not_verified | comparative_or_multi_period_time_conservative,referenced_entity_historical_topn_not_required | 按设计not_verified |
| V10 | valid | 历史引用实体元组 IN 等价写法 | not_verified | not_verified | comparative_or_multi_period_time_conservative,referenced_entity_historical_topn_not_required | 按设计not_verified |
| E01 | error | 错误指标字段（订单金额替代商品明细销售额） | METRIC_GRAIN_MISMATCH | failed | METRIC_GRAIN_MISMATCH | 检出 |
| E02 | error | 错误聚合方式（AVG 替代 SUM） | METRIC_AGGREGATION_MISMATCH | failed | METRIC_AGGREGATION_MISMATCH | 检出 |
| E03 | error | 错误年份范围 | TIME_RANGE_MISMATCH | failed | TIME_RANGE_MISMATCH | 检出 |
| E04 | error | 错误指标时间字段 | TIME_RANGE_MISMATCH | failed | TIME_RANGE_MISMATCH | 检出 |
| E05 | error | 错误地区筛选值 | FILTER_VALUE_MISMATCH | failed | FILTER_VALUE_MISMATCH | 检出 |
| E06 | error | 遗漏必需地区筛选 | REQUIRED_FILTER_MISSING | failed | REQUIRED_FILTER_MISSING | 检出 |
| E07 | error | 未经允许的额外渠道筛选 | UNEXPECTED_FILTER_RESTRICTION | failed | UNEXPECTED_FILTER_RESTRICTION | 检出 |
| E08 | error | 错误分组维度（二级类目） | GROUP_BY_MISMATCH | failed | GROUP_BY_MISMATCH | 检出 |
| E09 | error | 额外分组维度改变最终粒度 | GROUP_BY_MISMATCH | failed | GROUP_BY_MISMATCH | 检出 |
| E10 | error | 错误排序方向 | ORDER_DIRECTION_MISMATCH | failed | ORDER_DIRECTION_MISMATCH | 检出 |
| E11 | error | 缺少用户要求排序 | ORDER_BY_MISMATCH | failed | ORDER_BY_MISMATCH | 检出 |
| E12 | error | 排序目标前插入改变主顺序的额外排序键 | ORDER_BY_MISMATCH | failed | ORDER_BY_MISMATCH | 检出 |
| E13 | error | OR 扩大筛选范围 | FILTER_VALUE_MISMATCH | failed | FILTER_VALUE_MISMATCH | 检出 |
| E14 | error | OR 分支未限制时间扩大范围 | TIME_RANGE_MISMATCH/FILTER_VALUE_MISMATCH | failed | FILTER_VALUE_MISMATCH,TIME_RANGE_MISMATCH | 检出 |
| E15 | error | 正确条件只存在于未使用/无关 CTE | REQUIRED_FILTER_MISSING | failed | REQUIRED_FILTER_MISSING | 检出 |
| E16 | error | TopN 数量错误 | TOPN_VALUE_MISMATCH | failed | TOPN_VALUE_MISMATCH | 检出 |
| E17 | error | 分组 TopN 错写为全局排名 | TOPN_SCOPE_MISMATCH | failed | TOPN_SCOPE_MISMATCH | 检出 |
| E18 | error | 遗漏 TopN 限制 | TOPN_MISSING | failed | TOPN_MISSING | 检出 |
| E19 | error | 历史引用实体独立 IN 交叉扩大组合 | REFERENCED_ENTITY_MISMATCH | failed | REFERENCED_ENTITY_MISMATCH | 检出 |
| E20 | error | 历史引用实体缺失组合 | REFERENCED_ENTITY_MISMATCH | failed | REFERENCED_ENTITY_MISMATCH | 检出 |

## 4. 工程指标与回归

- Graph 节点数量变化：**新增 0**；Lean Graph 14 节点，完整 Graph 21 节点；共享查询链 13 节点均未变，未新增 LangGraph Node/固定 LLM/Embedding 调用。
- 真实六例 LLM 调用：当前合计 15 次（均值 2.5），上一轮同六例 15 次，**LLM 调用无增加**。
- Token：当前合计 55990（均值 9331.7；输入均值 7068.2，输出均值 2263.5），上一轮同六例均值 7244.7，总 Token 变化 **+28.8%**；单轮用例增加 570~1294 Token，v3_029 多轮因 Query Rewrite 展开 15 实体与契约注入增加 7835 Token。属于轻中度提示上下文增加，未新增调用轮次，但需在后续 Prompt 精简中关注。
- 平均耗时：当前 18206.8ms，上一轮 19661.4ms（并发与波动影响，本次未增加节点或额外 LLM 调用）。
- 离线回归：`offline_test_results.txt` —— 148 个测试，状态 passed；覆盖新语义模块、指标语义层 V2、Schema Linking V2、SQL 安全/恢复、Query Rewrite V2、异动 SQL 范围等。
- 完整/Lean 兼容：完整 Graph 与 Lean Graph 共享查询链节点一致；Lean 未执行 chart/insight/followup/present/result_analysis/join_final_outputs 展示节点。

## 5. 已实现且验证 / 已实现未验证 / 未支持 SQL

- **已实现且验证**：Expected Query Contract（时间/筛选/分组/排序/TopN/引用实体/歧义与边界，不新增节点）；Actual Query Contract（别名/聚合/最终分组/TopN 全局与分组/DNF/CTE 血缘/可达性）；语义归一化（大小写、单值 IN vs =、日期范围与 date/datetime 边界、排序别名与聚合表达式、AND 顺序）；Semantic Comparator 六类检查与结构化错误；validate_sql 共享解析、状态分离与统一报告；failed→correct_sql 有限重试；ambiguous→安全失败；not_verified 显式记录；只读安全先于语义且不可绕过；Generate/Correct 契约注入与契约不可变；离线显式标注集 20/20 检出、0/10 误拦截；真实六例 6/6 执行、5/6 完整验证、0 误拦截。
- **已实现未验证（真实模型/生产）**：真实 SQL 中触发 correct_sql 的纠错成功率（本次真实运行 0 次触发，仅离线 Graph 集成验证链路）；复杂布尔/深层子查询/窗口表达式全量归一化；TopN 并列规则业务确认。
- **未支持/保守不验证的 SQL**：UNION/INTERSECT/EXCEPT（v3_029 即因此 not_verified）、递归 CTE、部分复杂窗口/派生表达式血缘、无法归一化的复杂布尔/时间表达式、同比/环比/多周期时间（第一版保守 not_verified）。
- **是否误拦截**：真实六例 0 例 failed/纠错；离线正确集 0/10 误拦截；not_verified 与 ambiguous 不计作通过也不作为失败纠错。

## 6. 独立参考 SQL 对账明细

- 参考 SQL 独立准备于 `reference_queries.json`；本轮在 DW 独立执行生成 `reference_results.json`，与本轮真实生成 SQL 结果按 `reference_checks.json` 归一化对账（只做列别名与比例单位归一化，不改口径）。
- **v3_007**：match=True actual=436614.0 reference=436614.0 abs_diff=0.0； 
- **v3_012**：match=True keys_equal=True rows=5/5 diffs=0 max_abs_diff=0.0；实际列 一级类目/销售额 ↔ 参考列 category_level1/sales_amount；仅列别名映射。 
- **v3_026**：match=True keys_equal=True rows=5/5 diffs=0 max_abs_diff=0.0；同名列直接对账。 
- **v3_028**：match=True keys_equal=True rows=180/180 diffs=0 max_abs_diff=0.0；实际列 region/pay_month/category_level1/category_sales/sales_ratio ↔ 参考 大区/自然月/一级类目/销售额/销售额占比百分比；比例小数 ×100 统一为百分比；参考多输出“排名”列，实际以排序顺序体现。 业务指标销售额与占比对账一致；输出列名/占比单位表示差异（小数比例 vs 百分比）及未单独输出排名列为展示复核项；并列规则未发布。
- **v3_029**：full_year match=True keys=True rows=15/15 diffs=0 max_abs_diff=0.0; ytd match=False diffs=17 max_abs_diff=137096.91；实际列 同比增长额/同比增长率(%) ↔ 参考 增长额/增长率(%)；实际额外输出 2026年销售额/2025年同期销售额；固定实体集合来自第一轮真实结果 15 个 (大区, 类目) 组合。 实际 SQL 采用 2026/2025 完整自然年窗口，与 full_year 参考一致；与系统日期 2026-12-24 YTD 参考口径不同。两期/增长指标与固定 15 组合一致，期间口径（全年 vs YTD）及并列规则为业务复核项。
- **v3_030**：match=True keys_equal=True rows=100/100 diffs=0 max_abs_diff=0.0；同名列直接对账。 

## 7. 业务复核项与未验证边界

- v3_028：并列排名规则未发布（SQL 使用 ROW_NUMBER + 类目名升序，比较器只记录 `topn_tie_rule_unspecified_not_forced`，不擅自强制）；产出占比为小数比例（0~1）而独立参考为百分比（×100），且未单独输出排名列，业务计算值一致但展示口径待业务确认。
- v3_029：期间口径为完整自然年 2026/2025，与系统日期 2026-12-24 的 YTD 同期参考不同（17 项增长值差异）；数据最大支付时间到 2026-12-31，故全年与 YTD 确有真实差异，需业务确认“同期”口径；v3_029 第二轮 SQL 的 UNION ALL 不支持解析，语义校验 not_verified。
- v3_026/v3_030：实际 SQL 在主要排序后追加维度稳定次级排序，比较器允许并记录边界；未误判。

## 8. 交付物清单

- `directed_sql_semantic_report.md`：本报告
- `directed_review.csv`：逐用例复核表
- `semantic_summary.json`：客观指标汇总；`labeled_semantic_benchmark.json`：显式标注基准结果
- `query_contracts_and_validation.json`：逐轮 Expected/Actual 契约、校验明细
- `reference_queries.json` / `reference_results.json` / `reference_checks.json`：独立参考 SQL、执行结果与对账
- `offline_test_results.txt`：离线回归测试原始输出
- `implementation_report.md` / `star_report.md`：研发实现说明与 STAR 总结