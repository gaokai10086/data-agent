# Data-Agent Text-to-SQL V2.0 真实端到端 Baseline 评测报告

- Run ID：`baseline_v2_20261223_01`
- 生成时间：2026-12-23T14:14:01
- 性质：**Baseline Run（未经针对性优化的真实调用尝试）；正式 V2.0 金标 SQL/标准结果尚未建立，本轮不输出 Execution Accuracy。**
- 模型：`deepseek/flash`（API Model ID：`deepseek-flash`，DeepSeek-V4.1-Flash-1214）

## 1. 测试环境及模型配置

| 项目 | 检查结果 |
| --- | --- |
| Git Commit | `4652ef1f24b6a6b46edeebacca8870bcaacead96` |
| DW MySQL | OK；version=8.0.46 |
| DW 行数 | {"fact_order": 426758, "fact_order_detail": 695373, "dim_user": 3000, "dim_product": 240, "dim_store": 120, "dim_promotion": 8} |
| pay_time 范围 | 2025-01-01 09:02:09 至 2026-12-31 21:58:30（24 个自然月） |
| Meta 指标版本 | [{"metric_key": "order_count", "name": "订单数量", "version": 1, "status": "published", "updated_at": "2026-09-16 06:15:38"}, {"metric_key": "sales_amount", "name": "销售额", "version": 4, "status": "published", "updated_at": "2026-10-16 08:59:15"}] |
| Meta golden_sql 记录数 | 0 |
| Qdrant 目标集合点数 | {"data_agent_metric": 2, "data_agent_column": 48, "data_agent_sql_examples": 0} |
| ES 索引 | data_agent，exists=True，docs=None |
| LLM API 连通性探测 | {"ok": true} |
| Embedding 连通性探测 | {"ok": true} |
| 污染检查（V2 数据未入库） | {"golden_sql_count": 0, "qdrant_sql_examples_points": 0, "clean": true} |
| 模型 Provider / Model Key / API Model ID | deepseek / flash / deepseek-flash |
| Temperature 策略 | 生产节点各自配置：rewrite=0.0、intent=0.1、generate_sql=0.1(max_retries=0)、correct_sql=0.1、chart/insight/followup=0.0-0.2 |
| 推理模式 | 非流式 chat completions（generate_sql/correct_sql 等）；未配置 reasoning_effort |
| 最大重试次数 | 生产节点参数：默认 3；generate_sql 为 0 |

## 2. 测试执行概览

- 计划测试用例：20 条（18 条单轮 + 2 条双轮，正常共 22 次用户级工作流调用）
- 已记录/已尝试用例：20 条
- 实际用户级工作流调用次数：22（正常目标 22 次 = 18 单轮 + 2 双轮×2）
- 执行状态分布：{"EXECUTED": 18, "SQL_VALIDATION_FAILED": 2}
- 配置并发数：5；实际最大并发数：5

| 指标 | 分子 | 分母 | 比率 | 分母说明 |
| --- | ---: | ---: | ---: | --- |
| SQL 生成成功率 | 20 | 20 | 100.0% | 已尝试用例数 |
| SQL 校验通过率 | 18 | 20 | 90.0% | 已生成最终 SQL 的用例数 |
| SQL 首次执行成功率 | 16 | 20 | 80.0% | 已生成最终 SQL 的用例数（无纠错且 EXECUTED） |
| SQL 最终执行成功率 | 18 | 20 | 90.0% | 已尝试用例数 |
| SQL 自动纠错成功率 | 2 | 3 | 66.67% | 发生纠错的用例数 |
| Agent 异常率 | 0 | 20 | 0.0% | 已尝试用例数（不含基础设施异常） |
| 基础设施异常率 | 0 | 20 | 0.0% | 已尝试用例数 |
| SQL 自动纠错总次数 | 5 | — | — | 所有 correct_sql 节点实际执行次数 |
| 多轮被前轮阻塞数 | 0 | — | — | BLOCKED_BY_PREVIOUS_TURN |

> 技术执行成功 ≠ 业务正确；未建立正式金标前，不输出 Execution Accuracy。

## 3. 不同难度测试问题的执行表现

| 难度 | 用例数 | 已尝试 | EXECUTED | 执行成功率 | 平均耗时(ms) | 平均 Token |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| L2 | 4 | 4 | 4 | 100.0% | 47650.95 | 9690.5 |
| L3 | 10 | 10 | 10 | 100.0% | 68991.51 | 11509.9 |
| L4 | 6 | 6 | 4 | 66.67% | 110418.58 | 17261.17 |

## 4. 不同 SQL 能力类别的执行表现

| 测试类别 | 用例数 | 已尝试 | EXECUTED | 执行成功率 | 平均耗时(ms) | 平均 Token |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 窗口函数专项 | 5 | 5 | 5 | 100.0% | 61082.94 | 11291.2 |
| 多表关联专项 | 5 | 5 | 5 | 100.0% | 81883.44 | 11014.6 |
| 复杂 CTE 与派生计算 | 4 | 4 | 4 | 100.0% | 68998.65 | 11950.75 |
| 综合复杂业务查询 | 4 | 4 | 3 | 75.0% | 84201.6 | 15337 |
| 高难度多轮追问 | 2 | 2 | 1 | 50.0% | 107698.74 | 18374 |

## 5. RAG 与 Schema Linking 召回表现

- Table Recall（基于阶段一候选 CSV 的预期数据表 vs 实际召回 table_infos）：平均 1.0（20 条有预期表）
- SQL 实际使用表召回率（SQL 物理表 vs 预期数据表）：平均 0.7075
- Column Recall：NULL（阶段一未定义 expected_columns，无法可靠计算；已记录实际召回字段明细）
- 指标召回：已记录每条用例的 recalled_metrics / metric_infos；阶段一未给出结构化 expected_metric，不计算指标召回率。
- JOIN 路径召回（table_relations 边 vs 阶段一 JOIN 路径边，仅检索指标，不等于 JOIN Accuracy）：平均 1.0
- JOIN Accuracy：NOT_EVALUATED（无正式金标 SQL/业务审核，不自动判分）

| 用例 | 预期表 | 实际召回表 | SQL 实际使用表 | Table Recall | SQL Table Recall | JOIN 路径召回 | 枚举召回数 | 指标召回数 | 金标示例召回数 |
| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| v2_001 | ['dim_store', 'fact_order'] | ['dim_product', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | ['dim_store', 'fact_order'] | 1.0 | 1.0 | 1.0 | 0 | 3 | 0 |
| v2_002 | ['fact_order'] | ['dim_product', 'dim_promotion', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | ['fact_order'] | 1.0 | 1.0 | None | 0 | 6 | 0 |
| v2_003 | ['fact_order'] | ['dim_product', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | ['fact_order'] | 1.0 | 1.0 | None | 0 | 8 | 0 |
| v2_004 | ['dim_store', 'fact_order'] | ['dim_product', 'dim_promotion', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | ['dim_store', 'fact_order'] | 1.0 | 1.0 | 1.0 | 0 | 6 | 0 |
| v2_005 | ['dim_store', 'fact_order'] | ['dim_product', 'dim_promotion', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | ['dim_store', 'fact_order'] | 1.0 | 1.0 | 1.0 | 0 | 10 | 0 |
| v2_006 | ['dim_store', 'dim_user', 'fact_order'] | ['dim_product', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | ['dim_store', 'fact_order'] | 1.0 | 0.6667 | 1.0 | 0 | 3 | 0 |
| v2_007 | ['dim_promotion', 'dim_store', 'fact_order'] | ['dim_product', 'dim_promotion', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | ['dim_promotion', 'dim_store', 'fact_order'] | 1.0 | 1.0 | 1.0 | 0 | 8 | 0 |
| v2_008 | ['dim_product', 'dim_store', 'fact_order', 'fact_order_detail'] | ['dim_product', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | ['dim_product', 'dim_store', 'fact_order', 'fact_order_detail'] | 1.0 | 1.0 | 1.0 | 1 | 4 | 0 |
| v2_009 | ['dim_product', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | ['dim_product', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | ['dim_store', 'fact_order'] | 1.0 | 0.4 | 1.0 | 0 | 5 | 0 |
| v2_010 | ['dim_product', 'dim_promotion', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | ['dim_product', 'dim_promotion', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | ['dim_promotion', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | 1.0 | 0.8333 | 1.0 | 1 | 4 | 0 |
| v2_011 | ['dim_store', 'fact_order'] | ['dim_product', 'dim_promotion', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | ['fact_order'] | 1.0 | 0.5 | 1.0 | 0 | 6 | 0 |
| v2_012 | ['dim_store', 'fact_order'] | ['dim_product', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | ['dim_store', 'fact_order'] | 1.0 | 1.0 | 1.0 | 0 | 8 | 0 |
| v2_013 | ['dim_store', 'fact_order'] | ['dim_product', 'dim_promotion', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | ['dim_store', 'fact_order'] | 1.0 | 1.0 | 1.0 | 0 | 12 | 0 |
| v2_014 | ['dim_product', 'dim_user', 'fact_order', 'fact_order_detail'] | ['dim_product', 'dim_promotion', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | ['dim_product', 'fact_order', 'fact_order_detail'] | 1.0 | 0.75 | 1.0 | 1 | 3 | 0 |
| v2_015 | ['dim_product', 'dim_store', 'fact_order', 'fact_order_detail'] | ['dim_product', 'dim_promotion', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | [] | 1.0 | 0.0 | 1.0 | 0 | 6 | 0 |
| v2_016 | ['dim_store', 'dim_user', 'fact_order'] | ['dim_product', 'dim_promotion', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | [] | 1.0 | 0.0 | 1.0 | 0 | 6 | 0 |
| v2_017 | ['dim_product', 'dim_store', 'fact_order', 'fact_order_detail'] | ['dim_product', 'dim_promotion', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | ['dim_product'] | 1.0 | 0.25 | 1.0 | 0 | 9 | 0 |
| v2_018 | ['dim_product', 'dim_promotion', 'fact_order', 'fact_order_detail'] | ['dim_product', 'dim_promotion', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | ['dim_product', 'dim_promotion', 'fact_order', 'fact_order_detail'] | 1.0 | 1.0 | 1.0 | 0 | 11 | 0 |
| v2_019 | ['dim_product', 'dim_store', 'fact_order', 'fact_order_detail'] | ['dim_product', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | [] | 1.0 | 0.0 | 1.0 | 0 | 3 | 0 |
| v2_020 | ['dim_product', 'dim_store', 'fact_order', 'fact_order_detail'] | ['dim_product', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | ['dim_store', 'fact_order', 'fact_order_detail'] | 1.0 | 0.75 | 1.0 | 0 | 5 | 0 |

## 6. JOIN 路径及 SQL 生成表现

- 生成最终 SQL 的用例：20/20
- 最终 SQL 中缺少预期表的用例：10
- 最终 SQL 中额外使用非预期表的用例：0

| 用例 | 预期表数 | SQL 使用表 | 缺少预期表 | 额外表 | 初始 SQL 生成 | 最终 SQL 非空 |
| --- | ---: | --- | --- | --- | --- | --- |
| v2_001 | 2 | ['dim_store', 'fact_order'] | [] | [] | 是 | 是 |
| v2_002 | 1 | ['fact_order'] | [] | [] | 是 | 是 |
| v2_003 | 1 | ['fact_order'] | [] | [] | 是 | 是 |
| v2_004 | 2 | ['dim_store', 'fact_order'] | [] | [] | 是 | 是 |
| v2_005 | 2 | ['dim_store', 'fact_order'] | [] | [] | 是 | 是 |
| v2_006 | 3 | ['dim_store', 'fact_order'] | ['dim_user'] | [] | 是 | 是 |
| v2_007 | 3 | ['dim_promotion', 'dim_store', 'fact_order'] | [] | [] | 是 | 是 |
| v2_008 | 4 | ['dim_product', 'dim_store', 'fact_order', 'fact_order_detail'] | [] | [] | 是 | 是 |
| v2_009 | 5 | ['dim_store', 'fact_order'] | ['dim_product', 'dim_user', 'fact_order_detail'] | [] | 是 | 是 |
| v2_010 | 6 | ['dim_promotion', 'dim_store', 'dim_user', 'fact_order', 'fact_order_detail'] | ['dim_product'] | [] | 是 | 是 |
| v2_011 | 2 | ['fact_order'] | ['dim_store'] | [] | 是 | 是 |
| v2_012 | 2 | ['dim_store', 'fact_order'] | [] | [] | 是 | 是 |
| v2_013 | 2 | ['dim_store', 'fact_order'] | [] | [] | 是 | 是 |
| v2_014 | 4 | ['dim_product', 'fact_order', 'fact_order_detail'] | ['dim_user'] | [] | 是 | 是 |
| v2_015 | 4 | [] | ['dim_product', 'dim_store', 'fact_order', 'fact_order_detail'] | [] | 是 | 是 |
| v2_016 | 3 | [] | ['dim_store', 'dim_user', 'fact_order'] | [] | 是 | 是 |
| v2_017 | 4 | ['dim_product'] | ['dim_store', 'fact_order', 'fact_order_detail'] | [] | 是 | 是 |
| v2_018 | 4 | ['dim_product', 'dim_promotion', 'fact_order', 'fact_order_detail'] | [] | [] | 是 | 是 |
| v2_019 | 4 | [] | ['dim_product', 'dim_store', 'fact_order', 'fact_order_detail'] | [] | 是 | 是 |
| v2_020 | 4 | ['dim_store', 'fact_order', 'fact_order_detail'] | ['dim_product'] | [] | 是 | 是 |

## 7. SQL 校验、纠错和执行表现

- SQL 校验通过：18/20（分母为已生成最终 SQL 用例）
- SQL 自动纠错：发生纠错用例 3 条，总纠错次数 5，纠错后成功 2 条
- 执行状态统计：{"EXECUTED": 18, "SQL_VALIDATION_FAILED": 2}

| 用例 | 纠错次数 | 纠错前错误 | 最终状态 |
| --- | ---: | --- | --- |
| v2_008 | 1 | SQL引用校验失败：引用了不在候选 Schema 中的字段: category_level1 | EXECUTED |
| v2_017 | 2 | SQL引用校验失败：问题要求返回「名称/姓名」，但 SQL 未使用对应的可读名称字段（如 _name），禁止只用编码字段代替 | SQL_VALIDATION_FAILED |
| v2_018 | 2 | (1064, "You have an error in your SQL syntax; check the manual that corresponds to your MySQL server version for the right syntax to use near 'BIGINT) AS 去重订单量,\n  CAST(NULL AS DECIMAL(18, 2)) AS 平均每单 | EXECUTED |

## 8. 多轮对话表现

| 用例 | 第一轮状态 | 第二轮状态 | 首轮 SQL | 改写后第二轮问题 | 第二轮 SQL 行数 |
| --- | --- | --- | --- | --- | ---: |
| v2_019 | EXECUTED | SQL_VALIDATION_FAILED | 有 | 2026年各大区销售额排名前三的商品类目，相比2025年同期分别增长了多少？ | None |
| v2_020 | EXECUTED | EXECUTED | 有 | 2025年销售额最高的十家门店中，各门店销售额排名前三的商品类目分别是什么？ | 30 |

## 9. Token 消耗、延迟及并发性能分析

- 配置并发数：5；实际最大并发数：5
- 总评测耗时（wall clock，含冒烟/续跑阶段）：487.78 秒；吞吐量约 2.46 条/分钟
- 单条用例延迟：平均 77151.52 ms；P50 68858.74 ms；P95 148573.8 ms（并发负载=5，不等同串行延迟）；最大 189766.05 ms
- 排队耗时：平均 61396.9 ms；最大 172349.42 ms
- LLM 总调用次数：132；输入 Token：129574；输出 Token：127854；总 Token：257428；缓存命中 Token：20862
- 实际/估算 API 成本：NULL（项目无价格表，未虚构成本）
- 429/限流次数：0；并发降级次数：0；额外基础设施重试：2；基础设施异常用例：0

## 10. 失败用例详情

| 用例 | 难度 | 执行状态 | 主要归因 | 次要因素 | 失败原因 | 初始 SQL 是否生成 |
| --- | --- | --- | --- | --- | --- | --- |
| v2_017 | L4 | SQL_VALIDATION_FAILED | SQL_VALIDATION_ERROR |  | SQL引用校验失败：问题要求返回「名称/姓名」，但 SQL 未使用对应的可读名称字段（如 _name），禁止只用编码字段代替 | 是 |
| v2_019 | L4 | SQL_VALIDATION_FAILED | SQL_VALIDATION_ERROR |  | SQL 必须以 SELECT 或 WITH 开头 | 是 |

需要人工观察的业务歧义用例（全部 REVIEW_REQUIRED，不自动判定对错）：

- `v2_004`（EXECUTED）：2026年各大区每个自然月的销售额及环比增长率分别是多少？没有上一个月基期的月份环比增长率返回 NULL。
- `v2_011`（EXECUTED）：2025年销售额排名前20%的门店贡献了多少销售额？占全部门店销售额的比例是多少？
- `v2_013`（EXECUTED）：找出2026年销售额同比降幅大于订单量同比降幅的大区，并输出这些大区2025年和2026年的销售额、订单数量及同比变化率。
- `v2_014`（EXECUTED）：2025年购买过特步品牌的用户中，2026年再次购买特步品牌的比例（跨年复购率）是多少？请按会员等级分别给出。
- `v2_017`（SQL_VALIDATION_FAILED）：找出2026年各大区商品销售额同比降幅最大的一个一级类目，并计算该品类对所在大区商品销售额同比变化的贡献率。若多个类目同比变化金额相同，按类目名称升序取第一个。
- `v2_019`（SQL_VALIDATION_FAILED）：那这些类目相比2025年同期增长了多少？
- `v2_020`（EXECUTED）：其中各门店销售额排名前三的商品类目分别是什么？

## 11. 典型成功 SQL 展示

### v2_001（窗口函数专项 / L3，返回 36 行）

```sql
WITH monthly_sales AS (
    SELECT
        DATE_FORMAT(fo.pay_time, '%Y-%m') AS pay_month,
        ds.region AS region,
        SUM(fo.pay_amount) AS sales_amount
    FROM fact_order fo
    LEFT JOIN dim_store ds
        ON fo.store_id = ds.store_id
    WHERE fo.order_status = '已完成'
      AND fo.pay_time >= '2025-01-01 00:00:00'
      AND fo.pay_time < '2026-01-01 00:00:00'
      AND ds.region IS NOT NULL
    GROUP BY
        DATE_FORMAT(fo.pay_time, '%Y-%m'),
        ds.region
),
ranked_sales AS (
    SELECT
        pay_month,
        region,
        sales_amount,
        DENSE_RANK() OVER (
            PARTITION BY pay_month
            ORDER BY sales_amount DESC
        ) AS sales_rank
    FROM monthly_sales
)
SELECT
    pay_month,
    region,
    sales_amount,
    sales_rank
FROM ranked_sales
WHERE sales_rank <= 3
ORDER BY
    pay_month ASC,
    sales_rank ASC,
    sales_amount DESC,
    region ASC
```

### v2_002（窗口函数专项 / L2，返回 12 行）

```sql
WITH RECURSIVE months AS (
    SELECT 1 AS month_no
    UNION ALL
    SELECT month_no + 1
    FROM months
    WHERE month_no < 12
),
monthly_sales AS (
    SELECT
        DATE_FORMAT(pay_time, '%Y-%m') AS pay_month,
        SUM(pay_amount) AS monthly_sales_amount
    FROM fact_order
    WHERE order_status = '已完成'
      AND pay_time >= '2026-01-01'
      AND pay_time < '2027-01-01'
    GROUP BY DATE_FORMAT(pay_time, '%Y-%m')
),
all_months AS (
    SELECT
        month_no,
        CONCAT('2026-', LPAD(month_no, 2, '0')) AS pay_month
    FROM months
)
SELECT
    am.pay_month,
    COALESCE(ms.monthly_sales_amount, 0) AS monthly_sales_amount,
    SUM(COALESCE(ms.monthly_sales_amount, 0)) OVER (ORDER BY am.month_no) AS ytd_sales_amount
FROM all_months am
LEFT JOIN monthly_sales ms
    ON am.pay_month = ms.pay_month
ORDER BY am.month_no
```

### v2_003（窗口函数专项 / L3，返回 12 行）

```sql
WITH monthly_sales AS (
    SELECT
        DATE_FORMAT(pay_time, '%Y-%m') AS month,
        MONTH(pay_time) AS month_num,
        SUM(pay_amount) AS sales_amount
    FROM fact_order
    WHERE order_status = '已完成'
      AND pay_time >= '2026-01-01 00:00:00'
      AND pay_time < '2027-01-01 00:00:00'
    GROUP BY DATE_FORMAT(pay_time, '%Y-%m'), MONTH(pay_time)
)
SELECT
    month AS `月份`,
    ROUND(AVG(sales_amount) OVER (
        ORDER BY month_num
        RANGE BETWEEN 2 PRECEDING AND CURRENT ROW
    ), 2) AS `近三个月移动平均销售额`
FROM monthly_sales
ORDER BY month_num
```

## 12. 典型失败 SQL 展示

### v2_017（SQL_VALIDATION_FAILED）

```sql
SELECT '无法生成查询：可用数据表 dim_product 未声明一级类目字段（category_level1）' AS error_message, product_name AS category_name FROM dim_product WHERE 1 = 0
```

错误：SQL引用校验失败：问题要求返回「名称/姓名」，但 SQL 未使用对应的可读名称字段（如 _name），禁止只用编码字段代替

### v2_019（SQL_VALIDATION_FAILED）

```sql
无法生成：可用数据表中不存在商品类目字段，无法按商品类目进行大区销售额排名及同比增长计算
```

错误：SQL 必须以 SELECT 或 WITH 开头

## 13. 能力瓶颈总结

- 总体技术执行成功 18/20（90.0%）；其中 L2 执行成功 4/4，L3 10/10，L4 4/6。
- 失败状态分布：{"SQL_VALIDATION_FAILED": 2}；主要归因：{"SQL_VALIDATION_ERROR": 2}。
- Schema Linking：Table Recall 平均 1.0；存在缺失预期表的用例数：10。
- JOIN 路径召回：有预期 JOIN 的用例平均 1.0。
- 自动纠错：3 条用例触发共 5 次，纠错后成功 2 条。
- 多轮追问：v2_019=SQL_VALIDATION_FAILED, v2_020=EXECUTED。
- 说明：本轮没有正式金标结果，以上仅为技术执行与流程表现，不等同业务准确率；业务歧义用例需人工审核。

## 14. 后续优化建议及优先级

1. P0：针对最终 SQL 缺失预期表的用例，补强多表 Schema Linking / JOIN 路径召回与 SQL 引用校验。
2. P0：按第 10 节失败明细逐条复盘 SQL 生成/校验/纠错链路，优先修复高频失败状态。
3. P1：分析自动纠错的触发错误类型，沉淀通用 SQL 生成约束（不针对单题写特例）。
4. P1：检查多轮问题改写与上下文继承（时间范围、结果集合范围、指标切换）。
5. P1：先完成 V2.0 正式金标 SQL / 标准结果与人工业务审核，再计算 Execution Accuracy；业务歧义用例不要自动判分。
6. P2：补充可靠节点级耗时与模型成本采集（当前 node_latency_ms / estimated_cost 按要求为 NULL）。
7. P2：在相同 Run 环境与相同并发负载下重复运行，观察模型随机性与并发对延迟/成功率的影响。

---
附：交付文件位于 `app/evaluation/gold_v2/baseline_runs/<run_id>/`：`baseline_actual_results.jsonl`、`baseline_review.csv`、`baseline_evaluation_report.md`、`run_meta.json`。
