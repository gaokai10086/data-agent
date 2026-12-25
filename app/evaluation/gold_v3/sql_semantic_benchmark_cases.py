"""SQL Semantic Validation V2.0 显式标注离线评测集。

用于计算错误检出率与正确 SQL 误拦截率：每个用例都有明确 label 与 expected_error_types，
不依赖真实 LLM、数据库或 SQL 执行是否成功。
"""
from __future__ import annotations

import copy
from typing import Any

from app.core.query_semantics.actual_contract import build_actual_query_contract
from app.core.query_semantics.query_contract import build_query_contract
from app.core.query_semantics.semantic_comparator import compare_query_semantics
from app.service.sql_semantic_validator import SqlSemanticValidator


def benchmark_tables() -> list[dict]:
    def col(name, role="dimension", type_="VARCHAR", description="", alias=None, examples=None):
        return {"name": name, "type": type_, "role": role, "description": description,
                "alias": alias or [], "examples": examples or []}
    return [
        {"name": "fact_order", "columns": [
            col("order_sn", "primary_key"), col("user_id", "foreign_key", "BIGINT"),
            col("store_id", "foreign_key", "BIGINT"), col("promo_id", "foreign_key", "BIGINT"),
            col("order_status", description="订单状态", alias=["订单状态"], examples=["已完成", "已取消"]),
            col("pay_time", "time", "DATETIME", "支付时间", ["支付时间"]),
            col("cancel_time", "time", "DATETIME", "取消时间", ["取消时间"]),
            col("pay_amount", "measure", "DECIMAL", "订单支付金额", ["订单金额"]),
            col("discount_amount", "measure", "DECIMAL", "优惠金额", ["优惠金额"]),
            col("total_item_quantity", "measure", "INT", "商品总件数", ["商品总件数"]),
        ]},
        {"name": "fact_order_detail", "columns": [
            col("detail_id", "primary_key", "BIGINT"), col("order_sn", "foreign_key"),
            col("product_id", "foreign_key", "BIGINT"),
            col("total_sales_amount", "measure", "DECIMAL", "商品销售额", ["商品销售额", "销售额"]),
            col("buy_quantity", "measure", "INT", "购买数量", ["购买数量"]),
            col("gross_profit", "measure", "DECIMAL", "毛利额", ["毛利额"]),
        ]},
        {"name": "dim_product", "columns": [
            col("product_id", "primary_key", "BIGINT"),
            col("product_name", description="商品名称", alias=["商品名称"]),
            col("category_level1", description="一级商品类目", alias=["一级类目", "一级商品类目", "一级商品", "商品类目"],
                examples=["手机数码", "家用电器", "电脑办公"]),
            col("category_level2", description="二级商品类目", alias=["二级类目"], examples=["智能手机"]),
            col("brand", description="品牌", alias=["品牌"], examples=["华为"]),
        ]},
        {"name": "dim_store", "columns": [
            col("store_id", "primary_key", "BIGINT"),
            col("channel_type", description="渠道类型", alias=["渠道类型"], examples=["线上", "线下"]),
            col("region", description="大区", alias=["大区", "区域", "销售大区"], examples=["华北", "华东", "华南"]),
            col("city", description="城市", alias=["城市"], examples=["北京", "上海"]),
        ]},
        {"name": "dim_promotion", "columns": [
            col("promo_id", "primary_key", "BIGINT"), col("promo_name", description="促销名称", alias=["促销名称"]),
            col("promo_type", description="促销类型", alias=["促销类型"], examples=["满减", "无优惠"]),
        ]},
        {"name": "dim_user", "columns": [
            col("user_id", "primary_key", "BIGINT"),
            col("user_level", description="会员等级", alias=["会员等级"], examples=["钻石会员", "普通会员"]),
        ]},
    ]


def benchmark_relations() -> list[dict]:
    return [
        {"source_table": "fact_order", "source_column": "store_id", "target_table": "dim_store",
         "target_column": "store_id", "cardinality": "MANY_TO_ONE"},
        {"source_table": "fact_order_detail", "source_column": "order_sn", "target_table": "fact_order",
         "target_column": "order_sn", "cardinality": "MANY_TO_ONE"},
        {"source_table": "fact_order_detail", "source_column": "product_id", "target_table": "dim_product",
         "target_column": "product_id", "cardinality": "MANY_TO_ONE"},
    ]


def benchmark_resolved_metrics() -> list[dict]:
    return [{
        "status": "resolved", "metric_key": "sales_amount", "name": "商品销售额",
        "implementation_key": "product_level", "definition": "商品明细销售额",
        "grain": "order_detail", "fact_table": "fact_order_detail",
        "measure_column": "total_sales_amount", "measure_ref": "fact_order_detail.total_sales_amount",
        "aggregation": "SUM", "formula": "SUM(fact_order_detail.total_sales_amount)",
        "time_column": "fact_order.pay_time",
        "filters": [{"column": "fact_order.order_status", "operator": "=", "value": "已完成"}],
        "dimensions": [{"column": "dim_product.category_level1", "name": "一级类目",
                        "aliases": ["一级类目", "一级商品类目", "一级商品", "商品类目"]}],
        "required_columns": [
            "fact_order_detail.total_sales_amount", "fact_order.pay_time", "fact_order.order_status",
            "fact_order_detail.order_sn", "dim_product.product_id", "dim_product.category_level1",
        ],
        "required_relations": benchmark_relations(),
    }]


REFERENCE_QUERY = "2025年华北地区各一级商品类目的销售额是多少？请按销售额从高到低排序。"
REFERENCE_METRICS = benchmark_resolved_metrics()
REFERENCE_RETRIEVED = [{"table_name": "dim_store", "column_name": "region", "value": "华北", "matched_text": "华北"}]
REFERENCE_SQL = (
    "SELECT dp.category_level1, SUM(fod.total_sales_amount) AS sales_amount "
    "FROM fact_order fo JOIN fact_order_detail fod ON fo.order_sn = fod.order_sn "
    "JOIN dim_product dp ON fod.product_id = dp.product_id JOIN dim_store ds ON fo.store_id = ds.store_id "
    "WHERE fo.order_status = '已完成' AND fo.pay_time >= '2025-01-01 00:00:00' "
    "AND fo.pay_time < '2026-01-01 00:00:00' AND ds.region = '华北' "
    "GROUP BY dp.category_level1 ORDER BY sales_amount DESC"
)

GROUP_TOPN_QUERY = "2026年各大区每个自然月商品销售额排名前三的一级类目"
GROUP_TOPN_SQL_TEMPLATE = (
    "WITH ranked AS (SELECT ds.region, DATE_FORMAT(fo.pay_time, '%Y-%m') AS month, dp.category_level1, "
    "SUM(fod.total_sales_amount) AS sales, {rank_fn} OVER (PARTITION BY ds.region, DATE_FORMAT(fo.pay_time, '%Y-%m') "
    "ORDER BY SUM(fod.total_sales_amount) DESC, dp.category_level1 ASC) AS rn "
    "FROM fact_order fo JOIN fact_order_detail fod ON fo.order_sn = fod.order_sn "
    "JOIN dim_product dp ON fod.product_id = dp.product_id JOIN dim_store ds ON fo.store_id = ds.store_id "
    "WHERE fo.order_status = '已完成' AND fo.pay_time >= '2026-01-01' AND fo.pay_time < '2027-01-01' "
    "GROUP BY ds.region, DATE_FORMAT(fo.pay_time, '%Y-%m'), dp.category_level1) "
    "SELECT region, month, category_level1, sales FROM ranked WHERE rn <= 3"
)

ENTITY_QUERY = "那这些类目相比2025年同期增长了多少？"
ENTITY_REWRITTEN = "2026年各大区排名前三的类目（华北-手机数码、华北-家用电器、华南-手机数码）相比2025年同期增长了多少？"
ENTITY_ROWS = [
    {"大区": "华北", "类目": "手机数码"},
    {"大区": "华北", "类目": "家用电器"},
    {"大区": "华南", "类目": "手机数码"},
]
ENTITY_SQL_EXACT = (
    "WITH base AS (SELECT ds.region, dp.category_level1, "
    "SUM(CASE WHEN fo.pay_time >= '2026-01-01' AND fo.pay_time < '2027-01-01' THEN fod.total_sales_amount END) AS s26, "
    "SUM(CASE WHEN fo.pay_time >= '2025-01-01' AND fo.pay_time < '2026-01-01' THEN fod.total_sales_amount END) AS s25 "
    "FROM fact_order fo JOIN fact_order_detail fod ON fo.order_sn=fod.order_sn "
    "JOIN dim_product dp ON fod.product_id=dp.product_id JOIN dim_store ds ON fo.store_id=ds.store_id "
    "WHERE fo.order_status='已完成' AND ((ds.region='华北' AND dp.category_level1='手机数码') "
    "OR (ds.region='华北' AND dp.category_level1='家用电器') OR (ds.region='华南' AND dp.category_level1='手机数码')) "
    "GROUP BY ds.region, dp.category_level1) SELECT region, category_level1, s26-s25 AS growth FROM base"
)
ENTITY_SQL_CROSS = ENTITY_SQL_EXACT.replace(
    "((ds.region='华北' AND dp.category_level1='手机数码') OR (ds.region='华北' AND dp.category_level1='家用电器') "
    "OR (ds.region='华南' AND dp.category_level1='手机数码'))",
    "(ds.region IN ('华北','华南') AND dp.category_level1 IN ('手机数码','家用电器'))",
)
ENTITY_SQL_MISSING = ENTITY_SQL_EXACT.replace(" OR (ds.region='华南' AND dp.category_level1='手机数码')", "")


def build_contract(kind: str, tables: list[dict] | None = None) -> dict:
    tables = tables if tables is not None else benchmark_tables()
    if kind == "reference":
        return build_query_contract(original_query=REFERENCE_QUERY, table_infos=tables,
                                    resolved_metrics=REFERENCE_METRICS, retrieved_values=REFERENCE_RETRIEVED)
    if kind == "reference_no_order":
        q = "2025年华北地区各一级商品类目的销售额是多少？"
        return build_query_contract(original_query=q, table_infos=tables,
                                    resolved_metrics=REFERENCE_METRICS, retrieved_values=REFERENCE_RETRIEVED)
    if kind == "group_topn":
        return build_query_contract(original_query=GROUP_TOPN_QUERY, table_infos=tables,
                                    resolved_metrics=REFERENCE_METRICS)
    if kind == "global_topn":
        q = "2026年销售额排名前5的一级类目"
        return build_query_contract(original_query=q, table_infos=tables,
                                    resolved_metrics=REFERENCE_METRICS)
    if kind == "entities":
        return build_query_contract(
            original_query=ENTITY_QUERY, rewritten_query=ENTITY_REWRITTEN,
            table_infos=tables, resolved_metrics=REFERENCE_METRICS, referenced_entities=ENTITY_ROWS,
        )
    if kind in {"year_between_date", "year_close_datetime"}:
        q = "2025年销售额是多少？"
        use_tables = copy.deepcopy(tables)
        if kind == "year_between_date":
            for table in use_tables:
                if table["name"] == "fact_order":
                    for column in table["columns"]:
                        if column["name"] == "pay_time":
                            column["type"] = "DATE"
        return build_query_contract(original_query=q, table_infos=use_tables)
    if kind == "multi_period":
        q = "2026年各一级类目销售额相比2025年同期增长了多少？"
        return build_query_contract(original_query=q, table_infos=tables,
                                    resolved_metrics=REFERENCE_METRICS)
    raise ValueError(f"unknown contract kind: {kind}")


def build_cases() -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []

    def add(cid, label, category, description, query, sql, contract_kind, expected_statuses,
            expected_error_types=None, tables=None, metric_sql=None):
        cases.append({
            "id": cid, "label": label, "category": category, "description": description,
            "query": query, "sql": sql, "contract_kind": contract_kind,
            "expected_statuses": expected_statuses,
            "expected_error_types": expected_error_types or [],
            "tables": tables, "metric_sql": metric_sql,
        })

    # ---- 正确 SQL 回归集（10 例） ----
    add("V01", "valid", "query_semantic", "v3_026 等价正确参考 SQL", REFERENCE_QUERY, REFERENCE_SQL,
        "reference", ["passed"])
    equivalent_sql = (
        "select p.category_level1 as c, sum(d.total_sales_amount) as total_sales "
        "from fact_order as o join fact_order_detail as d on o.order_sn=d.order_sn "
        "join dim_product as p on d.product_id=p.product_id join dim_store as s on o.store_id=s.store_id "
        "where s.region in ('华北') and o.order_status = '已完成' "
        "and o.pay_time < '2026-01-01' and o.pay_time >= '2025-01-01' "
        "group by p.category_level1 order by sum(d.total_sales_amount) desc, p.category_level1 asc"
    )
    add("V02", "valid", "query_semantic", "单值 IN、大小写、别名、AND 顺序、聚合表达式排序等价",
        REFERENCE_QUERY, equivalent_sql, "reference", ["passed"])
    date_tables = copy.deepcopy(benchmark_tables())
    for table in date_tables:
        if table["name"] == "fact_order":
            for column in table["columns"]:
                if column["name"] == "pay_time":
                    column["type"] = "DATE"
    between_date_sql = (
        "SELECT SUM(fo.pay_amount) FROM fact_order fo "
        "WHERE fo.pay_time BETWEEN '2025-01-01' AND '2025-12-31'"
    )
    add("V03", "valid", "query_semantic", "DATE 列 BETWEEN 整日范围等价于左闭右开",
        "2025年销售额是多少？", between_date_sql, "year_between_date", ["passed"], tables=date_tables)
    legal_cte_sql = (
        "WITH per_cat AS (SELECT ds.region AS region, dp.category_level1 AS category_level1, "
        "SUM(fod.total_sales_amount) AS amt FROM fact_order fo JOIN fact_order_detail fod ON fo.order_sn=fod.order_sn "
        "JOIN dim_product dp ON fod.product_id=dp.product_id JOIN dim_store ds ON fo.store_id=ds.store_id "
        "WHERE fo.order_status='已完成' AND fo.pay_time >= '2025-01-01' AND fo.pay_time < '2026-01-01' "
        "AND ds.region='华北' GROUP BY ds.region, dp.category_level1) "
        "SELECT category_level1, SUM(amt) AS sales FROM per_cat GROUP BY category_level1"
    )
    add("V04", "valid", "query_semantic", "合法 CTE 预聚合含中间额外分组但最终粒度正确",
        "2025年华北地区各一级商品类目的销售额是多少？", legal_cte_sql, "reference_no_order", ["passed"])
    add("V05", "valid", "query_semantic", "额外稳定次级排序允许",
        REFERENCE_QUERY, REFERENCE_SQL + ", dp.category_level1 ASC, dp.brand ASC", "reference", ["passed"])
    no_order_sql = REFERENCE_SQL.replace(" ORDER BY sales_amount DESC", "")
    add("V06", "valid", "query_semantic", "未要求排序时正确 SQL 不添加 ORDER BY",
        "2025年华北地区各一级商品类目的销售额是多少？", no_order_sql, "reference_no_order", ["passed"])
    multi_sql = (
        "SELECT dp.category_level1, SUM(CASE WHEN fo.pay_time >= '2026-01-01' AND fo.pay_time < '2027-01-01' "
        "THEN fod.total_sales_amount END) AS s26, SUM(CASE WHEN fo.pay_time >= '2025-01-01' AND fo.pay_time < '2026-01-01' "
        "THEN fod.total_sales_amount END) AS s25 FROM fact_order fo JOIN fact_order_detail fod ON fo.order_sn=fod.order_sn "
        "JOIN dim_product dp ON fod.product_id=dp.product_id WHERE fo.order_status='已完成' GROUP BY dp.category_level1"
    )
    add("V07", "valid", "query_semantic", "多周期同比保守标 not_verified 而不是误报失败",
        "2026年各一级类目销售额相比2025年同期增长了多少？", multi_sql, "multi_period", ["not_verified"])
    close_bound_sql = (
        "SELECT SUM(fo.pay_amount) FROM fact_order fo "
        "WHERE fo.pay_time >= '2025-01-01' AND fo.pay_time <= '2025-12-31 23:59:59'"
    )
    add("V08", "valid", "query_semantic", "DATETIME 秒级闭区间末边界无法严格证明，标 not_verified",
        "2025年销售额是多少？", close_bound_sql, "year_close_datetime", ["not_verified"])
    add("V09", "valid", "query_semantic", "历史引用实体 OR 组合精确匹配",
        ENTITY_QUERY, ENTITY_SQL_EXACT, "entities", ["not_verified"])
    tuple_sql = ENTITY_SQL_EXACT.replace(
        "((ds.region='华北' AND dp.category_level1='手机数码') OR (ds.region='华北' AND dp.category_level1='家用电器') "
        "OR (ds.region='华南' AND dp.category_level1='手机数码'))",
        "(ds.region, dp.category_level1) IN (('华北','手机数码'),('华北','家用电器'),('华南','手机数码'))",
    )
    add("V10", "valid", "query_semantic", "历史引用实体元组 IN 等价写法",
        ENTITY_QUERY, tuple_sql, "entities", ["not_verified"])

    # ---- 明确语义错误注入集（20 例） ----
    wrong_field_sql = REFERENCE_SQL.replace("SUM(fod.total_sales_amount)", "SUM(fo.pay_amount)")
    add("E01", "error", "metric_semantic", "错误指标字段（订单金额替代商品明细销售额）",
        REFERENCE_QUERY, wrong_field_sql, "reference", ["failed"], ["METRIC_GRAIN_MISMATCH"], metric_sql=wrong_field_sql)
    wrong_agg_sql = REFERENCE_SQL.replace("SUM(fod.total_sales_amount)", "AVG(fod.total_sales_amount)")
    add("E02", "error", "metric_semantic", "错误聚合方式（AVG 替代 SUM）",
        REFERENCE_QUERY, wrong_agg_sql, "reference", ["failed"], ["METRIC_AGGREGATION_MISMATCH"], metric_sql=wrong_agg_sql)
    wrong_year_sql = REFERENCE_SQL.replace("2026-01-01", "2027-01-01").replace("2025-01-01", "2026-01-01")
    add("E03", "error", "query_semantic", "错误年份范围", REFERENCE_QUERY, wrong_year_sql, "reference",
        ["failed"], ["TIME_RANGE_MISMATCH"])
    add("E04", "error", "query_semantic", "错误指标时间字段", REFERENCE_QUERY,
        REFERENCE_SQL.replace("fo.pay_time", "fo.cancel_time"), "reference", ["failed"], ["TIME_RANGE_MISMATCH"])
    add("E05", "error", "query_semantic", "错误地区筛选值", REFERENCE_QUERY,
        REFERENCE_SQL.replace("ds.region = '华北'", "ds.region = '华东'"), "reference",
        ["failed"], ["FILTER_VALUE_MISMATCH"])
    add("E06", "error", "query_semantic", "遗漏必需地区筛选", REFERENCE_QUERY,
        REFERENCE_SQL.replace(" AND ds.region = '华北'", ""), "reference", ["failed"], ["REQUIRED_FILTER_MISSING"])
    add("E07", "error", "query_semantic", "未经允许的额外渠道筛选", REFERENCE_QUERY,
        REFERENCE_SQL.replace("AND ds.region = '华北'", "AND ds.region = '华北' AND ds.channel_type = '线上'"),
        "reference", ["failed"], ["UNEXPECTED_FILTER_RESTRICTION"])
    add("E08", "error", "query_semantic", "错误分组维度（二级类目）", REFERENCE_QUERY,
        REFERENCE_SQL.replace("category_level1", "category_level2"), "reference", ["failed"], ["GROUP_BY_MISMATCH"])
    extra_group_sql = REFERENCE_SQL.replace(
        "SELECT dp.category_level1, SUM", "SELECT dp.category_level1, dp.category_level2, SUM"
    ).replace("GROUP BY dp.category_level1", "GROUP BY dp.category_level1, dp.category_level2")
    add("E09", "error", "query_semantic", "额外分组维度改变最终粒度", REFERENCE_QUERY,
        extra_group_sql, "reference", ["failed"], ["GROUP_BY_MISMATCH"])
    add("E10", "error", "query_semantic", "错误排序方向", REFERENCE_QUERY,
        REFERENCE_SQL.replace("ORDER BY sales_amount DESC", "ORDER BY sales_amount ASC"), "reference",
        ["failed"], ["ORDER_DIRECTION_MISMATCH"])
    add("E11", "error", "query_semantic", "缺少用户要求排序", REFERENCE_QUERY,
        REFERENCE_SQL.replace(" ORDER BY sales_amount DESC", ""), "reference", ["failed"], ["ORDER_BY_MISMATCH"])
    add("E12", "error", "query_semantic", "排序目标前插入改变主顺序的额外排序键", REFERENCE_QUERY,
        REFERENCE_SQL.replace("ORDER BY sales_amount DESC", "ORDER BY dp.category_level1, sales_amount DESC"),
        "reference", ["failed"], ["ORDER_BY_MISMATCH"])
    add("E13", "error", "query_semantic", "OR 扩大筛选范围", REFERENCE_QUERY,
        REFERENCE_SQL.replace("AND ds.region = '华北'", "AND (ds.region = '华北' OR ds.region = '华东')"),
        "reference", ["failed"], ["FILTER_VALUE_MISMATCH"])
    or_time_sql = REFERENCE_SQL.replace(
        "AND fo.pay_time >= '2025-01-01 00:00:00' AND fo.pay_time < '2026-01-01 00:00:00' AND ds.region = '华北'",
        "AND (fo.pay_time >= '2025-01-01 00:00:00' AND fo.pay_time < '2026-01-01 00:00:00' OR ds.region = '华北')",
    )
    add("E14", "error", "query_semantic", "OR 分支未限制时间扩大范围", REFERENCE_QUERY, or_time_sql,
        "reference", ["failed"], ["TIME_RANGE_MISMATCH", "FILTER_VALUE_MISMATCH"])
    unused_cte_sql = (
        "WITH unused_region AS (SELECT store_id FROM dim_store WHERE region = '华北'), "
        "base AS (SELECT fo.order_sn, fo.store_id FROM fact_order fo "
        "WHERE fo.order_status='已完成' AND fo.pay_time >= '2025-01-01' AND fo.pay_time < '2026-01-01') "
        "SELECT dp.category_level1, SUM(fod.total_sales_amount) AS sales_amount FROM base b "
        "JOIN fact_order_detail fod ON b.order_sn = fod.order_sn "
        "JOIN dim_product dp ON fod.product_id = dp.product_id "
        "WHERE b.store_id IN (SELECT store_id FROM unused_region) "
        "GROUP BY dp.category_level1 ORDER BY sales_amount DESC"
    )
    add("E15", "error", "query_semantic", "正确条件只存在于未使用/无关 CTE", REFERENCE_QUERY, unused_cte_sql,
        "reference", ["failed"], ["REQUIRED_FILTER_MISSING"])
    global_topn_base = (
        "SELECT dp.category_level1, SUM(fod.total_sales_amount) AS sales FROM fact_order fo "
        "JOIN fact_order_detail fod ON fo.order_sn = fod.order_sn JOIN dim_product dp ON fod.product_id = dp.product_id "
        "WHERE fo.pay_time >= '2026-01-01' AND fo.pay_time < '2027-01-01' AND fo.order_status = '已完成' "
        "GROUP BY dp.category_level1 ORDER BY sales DESC"
    )
    add("E16", "error", "query_semantic", "TopN 数量错误", "2026年销售额排名前5的一级类目",
        global_topn_base + " LIMIT 4", "global_topn", ["failed"], ["TOPN_VALUE_MISMATCH"])
    group_global_scope = GROUP_TOPN_SQL_TEMPLATE.format(rank_fn="ROW_NUMBER()").replace(
        "PARTITION BY ds.region, DATE_FORMAT(fo.pay_time, '%Y-%m')", ""
    )
    add("E17", "error", "query_semantic", "分组 TopN 错写为全局排名", GROUP_TOPN_QUERY, group_global_scope,
        "group_topn", ["failed"], ["TOPN_SCOPE_MISMATCH"])
    add("E18", "error", "query_semantic", "遗漏 TopN 限制", "2026年销售额排名前5的一级类目",
        global_topn_base, "global_topn", ["failed"], ["TOPN_MISSING"])
    add("E19", "error", "query_semantic", "历史引用实体独立 IN 交叉扩大组合", ENTITY_QUERY, ENTITY_SQL_CROSS,
        "entities", ["failed"], ["REFERENCED_ENTITY_MISMATCH"])
    add("E20", "error", "query_semantic", "历史引用实体缺失组合", ENTITY_QUERY, ENTITY_SQL_MISSING,
        "entities", ["failed"], ["REFERENCED_ENTITY_MISMATCH"])
    return cases


def run_case(case: dict[str, Any]) -> dict[str, Any]:
    tables = case.get("tables") or benchmark_tables()
    metrics = benchmark_resolved_metrics()
    if case["category"] == "metric_semantic":
        result = SqlSemanticValidator().validate(
            sql=case["metric_sql"], resolved_metrics=metrics,
            table_relations=benchmark_relations(), table_infos=tables,
        )
        actual_status = result.get("status")
        error_types = sorted({str(e.get("error_type")) for e in (result.get("errors") or [])})
        not_verified = []
        boundary_notes = result.get("boundary_notes") or []
        checks = {}
    else:
        contract = build_contract(case["contract_kind"], tables=tables)
        if case["contract_kind"] == "reference_no_order":
            contract = build_contract("reference_no_order", tables=tables)
        actual = build_actual_query_contract(sql=case["sql"], table_infos=tables)
        result = compare_query_semantics(contract, actual, table_infos=tables, resolved_metrics=metrics)
        actual_status = result.get("status")
        error_types = sorted({
            str(e.get("error_type"))
            for e in (result.get("errors") or []) + (result.get("all_errors") or [])
            if e.get("status") == "failed"
        })
        not_verified = sorted({
            str(e.get("error_type")) for e in (result.get("not_verified_errors") or []) + (result.get("all_errors") or [])
            if e.get("status") == "not_verified"
        })
        boundary_notes = result.get("boundary_notes") or []
        checks = {name: check.get("status") for name, check in (result.get("checks") or {}).items()}
    expected_statuses = case["expected_statuses"]
    expected_errors = case["expected_error_types"]
    if case["label"] == "error":
        detected = actual_status == "failed" and all(err in error_types for err in expected_errors)
        false_intercept = False
    else:
        detected = None
        false_intercept = actual_status == "failed" or actual_status not in expected_statuses
    return {
        "id": case["id"], "label": case["label"], "category": case["category"],
        "description": case["description"], "expected_statuses": expected_statuses,
        "expected_error_types": expected_errors, "actual_status": actual_status,
        "actual_error_types": error_types, "not_verified_error_types": not_verified,
        "boundary_notes": boundary_notes, "checks": checks,
        "detected": detected, "false_intercept": false_intercept,
        "pass": detected if case["label"] == "error" else not false_intercept,
    }


def run_benchmark() -> dict[str, Any]:
    results = [run_case(case) for case in build_cases()]
    error_results = [r for r in results if r["label"] == "error"]
    valid_results = [r for r in results if r["label"] == "valid"]
    detected_count = sum(1 for r in error_results if r["detected"])
    false_intercept_count = sum(1 for r in valid_results if r["false_intercept"])
    return {
        "dataset_kind": "explicit_labeled_sql_semantic_benchmark_v2",
        "not_based_on_sql_execution_success": True,
        "total_cases": len(results),
        "error_case_count": len(error_results),
        "error_detected_count": detected_count,
        "error_detection_rate": round(detected_count / len(error_results), 4) if error_results else None,
        "valid_case_count": len(valid_results),
        "valid_false_intercept_count": false_intercept_count,
        "valid_false_intercept_rate": round(false_intercept_count / len(valid_results), 4) if valid_results else None,
        "valid_not_verified_count": sum(1 for r in valid_results if r["actual_status"] == "not_verified"),
        "results": results,
    }


if __name__ == "__main__":
    import json
    print(json.dumps(run_benchmark(), ensure_ascii=False, indent=2))
