# Data-Agent Text-to-SQL V3.0 真实端到端 Baseline 评测报告

- Run ID：`baseline_v3_20261224_01`
- 生成时间：2026-12-24T10:34:39
- 性质：**Baseline Run（未经针对性优化的真实调用尝试）；正式 V3.0 金标 SQL/标准结果尚未建立，本轮不输出 Execution Accuracy。**
- 模型：`deepseek/flash`（API Model ID：`deepseek-flash`，DeepSeek-V4.1-Flash-1214）

## 1. 测试环境及模型配置

| 项目 | 检查结果 |
| --- | --- |
| Git Commit | `83c4508de32ec068781734d2616efc9fa7f43aef` |
| DW MySQL | OK；version=8.0.46 |
| DW 行数 | {"fact_order": 426758, "fact_order_detail": 695373, "dim_user": 3000, "dim_product": 240, "dim_store": 120, "dim_promotion": 8} |
| pay_time 范围 | 2025-01-01 09:02:09 至 2026-12-31 21:58:30（24 个自然月） |
| Meta 指标版本 | [{"metric_key": "order_count", "name": "订单数量", "version": 1, "status": "published", "updated_at": "2026-09-16 06:15:38"}, {"metric_key": "sales_amount", "name": "销售额", "version": 4, "status": "published", "updated_at": "2026-10-16 08:59:15"}] |
| Meta golden_sql 记录数 | 0 |
| Qdrant 目标集合点数 | {"data_agent_metric": 2, "data_agent_column": 48, "data_agent_sql_examples": 0} |
| ES 索引 | data_agent，exists=True，docs=None |
| LLM API 连通性探测 | {"ok": true} |
| Embedding 连通性探测 | {"ok": true} |
| 污染检查（V3 数据未入库） | {"golden_sql_count": 0, "qdrant_sql_examples_points": 0, "clean": true} |
| 模型 Provider / Model Key / API Model ID | deepseek / flash / deepseek-flash |
| Temperature 策略 | 生产节点各自配置：rewrite=0.0、intent=0.1、generate_sql=0.1(max_retries=0)、correct_sql=0.1、chart/insight/followup=0.0-0.2 |
| 推理模式 | 非流式 chat completions（generate_sql/correct_sql 等）；未配置 reasoning_effort |
| 最大重试次数 | 生产节点参数：默认 3；generate_sql 为 0 |

## 2. 测试执行概览

- 计划测试用例：30 条（27 条单轮 + 3 条双轮，正常共 33 次用户级工作流调用）
- 已记录/已尝试用例：30 条
- 实际用户级工作流调用次数：33（正常目标 33 次 = 27 单轮 + 3 双轮×2）
- 执行状态分布：{"EXECUTED": 29, "SQL_VALIDATION_FAILED": 1}
- 配置并发数：5；实际最大并发数：5

| 指标 | 分子 | 分母 | 比率 | 分母说明 |
| --- | ---: | ---: | ---: | --- |
| SQL 生成成功率 | 30 | 30 | 100.0% | 已尝试用例数 |
| SQL 校验通过率 | 29 | 30 | 96.67% | 已生成最终 SQL 的用例数 |
| SQL 首次执行成功率 | 27 | 30 | 90.0% | 已生成最终 SQL 的用例数（无纠错且 EXECUTED） |
| SQL 最终执行成功率 | 29 | 30 | 96.67% | 已尝试用例数 |
| SQL 自动纠错成功率 | 2 | 2 | 100.0% | 发生纠错的用例数 |
| Agent 异常率 | 0 | 30 | 0.0% | 已尝试用例数（不含基础设施异常） |
| 基础设施异常率 | 0 | 30 | 0.0% | 已尝试用例数 |
| SQL 自动纠错总次数 | 3 | — | — | 所有 correct_sql 节点实际执行次数 |
| 多轮被前轮阻塞数 | 0 | — | — | BLOCKED_BY_PREVIOUS_TURN |

> 技术执行成功 ≠ 业务正确；未建立正式金标前，不输出 Execution Accuracy。

## 3. 不同难度测试问题的执行表现

| 难度 | 用例数 | 已尝试 | EXECUTED | 执行成功率 | 平均耗时(ms) | 平均 Token |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| L1 | 9 | 9 | 9 | 100.0% | 20935.53 | 8357.33 |
| L2 | 12 | 12 | 11 | 91.67% | 31321.15 | 10178.58 |
| L3 | 8 | 8 | 8 | 100.0% | 39750.09 | 12354.88 |
| L4 | 1 | 1 | 1 | 100.0% | 45595.59 | 13107 |

## 4. 不同 SQL 能力类别的执行表现

| 测试类别 | 用例数 | 已尝试 | EXECUTED | 执行成功率 | 平均耗时(ms) | 平均 Token |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 基础查询 | 9 | 9 | 9 | 100.0% | 20935.53 | 8357.33 |
| 常规业务分析 | 12 | 12 | 11 | 91.67% | 31321.15 | 10178.58 |
| 高级分析 | 8 | 8 | 8 | 100.0% | 39750.09 | 12354.88 |
| 极限能力 | 1 | 1 | 1 | 100.0% | 45595.59 | 13107 |

## 5. RAG 与 Schema Linking 召回表现

- Table Recall（基于阶段一候选 CSV 的预期数据表 vs 实际召回 table_infos）：平均 1.0（30 条有预期表）
- SQL 实际使用表召回率（SQL 物理表 vs 预期数据表）：平均 0.9056
- Column Recall：NULL（阶段一未定义 expected_columns，无法可靠计算；已记录实际召回字段明细）
- 指标召回：已记录每条用例的 recalled_metrics / metric_infos；阶段一未给出结构化 expected_metric，不计算指标召回率。
- JOIN 路径召回（table_relations 边 vs 阶段一 JOIN 路径边，仅检索指标，不等于 JOIN Accuracy）：平均 1.0
- JOIN Accuracy：NOT_EVALUATED（无正式金标 SQL/业务审核，不自动判分）

| 用例 | 预期表 | 实际召回表 | SQL 实际使用表 | Table Recall | SQL Table Recall | JOIN 路径召回 | 枚举召回数 | 指标召回数 | 金标示例召回数 |
| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| v3_001 | ['fact_order'] | ['dim_product', 'fact_order', 'fact_order_detail'] | ['fact_order'] | 1.0 | 1.0 | None | 1 | 8 | 0 |
| v3_002 | ['fact_order'] | ['dim_product', 'fact_order', 'fact_order_detail'] | ['fact_order'] | 1.0 | 1.0 | None | 1 | 8 | 0 |
| v3_003 | ['fact_order'] | ['dim_product', 'dim_user', 'fact_order', 'fact_order_detail'] | ['fact_order'] | 1.0 | 1.0 | None | 1 | 8 | 0 |
| v3_004 | ['fact_order'] | ['dim_product', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | ['fact_order'] | 1.0 | 1.0 | None | 1 | 8 | 0 |
| v3_005 | ['fact_order'] | ['dim_product', 'dim_promotion', 'fact_order', 'fact_order_detail'] | ['fact_order'] | 1.0 | 1.0 | None | 1 | 10 | 0 |
| v3_006 | ['fact_order'] | ['dim_product', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | ['fact_order'] | 1.0 | 1.0 | None | 0 | 7 | 0 |
| v3_007 | ['fact_order'] | ['dim_product', 'fact_order', 'fact_order_detail'] | ['fact_order', 'fact_order_detail'] | 1.0 | 1.0 | None | 1 | 8 | 0 |
| v3_008 | ['fact_order'] | ['dim_product', 'fact_order', 'fact_order_detail'] | ['fact_order'] | 1.0 | 1.0 | None | 1 | 9 | 0 |
| v3_009 | ['fact_order'] | ['dim_product', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | ['fact_order'] | 1.0 | 1.0 | None | 0 | 5 | 0 |
| v3_010 | ['dim_store', 'fact_order'] | ['dim_product', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | ['dim_store', 'fact_order'] | 1.0 | 1.0 | 1.0 | 0 | 9 | 0 |
| v3_011 | ['dim_promotion', 'fact_order'] | ['dim_product', 'dim_promotion', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | ['dim_promotion', 'fact_order'] | 1.0 | 1.0 | 1.0 | 1 | 9 | 0 |
| v3_012 | ['dim_product', 'fact_order', 'fact_order_detail'] | ['dim_product', 'dim_store', 'fact_order', 'fact_order_detail'] | [] | 1.0 | 0.0 | 1.0 | 0 | 5 | 0 |
| v3_013 | ['fact_order'] | ['dim_product', 'dim_promotion', 'fact_order', 'fact_order_detail'] | ['fact_order'] | 1.0 | 1.0 | None | 0 | 2 | 0 |
| v3_014 | ['fact_order'] | ['dim_product', 'dim_promotion', 'fact_order', 'fact_order_detail'] | ['fact_order'] | 1.0 | 1.0 | None | 0 | 2 | 0 |
| v3_015 | ['dim_store', 'fact_order'] | ['dim_product', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | ['dim_store', 'fact_order'] | 1.0 | 1.0 | 1.0 | 0 | 4 | 0 |
| v3_016 | ['dim_store', 'fact_order'] | ['dim_product', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | ['dim_store', 'fact_order'] | 1.0 | 1.0 | 1.0 | 0 | 2 | 0 |
| v3_017 | ['dim_store', 'fact_order'] | ['dim_product', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | ['dim_store', 'fact_order'] | 1.0 | 1.0 | 1.0 | 0 | 3 | 0 |
| v3_018 | ['fact_order'] | ['dim_product', 'dim_store', 'fact_order', 'fact_order_detail'] | ['fact_order'] | 1.0 | 1.0 | None | 0 | 2 | 0 |
| v3_019 | ['dim_store', 'dim_user', 'fact_order'] | ['dim_product', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | ['dim_store', 'fact_order'] | 1.0 | 0.6667 | 1.0 | 0 | 3 | 0 |
| v3_020 | ['dim_promotion', 'dim_store', 'fact_order'] | ['dim_product', 'dim_promotion', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | ['dim_promotion', 'dim_store', 'fact_order'] | 1.0 | 1.0 | 1.0 | 0 | 8 | 0 |
| v3_021 | ['dim_store', 'fact_order'] | ['dim_product', 'dim_promotion', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | ['dim_store', 'fact_order'] | 1.0 | 1.0 | 1.0 | 0 | 4 | 0 |
| v3_022 | ['fact_order'] | ['dim_product', 'dim_promotion', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | ['fact_order'] | 1.0 | 1.0 | None | 0 | 6 | 0 |
| v3_023 | ['fact_order'] | ['dim_product', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | ['fact_order'] | 1.0 | 1.0 | None | 0 | 8 | 0 |
| v3_024 | ['dim_store', 'fact_order'] | ['dim_product', 'dim_promotion', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | ['dim_store', 'fact_order'] | 1.0 | 1.0 | 1.0 | 0 | 6 | 0 |
| v3_025 | ['dim_store', 'fact_order'] | ['dim_product', 'dim_promotion', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | ['dim_store', 'fact_order'] | 1.0 | 1.0 | 1.0 | 0 | 10 | 0 |
| v3_026 | ['dim_product', 'dim_store', 'fact_order', 'fact_order_detail'] | ['dim_product', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | ['dim_store'] | 1.0 | 0.25 | 1.0 | 1 | 4 | 0 |
| v3_027 | ['dim_store', 'fact_order'] | ['dim_product', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | ['dim_store', 'fact_order'] | 1.0 | 1.0 | 1.0 | 0 | 8 | 0 |
| v3_028 | ['dim_product', 'dim_store', 'fact_order', 'fact_order_detail'] | ['dim_product', 'dim_promotion', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | ['fact_order'] | 1.0 | 0.25 | 1.0 | 0 | 6 | 0 |
| v3_029 | ['dim_product', 'dim_store', 'fact_order', 'fact_order_detail'] | ['dim_product', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | ['dim_product', 'dim_store', 'fact_order', 'fact_order_detail'] | 1.0 | 1.0 | 1.0 | 0 | 3 | 0 |
| v3_030 | ['dim_product', 'dim_promotion', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | ['dim_product', 'dim_promotion', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | ['dim_product', 'dim_promotion', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | 1.0 | 1.0 | 1.0 | 1 | 4 | 0 |

## 6. JOIN 路径及 SQL 生成表现

- 生成最终 SQL 的用例：30/30
- 最终 SQL 中缺少预期表的用例：4
- 最终 SQL 中额外使用非预期表的用例：1

| 用例 | 预期表数 | SQL 使用表 | 缺少预期表 | 额外表 | 初始 SQL 生成 | 最终 SQL 非空 |
| --- | ---: | --- | --- | --- | --- | --- |
| v3_001 | 1 | ['fact_order'] | [] | [] | 是 | 是 |
| v3_002 | 1 | ['fact_order'] | [] | [] | 是 | 是 |
| v3_003 | 1 | ['fact_order'] | [] | [] | 是 | 是 |
| v3_004 | 1 | ['fact_order'] | [] | [] | 是 | 是 |
| v3_005 | 1 | ['fact_order'] | [] | [] | 是 | 是 |
| v3_006 | 1 | ['fact_order'] | [] | [] | 是 | 是 |
| v3_007 | 1 | ['fact_order', 'fact_order_detail'] | [] | ['fact_order_detail'] | 是 | 是 |
| v3_008 | 1 | ['fact_order'] | [] | [] | 是 | 是 |
| v3_009 | 1 | ['fact_order'] | [] | [] | 是 | 是 |
| v3_010 | 2 | ['dim_store', 'fact_order'] | [] | [] | 是 | 是 |
| v3_011 | 2 | ['dim_promotion', 'fact_order'] | [] | [] | 是 | 是 |
| v3_012 | 3 | [] | ['dim_product', 'fact_order', 'fact_order_detail'] | [] | 是 | 是 |
| v3_013 | 1 | ['fact_order'] | [] | [] | 是 | 是 |
| v3_014 | 1 | ['fact_order'] | [] | [] | 是 | 是 |
| v3_015 | 2 | ['dim_store', 'fact_order'] | [] | [] | 是 | 是 |
| v3_016 | 2 | ['dim_store', 'fact_order'] | [] | [] | 是 | 是 |
| v3_017 | 2 | ['dim_store', 'fact_order'] | [] | [] | 是 | 是 |
| v3_018 | 1 | ['fact_order'] | [] | [] | 是 | 是 |
| v3_019 | 3 | ['dim_store', 'fact_order'] | ['dim_user'] | [] | 是 | 是 |
| v3_020 | 3 | ['dim_promotion', 'dim_store', 'fact_order'] | [] | [] | 是 | 是 |
| v3_021 | 2 | ['dim_store', 'fact_order'] | [] | [] | 是 | 是 |
| v3_022 | 1 | ['fact_order'] | [] | [] | 是 | 是 |
| v3_023 | 1 | ['fact_order'] | [] | [] | 是 | 是 |
| v3_024 | 2 | ['dim_store', 'fact_order'] | [] | [] | 是 | 是 |
| v3_025 | 2 | ['dim_store', 'fact_order'] | [] | [] | 是 | 是 |
| v3_026 | 4 | ['dim_store'] | ['dim_product', 'fact_order', 'fact_order_detail'] | [] | 是 | 是 |
| v3_027 | 2 | ['dim_store', 'fact_order'] | [] | [] | 是 | 是 |
| v3_028 | 4 | ['fact_order'] | ['dim_product', 'dim_store', 'fact_order_detail'] | [] | 是 | 是 |
| v3_029 | 4 | ['dim_product', 'dim_store', 'fact_order', 'fact_order_detail'] | [] | [] | 是 | 是 |
| v3_030 | 6 | ['dim_product', 'dim_promotion', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | [] | [] | 是 | 是 |

## 7. SQL 校验、纠错和执行表现

- SQL 校验通过：29/30（分母为已生成最终 SQL 用例）
- SQL 自动纠错：发生纠错用例 2 条，总纠错次数 3，纠错后成功 2 条
- 执行状态统计：{"EXECUTED": 29, "SQL_VALIDATION_FAILED": 1}

| 用例 | 纠错次数 | 纠错前错误 | 最终状态 |
| --- | ---: | --- | --- |
| v3_005 | 2 | SQL引用校验失败：问题涉及枚举值 [已完成]，但 SQL 未使用字段 [fact_order.order_status] | EXECUTED |
| v3_026 | 1 | SQL引用校验失败：问题涉及枚举值 [华北]，但 SQL 未使用字段 [dim_store.region] | EXECUTED |

## 8. 多轮对话表现

| 用例 | 第一轮状态 | 第二轮状态 | 首轮 SQL | 改写后第二轮问题 | 第二轮 SQL 行数 |
| --- | --- | --- | --- | --- | ---: |
| v3_017 | EXECUTED | EXECUTED | 有 | 2026年3月销售额最高的5个城市中，销售额最低的是哪个城市？销售额是多少？ | 1 |
| v3_018 | EXECUTED | EXECUTED | 有 | 2026年2月的销售额相比2025年2月是增长还是下降？ | 1 |
| v3_029 | EXECUTED | EXECUTED | 有 | 2026年各大区销售额排名前三的商品类目，相比2025年同期销售额增长了多少？ | 15 |

## 9. Token 消耗、延迟及并发性能分析

- 配置并发数：5；实际最大并发数：5
- 总评测耗时（wall clock，含冒烟/续跑阶段）：277.4 秒；吞吐量约 6.49 条/分钟
- 单条用例延迟：平均 30929.0 ms；P50 28251.57 ms；P95 65869.16 ms（并发负载=5，不等同串行延迟）；最大 97816.06 ms
- 排队耗时：平均 48325.26 ms；最大 133965.92 ms
- LLM 总调用次数：190；输入 Token：166367；输出 Token：142938；总 Token：309305；缓存命中 Token：22778
- 实际/估算 API 成本：NULL（项目无价格表，未虚构成本）
- 429/限流次数：0；并发降级次数：0；额外基础设施重试：0；基础设施异常用例：0

## 10. 失败用例详情

| 用例 | 难度 | 执行状态 | 主要归因 | 次要因素 | 失败原因 | 初始 SQL 是否生成 |
| --- | --- | --- | --- | --- | --- | --- |
| v3_012 | L2 | SQL_VALIDATION_FAILED | SQL_VALIDATION_ERROR |  | SQL 必须以 SELECT 或 WITH 开头 | 是 |

需要人工观察的业务歧义用例（全部 REVIEW_REQUIRED，不自动判定对错）：

- `v3_006`（EXECUTED）：2026年各订单状态的订单笔数分别是多少？请按订单笔数从高到低排列。
- `v3_016`（EXECUTED）：2025年销售额超过1000万元的线下门店有哪些？
- `v3_024`（EXECUTED）：2026年各大区每个自然月的销售额及环比增长率分别是多少？没有上一个月基期的月份环比增长率返回 NULL。
- `v3_028`（EXECUTED）：计算2026年各大区每个自然月商品销售额排名前三的一级类目，以及这些类目占该大区当月全部商品销售额的比例。
- `v3_029`（EXECUTED）：那这些类目相比2025年同期增长了多少？

## 11. 典型成功 SQL 展示

### v3_001（基础查询 / L1，返回 1 行）

```sql
SELECT SUM(pay_amount) AS 销售额
FROM fact_order
WHERE order_status = '已完成'
  AND pay_time >= '2025-01-01 00:00:00'
  AND pay_time < '2026-01-01 00:00:00'
```

### v3_002（基础查询 / L1，返回 1 行）

```sql
SELECT SUM(pay_amount) AS sales_amount
FROM fact_order
WHERE order_status = '已完成'
  AND pay_time >= '2025-11-30 00:00:00'
  AND pay_time < '2025-12-01 00:00:00'
```

### v3_003（基础查询 / L1，返回 1 行）

```sql
SELECT ROUND(SUM(fact_order.pay_amount) / NULLIF(COUNT(DISTINCT fact_order.order_sn), 0), 2) AS avg_order_amount
FROM fact_order
WHERE fact_order.order_status = '已完成'
  AND fact_order.pay_time >= '2026-11-01 00:00:00'
  AND fact_order.pay_time < '2026-12-01 00:00:00'
```

## 12. 典型失败 SQL 展示

### v3_012（SQL_VALIDATION_FAILED）

```sql
无法生成合规 SQL：dim_product 未提供一级类目字段（如 category_level1），且规则禁止使用 product_id 代替类目字段或臆造字段。
```

错误：SQL 必须以 SELECT 或 WITH 开头

## 13. 能力瓶颈总结

- 总体技术执行成功 29/30（96.67%）；其中 L1 9/9，L2 11/12，L3 8/8，L4 1/1。
- 失败状态分布：{"SQL_VALIDATION_FAILED": 1}；主要归因：{"SQL_VALIDATION_ERROR": 1}。
- Schema Linking：Table Recall 平均 1.0；存在缺失预期表的用例数：4。
- JOIN 路径召回：有预期 JOIN 的用例平均 1.0。
- 自动纠错：2 条用例触发共 3 次，纠错后成功 2 条。
- 多轮追问：v3_017=EXECUTED, v3_018=EXECUTED, v3_029=EXECUTED。
- 说明：本轮没有正式金标结果，以上仅为技术执行与流程表现，不等同业务准确率；业务歧义用例需人工审核。

## 14. 后续优化建议及优先级

1. P0：针对最终 SQL 缺失预期表的用例，补强多表 Schema Linking / JOIN 路径召回与 SQL 引用校验。
2. P0：按第 10 节失败明细逐条复盘 SQL 生成/校验/纠错链路，优先修复高频失败状态。
3. P1：分析自动纠错的触发错误类型，沉淀通用 SQL 生成约束（不针对单题写特例）。
4. P1：先完成 V3.0 正式金标 SQL / 标准结果与人工业务审核，再计算 Execution Accuracy；业务歧义用例不要自动判分。
5. P2：补充可靠节点级耗时与模型成本采集（当前 node_latency_ms / estimated_cost 按要求为 NULL）。
6. P2：在相同 Run 环境与相同并发负载下重复运行，观察模型随机性与并发对延迟/成功率的影响。

---
附：交付文件位于 `app/evaluation/gold_v3/baseline_runs/<run_id>/`：`baseline_actual_results.jsonl`、`baseline_review.csv`、`baseline_evaluation_report.md`、`run_meta.json`。
