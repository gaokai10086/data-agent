# Query Rewrite V2.0 多轮定向评测报告（directed_query_rewrite_v2_20261224_02）

## 1. 范围与执行方式
- 用例：`v3_017`、`v3_018`、`v3_029`（3 个多轮用例，共 6 轮请求）；每用例独立 `session_id`，用例内多轮共享。
- 实际执行 Graph：`app.agent.data_agent.query_graph.data_query_graph`（Lean Graph，保留真实 Orchestrator 改写/意图识别/会话记录/结果回流）。
- 驱动方式：真实 `ChatService.run_once`；历史仅由升级后的会话记录逻辑写入，未人工注入参考结果。
- 模型：`deepseek/flash`（`deepseek-flash`，DeepSeek-V4.1-Flash-1214）；并发 3；污染检查 clean（`golden_sql=0`、Qdrant `sql_examples=0`）。
- 说明：`directed_query_rewrite_v2_20261224_01` 为首轮真实运行，暴露“多窗口 OR 时间条件被合并为错误单一区间”的摘要提取缺陷；修复后以本 Run（`_02`）作为最终验证结果，`_01` 保留作缺陷证据与 YTD 分支记录。

## 2. 汇总
- 已完成用例：3/3；轮次：6；顶层 EXECUTED：3/3
- LLM 调用：16 次（每轮最多 1 次改写调用，无新增摘要/二次校验调用）；输入 Token 35610，输出 17380，总计 52990

| 用例 | 状态 | 轮数 | LLM 调用 | 总 Token | 耗时(ms) |
| --- | --- | ---: | ---: | ---: | ---: |
| v3_017 | EXECUTED | 2 | 5 | 13227 | 46620.91 |
| v3_018 | EXECUTED | 2 | 6 | 18935 | 53302.65 |
| v3_029 | EXECUTED | 2 | 5 | 20828 | 75462.58 |

## 3.1 v3_017
- session_id：`goldv2-directed_query_rewrite_v2_20261224_02-v3_017-2ad9dc6b07`
### 第 1 轮
- 原始问题：2026年3月销售额最高的5个城市是哪些？
- 改写后问题：2026年3月销售额最高的5个城市是哪些？
- 改写状态：`passthrough`；引用 turn_id：`None`；引用实体数：0；query_rewritten 事件：无
- 本轮结果摘要：原始行数 5，保留实体 5，截断=False，完整性=complete，未知项=[]，时间范围=[{"column": "fact_order.pay_time", "source": "sql", "start": "2026-03-01 00:00:00", "start_inclusive": true, "end": "2026-04-01 00:00:00", "end_inclusive": false}]
- 指标口径契约：[{"metric_key": "sales_amount", "implementation_key": "order_level", "measure_ref": "fact_order.pay_amount"}]
- SQL 语义校验：`passed`；纠错次数：0；执行状态：`EXECUTED`；结果行数：5
- 实际 SQL：
```sql
SELECT dim_store.city AS city, SUM(fact_order.pay_amount) AS sales_amount
FROM fact_order
LEFT JOIN dim_store ON fact_order.store_id = dim_store.store_id
WHERE fact_order.order_status = '已完成'
  AND fact_order.pay_time >= '2026-03-01 00:00:00'
  AND fact_order.pay_time < '2026-04-01 00:00:00'
  AND dim_store.city IS NOT NULL
GROUP BY dim_store.city
ORDER BY sales_amount DESC, dim_store.city ASC
LIMIT 5
```
- 结果对象（前 5 行，完整结果见 `turn_details.json`）：
```json
[
  {
    "city": "西安",
    "sales_amount": 1272996.47
  },
  {
    "city": "广州",
    "sales_amount": 1238206.11
  },
  {
    "city": "深圳",
    "sales_amount": 1219319.85
  },
  {
    "city": "长沙",
    "sales_amount": 1204139.14
  },
  {
    "city": "南京",
    "sales_amount": 1194154.58
  }
]
```
- 本轮 LLM 调用 2 次，Token 5065

### 第 2 轮
- 原始问题：其中销售额最低的是哪个城市？销售额是多少？
- 改写后问题：2026年3月销售额最高的5个城市（西安、广州、深圳、长沙、南京）中，销售额最低的是哪个城市？销售额是多少？
- 改写状态：`rewritten`；引用 turn_id：`turn_51933a9a4500`；引用实体数：1；query_rewritten 事件：有
- 本轮结果摘要：原始行数 1，保留实体 1，截断=False，完整性=complete，未知项=[]，时间范围=[{"column": "fo.pay_time", "source": "sql", "start": "2026-03-01 00:00:00", "start_inclusive": true, "end": "2026-04-01 00:00:00", "end_inclusive": false}]
- 指标口径契约：[{"metric_key": "sales_amount", "implementation_key": "order_level", "measure_ref": "fact_order.pay_amount"}]
- SQL 语义校验：`passed`；纠错次数：0；执行状态：`EXECUTED`；结果行数：1
- 实际 SQL：
```sql
SELECT
  ds.city,
  SUM(fo.pay_amount) AS sales_amount
FROM fact_order fo
JOIN dim_store ds
  ON fo.store_id = ds.store_id
WHERE fo.order_status = '已完成'
  AND fo.pay_time >= '2026-03-01 00:00:00'
  AND fo.pay_time < '2026-04-01 00:00:00'
  AND ds.city IN ('西安', '广州', '深圳', '长沙', '南京')
GROUP BY ds.city
ORDER BY sales_amount ASC, ds.city ASC
LIMIT 1
```
- 结果对象（前 1 行，完整结果见 `turn_details.json`）：
```json
[
  {
    "city": "南京",
    "sales_amount": 1194154.58
  }
]
```
- 本轮 LLM 调用 3 次，Token 8162

**客观检查：**
- 首轮 Top5 与独立参考一致：True
- 第二轮返回城市/销售额：南京 / 1194154.58；匹配参考最低城市：True
- 改写文本显式引用参考城市：True；引用实体均为首轮真实结果：True
- 时间范围保持 2026-03：True；指标口径：order_level → order_level

## 3.2 v3_018
- session_id：`goldv2-directed_query_rewrite_v2_20261224_02-v3_018-a2d7b9ab15`
### 第 1 轮
- 原始问题：2026年1月的销售额相比2025年1月是增长还是下降？
- 改写后问题：2026年1月的销售额相比2025年1月是增长还是下降？
- 改写状态：`passthrough`；引用 turn_id：`None`；引用实体数：0；query_rewritten 事件：无
- 本轮结果摘要：原始行数 1，保留实体 1，截断=False，完整性=complete，未知项=['time_ranges', 'time_ranges_multiple_windows']，时间范围=[]
- 指标口径契约：[{"metric_key": "sales_amount", "implementation_key": "order_level", "measure_ref": "fact_order.pay_amount"}]
- SQL 语义校验：`passed`；纠错次数：1；执行状态：`EXECUTED`；结果行数：1
- 实际 SQL：
```sql
WITH monthly_sales AS (
    SELECT
        DATE_FORMAT(pay_time, '%Y-%m') AS month,
        SUM(pay_amount) AS sales_amount
    FROM fact_order
    WHERE order_status = '已完成'
      AND (
          (pay_time >= '2025-01-01 00:00:00' AND pay_time < '2025-02-01 00:00:00')
          OR
          (pay_time >= '2026-01-01 00:00:00' AND pay_time < '2026-02-01 00:00:00')
      )
    GROUP BY DATE_FORMAT(pay_time, '%Y-%m')
)
SELECT
    COALESCE(SUM(CASE WHEN month = '2026-01' THEN sales_amount END), 0) AS sales_2026_01,
    COALESCE(SUM(CASE WHEN month = '2025-01' THEN sales_amount END), 0) AS sales_2025_01,
    CASE
        WHEN COALESCE(SUM(CASE WHEN month = '2026-01' THEN sales_amount END), 0)
           > COALESCE(SUM(CASE WHEN month = '2025-01' THEN sales_amount END), 0) THEN '增长'
        WHEN COALESCE(SUM(CASE WHEN month = '2026-01' THEN sales_amount END), 0)
           < COALESCE(SUM(CASE WHEN month = '2025-01' THEN sales_amount END), 0) THEN '下降'
        ELSE '持平'
    END AS trend
FROM monthly_sales
```
- 结果对象（前 1 行，完整结果见 `turn_details.json`）：
```json
[
  {
    "sales_2026_01": 19765292.38,
    "sales_2025_01": 23388737.48,
    "trend": "下降"
  }
]
```
- 本轮 LLM 调用 3 次，Token 11280

### 第 2 轮
- 原始问题：那2026年2月呢？
- 改写后问题：2026年2月的销售额相比2025年2月是增长还是下降？
- 改写状态：`rewritten`；引用 turn_id：`turn_41bdff2fa60d`；引用实体数：0；query_rewritten 事件：有
- 本轮结果摘要：原始行数 1，保留实体 1，截断=False，完整性=complete，未知项=['time_ranges', 'time_ranges_multiple_windows']，时间范围=[]
- 指标口径契约：[{"metric_key": "sales_amount", "implementation_key": "order_level", "measure_ref": "fact_order.pay_amount"}]
- SQL 语义校验：`passed`；纠错次数：0；执行状态：`EXECUTED`；结果行数：1
- 实际 SQL：
```sql
WITH base AS (
  SELECT
    COALESCE(SUM(CASE WHEN pay_time >= '2025-02-01' AND pay_time < '2025-03-01' THEN pay_amount END), 0) AS sales_2025_02,
    COALESCE(SUM(CASE WHEN pay_time >= '2026-02-01' AND pay_time < '2026-03-01' THEN pay_amount END), 0) AS sales_2026_02
  FROM fact_order
  WHERE order_status = '已完成'
    AND (
      (pay_time >= '2025-02-01' AND pay_time < '2025-03-01')
      OR (pay_time >= '2026-02-01' AND pay_time < '2026-03-01')
    )
)
SELECT
  CASE
    WHEN sales_2026_02 > sales_2025_02 THEN '增长'
    WHEN sales_2026_02 < sales_2025_02 THEN '下降'
    ELSE '持平'
  END AS trend,
  sales_2025_02,
  sales_2026_02,
  CASE
    WHEN sales_2025_02 = 0 THEN NULL
    ELSE ROUND((sales_2026_02 - sales_2025_02) / sales_2025_02 * 100, 2)
  END AS yoy_change_pct
FROM base
```
- 结果对象（前 1 行，完整结果见 `turn_details.json`）：
```json
[
  {
    "trend": "增长",
    "sales_2025_02": 21370792.14,
    "sales_2026_02": 21752050.45,
    "yoy_change_pct": 1.78
  }
]
```
- 本轮 LLM 调用 3 次，Token 7655

**客观检查：**
- 首轮 1 月数值与独立参考一致：True；第二轮 2 月数值一致：True
- 第二轮趋势：增长（参考：增长）
- 改写同步切换两期：True；SQL 同步切换两期：True；未沿用 1 月窗口：True
- 指标口径：order_level → order_level

## 3.3 v3_029
- session_id：`goldv2-directed_query_rewrite_v2_20261224_02-v3_029-5387d2ce70`
### 第 1 轮
- 原始问题：2026年各大区销售额排名前三的商品类目分别是什么？
- 改写后问题：2026年各大区销售额排名前三的商品类目分别是什么？
- 改写状态：`passthrough`；引用 turn_id：`None`；引用实体数：0；query_rewritten 事件：无
- 本轮结果摘要：原始行数 15，保留实体 15，截断=False，完整性=complete，未知项=[]，时间范围=[{"column": "fo.pay_time", "source": "sql", "start": "2026-01-01 00:00:00", "start_inclusive": true, "end": "2027-01-01 00:00:00", "end_inclusive": false}]
- 指标口径契约：[{"metric_key": "sales_amount", "implementation_key": "product_level", "measure_ref": "fact_order_detail.total_sales_amount"}]
- SQL 语义校验：`passed`；纠错次数：0；执行状态：`EXECUTED`；结果行数：15
- 实际 SQL：
```sql
WITH category_sales AS (
  SELECT
    ds.region AS region,
    dp.category_level1 AS category_level1,
    SUM(fod.total_sales_amount) AS sales_amount
  FROM fact_order_detail fod
  JOIN fact_order fo ON fod.order_sn = fo.order_sn
  JOIN dim_product dp ON fod.product_id = dp.product_id
  JOIN dim_store ds ON fo.store_id = ds.store_id
  WHERE fo.order_status = '已完成'
    AND fo.pay_time >= '2026-01-01 00:00:00'
    AND fo.pay_time < '2027-01-01 00:00:00'
  GROUP BY ds.region, dp.category_level1
),
ranked AS (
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
FROM ranked
WHERE rn <= 3
ORDER BY region, rn
```
- 结果对象（前 5 行，完整结果见 `turn_details.json`）：
```json
[
  {
    "大区": "华东",
    "商品类目": "手机数码",
    "销售额": 30746874.04,
    "排名": 1
  },
  {
    "大区": "华东",
    "商品类目": "家用电器",
    "销售额": 22013827.1,
    "排名": 2
  },
  {
    "大区": "华东",
    "商品类目": "运动户外",
    "销售额": 6678636.66,
    "排名": 3
  },
  {
    "大区": "华中",
    "商品类目": "手机数码",
    "销售额": 27656063.86,
    "排名": 1
  },
  {
    "大区": "华中",
    "商品类目": "家用电器",
    "销售额": 20584974.83,
    "排名": 2
  }
]
```
- 本轮 LLM 调用 2 次，Token 6476

### 第 2 轮
- 原始问题：那这些类目相比2025年同期增长了多少？
- 改写后问题：请查询2026年各大区销售额排名前三的商品类目组合（即华东-手机数码、华东-家用电器、华东-运动户外、华中-手机数码、华中-家用电器、华中-运动户外、华北-手机数码、华北-家用电器、华北-运动户外、华南-手机数码、华南-家用电器、华南-运动户外、华西-手机数码、华西-家用电器、华西-运动户外）的销售额，并分别与2025年同期销售额相比，计算增长了多少。
- 改写状态：`rewritten`；引用 turn_id：`turn_b0136f5dce49`；引用实体数：15；query_rewritten 事件：有
- 本轮结果摘要：原始行数 15，保留实体 15，截断=False，完整性=complete，未知项=['time_ranges', 'time_ranges_multiple_windows']，时间范围=[]
- 指标口径契约：[{"metric_key": "sales_amount", "implementation_key": "product_level", "measure_ref": "fact_order_detail.total_sales_amount"}]
- SQL 语义校验：`passed`；纠错次数：0；执行状态：`EXECUTED`；结果行数：15
- 实际 SQL：
```sql
WITH sales_by_region_category AS (
    SELECT
        dim_store.region,
        dim_product.category_level1,
        SUM(
            CASE
                WHEN fact_order.pay_time >= '2026-01-01 00:00:00'
                 AND fact_order.pay_time < '2027-01-01 00:00:00'
                THEN fact_order_detail.total_sales_amount
                ELSE 0
            END
        ) AS sales_2026,
        SUM(
            CASE
                WHEN fact_order.pay_time >= '2025-01-01 00:00:00'
                 AND fact_order.pay_time < '2026-01-01 00:00:00'
                THEN fact_order_detail.total_sales_amount
                ELSE 0
            END
        ) AS sales_2025
    FROM fact_order_detail
    INNER JOIN fact_order
        ON fact_order_detail.order_sn = fact_order.order_sn
    INNER JOIN dim_product
        ON fact_order_detail.product_id = dim_product.product_id
    INNER JOIN dim_store
        ON fact_order.store_id = dim_store.store_id
    WHERE fact_order.order_status = '已完成'
      AND fact_order.pay_time >= '2025-01-01 00:00:00'
      AND fact_order.pay_time < '2027-01-01 00:00:00'
      AND dim_store.region IN ('华东', '华中', '华北', '华南', '华西')
      AND dim_product.category_level1 IN ('手机数码', '家用电器', '运动户外')
    GROUP BY
        dim_store.region,
        dim_product.category_level1
)
SELECT
    region AS 大区,
    category_level1 AS 商品类目,
    sales_2026 AS `2026年销售额`,
    sales_2025 AS `2025年同期销售额`,
    sales_2026 - sales_2025 AS `同比增长额`
FROM sales_by_region_category
ORDER BY
    region,
    FIELD(category_level1, '手机数码', '家用电器', '运动户外')
```
- 结果对象（前 5 行，完整结果见 `turn_details.json`）：
```json
[
  {
    "大区": "华东",
    "商品类目": "手机数码",
    "2026年销售额": 30746874.04,
    "2025年同期销售额": 34295264.71,
    "同比增长额": -3548390.67
  },
  {
    "大区": "华东",
    "商品类目": "家用电器",
    "2026年销售额": 22013827.1,
    "2025年同期销售额": 24615256.97,
    "同比增长额": -2601429.87
  },
  {
    "大区": "华东",
    "商品类目": "运动户外",
    "2026年销售额": 6678636.66,
    "2025年同期销售额": 7469480.13,
    "同比增长额": -790843.47
  },
  {
    "大区": "华中",
    "商品类目": "手机数码",
    "2026年销售额": 27656063.86,
    "2025年同期销售额": 28139116.97,
    "同比增长额": -483053.11
  },
  {
    "大区": "华中",
    "商品类目": "家用电器",
    "2026年销售额": 20584974.83,
    "2025年同期销售额": 20888746.58,
    "同比增长额": -303771.75
  }
]
```
- 本轮 LLM 调用 3 次，Token 14352

**客观检查：**
- 首轮 Top3 与完整自然年独立参考一致：True
- 第二轮增长额与完整自然年参考一致：True
- 第二轮时间窗：['2025-01-01 00:00:00', '2026-01-01 00:00:00', '2027-01-01 00:00:00']；自然年口径：True；YTD 口径：False
- 结构化引用：turn_id=turn_b0136f5dce49，引用实体 15 个，均为首轮真实组合：True
- 第二轮 SQL 是否重新计算 TopN：False；是否固定地域/类目集合：True
- 输出列：['大区', '商品类目', '2026年销售额', '2025年同期销售额', '同比增长额']；是否含同比增长率列：False
- 口径注意：本轮 2026 Top3 在每个大区均为 手机数码/家用电器/运动户外，15 个固定组合恰好等于 5 大区×3 类目；SQL 使用两个 IN 固定集合与 15 组合结果等价，单靠本数据集无法区分是否发生错误交叉匹配；多维度组合绑定验证由离线测试（test_entity_set_reference_preserves_multidim_combinations）覆盖。
- 指标口径：product_level → product_level

## 4. 业务歧义记录（v3_029 全年 vs YTD）
- 该规则尚未正式确认；不同运行采样到了不同窗口，分别记录、不强行判通过：
  - `directed_query_rewrite_v2_20261224_01`：YTD(2026-01-01..2026-12-25 / 2025-01-01..2025-12-25)，时间字面量=['2025-01-01 00:00:00', '2025-12-25 00:00:00', '2026-01-01 00:00:00', '2026-12-25 00:00:00']，改写=上述2026年各大区销售额排名前三的15个“大区-商品类目”组合（华东：手机数码、家用电器、运动户外；华中：手机数码、家用电器、运动户外；华北：手机数码、家用电器、运动户外；华南：手机数码、家用电器、运动户外；华西：手机数码、家用电器、运动户外），其销售额相比2025年同期分别增长了多少？，输出列=['大区', '商品类目', '2026年销售额', '2025年同期销售额', '同比增长额', '同比增长率(%)']
  - `directed_query_rewrite_v2_20261224_02`：full_natural_year(2026-01-01..2027-01-01 / 2025-01-01..2026-01-01)，时间字面量=['2025-01-01 00:00:00', '2026-01-01 00:00:00', '2027-01-01 00:00:00']，改写=请查询2026年各大区销售额排名前三的商品类目组合（即华东-手机数码、华东-家用电器、华东-运动户外、华中-手机数码、华中-家用电器、华中-运动户外、华北-手机数码、华北-家用电器、华北-运动户外、华南-手机数码、华南-家用电器、华南-运动户外、华西-手机数码、华西-家用电器、华西-运动户外）的销售额，并分别与2025年同期销售额相比，计算增长了多少。，输出列=['大区', '商品类目', '2026年销售额', '2025年同期销售额', '同比增长额']

## 5. 能力边界、局限与未决问题
- 三轮滑动窗口：仅保留最近 3 轮；更早轮次被淘汰后，跨轮引用无法恢复，会按“无历史”透传或需澄清。
- 摘要限制：默认单轮最多 30 个实体、≤4000 字符；截断时标记 `is_truncated=true`/`completeness_status=truncated`，Prompt 要求不可伪造缺失实体，引用不确定时请求澄清。
- 时间/过滤提取：仅确定性提取单区间时间比较、BETWEEN、YEAR(col)=yyyy 与字符串等值/IN；OR 多窗口或复杂表达式标记为 `unknown_items`（如 `time_ranges_multiple_windows`），不做复杂 SQL 解析。
- v3_029 第二轮返回同比增长额但未输出同比增长率列；是否必须在“增长了多少”中返回增长率需结合业务口径确认。
- v3_029 第二轮使用 `region IN (5) AND category_level1 IN (3)` 固定集合，因本数据集各大区 Top3 类目相同，结果与 15 组合等价；结构上等价于固定 15 组合，但单靠该数据集无法区分错误交叉匹配，已由离线测试覆盖组合绑定。
- 未正式金标 SQL/标准结果（阶段二未开始），本报告只做执行、口径与独立参考对账，不输出 Execution Accuracy。

## 6. 结论
- 三个多轮用例 6/6 轮执行成功；改写节点每轮最多 1 次 LLM 调用，无额外摘要/校验调用；历史摘要均在真实查询后生成并回流。
- v3_017 引用上一轮 Top5 结果中的最低城市（南京）；v3_018 同步切换同比两期；v3_029 第二轮固定上一轮 15 个（大区-类目）组合并保持商品明细口径，未重新计算 TopN。
- 未观察到指标口径擅自切换；v3_029 全年/YTD 与增长率列属于业务规则待确认项，建议与阶段二金标确认一并决议。
