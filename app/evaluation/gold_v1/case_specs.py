# -*- coding: utf-8 -*-
"""Data-Agent 独立金标评测集 V1.0（20 条）的规格定义。

本模块只保存数据集定义，不参与生产 Graph，也不写入任何召回知识库。
所有 SQL 均基于当前 DW（dw-retail-v2）真实表结构与 `docs/业务指标口径.md` 口径编写。
"""

SALES_METRIC = (
    "销售额（sales_amount）：订单状态为“已完成”的订单实付金额之和，"
    "SUM(fact_order.pay_amount)；固定过滤 order_status = '已完成'；默认时间字段 pay_time；订单粒度，一单一行。"
)
ORDER_METRIC = (
    "订单数量（order_count）：订单状态为“已完成”的去重订单数，"
    "COUNT(DISTINCT fact_order.order_sn)；固定过滤 order_status = '已完成'；默认时间字段 pay_time。"
)
PRODUCT_SALES_METRIC = (
    "商品销售额：订单状态为“已完成”的订单商品明细销售额之和，"
    "SUM(fact_order_detail.total_sales_amount)；订单状态与支付时间条件通过 fact_order.order_sn 关联过滤。"
)

CASES = [
    # ==================== 基础指标查询（3） ====================
    {
        "case_id": "gold_v1_001",
        "category": "基础指标查询",
        "difficulty": "简单",
        "question": "2025年全年已完成订单的销售额是多少？",
        "conversation_history": [],
        "metric_definition": SALES_METRIC,
        "time_range": "2025-01-01 00:00:00 <= fact_order.pay_time < 2026-01-01 00:00:00（2025 自然年）",
        "dimensions": [],
        "filters": [
            "fact_order.order_status = '已完成'",
            "fact_order.pay_time >= '2025-01-01'",
            "fact_order.pay_time < '2026-01-01'",
        ],
        "aggregation_grain": "2025 年全周期汇总（单行）",
        "business_rules": [
            "只统计已完成订单，待付款、已发货、已退款、已取消均不计入",
            "使用订单实付金额 pay_amount，不使用 original_amount 或 fact_order_detail.total_sales_amount",
            "时间范围为左闭右开区间，pay_time 为支付时间",
        ],
        "expected_tables": ["fact_order"],
        "expected_columns": ["fact_order.pay_amount", "fact_order.order_status", "fact_order.pay_time"],
        "expected_enum_values": {"fact_order.order_status": ["已完成"]},
        "expected_sql": """SELECT
    ROUND(SUM(pay_amount), 2) AS sales_amount
FROM fact_order
WHERE order_status = '已完成'
  AND pay_time >= '2025-01-01'
  AND pay_time < '2026-01-01';""",
        "verification_sql": [
            """SELECT
    DATE_FORMAT(pay_time, '%Y-%m') AS month,
    ROUND(SUM(pay_amount), 2) AS sales_amount
FROM fact_order
WHERE order_status = '已完成'
  AND pay_time >= '2025-01-01'
  AND pay_time < '2026-01-01'
GROUP BY DATE_FORMAT(pay_time, '%Y-%m')
ORDER BY month;""",
        ],
        "verification_logic": (
            "分别取得 2025 年 12 个自然月的销售额（验证 SQL 按 DATE_FORMAT 月度聚合），"
            "在 Python 中用 Decimal 对 12 个月度值求和并四舍五入到 2 位小数，"
            "同时断言月份集合恰为 2025-01 至 2025-12，与参考 SQL 的单值结果比较。"
        ),
        "comparison_config": {
            "float_abs_tolerance": 0.01,
            "numeric_rounding": 2,
            "row_order_sensitive": False,
            "key_columns": [],
            "null_equals_zero": False,
            "notes": "单行单值比较；金额与原值差值绝对值 <= 0.01 视为一致。",
        },
        "review_notes": "确认“2025年全年”按 pay_time 自然年口径，且仅统计已完成订单的实付金额。",
    },
    {
        "case_id": "gold_v1_002",
        "category": "基础指标查询",
        "difficulty": "简单",
        "question": "2025年11月30日当天已完成订单的销售额是多少？",
        "conversation_history": [],
        "metric_definition": SALES_METRIC,
        "time_range": "2025-11-30 00:00:00 <= fact_order.pay_time < 2025-12-01 00:00:00（单日）",
        "dimensions": [],
        "filters": [
            "fact_order.order_status = '已完成'",
            "fact_order.pay_time >= '2025-11-30'",
            "fact_order.pay_time < '2025-12-01'",
        ],
        "aggregation_grain": "单日汇总（单行）",
        "business_rules": [
            "“当天”按 pay_time 的 [2025-11-30 00:00:00, 2025-12-01 00:00:00) 半开区间统计",
            "2025-12-01 00:00:00 及之后的订单不得计入",
            "只统计已完成订单",
        ],
        "expected_tables": ["fact_order"],
        "expected_columns": ["fact_order.pay_amount", "fact_order.order_status", "fact_order.pay_time"],
        "expected_enum_values": {"fact_order.order_status": ["已完成"]},
        "expected_sql": """SELECT
    ROUND(SUM(pay_amount), 2) AS sales_amount
FROM fact_order
WHERE order_status = '已完成'
  AND pay_time >= '2025-11-30'
  AND pay_time < '2025-12-01';""",
        "verification_sql": [
            """SELECT
    DATE(pay_time) AS pay_date,
    ROUND(SUM(pay_amount), 2) AS sales_amount
FROM fact_order
WHERE order_status = '已完成'
  AND pay_time >= '2025-11-29'
  AND pay_time < '2025-12-03'
GROUP BY DATE(pay_time)
ORDER BY pay_date;""",
        ],
        "verification_logic": (
            "取得 2025-11-29 至 2025-12-02 的逐日销售额，Python 只取 pay_date = 2025-11-30 的日值，"
            "并检查相邻日期 2025-12-01 也返回非零数值，确认日区间边界未把 12 月 1 日并入，也未漏掉 11 月 30 日。"
        ),
        "comparison_config": {
            "float_abs_tolerance": 0.01,
            "numeric_rounding": 2,
            "row_order_sensitive": False,
            "key_columns": [],
            "null_equals_zero": False,
            "notes": "单行单值比较；金额差值绝对值 <= 0.01 视为一致。",
        },
        "review_notes": "确认“当天”采用自然日半开区间口径，pay_time 为唯一时间字段。",
    },
    {
        "case_id": "gold_v1_003",
        "category": "基础指标查询",
        "difficulty": "中等",
        "question": "2026年11月已完成订单的平均订单金额是多少？",
        "conversation_history": [],
        "metric_definition": (
            "平均订单金额（平均支付订单金额）= 销售额 ÷ 订单数量；"
            "销售额 = SUM(fact_order.pay_amount)，订单数量 = COUNT(DISTINCT fact_order.order_sn)，"
            "两者均限定 order_status = '已完成'；结果保留 2 位小数。"
        ),
        "time_range": "2026-11-01 00:00:00 <= fact_order.pay_time < 2026-12-01 00:00:00（2026 年 11 月）",
        "dimensions": [],
        "filters": [
            "fact_order.order_status = '已完成'",
            "fact_order.pay_time >= '2026-11-01'",
            "fact_order.pay_time < '2026-12-01'",
        ],
        "aggregation_grain": "单月汇总（单行）",
        "business_rules": [
            "平均订单金额 = 销售额 / 订单数量，不是按用户维度的“人均消费”",
            "订单数量使用 COUNT(DISTINCT order_sn)，避免一单多明细时重复计数",
            "订单数量为 0 时分母不可用，使用 NULLIF 避免除零；本月数据非零",
        ],
        "expected_tables": ["fact_order"],
        "expected_columns": [
            "fact_order.pay_amount",
            "fact_order.order_sn",
            "fact_order.order_status",
            "fact_order.pay_time",
        ],
        "expected_enum_values": {"fact_order.order_status": ["已完成"]},
        "expected_sql": """SELECT
    ROUND(SUM(pay_amount), 2) AS sales_amount,
    COUNT(DISTINCT order_sn) AS order_count,
    ROUND(SUM(pay_amount) / NULLIF(COUNT(DISTINCT order_sn), 0), 2) AS avg_order_amount
FROM fact_order
WHERE order_status = '已完成'
  AND pay_time >= '2026-11-01'
  AND pay_time < '2026-12-01';""",
        "verification_sql": [
            """SELECT
    SUM(pay_amount) AS total_sales
FROM fact_order
WHERE order_status = '已完成'
  AND pay_time >= '2026-11-01'
  AND pay_time < '2026-12-01';""",
            """SELECT
    COUNT(DISTINCT order_sn) AS order_count
FROM fact_order
WHERE order_status = '已完成'
  AND pay_time >= '2026-11-01'
  AND pay_time < '2026-12-01';""",
        ],
        "verification_logic": (
            "分别查询分子（销售额合计）与分母（去重订单数）两个独立标量，"
            "在 Python 中用 Decimal 相除并四舍五入到 2 位小数，与参考 SQL 结果比较。"
        ),
        "comparison_config": {
            "float_abs_tolerance": 0.01,
            "numeric_rounding": 2,
            "row_order_sensitive": False,
            "key_columns": [],
            "null_equals_zero": False,
            "notes": "单行单值比较；比值差值绝对值 <= 0.01 视为一致。",
        },
        "review_notes": "确认“平均订单金额”口径为销售额÷已完成订单数（订单口径），而非用户人均消费。",
    },
    # ==================== 多维度聚合（4） ====================
    {
        "case_id": "gold_v1_004",
        "category": "多维度聚合",
        "difficulty": "简单",
        "question": "2025年每个月的已完成订单销售额分别是多少？请按月份从早到晚排列。",
        "conversation_history": [],
        "metric_definition": SALES_METRIC,
        "time_range": "2025-01-01 00:00:00 <= fact_order.pay_time < 2026-01-01 00:00:00（2025 自然年，按月分组）",
        "dimensions": ["月份（DATE_FORMAT(pay_time, '%Y-%m')，自然月）"],
        "filters": [
            "fact_order.order_status = '已完成'",
            "fact_order.pay_time >= '2025-01-01'",
            "fact_order.pay_time < '2026-01-01'",
        ],
        "aggregation_grain": "自然月（2025-01 至 2025-12，共 12 行）",
        "business_rules": [
            "月份按 pay_time 的自然月（YYYY-MM）划分",
            "时间范围限定 2025 年，结果按月份升序排列",
            "只统计已完成订单",
        ],
        "expected_tables": ["fact_order"],
        "expected_columns": ["fact_order.pay_time", "fact_order.pay_amount", "fact_order.order_status"],
        "expected_enum_values": {"fact_order.order_status": ["已完成"]},
        "expected_sql": """SELECT
    DATE_FORMAT(pay_time, '%Y-%m') AS month,
    ROUND(SUM(pay_amount), 2) AS sales_amount
FROM fact_order
WHERE order_status = '已完成'
  AND pay_time >= '2025-01-01'
  AND pay_time < '2026-01-01'
GROUP BY DATE_FORMAT(pay_time, '%Y-%m')
ORDER BY month ASC;""",
        "verification_sql": [
            """SELECT
    DATE(pay_time) AS pay_date,
    SUM(pay_amount) AS sales_amount
FROM fact_order
WHERE order_status = '已完成'
  AND pay_time >= '2025-01-01'
  AND pay_time < '2026-01-01'
GROUP BY DATE(pay_time)
ORDER BY pay_date;""",
        ],
        "verification_logic": (
            "先按日（DATE(pay_time)）取得 2025 年逐日销售额，再由 Python 取日期前 7 位作为月份分组键，"
            "用 Decimal 汇总各日金额并四舍五入到 2 位小数，按月份升序输出，与参考 SQL 的 12 行逐行比较。"
        ),
        "comparison_config": {
            "float_abs_tolerance": 0.01,
            "numeric_rounding": 2,
            "row_order_sensitive": True,
            "key_columns": ["month"],
            "null_equals_zero": False,
            "notes": "按 month 升序逐行比较，金额差值绝对值 <= 0.01 视为一致。",
        },
        "review_notes": "确认月度分组使用 pay_time 自然月，时间窗不包含 2024-12 与 2026-01。",
    },
    {
        "case_id": "gold_v1_005",
        "category": "多维度聚合",
        "difficulty": "中等",
        "question": "2026年各大区的销售额和订单数量分别是多少？请按销售额从高到低排序。",
        "conversation_history": [],
        "metric_definition": SALES_METRIC + " " + ORDER_METRIC,
        "time_range": "2026-01-01 00:00:00 <= fact_order.pay_time < 2027-01-01 00:00:00（2026 自然年）",
        "dimensions": ["大区（dim_store.region）"],
        "filters": [
            "fact_order.order_status = '已完成'",
            "fact_order.pay_time >= '2026-01-01'",
            "fact_order.pay_time < '2027-01-01'",
        ],
        "aggregation_grain": "大区（dim_store.region，5 个大区）",
        "business_rules": [
            "订单所属大区取 fact_order.store_id → dim_store.region",
            "销售额为订单实付金额 SUM(fact_order.pay_amount)，不得先关联明细表再求和导致重复累计",
            "订单数量为 COUNT(DISTINCT fact_order.order_sn)",
            "结果按销售额降序排列；华北与华西销售额非常接近（相差 131.01 元），需注意排序",
        ],
        "expected_tables": ["fact_order", "dim_store"],
        "expected_columns": [
            "fact_order.pay_amount",
            "fact_order.order_sn",
            "fact_order.order_status",
            "fact_order.pay_time",
            "fact_order.store_id",
            "dim_store.store_id",
            "dim_store.region",
        ],
        "expected_enum_values": {"fact_order.order_status": ["已完成"]},
        "expected_sql": """SELECT
    s.region AS region,
    ROUND(SUM(o.pay_amount), 2) AS sales_amount,
    COUNT(DISTINCT o.order_sn) AS order_count
FROM fact_order AS o
JOIN dim_store AS s ON o.store_id = s.store_id
WHERE o.order_status = '已完成'
  AND o.pay_time >= '2026-01-01'
  AND o.pay_time < '2027-01-01'
GROUP BY s.region
ORDER BY SUM(o.pay_amount) DESC;""",
        "verification_sql": [
            """SELECT
    s.store_id AS store_id,
    s.region AS region,
    SUM(o.pay_amount) AS store_sales,
    COUNT(DISTINCT o.order_sn) AS store_orders
FROM fact_order AS o
JOIN dim_store AS s ON o.store_id = s.store_id
WHERE o.order_status = '已完成'
  AND o.pay_time >= '2026-01-01'
  AND o.pay_time < '2027-01-01'
GROUP BY s.store_id, s.region;""",
        ],
        "verification_logic": (
            "先按门店粒度（store_id + region）取得 120 家门店的销售额与订单数，"
            "再由 Python 按 region 汇总门店销售额（Decimal 求和）、汇总门店订单数（一笔订单仅属于一个门店，可直接相加），"
            "四舍五入到 2 位后按销售额降序与参考 SQL 的 5 行比较。"
        ),
        "comparison_config": {
            "float_abs_tolerance": 0.01,
            "numeric_rounding": 2,
            "row_order_sensitive": True,
            "key_columns": ["region"],
            "null_equals_zero": False,
            "notes": "按销售额降序比较 region/sales_amount/order_count；金额差值绝对值 <= 0.01，订单数为整数需完全相等。",
        },
        "review_notes": "确认大区维度取门店维度表 dim_store.region；华北与华西销售额只差 131.01 元，需人工确认结果展示无误。",
    },
    {
        "case_id": "gold_v1_006",
        "category": "多维度聚合",
        "difficulty": "中等",
        "question": "2025年各会员等级的销售额分别是多少？请按销售额从高到低排序。",
        "conversation_history": [],
        "metric_definition": SALES_METRIC,
        "time_range": "2025-01-01 00:00:00 <= fact_order.pay_time < 2026-01-01 00:00:00（2025 自然年）",
        "dimensions": ["会员等级（dim_user.user_level）"],
        "filters": [
            "fact_order.order_status = '已完成'",
            "fact_order.pay_time >= '2025-01-01'",
            "fact_order.pay_time < '2026-01-01'",
        ],
        "aggregation_grain": "会员等级（dim_user.user_level，4 个等级）",
        "business_rules": [
            "订单的会员等级取 fact_order.user_id → dim_user.user_level（用户维表当前属性）",
            "订单与 dim_user 为多对一关联，不会放大订单行数",
            "只统计已完成订单；结果按销售额降序排列",
        ],
        "expected_tables": ["fact_order", "dim_user"],
        "expected_columns": [
            "fact_order.pay_amount",
            "fact_order.order_status",
            "fact_order.pay_time",
            "fact_order.user_id",
            "dim_user.user_id",
            "dim_user.user_level",
        ],
        "expected_enum_values": {
            "fact_order.order_status": ["已完成"],
            "dim_user.user_level": ["普通会员", "黄金会员", "白金会员", "钻石会员"],
        },
        "expected_sql": """SELECT
    u.user_level AS user_level,
    ROUND(SUM(o.pay_amount), 2) AS sales_amount
FROM fact_order AS o
JOIN dim_user AS u ON o.user_id = u.user_id
WHERE o.order_status = '已完成'
  AND o.pay_time >= '2025-01-01'
  AND o.pay_time < '2026-01-01'
GROUP BY u.user_level
ORDER BY SUM(o.pay_amount) DESC;""",
        "verification_sql": [
            """SELECT
    u.user_id AS user_id,
    u.user_level AS user_level,
    SUM(o.pay_amount) AS user_sales
FROM fact_order AS o
JOIN dim_user AS u ON o.user_id = u.user_id
WHERE o.order_status = '已完成'
  AND o.pay_time >= '2025-01-01'
  AND o.pay_time < '2026-01-01'
GROUP BY u.user_id, u.user_level;""",
        ],
        "verification_logic": (
            "先按用户粒度（user_id + user_level）聚合 2025 年销售额，再由 Python 按 user_level 汇总并四舍五入，"
            "按销售额降序与参考 SQL 的 4 行比较。"
        ),
        "comparison_config": {
            "float_abs_tolerance": 0.01,
            "numeric_rounding": 2,
            "row_order_sensitive": True,
            "key_columns": ["user_level"],
            "null_equals_zero": False,
            "notes": "按销售额降序比较 user_level/sales_amount。",
        },
        "review_notes": "确认会员等级取 dim_user 当前等级（非历史快照），且四个等级枚举与真实一致。",
    },
    {
        "case_id": "gold_v1_007",
        "category": "多维度聚合",
        "difficulty": "中等",
        "question": "2026年各渠道类型的销售额和订单数量分别是多少？请按销售额从高到低排序。",
        "conversation_history": [],
        "metric_definition": SALES_METRIC + " " + ORDER_METRIC,
        "time_range": "2026-01-01 00:00:00 <= fact_order.pay_time < 2027-01-01 00:00:00（2026 自然年）",
        "dimensions": ["渠道类型（dim_store.channel_type）"],
        "filters": [
            "fact_order.order_status = '已完成'",
            "fact_order.pay_time >= '2026-01-01'",
            "fact_order.pay_time < '2027-01-01'",
        ],
        "aggregation_grain": "渠道类型（dim_store.channel_type，4 类）",
        "business_rules": [
            "渠道类型取 order.store_id → dim_store.channel_type：线上自营、线上商城、线下旗舰店、线下加盟店",
            "订单数量必须使用 COUNT(DISTINCT order_sn)，不可与明细表关联后按明细行计数",
            "只统计已完成订单；结果按销售额降序排列",
        ],
        "expected_tables": ["fact_order", "dim_store"],
        "expected_columns": [
            "fact_order.pay_amount",
            "fact_order.order_sn",
            "fact_order.order_status",
            "fact_order.pay_time",
            "fact_order.store_id",
            "dim_store.store_id",
            "dim_store.channel_type",
        ],
        "expected_enum_values": {
            "fact_order.order_status": ["已完成"],
            "dim_store.channel_type": ["线上自营", "线上商城", "线下旗舰店", "线下加盟店"],
        },
        "expected_sql": """SELECT
    s.channel_type AS channel_type,
    ROUND(SUM(o.pay_amount), 2) AS sales_amount,
    COUNT(DISTINCT o.order_sn) AS order_count
FROM fact_order AS o
JOIN dim_store AS s ON o.store_id = s.store_id
WHERE o.order_status = '已完成'
  AND o.pay_time >= '2026-01-01'
  AND o.pay_time < '2027-01-01'
GROUP BY s.channel_type
ORDER BY SUM(o.pay_amount) DESC;""",
        "verification_sql": [
            """SELECT
    s.store_id AS store_id,
    s.channel_type AS channel_type,
    SUM(o.pay_amount) AS store_sales,
    COUNT(DISTINCT o.order_sn) AS store_orders
FROM fact_order AS o
JOIN dim_store AS s ON o.store_id = s.store_id
WHERE o.order_status = '已完成'
  AND o.pay_time >= '2026-01-01'
  AND o.pay_time < '2027-01-01'
GROUP BY s.store_id, s.channel_type;""",
        ],
        "verification_logic": (
            "先按门店粒度取得 2026 年每家门店的销售额和订单数，再由 Python 按 channel_type 汇总（销售额用 Decimal 求和，"
            "订单数直接相加，因为一笔订单只属于一家门店），按销售额降序与参考 SQL 比较。"
        ),
        "comparison_config": {
            "float_abs_tolerance": 0.01,
            "numeric_rounding": 2,
            "row_order_sensitive": True,
            "key_columns": ["channel_type"],
            "null_equals_zero": False,
            "notes": "按销售额降序比较 channel_type/sales_amount/order_count。",
        },
        "review_notes": "确认渠道类型使用 dim_store.channel_type 的实际枚举值，而不是按门店名称猜测线上/线下。",
    },
    # ==================== 多表关联查询（3） ====================
    {
        "case_id": "gold_v1_008",
        "category": "多表关联查询",
        "difficulty": "中等",
        "question": "2025年各一级类目商品的销售额分别是多少？请按销售额从高到低排序。",
        "conversation_history": [],
        "metric_definition": PRODUCT_SALES_METRIC,
        "time_range": "2025-01-01 00:00:00 <= fact_order.pay_time < 2026-01-01 00:00:00（2025 自然年）",
        "dimensions": ["一级类目（dim_product.category_level1）"],
        "filters": [
            "fact_order.order_status = '已完成'",
            "fact_order.pay_time >= '2025-01-01'",
            "fact_order.pay_time < '2026-01-01'",
        ],
        "aggregation_grain": "一级类目（dim_product.category_level1，5 个类目）",
        "business_rules": [
            "必须按 fact_order.order_sn = fact_order_detail.order_sn 关联订单与明细，再按 detail.product_id = dim_product.product_id 关联商品",
            "商品口径销售额使用 SUM(fact_order_detail.total_sales_amount)，不可对 fact_order.pay_amount 求和：一笔订单对应多条明细，会把订单实付金额重复累计",
            "订单状态与时间过滤必须来自 fact_order（明细表无 status/pay_time 字段）",
            "结果按商品销售额降序排列",
        ],
        "expected_tables": ["fact_order", "fact_order_detail", "dim_product"],
        "expected_columns": [
            "fact_order.order_sn",
            "fact_order.order_status",
            "fact_order.pay_time",
            "fact_order_detail.order_sn",
            "fact_order_detail.product_id",
            "fact_order_detail.total_sales_amount",
            "dim_product.product_id",
            "dim_product.category_level1",
        ],
        "expected_enum_values": {
            "fact_order.order_status": ["已完成"],
            "dim_product.category_level1": ["手机数码", "家用电器", "运动户外", "服装服饰", "食品饮料"],
        },
        "expected_sql": """SELECT
    p.category_level1 AS category_level1,
    ROUND(SUM(d.total_sales_amount), 2) AS product_sales_amount
FROM fact_order AS o
JOIN fact_order_detail AS d ON o.order_sn = d.order_sn
JOIN dim_product AS p ON d.product_id = p.product_id
WHERE o.order_status = '已完成'
  AND o.pay_time >= '2025-01-01'
  AND o.pay_time < '2026-01-01'
GROUP BY p.category_level1
ORDER BY SUM(d.total_sales_amount) DESC;""",
        "verification_sql": [
            """SELECT
    d.product_id AS product_id,
    ROUND(SUM(d.total_sales_amount), 2) AS product_sales
FROM fact_order_detail AS d
JOIN (
    SELECT DISTINCT order_sn
    FROM fact_order
    WHERE order_status = '已完成'
      AND pay_time >= '2025-01-01'
      AND pay_time < '2026-01-01'
) AS completed_orders ON completed_orders.order_sn = d.order_sn
GROUP BY d.product_id;""",
            "SELECT product_id, category_level1 FROM dim_product;",
        ],
        "verification_logic": (
            "验证路径不使用三表 JOIN：先用 DISTINCT 子查询取出 2025 年已完成订单号并半连接订单明细，聚合到 product_id，"
            "再单独取出 dim_product 的 product_id→category_level1 映射，由 Python 完成类目汇总并四舍五入到 2 位。"
            "该写法与参考 SQL 的 JOIN 方式不同，可独立发现重复累计或关联错误。"
        ),
        "comparison_config": {
            "float_abs_tolerance": 0.01,
            "numeric_rounding": 2,
            "row_order_sensitive": True,
            "key_columns": ["category_level1"],
            "null_equals_zero": False,
            "notes": "按销售额降序比较 category_level1/product_sales_amount。",
        },
        "review_notes": "确认“商品销售额”使用明细口径 total_sales_amount，且没有把订单实付金额按明细行重复累加。",
    },
    {
        "case_id": "gold_v1_009",
        "category": "多表关联查询",
        "difficulty": "中等",
        "question": "2025年各省份用户的已完成订单销售额分别是多少？请按销售额从高到低排序。",
        "conversation_history": [],
        "metric_definition": SALES_METRIC,
        "time_range": "2025-01-01 00:00:00 <= fact_order.pay_time < 2026-01-01 00:00:00（2025 自然年）",
        "dimensions": ["用户所在省份（dim_user.province）"],
        "filters": [
            "fact_order.order_status = '已完成'",
            "fact_order.pay_time >= '2025-01-01'",
            "fact_order.pay_time < '2026-01-01'",
        ],
        "aggregation_grain": "省份（dim_user.province，18 个省份）",
        "business_rules": [
            "省份取订单用户 dim_user.province（用户注册地），不是门店所在城市或省份",
            "fact_order → dim_user 通过 user_id 多对一关联，不放大订单行数",
            "只统计已完成订单；结果按销售额降序排列",
        ],
        "expected_tables": ["fact_order", "dim_user"],
        "expected_columns": [
            "fact_order.pay_amount",
            "fact_order.order_status",
            "fact_order.pay_time",
            "fact_order.user_id",
            "dim_user.user_id",
            "dim_user.province",
        ],
        "expected_enum_values": {"fact_order.order_status": ["已完成"]},
        "expected_sql": """SELECT
    u.province AS province,
    ROUND(SUM(o.pay_amount), 2) AS sales_amount
FROM fact_order AS o
JOIN dim_user AS u ON o.user_id = u.user_id
WHERE o.order_status = '已完成'
  AND o.pay_time >= '2025-01-01'
  AND o.pay_time < '2026-01-01'
GROUP BY u.province
ORDER BY SUM(o.pay_amount) DESC;""",
        "verification_sql": [
            """SELECT
    u.user_id AS user_id,
    u.province AS province,
    SUM(o.pay_amount) AS user_sales
FROM fact_order AS o
JOIN dim_user AS u ON o.user_id = u.user_id
WHERE o.order_status = '已完成'
  AND o.pay_time >= '2025-01-01'
  AND o.pay_time < '2026-01-01'
GROUP BY u.user_id, u.province;""",
        ],
        "verification_logic": (
            "先按用户粒度聚合 2025 年销售额（user_id + province），再由 Python 按 province 汇总并四舍五入到 2 位，"
            "按销售额降序与参考 SQL 的 18 行逐行比较。"
        ),
        "comparison_config": {
            "float_abs_tolerance": 0.01,
            "numeric_rounding": 2,
            "row_order_sensitive": True,
            "key_columns": ["province"],
            "null_equals_zero": False,
            "notes": "按销售额降序比较 province/sales_amount。",
        },
        "review_notes": "确认“省份”是用户维度属性 dim_user.province，而不是门店所在城市所属省份。",
    },
    {
        "case_id": "gold_v1_010",
        "category": "多表关联查询",
        "difficulty": "中等",
        "question": "2026年各促销类型的已完成订单销售额分别是多少？请按销售额从高到低排序。",
        "conversation_history": [],
        "metric_definition": SALES_METRIC,
        "time_range": "2026-01-01 00:00:00 <= fact_order.pay_time < 2027-01-01 00:00:00（2026 自然年）",
        "dimensions": ["促销类型（dim_promotion.promo_type）"],
        "filters": [
            "fact_order.order_status = '已完成'",
            "fact_order.pay_time >= '2026-01-01'",
            "fact_order.pay_time < '2027-01-01'",
        ],
        "aggregation_grain": "促销类型（dim_promotion.promo_type，4 类）",
        "business_rules": [
            "促销类型取 fact_order.promo_id → dim_promotion.promo_type：满减券、直降打折、无优惠、秒杀促销",
            "“无优惠”是 real 枚举值（promo_id = PRM001，对应未参加促销的订单），应作为一个分组保留，不能当作 NULL 过滤掉",
            "fact_order → dim_promotion 多对一关联，不放大订单",
            "只统计已完成订单；结果按销售额降序排列",
        ],
        "expected_tables": ["fact_order", "dim_promotion"],
        "expected_columns": [
            "fact_order.pay_amount",
            "fact_order.order_status",
            "fact_order.pay_time",
            "fact_order.promo_id",
            "dim_promotion.promo_id",
            "dim_promotion.promo_type",
        ],
        "expected_enum_values": {
            "fact_order.order_status": ["已完成"],
            "dim_promotion.promo_type": ["满减券", "直降打折", "无优惠", "秒杀促销"],
        },
        "expected_sql": """SELECT
    p.promo_type AS promo_type,
    ROUND(SUM(o.pay_amount), 2) AS sales_amount
FROM fact_order AS o
JOIN dim_promotion AS p ON o.promo_id = p.promo_id
WHERE o.order_status = '已完成'
  AND o.pay_time >= '2026-01-01'
  AND o.pay_time < '2027-01-01'
GROUP BY p.promo_type
ORDER BY SUM(o.pay_amount) DESC;""",
        "verification_sql": [
            """SELECT
    o.promo_id AS promo_id,
    SUM(o.pay_amount) AS promo_sales
FROM fact_order AS o
WHERE o.order_status = '已完成'
  AND o.pay_time >= '2026-01-01'
  AND o.pay_time < '2027-01-01'
GROUP BY o.promo_id;""",
            "SELECT promo_id, promo_type FROM dim_promotion;",
        ],
        "verification_logic": (
            "先按 promo_id 取得 8 个促销编号的销售额，再单独取出 dim_promotion 映射，由 Python 按 promo_type 汇总并四舍五入，"
            "按销售额降序与参考 SQL 比较；同时确认 promo_type='无优惠' 分组存在且未被丢弃。"
        ),
        "comparison_config": {
            "float_abs_tolerance": 0.01,
            "numeric_rounding": 2,
            "row_order_sensitive": True,
            "key_columns": ["promo_type"],
            "null_equals_zero": False,
            "notes": "按销售额降序比较 promo_type/sales_amount。",
        },
        "review_notes": "确认“无优惠”作为真实枚举值保留；若业务希望单独剔除无促销订单，需要另行确认。",
    },
    # ==================== 同比、环比计算（4） ====================
    {
        "case_id": "gold_v1_011",
        "category": "同比、环比计算",
        "difficulty": "中等",
        "question": "2026年11月的销售额相比2025年11月同比增长了多少？同比增长率是多少？",
        "conversation_history": [],
        "metric_definition": SALES_METRIC + " 同比变化金额 = 本期销售额 - 基期销售额；同比增长率 = (本期 - 基期) / 基期 × 100%。",
        "time_range": "本期 2026-11-01 <= pay_time < 2026-12-01；基期 2025-11-01 <= pay_time < 2025-12-01",
        "dimensions": [],
        "filters": [
            "fact_order.order_status = '已完成'",
            "本期 fact_order.pay_time >= '2026-11-01' AND pay_time < '2026-12-01'",
            "基期 fact_order.pay_time >= '2025-11-01' AND pay_time < '2025-12-01'",
        ],
        "aggregation_grain": "单月同比（单行）",
        "business_rules": [
            "同比基期为上年同月（2025-11），本期为 2026-11，两个窗口均为左闭右开自然月",
            "增长率 = (本期 - 基期) / 基期 × 100%，保留 2 位小数；下降为负值",
            "基期与本期均只统计已完成订单",
        ],
        "expected_tables": ["fact_order"],
        "expected_columns": ["fact_order.pay_amount", "fact_order.order_status", "fact_order.pay_time"],
        "expected_enum_values": {"fact_order.order_status": ["已完成"]},
        "expected_sql": """SELECT
    ROUND(cur.sales_amount, 2) AS current_sales_amount,
    ROUND(base.sales_amount, 2) AS base_sales_amount,
    ROUND(cur.sales_amount - base.sales_amount, 2) AS yoy_change_amount,
    ROUND((cur.sales_amount - base.sales_amount) * 100.0 / base.sales_amount, 2) AS yoy_growth_rate_pct,
    CASE
        WHEN cur.sales_amount > base.sales_amount THEN '增长'
        WHEN cur.sales_amount < base.sales_amount THEN '下降'
        ELSE '持平'
    END AS yoy_direction
FROM (
    SELECT SUM(pay_amount) AS sales_amount
    FROM fact_order
    WHERE order_status = '已完成'
      AND pay_time >= '2026-11-01'
      AND pay_time < '2026-12-01'
) AS cur
CROSS JOIN (
    SELECT SUM(pay_amount) AS sales_amount
    FROM fact_order
    WHERE order_status = '已完成'
      AND pay_time >= '2025-11-01'
      AND pay_time < '2025-12-01'
) AS base;""",
        "verification_sql": [
            """SELECT SUM(pay_amount) AS sales_amount
FROM fact_order
WHERE order_status = '已完成'
  AND pay_time >= '2026-11-01'
  AND pay_time < '2026-12-01';""",
            """SELECT SUM(pay_amount) AS sales_amount
FROM fact_order
WHERE order_status = '已完成'
  AND pay_time >= '2025-11-01'
  AND pay_time < '2025-12-01';""",
        ],
        "verification_logic": (
            "分别独立查询本期（2026-11）与基期（2025-11）销售额，在 Python 中用 Decimal 计算"
            "差值、增长率=(本期-基期)/基期×100%（四舍五入 2 位）及方向（增长/下降/持平），与参考 SQL 的 5 个字段比较。"
        ),
        "comparison_config": {
            "float_abs_tolerance": 0.01,
            "numeric_rounding": 2,
            "row_order_sensitive": False,
            "key_columns": [],
            "null_equals_zero": False,
            "notes": "单行比较 5 个字段；数值差值绝对值 <= 0.01，方向字符串需完全相等。",
        },
        "review_notes": "确认同比基期为 2025 年 11 月，增长率为负表示下降；请业务确认展示时是否带“下降 12.02%”表述。",
    },
    {
        "case_id": "gold_v1_012",
        "category": "同比、环比计算",
        "difficulty": "中等",
        "question": "2026年3月的销售额相比2026年2月环比增长了多少？环比增长率是多少？",
        "conversation_history": [],
        "metric_definition": SALES_METRIC + " 环比变化金额 = 本期销售额 - 上期销售额；环比增长率 = (本期 - 上期) / 上期 × 100%。",
        "time_range": "本期 2026-03-01 <= pay_time < 2026-04-01；上期 2026-02-01 <= pay_time < 2026-03-01",
        "dimensions": [],
        "filters": [
            "fact_order.order_status = '已完成'",
            "本期 fact_order.pay_time >= '2026-03-01' AND pay_time < '2026-04-01'",
            "上期 fact_order.pay_time >= '2026-02-01' AND pay_time < '2026-03-01'",
        ],
        "aggregation_grain": "单月环比（单行）",
        "business_rules": [
            "环比上期为上一个自然月（2026-02），本期为 2026-03",
            "增长率 = (本期 - 上期) / 上期 × 100%，保留 2 位小数",
            "两个月份窗口均只统计已完成订单，且不能遗漏月份最后一天或纳入下月首日",
        ],
        "expected_tables": ["fact_order"],
        "expected_columns": ["fact_order.pay_amount", "fact_order.order_status", "fact_order.pay_time"],
        "expected_enum_values": {"fact_order.order_status": ["已完成"]},
        "expected_sql": """SELECT
    ROUND(cur.sales_amount, 2) AS current_sales_amount,
    ROUND(base.sales_amount, 2) AS base_sales_amount,
    ROUND(cur.sales_amount - base.sales_amount, 2) AS mom_change_amount,
    ROUND((cur.sales_amount - base.sales_amount) * 100.0 / base.sales_amount, 2) AS mom_growth_rate_pct,
    CASE
        WHEN cur.sales_amount > base.sales_amount THEN '增长'
        WHEN cur.sales_amount < base.sales_amount THEN '下降'
        ELSE '持平'
    END AS mom_direction
FROM (
    SELECT SUM(pay_amount) AS sales_amount
    FROM fact_order
    WHERE order_status = '已完成'
      AND pay_time >= '2026-03-01'
      AND pay_time < '2026-04-01'
) AS cur
CROSS JOIN (
    SELECT SUM(pay_amount) AS sales_amount
    FROM fact_order
    WHERE order_status = '已完成'
      AND pay_time >= '2026-02-01'
      AND pay_time < '2026-03-01'
) AS base;""",
        "verification_sql": [
            """SELECT SUM(pay_amount) AS sales_amount
FROM fact_order
WHERE order_status = '已完成'
  AND pay_time >= '2026-03-01'
  AND pay_time < '2026-04-01';""",
            """SELECT SUM(pay_amount) AS sales_amount
FROM fact_order
WHERE order_status = '已完成'
  AND pay_time >= '2026-02-01'
  AND pay_time < '2026-03-01';""",
        ],
        "verification_logic": (
            "分别独立查询 2026-03 与 2026-02 两个月的销售额，在 Python 中用 Decimal 计算差额、"
            "增长率=(本期-上期)/上期×100%（四舍五入 2 位）及方向，与参考 SQL 的 5 个字段比较。"
        ),
        "comparison_config": {
            "float_abs_tolerance": 0.01,
            "numeric_rounding": 2,
            "row_order_sensitive": False,
            "key_columns": [],
            "null_equals_zero": False,
            "notes": "单行比较 5 个字段；数值差值绝对值 <= 0.01，方向字符串需完全相等。",
        },
        "review_notes": "确认环比基期为上一个自然月 2026-02，且 2026-02 为平年 28 天。",
    },
    {
        "case_id": "gold_v1_013",
        "category": "同比、环比计算",
        "difficulty": "中等",
        "question": "2026年第一季度已完成订单数量相比2025年第一季度同比增长了多少？同比增长率是多少？",
        "conversation_history": [],
        "metric_definition": ORDER_METRIC + " 同比变化量 = 本期订单数量 - 基期订单数量；同比增长率 = (本期 - 基期) / 基期 × 100%。",
        "time_range": "本期 2026-01-01 <= pay_time < 2026-04-01；基期 2025-01-01 <= pay_time < 2025-04-01",
        "dimensions": [],
        "filters": [
            "fact_order.order_status = '已完成'",
            "本期 fact_order.pay_time >= '2026-01-01' AND pay_time < '2026-04-01'",
            "基期 fact_order.pay_time >= '2025-01-01' AND pay_time < '2025-04-01'",
        ],
        "aggregation_grain": "自然季度同比（单行）",
        "business_rules": [
            "第一季度为自然季度 1 月 1 日至 3 月 31 日（pay_time < 4 月 1 日）",
            "订单数量使用 COUNT(DISTINCT order_sn)，不能使用订单明细行数或 COUNT(*)",
            "同比基期为上一年同季度",
        ],
        "expected_tables": ["fact_order"],
        "expected_columns": ["fact_order.order_sn", "fact_order.order_status", "fact_order.pay_time"],
        "expected_enum_values": {"fact_order.order_status": ["已完成"]},
        "expected_sql": """SELECT
    cur.order_count AS current_order_count,
    base.order_count AS base_order_count,
    cur.order_count - base.order_count AS yoy_change_orders,
    ROUND((cur.order_count - base.order_count) * 100.0 / base.order_count, 2) AS yoy_growth_rate_pct,
    CASE
        WHEN cur.order_count > base.order_count THEN '增长'
        WHEN cur.order_count < base.order_count THEN '下降'
        ELSE '持平'
    END AS yoy_direction
FROM (
    SELECT COUNT(DISTINCT order_sn) AS order_count
    FROM fact_order
    WHERE order_status = '已完成'
      AND pay_time >= '2026-01-01'
      AND pay_time < '2026-04-01'
) AS cur
CROSS JOIN (
    SELECT COUNT(DISTINCT order_sn) AS order_count
    FROM fact_order
    WHERE order_status = '已完成'
      AND pay_time >= '2025-01-01'
      AND pay_time < '2025-04-01'
) AS base;""",
        "verification_sql": [
            """SELECT COUNT(DISTINCT order_sn) AS order_count
FROM fact_order
WHERE order_status = '已完成'
  AND pay_time >= '2026-01-01'
  AND pay_time < '2026-04-01';""",
            """SELECT COUNT(DISTINCT order_sn) AS order_count
FROM fact_order
WHERE order_status = '已完成'
  AND pay_time >= '2025-01-01'
  AND pay_time < '2025-04-01';""",
        ],
        "verification_logic": (
            "分别查询 2026Q1 与 2025Q1 的去重订单数，在 Python 中用 Decimal 计算差值与增长率"
            "=(本期-基期)/基期×100%（四舍五入 2 位）及方向，与参考 SQL 的 5 个字段比较。"
        ),
        "comparison_config": {
            "float_abs_tolerance": 0.01,
            "numeric_rounding": 2,
            "row_order_sensitive": False,
            "key_columns": [],
            "null_equals_zero": False,
            "notes": "计数为整数需完全相等；增长率差值绝对值 <= 0.01；方向字符串需完全相等。",
        },
        "review_notes": "确认“第一季度”为自然季度 Q1（1-3月）；订单数量口径 COUNT(DISTINCT order_sn)。",
    },
    {
        "case_id": "gold_v1_014",
        "category": "同比、环比计算",
        "difficulty": "困难",
        "question": "2026年12月南昌新开业的4家门店，当月销售额相比2025年12月增长了多少？",
        "conversation_history": [],
        "metric_definition": SALES_METRIC + " 同比基期为 2025-12；基期为 0 或 NULL 时增长率不可计算，输出 NULL。",
        "time_range": "本期 2026-12-01 <= pay_time < 2027-01-01；基期 2025-12-01 <= pay_time < 2026-01-01",
        "dimensions": ["门店（南昌市、2026-12 开业的门店）"],
        "filters": [
            "dim_store.city = '南昌'",
            "dim_store.opened_date >= '2026-12-01'（筛选出 2026 年 12 月新开业的 S0117、S0118、S0119、S0120 共 4 家门店）",
            "fact_order.order_status = '已完成'",
            "本期 fact_order.pay_time >= '2026-12-01' AND pay_time < '2027-01-01'",
            "基期 fact_order.pay_time >= '2025-12-01' AND pay_time < '2026-01-01'",
        ],
        "aggregation_grain": "新开 4 家门店合计同比（单行）",
        "business_rules": [
            "“2026年12月南昌新开业的4家门店”限定 dim_store.city='南昌' 且 opened_date >= '2026-12-01'（实际为 2026-12-01 开业的 S0117-S0120）",
            "四家门店在 2025 年 12 月尚未开业，没有任何订单记录，基期 SUM(pay_amount) 返回 NULL，而不是 0 元销售额",
            "NULL 与 0 的业务含义不同：NULL=无数据/门店不存在，0=存在但销售额为 0；两者都不能直接作为除数",
            "分母为 NULL 或 0 时同比增长率输出 NULL，comparison_status 标记为“基期无数据”，不得显示为 0% 或 100%",
            "本期与基期都只统计已完成订单，门店属性取自 dim_store",
        ],
        "expected_tables": ["fact_order", "dim_store"],
        "expected_columns": [
            "fact_order.pay_amount",
            "fact_order.order_status",
            "fact_order.pay_time",
            "fact_order.store_id",
            "dim_store.store_id",
            "dim_store.city",
            "dim_store.opened_date",
        ],
        "expected_enum_values": {"fact_order.order_status": ["已完成"]},
        "expected_sql": """SELECT
    ROUND(cur.sales_amount, 2) AS current_sales_amount,
    base.sales_amount AS base_sales_amount,
    CASE
        WHEN base.sales_amount IS NULL OR base.sales_amount = 0 THEN NULL
        ELSE ROUND(cur.sales_amount - base.sales_amount, 2)
    END AS yoy_change_amount,
    CASE
        WHEN base.sales_amount IS NULL OR base.sales_amount = 0 THEN NULL
        ELSE ROUND((cur.sales_amount - base.sales_amount) * 100.0 / base.sales_amount, 2)
    END AS yoy_growth_rate_pct,
    CASE
        WHEN base.sales_amount IS NULL THEN '基期无数据'
        WHEN base.sales_amount = 0 THEN '基期销售额为0'
        ELSE '可计算'
    END AS comparison_status
FROM (
    SELECT SUM(o.pay_amount) AS sales_amount
    FROM fact_order AS o
    JOIN dim_store AS s ON o.store_id = s.store_id
    WHERE s.city = '南昌'
      AND s.opened_date >= '2026-12-01'
      AND o.order_status = '已完成'
      AND o.pay_time >= '2026-12-01'
      AND o.pay_time < '2027-01-01'
) AS cur
CROSS JOIN (
    SELECT SUM(o.pay_amount) AS sales_amount
    FROM fact_order AS o
    JOIN dim_store AS s ON o.store_id = s.store_id
    WHERE s.city = '南昌'
      AND s.opened_date >= '2026-12-01'
      AND o.order_status = '已完成'
      AND o.pay_time >= '2025-12-01'
      AND o.pay_time < '2026-01-01'
) AS base;""",
        "verification_sql": [
            """SELECT
    s.store_id AS store_id,
    s.store_name AS store_name,
    SUM(o.pay_amount) AS store_sales
FROM dim_store AS s
LEFT JOIN fact_order AS o
  ON o.store_id = s.store_id
 AND o.order_status = '已完成'
 AND o.pay_time >= '2026-12-01'
 AND o.pay_time < '2027-01-01'
WHERE s.city = '南昌'
  AND s.opened_date >= '2026-12-01'
GROUP BY s.store_id, s.store_name
ORDER BY s.store_id;""",
            """SELECT
    s.store_id AS store_id,
    COUNT(o.order_sn) AS order_count
FROM dim_store AS s
LEFT JOIN fact_order AS o
  ON o.store_id = s.store_id
 AND o.order_status = '已完成'
 AND o.pay_time >= '2025-12-01'
 AND o.pay_time < '2026-01-01'
WHERE s.city = '南昌'
  AND s.opened_date >= '2026-12-01'
GROUP BY s.store_id
ORDER BY s.store_id;""",
            """SELECT store_id, store_name, opened_date
FROM dim_store
WHERE city = '南昌'
  AND opened_date >= '2026-12-01'
ORDER BY store_id;""",
        ],
        "verification_logic": (
            "独立查询三组底层数据：① 4 家新店在 2026-12 的逐店销售额；② 4 家新店在 2025-12 的订单行数（期望全部为 0）；"
            "③ 4 家新店的 store_id/store_name/opened_date（确认恰为 S0117-S0120、开业日为 2026-12-01）。"
            "在 Python 中：本期 = 逐店销售额 Decimal 求和（4 家均有值）；基期 = 若所有店铺销售额均为 NULL（无订单）则为 None；"
            "基期 None 或 0 时，增长率与变化金额输出 None，comparison_status='基期无数据'，并断言基期订单数合计为 0。"
        ),
        "comparison_config": {
            "float_abs_tolerance": 0.01,
            "numeric_rounding": 2,
            "row_order_sensitive": False,
            "key_columns": [],
            "null_equals_zero": False,
            "notes": "基期销售额为 NULL 时必须保持 NULL；增长率必须为 NULL，禁止把 NULL 当作 0 计算。",
        },
        "review_notes": "重点人工确认：① 新店范围为南昌且 opened_date>=2026-12-01（共4家：S0117-S0120）；② 基期无数据（NULL）而非 0 元；③ 增长率返回 NULL 的业务展示规则。",
    },
    # ==================== 复杂筛选与排名（3） ====================
    {
        "case_id": "gold_v1_015",
        "category": "复杂筛选与排名",
        "difficulty": "中等",
        "question": "2025年销售额最高的5家门店是哪些？请按销售额从高到低排列。",
        "conversation_history": [],
        "metric_definition": SALES_METRIC,
        "time_range": "2025-01-01 00:00:00 <= fact_order.pay_time < 2026-01-01 00:00:00（2025 自然年）",
        "dimensions": ["门店（dim_store.store_name，按 store_id 分组）"],
        "filters": [
            "fact_order.order_status = '已完成'",
            "fact_order.pay_time >= '2025-01-01'",
            "fact_order.pay_time < '2026-01-01'",
        ],
        "aggregation_grain": "门店（store_id + store_name + channel_type + region），取销售额前 5",
        "business_rules": [
            "先按门店聚合 2025 年销售额，再按销售额降序取前 5 家",
            "排序必须带确定性规则：销售额 DESC，若并列按 store_name ASC（当前数据前 5 无并列）",
            "排名截断使用 LIMIT 5，返回行数为 5",
        ],
        "expected_tables": ["fact_order", "dim_store"],
        "expected_columns": [
            "fact_order.pay_amount",
            "fact_order.order_status",
            "fact_order.pay_time",
            "fact_order.store_id",
            "dim_store.store_id",
            "dim_store.store_name",
            "dim_store.channel_type",
            "dim_store.region",
        ],
        "expected_enum_values": {"fact_order.order_status": ["已完成"]},
        "expected_sql": """SELECT
    s.store_name AS store_name,
    s.channel_type AS channel_type,
    s.region AS region,
    ROUND(SUM(o.pay_amount), 2) AS sales_amount
FROM fact_order AS o
JOIN dim_store AS s ON o.store_id = s.store_id
WHERE o.order_status = '已完成'
  AND o.pay_time >= '2025-01-01'
  AND o.pay_time < '2026-01-01'
GROUP BY s.store_id, s.store_name, s.channel_type, s.region
ORDER BY SUM(o.pay_amount) DESC, s.store_name ASC
LIMIT 5;""",
        "verification_sql": [
            """SELECT
    s.store_id AS store_id,
    s.store_name AS store_name,
    s.channel_type AS channel_type,
    s.region AS region,
    SUM(o.pay_amount) AS store_sales
FROM fact_order AS o
JOIN dim_store AS s ON o.store_id = s.store_id
WHERE o.order_status = '已完成'
  AND o.pay_time >= '2025-01-01'
  AND o.pay_time < '2026-01-01'
GROUP BY s.store_id, s.store_name, s.channel_type, s.region;""",
        ],
        "verification_logic": (
            "先查询全部 120 家门店 2025 年销售额（未截断），在 Python 中按 (=金额 DESC, store_name ASC) 排序后取前 5，"
            "四舍五入到 2 位，与参考 SQL 的 LIMIT 5 结果逐行比较；可同时验证第 5 名与第 6 名的边界。"
        ),
        "comparison_config": {
            "float_abs_tolerance": 0.01,
            "numeric_rounding": 2,
            "row_order_sensitive": True,
            "key_columns": ["store_name"],
            "null_equals_zero": False,
            "notes": "按排名顺序逐行比较 store_name/channel_type/region/sales_amount。",
        },
        "review_notes": "确认 Top5 排序口径为销售额降序，并列时按门店名称升序兜底；实际数据无并列。",
    },
    {
        "case_id": "gold_v1_016",
        "category": "复杂筛选与排名",
        "difficulty": "困难",
        "question": "2025年订单量最多的10个城市是哪些？如果订单量相同，按城市名称升序排列。",
        "conversation_history": [],
        "metric_definition": ORDER_METRIC,
        "time_range": "2025-01-01 00:00:00 <= fact_order.pay_time < 2026-01-01 00:00:00（2025 自然年）",
        "dimensions": ["城市（dim_store.city）"],
        "filters": [
            "fact_order.order_status = '已完成'",
            "fact_order.pay_time >= '2025-01-01'",
            "fact_order.pay_time < '2026-01-01'",
        ],
        "aggregation_grain": "城市（dim_store.city，按订单数降序取前 10，带并列兜底）",
        "business_rules": [
            "订单量 = COUNT(DISTINCT fact_order.order_sn)，按订单门店 dim_store.city 分组",
            "并列规则：订单量相同时按城市名称升序；ROW_NUMBER() 产生唯一名次后取 <=10，保证结果恰好 10 行",
            "现实数据存在并列：石家庄与重庆均为 10300 单（第8/9名），厦门与成都均为 10297 单（第10/11名边界）；按城市名升序时厦门排第10进入结果、成都排第11被截断",
            "若业务要求“并列第10名均计入”，结果将包含 11 个城市，需人工确认采用哪一种排名口径",
        ],
        "expected_tables": ["fact_order", "dim_store"],
        "expected_columns": [
            "fact_order.order_sn",
            "fact_order.order_status",
            "fact_order.pay_time",
            "fact_order.store_id",
            "dim_store.store_id",
            "dim_store.city",
        ],
        "expected_enum_values": {"fact_order.order_status": ["已完成"]},
        "expected_sql": """WITH city_orders AS (
    SELECT
        s.city AS city,
        COUNT(DISTINCT o.order_sn) AS order_count
    FROM fact_order AS o
    JOIN dim_store AS s ON o.store_id = s.store_id
    WHERE o.order_status = '已完成'
      AND o.pay_time >= '2025-01-01'
      AND o.pay_time < '2026-01-01'
    GROUP BY s.city
),
ranked AS (
    SELECT
        city,
        order_count,
        ROW_NUMBER() OVER (ORDER BY order_count DESC, city ASC) AS rn
    FROM city_orders
)
SELECT city, order_count
FROM ranked
WHERE rn <= 10
ORDER BY rn;""",
        "verification_sql": [
            """SELECT
    s.city AS city,
    COUNT(DISTINCT o.order_sn) AS order_count
FROM fact_order AS o
JOIN dim_store AS s ON o.store_id = s.store_id
WHERE o.order_status = '已完成'
  AND o.pay_time >= '2025-01-01'
  AND o.pay_time < '2026-01-01'
GROUP BY s.city;""",
        ],
        "verification_logic": (
            "先查询全部 20 个城市的订单数（不截断），在 Python 中按 key=(-order_count, city) 排序后取前 10，"
            "与参考 SQL 的 10 行比较；同时检查第10/11名（厦门/成都）均为 10297 单，确认并列处理与城市名称升序规则一致。"
        ),
        "comparison_config": {
            "float_abs_tolerance": 0.01,
            "numeric_rounding": 2,
            "row_order_sensitive": True,
            "key_columns": ["city"],
            "null_equals_zero": False,
            "notes": "按排名顺序比较 city/order_count；订单数为整数需完全相等。",
        },
        "review_notes": "重点人工确认并列排名规则：厦门与成都同为 10297 单，按城市名称升序厦门进入前10；若采用 RANK/DENSE_RANK 允许并列，将返回 11 个城市，需业务确认。",
    },
    {
        "case_id": "gold_v1_017",
        "category": "复杂筛选与排名",
        "difficulty": "中等",
        "question": "2025年销售额超过1000万元的线下门店有哪些？",
        "conversation_history": [],
        "metric_definition": SALES_METRIC,
        "time_range": "2025-01-01 00:00:00 <= fact_order.pay_time < 2026-01-01 00:00:00（2025 自然年）",
        "dimensions": ["门店（dim_store.store_name）"],
        "filters": [
            "fact_order.order_status = '已完成'",
            "fact_order.pay_time >= '2025-01-01'",
            "fact_order.pay_time < '2026-01-01'",
            "dim_store.channel_type IN ('线下旗舰店', '线下加盟店')",
            "分组后 HAVING SUM(fact_order.pay_amount) > 10000000",
        ],
        "aggregation_grain": "门店（store_id + store_name + channel_type + region），过滤后输出",
        "business_rules": [
            "自然语言“线下门店”需映射到真实枚举：channel_type IN ('线下旗舰店', '线下加盟店')；不存在名为“线下”的 channel_type",
            "“超过1000万元”为严格大于 10000000（不是 >=）",
            "先用 HAVING 对门店聚合销售额过滤，再输出；当前数据没有任何线下门店超过该阈值，参考结果为空集（0 行）",
            "空结果表示“没有满足条件的门店”，不是 SQL 出错，也不能把空结果当作 0 家门店的门店列表填充",
        ],
        "expected_tables": ["fact_order", "dim_store"],
        "expected_columns": [
            "fact_order.pay_amount",
            "fact_order.order_status",
            "fact_order.pay_time",
            "fact_order.store_id",
            "dim_store.store_id",
            "dim_store.store_name",
            "dim_store.channel_type",
            "dim_store.region",
        ],
        "expected_enum_values": {
            "fact_order.order_status": ["已完成"],
            "dim_store.channel_type": ["线下旗舰店", "线下加盟店"],
        },
        "expected_sql": """SELECT
    s.store_name AS store_name,
    s.channel_type AS channel_type,
    s.region AS region,
    ROUND(SUM(o.pay_amount), 2) AS sales_amount
FROM fact_order AS o
JOIN dim_store AS s ON o.store_id = s.store_id
WHERE o.order_status = '已完成'
  AND o.pay_time >= '2025-01-01'
  AND o.pay_time < '2026-01-01'
  AND s.channel_type IN ('线下旗舰店', '线下加盟店')
GROUP BY s.store_id, s.store_name, s.channel_type, s.region
HAVING SUM(o.pay_amount) > 10000000
ORDER BY SUM(o.pay_amount) DESC, s.store_name ASC;""",
        "verification_sql": [
            """SELECT
    s.store_id AS store_id,
    s.store_name AS store_name,
    s.channel_type AS channel_type,
    s.region AS region,
    SUM(o.pay_amount) AS store_sales
FROM fact_order AS o
JOIN dim_store AS s ON o.store_id = s.store_id
WHERE o.order_status = '已完成'
  AND o.pay_time >= '2025-01-01'
  AND o.pay_time < '2026-01-01'
GROUP BY s.store_id, s.store_name, s.channel_type, s.region;""",
        ],
        "verification_logic": (
            "先查询全部 120 家门店 2025 年销售额，在 Python 中筛选 channel_type ∈ {'线下旗舰店','线下加盟店'} 且 "
            "store_sales > 10,000,000（严格大于），得到空列表 []；同时观察线下门店最高销售额（南京线下旗舰店5号店 3,466,222.34 元）远低于阈值，确认空结果合理。"
        ),
        "comparison_config": {
            "float_abs_tolerance": 0.01,
            "numeric_rounding": 2,
            "row_order_sensitive": True,
            "key_columns": [],
            "null_equals_zero": False,
            "notes": "期望结果为空列表 []（0 行）；空列表只能与空列表比较，不得用 0 或其他占位行替代。",
        },
        "review_notes": "确认“线下门店”枚举映射（线下旗舰店、线下加盟店）与 1000 万元严格大于阈值；空结果属于预期业务结果，需确认后续评测对空结果的判分口径。",
    },
    # ==================== 多轮追问（3） ====================
    {
        "case_id": "gold_v1_018",
        "category": "多轮追问",
        "difficulty": "中等",
        "question": "那每个月的订单量呢？",
        "conversation_history": [
            {"role": "user", "content": "2025年每个月的销售额分别是多少？"},
            {
                "role": "assistant",
                "content": "已按月份统计 2025 年已完成订单销售额，返回 2025-01 至 2025-12 共 12 个月的数据。",
            },
        ],
        "metric_definition": ORDER_METRIC + " 本轮追问继承上一轮的时间范围（2025 年）和月度分组粒度，仅将指标从销售额替换为订单数量。",
        "time_range": "2025-01-01 00:00:00 <= fact_order.pay_time < 2026-01-01 00:00:00（从上一轮继承的 2025 自然年）",
        "dimensions": ["月份（DATE_FORMAT(pay_time, '%Y-%m')，自然月）"],
        "filters": [
            "fact_order.order_status = '已完成'",
            "fact_order.pay_time >= '2025-01-01'",
            "fact_order.pay_time < '2026-01-01'",
        ],
        "aggregation_grain": "自然月（2025-01 至 2025-12，共 12 行）",
        "business_rules": [
            "问题改写结果：“2025年每个月的已完成订单数量分别是多少？”",
            "继承上一轮的时间范围 2025 年与月度粒度，不改变时间维度和过滤口径",
            "本轮指标切换为订单数量（COUNT(DISTINCT order_sn)），不是销售额",
            "月份按 pay_time 自然月分组，按月份升序排列",
        ],
        "expected_tables": ["fact_order"],
        "expected_columns": ["fact_order.order_sn", "fact_order.order_status", "fact_order.pay_time"],
        "expected_enum_values": {"fact_order.order_status": ["已完成"]},
        "expected_sql": """SELECT
    DATE_FORMAT(pay_time, '%Y-%m') AS month,
    COUNT(DISTINCT order_sn) AS order_count
FROM fact_order
WHERE order_status = '已完成'
  AND pay_time >= '2025-01-01'
  AND pay_time < '2026-01-01'
GROUP BY DATE_FORMAT(pay_time, '%Y-%m')
ORDER BY month ASC;""",
        "verification_sql": [
            """SELECT
    DATE(pay_time) AS pay_date,
    COUNT(DISTINCT order_sn) AS order_count
FROM fact_order
WHERE order_status = '已完成'
  AND pay_time >= '2025-01-01'
  AND pay_time < '2026-01-01'
GROUP BY DATE(pay_time)
ORDER BY pay_date;""",
        ],
        "verification_logic": (
            "先按自然日取得 2025 年每日去重订单数，再由 Python 按日期前 7 位汇总为月份（同一订单只有一个支付日，日间订单集合不会重复），"
            "输出 12 个月度订单数并与参考 SQL 逐行比较。"
        ),
        "comparison_config": {
            "float_abs_tolerance": 0.01,
            "numeric_rounding": 2,
            "row_order_sensitive": True,
            "key_columns": ["month"],
            "null_equals_zero": False,
            "notes": "按月份升序比较 month/order_count；订单数为整数需完全相等。",
        },
        "review_notes": "确认追问改写是否继承“2025年”“每月”上下文，并把指标正确切换为订单数量。",
    },
    {
        "case_id": "gold_v1_019",
        "category": "多轮追问",
        "difficulty": "中等",
        "question": "其中销售额最低的是哪个城市？销售额是多少？",
        "conversation_history": [
            {"role": "user", "content": "2026年3月销售额最高的5个城市是哪些？"},
            {
                "role": "assistant",
                "content": "2026年3月销售额前5的城市依次为：西安、广州、深圳、长沙、南京。",
            },
        ],
        "metric_definition": SALES_METRIC + " 本轮追问继承上一轮的时间范围（2026-03）和城市维度，并沿用上一轮 Top5 城市集合。",
        "time_range": "2026-03-01 00:00:00 <= fact_order.pay_time < 2026-04-01 00:00:00（从上一轮继承的 2026 年 3 月）",
        "dimensions": ["城市（dim_store.city）"],
        "filters": [
            "fact_order.order_status = '已完成'",
            "fact_order.pay_time >= '2026-03-01'",
            "fact_order.pay_time < '2026-04-01'",
            "继承上一轮 Top5 城市集合：西安、广州、深圳、长沙、南京（由销售额 DESC 取前 5 得到）",
        ],
        "aggregation_grain": "城市（先取 2026-03 销售额 Top5，再在 5 个城市中取销售额最低的 1 个）",
        "business_rules": [
            "问题改写结果：“2026年3月销售额最高的5个城市中，销售额最低的城市及其销售额是多少？”",
            "“其中”指上一轮返回的 Top5 城市集合，不能理解为全部 20 个城市中销售额最低的城市",
            "上一轮 Top5 排序规则：销售额 DESC，并列时城市名 ASC；本轮在 Top5 内部取销售额最低者（同样按销售额 ASC、城市名 ASC 兜底）",
            "继承时间范围 2026-03 和已完成订单口径",
        ],
        "expected_tables": ["fact_order", "dim_store"],
        "expected_columns": [
            "fact_order.pay_amount",
            "fact_order.order_status",
            "fact_order.pay_time",
            "fact_order.store_id",
            "dim_store.store_id",
            "dim_store.city",
        ],
        "expected_enum_values": {"fact_order.order_status": ["已完成"]},
        "expected_sql": """WITH city_sales AS (
    SELECT
        s.city AS city,
        SUM(o.pay_amount) AS sales_amount
    FROM fact_order AS o
    JOIN dim_store AS s ON o.store_id = s.store_id
    WHERE o.order_status = '已完成'
      AND o.pay_time >= '2026-03-01'
      AND o.pay_time < '2026-04-01'
    GROUP BY s.city
),
top5 AS (
    SELECT city, sales_amount
    FROM city_sales
    ORDER BY sales_amount DESC, city ASC
    LIMIT 5
)
SELECT
    city,
    ROUND(sales_amount, 2) AS sales_amount
FROM top5
ORDER BY sales_amount ASC, city ASC
LIMIT 1;""",
        "verification_sql": [
            """SELECT
    s.city AS city,
    SUM(o.pay_amount) AS sales_amount
FROM fact_order AS o
JOIN dim_store AS s ON o.store_id = s.store_id
WHERE o.order_status = '已完成'
  AND o.pay_time >= '2026-03-01'
  AND o.pay_time < '2026-04-01'
GROUP BY s.city;""",
        ],
        "verification_logic": (
            "先查询 2026-03 全部 20 个城市的销售额，Python 按 (=金额 DESC, 城市名 ASC) 取前 5，"
            "再在这 5 个城市中按 (=金额 ASC, 城市名 ASC) 取第 1 个，四舍五入到 2 位，与参考 SQL 比较；"
            "同时确认第 5 名（南京）与第 6 名（苏州）的边界，证明“其中”限定在 Top5 内。"
        ),
        "comparison_config": {
            "float_abs_tolerance": 0.01,
            "numeric_rounding": 2,
            "row_order_sensitive": False,
            "key_columns": ["city"],
            "null_equals_zero": False,
            "notes": "单行比较 city/sales_amount。",
        },
        "review_notes": "确认追问的“其中”限定为上一轮 Top5 城市；Top5 排序按销售额降序、城市名升序兜底。",
    },
    {
        "case_id": "gold_v1_020",
        "category": "多轮追问",
        "difficulty": "中等",
        "question": "那2026年2月呢？",
        "conversation_history": [
            {"role": "user", "content": "2026年1月的销售额相比2025年1月是增长还是下降？"},
            {
                "role": "assistant",
                "content": "下降。2026年1月销售额为19,765,292.38元，2025年1月为23,388,737.48元，同比减少3,623,445.10元，增长率为-15.49%。",
            },
        ],
        "metric_definition": SALES_METRIC + " 同比变化金额 = 本期销售额 - 基期销售额；同比增长率 = (本期 - 基期) / 基期 × 100%。",
        "time_range": "本期 2026-02-01 <= pay_time < 2026-03-01；基期 2025-02-01 <= pay_time < 2025-03-01（继承上一轮同比比较意图，月份切换为 2 月）",
        "dimensions": [],
        "filters": [
            "fact_order.order_status = '已完成'",
            "本期 fact_order.pay_time >= '2026-02-01' AND pay_time < '2026-03-01'",
            "基期 fact_order.pay_time >= '2025-02-01' AND pay_time < '2025-03-01'",
        ],
        "aggregation_grain": "单月同比（单行）",
        "business_rules": [
            "问题改写结果：“2026年2月的销售额相比2025年2月是增长还是下降？增长/下降了多少钱，增长率是多少？”",
            "继承上一轮的“同比比较”意图与指标（销售额），将本期月份从 2026年1月 切换为 2026年2月，基期相应为 2025年2月",
            "同比增长率 = (本期 - 基期)/基期×100%，保留 2 位小数；本期大于基期为“增长”，小于为“下降”",
            "两个月份窗口均为左闭右开自然月，只统计已完成订单",
        ],
        "expected_tables": ["fact_order"],
        "expected_columns": ["fact_order.pay_amount", "fact_order.order_status", "fact_order.pay_time"],
        "expected_enum_values": {"fact_order.order_status": ["已完成"]},
        "expected_sql": """SELECT
    ROUND(cur.sales_amount, 2) AS current_sales_amount,
    ROUND(base.sales_amount, 2) AS base_sales_amount,
    ROUND(cur.sales_amount - base.sales_amount, 2) AS yoy_change_amount,
    ROUND((cur.sales_amount - base.sales_amount) * 100.0 / base.sales_amount, 2) AS yoy_growth_rate_pct,
    CASE
        WHEN cur.sales_amount > base.sales_amount THEN '增长'
        WHEN cur.sales_amount < base.sales_amount THEN '下降'
        ELSE '持平'
    END AS yoy_direction
FROM (
    SELECT SUM(pay_amount) AS sales_amount
    FROM fact_order
    WHERE order_status = '已完成'
      AND pay_time >= '2026-02-01'
      AND pay_time < '2026-03-01'
) AS cur
CROSS JOIN (
    SELECT SUM(pay_amount) AS sales_amount
    FROM fact_order
    WHERE order_status = '已完成'
      AND pay_time >= '2025-02-01'
      AND pay_time < '2025-03-01'
) AS base;""",
        "verification_sql": [
            """SELECT SUM(pay_amount) AS sales_amount
FROM fact_order
WHERE order_status = '已完成'
  AND pay_time >= '2026-02-01'
  AND pay_time < '2026-03-01';""",
            """SELECT SUM(pay_amount) AS sales_amount
FROM fact_order
WHERE order_status = '已完成'
  AND pay_time >= '2025-02-01'
  AND pay_time < '2025-03-01';""",
        ],
        "verification_logic": (
            "分别独立查询 2026-02 与 2025-02 两个月的销售额，在 Python 中用 Decimal 计算差额、"
            "增长率=(本期-基期)/基期×100%（四舍五入 2 位）及方向，与参考 SQL 的 5 个字段比较。"
        ),
        "comparison_config": {
            "float_abs_tolerance": 0.01,
            "numeric_rounding": 2,
            "row_order_sensitive": False,
            "key_columns": [],
            "null_equals_zero": False,
            "notes": "单行比较 5 个字段；数值差值绝对值 <= 0.01，方向字符串需完全相等。",
        },
        "review_notes": "确认追问正确继承“同比比较”意图并把月份切换为 2026年2月 vs 2025年2月。",
    },
]
