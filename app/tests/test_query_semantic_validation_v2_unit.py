"""SQL Semantic Validation V2.0 离线测试（不调用真实大模型/数据库）。

覆盖 Expected Contract、Actual Contract、语义归一化、Semantic Comparator 错误注入与
正确 SQL 回归、Generate/Correct 契约注入、validate_sql 状态/路由集成以及完整/Lean Graph 兼容。
"""
import copy
import json
import re
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda
from langgraph.graph import END, START, StateGraph

from app.agent.data_agent.context import DataAgentContext
from app.agent.data_agent.nodes.correct_sql import correct_sql
from app.agent.data_agent.nodes.generate_sql import generate_sql
from app.agent.data_agent.nodes.validate_sql import validate_sql
from app.agent.data_agent.sql_routing import route_after_validation
from app.agent.data_agent.state import DataAgentState
from app.core.query_semantics.actual_contract import build_actual_query_contract
from app.core.query_semantics.query_contract import build_query_contract, prompt_query_contract
from app.core.query_semantics.semantic_comparator import compare_query_semantics
from app.service.sql_error_handling import QuerySemanticAmbiguityError, classify_sql_error
from app.service.sql_semantic_validator import parse_sql_structure
from app.tests.test_metric_semantic_v2_unit import resolve, validator_relations


def tables() -> list[dict]:
    """带角色/类型/别名/枚举的确定性 Schema，覆盖目标评测用例所涉及的六张表。"""
    def col(name, role="dimension", type_="VARCHAR", description="", alias=None, examples=None):
        return {
            "name": name, "type": type_, "role": role, "description": description,
            "alias": alias or [], "examples": examples or [],
        }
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


def expected(q, *, resolved_metrics=None, retrieved_values=None, table_infos=None,
             referenced_entities=None, rewritten_query="", original_query=None, date_info=None):
    return build_query_contract(
        original_query=original_query if original_query is not None else q,
        rewritten_query=rewritten_query,
        resolved_metrics=resolved_metrics or [],
        table_infos=table_infos if table_infos is not None else tables(),
        retrieved_values=retrieved_values or [],
        referenced_entities=referenced_entities or [],
        date_info=date_info or {"date": "2026-12-24"},
    )


def actual(sql, table_infos=None):
    return build_actual_query_contract(sql=sql, table_infos=table_infos if table_infos is not None else tables())


def compare(contract, sql, *, resolved_metrics=None, table_infos=None):
    return compare_query_semantics(
        contract,
        actual(sql, table_infos),
        table_infos=table_infos if table_infos is not None else tables(),
        resolved_metrics=resolved_metrics,
    )


DETAIL_SQL = (
    "SELECT dp.category_level1, SUM(fod.total_sales_amount) AS sales_amount "
    "FROM fact_order fo "
    "JOIN fact_order_detail fod ON fo.order_sn = fod.order_sn "
    "JOIN dim_product dp ON fod.product_id = dp.product_id "
    "JOIN dim_store ds ON fo.store_id = ds.store_id "
    "WHERE fo.order_status = '已完成' "
    "AND fo.pay_time >= '2025-01-01 00:00:00' AND fo.pay_time < '2026-01-01 00:00:00' "
    "AND ds.region = '华北' "
    "GROUP BY dp.category_level1 ORDER BY sales_amount DESC"
)


# ---------------------------------------------------------------------------
# Task 2: Expected Contract
# ---------------------------------------------------------------------------


class ExpectedContractTest(unittest.TestCase):
    def test_time_filters_group_order_are_explicit_and_unrelated_columns_not_forced(self):
        query = "2026年华北地区钻石会员各一级商品类目的销售额是多少？请按销售额从高到低排序。"
        metric = resolve("2025年各一级类目的销售额是多少？") if False else resolve("各一级类目的销售额")
        contract = expected(
            query,
            resolved_metrics=metric,
            retrieved_values=[
                {"table_name": "dim_store", "column_name": "region", "value": "华北", "matched_text": "华北"},
                {"table_name": "dim_user", "column_name": "user_level", "value": "钻石会员", "matched_text": "钻石会员"},
            ],
        )
        self.assertEqual(contract["status"], "ready")
        self.assertEqual(contract["time_range"]["field"], "fact_order.pay_time")
        self.assertEqual((contract["time_range"]["start"], contract["time_range"]["end"]), ("2026-01-01", "2027-01-01"))
        self.assertFalse(contract["time_range"]["end_inclusive"])
        filters = {item["field"]: item["values"] for item in contract["filters"]}
        self.assertEqual(filters["dim_store.region"], ["华北"])
        self.assertEqual(filters["dim_user.user_level"], ["钻石会员"])
        self.assertEqual([item["field"] for item in contract["group_by"]], ["dim_product.category_level1"])
        self.assertEqual(len(contract["order_by"]), 1)
        self.assertEqual(contract["order_by"][0]["direction"], "DESC")
        self.assertEqual(contract["order_by"][0]["field"], "fact_order_detail.total_sales_amount")
        self.assertIsNone(contract["top_n"])
        # 每个约束都带来源、证据、明确性与必需标记
        for item in [contract["time_range"], *contract["filters"], *contract["group_by"], *contract["order_by"]]:
            self.assertIn("source", item)
            self.assertIn("evidence", item)
            self.assertIn("required", item)
            self.assertIn("confidence", item)
            self.assertTrue(item["required"])
            self.assertFalse(item["ambiguous"])
        # 未被提及的维度/召回字段不能成为必需分组或筛选
        fields = {item["field"] for item in contract["group_by"]} | set(filters)
        for unrelated in ("dim_store.channel_type", "dim_product.brand", "dim_product.category_level2", "dim_promotion.promo_type"):
            self.assertNotIn(unrelated, fields)

    def test_unreleased_metric_still_builds_time_and_filter_contract(self):
        contract = expected("2025年已完成订单的商品总件数是多少？")
        self.assertEqual(contract["metric_refs"], [])
        self.assertEqual((contract["time_range"]["start"], contract["time_range"]["end"]), ("2025-01-01", "2026-01-01"))
        self.assertEqual(contract["time_range"]["field"], "fact_order.pay_time")
        self.assertEqual(contract["filters"][0]["field"], "fact_order.order_status")
        self.assertEqual(contract["filters"][0]["values"], ["已完成"])
        self.assertEqual(contract["group_by"], [])
        self.assertEqual(contract["order_by"], [])
        self.assertIsNone(contract["top_n"])

    def test_relative_time_uses_date_info_and_unresolved_time_not_fabricated(self):
        contract = expected("本月华北地区销售额是多少？", retrieved_values=[
            {"table_name": "dim_store", "column_name": "region", "value": "华北", "matched_text": "华北"},
        ])
        self.assertEqual((contract["time_range"]["start"], contract["time_range"]["end"]), ("2026-12-01", "2027-01-01"))
        self.assertEqual(contract["time_range"]["source"], "date_info")
        unresolved = expected("近年来华北地区销售额是多少？", retrieved_values=[
            {"table_name": "dim_store", "column_name": "region", "value": "华北", "matched_text": "华北"},
        ])
        self.assertIsNone(unresolved["time_range"])
        self.assertIn("time_expression_unresolved", unresolved["boundary_notes"])

    def test_comparative_or_multi_period_time_is_conservative_not_forced(self):
        contract = expected(
            "那这些类目相比2025年同期增长了多少？",
            original_query="那这些类目相比2025年同期增长了多少？",
            rewritten_query="2026年各大区排名前三的类目（华北-手机数码、华北-家用电器、华南-手机数码）相比2025年同期增长了多少？",
            resolved_metrics=resolve("各一级类目的销售额"),
            referenced_entities=[
                {"大区": "华北", "类目": "手机数码"},
                {"大区": "华北", "类目": "家用电器"},
                {"大区": "华南", "类目": "手机数码"},
            ],
        )
        self.assertIsNone(contract["time_range"])
        self.assertEqual(len(contract["time_ranges"]), 2)
        self.assertTrue(all(item["ambiguous"] and not item["required"] for item in contract["time_ranges"]))
        self.assertIn("comparative_or_multi_period_time_conservative", contract["boundary_notes"])
        # 历史 TopN 描述不强制本轮重排；实体字段的单值筛选延后到组合校验
        self.assertIsNone(contract["top_n"])
        self.assertIn("referenced_entity_historical_topn_not_required", contract["boundary_notes"])
        entity_filters = [item for item in contract["filters"] if item.get("deferred_to_referenced_entities")]
        self.assertTrue(entity_filters)
        self.assertTrue(all(not item["required"] for item in entity_filters))
        # 历史实体组合保持配对且优先映射到已发布指标维度 category_level1
        self.assertEqual(len(contract["referenced_entities"]), 3)
        self.assertEqual(
            {(row["dim_store.region"], row["dim_product.category_level1"]) for row in contract["referenced_entities"]},
            {("华北", "手机数码"), ("华北", "家用电器"), ("华南", "手机数码")},
        )
        self.assertIn("dim_product.category_level1", [item["field"] for item in contract["group_by"]])
        prompt_view = prompt_query_contract(contract)
        self.assertTrue(all("deferred_to_referenced_entities" not in item for item in prompt_view["filters"]))
        self.assertFalse(any(item["field"] == "dim_product.category_level1" for item in prompt_view["filters"]))
        self.assertEqual(prompt_view["group_by"][1]["field"], "dim_product.category_level1")

    def test_rewritten_historical_ranking_without_entities_not_forced_as_topn(self):
        contract = expected(
            "那这些类目相比2025年同期增长了多少？",
            original_query="那这些类目相比2025年同期增长了多少？",
            rewritten_query="2026年各大区销售额排名前三的商品类目，相比2025年同期增长了多少？",
            resolved_metrics=resolve("各一级类目的销售额"),
        )
        self.assertIsNone(contract["top_n"])
        self.assertIn("rewritten_historical_ranking_not_required", contract["boundary_notes"])

    def test_unrequested_order_topn_not_invented(self):
        contract = expected("2025年各一级类目销售额", resolved_metrics=resolve("各一级类目的销售额"))
        self.assertEqual(contract["group_by"][0]["field"], "dim_product.category_level1")
        self.assertEqual(contract["order_by"], [])
        self.assertIsNone(contract["top_n"])

    def test_ambiguous_filter_field_marked_not_forced(self):
        ambiguous_tables = [
            {"name": "dim_store", "columns": [
                {"name": "store_id", "type": "BIGINT", "role": "primary_key", "alias": [], "examples": []},
                {"name": "city", "type": "VARCHAR", "role": "dimension", "alias": ["城市"], "examples": ["北京"]},
                {"name": "region", "type": "VARCHAR", "role": "dimension", "alias": ["大区"], "examples": ["华北"]},
            ]},
            {"name": "dim_user", "columns": [
                {"name": "user_id", "type": "BIGINT", "role": "primary_key", "alias": [], "examples": []},
                {"name": "city", "type": "VARCHAR", "role": "dimension", "alias": ["城市"], "examples": ["北京"]},
            ]},
        ]
        contract = expected("2025年北京销售额", table_infos=ambiguous_tables)
        self.assertEqual(contract["filters"], [])
        self.assertTrue(any(note.startswith("ambiguous_filter_field:北京") for note in contract["boundary_notes"]))
        self.assertTrue(any(note.startswith("ambiguous_filter_field:北京") for note in contract["warnings"]))

    def test_group_dimension_versus_filter_value_differentiation(self):
        contract = expected("2025年各一级类目销售额", resolved_metrics=resolve("各一级类目的销售额"),
                            retrieved_values=[])
        # 一级类目是分组维度，不因为字段有枚举值而落入 filters
        self.assertEqual([item["field"] for item in contract["group_by"]], ["dim_product.category_level1"])
        self.assertEqual([item for item in contract["filters"] if item["field"] == "dim_product.category_level1"], [])


# ---------------------------------------------------------------------------
# Task 3/4: Actual Contract + Normalization
# ---------------------------------------------------------------------------


class ActualContractTest(unittest.TestCase):
    def test_alias_aggregation_where_order_limit_and_physical_ownership(self):
        sql = (
            "SELECT p.category_level1 AS cat, SUM(d.total_sales_amount) AS sales "
            "FROM fact_order o JOIN fact_order_detail d ON o.order_sn = d.order_sn "
            "JOIN dim_product p ON d.product_id = p.product_id "
            "WHERE o.order_status = '已完成' AND o.pay_time >= '2025-01-01' AND o.pay_time < '2026-01-01' "
            "GROUP BY p.category_level1 ORDER BY sales DESC LIMIT 5"
        )
        contract = actual(sql)
        self.assertEqual(contract["status"], "parsed")
        self.assertEqual(contract["table_aliases"]["o"], "fact_order")
        self.assertEqual(contract["table_aliases"]["p"], "dim_product")
        self.assertEqual(contract["group_by"], [{"kind": "field", "field": "dim_product.category_level1"}])
        self.assertEqual(contract["order_by"][0]["direction"], "DESC")
        self.assertEqual(contract["order_by"][0]["field"], "fact_order_detail.total_sales_amount")
        self.assertEqual(contract["limit"], 5)
        self.assertEqual(contract["topn"][0]["source"], "limit")
        atom_fields = {atom.get("field") for group in contract["predicate_groups"] for clause in group["dnf"] for atom in clause}
        self.assertIn("fact_order.order_status", atom_fields)
        self.assertIn("fact_order.pay_time", atom_fields)

    def test_cte_preaggregation_intermediate_extra_grouping_not_final_grain(self):
        sql = (
            "WITH per_cat AS ("
            "SELECT ds.region AS region, dp.category_level1 AS category_level1, SUM(fod.total_sales_amount) AS amt "
            "FROM fact_order fo JOIN fact_order_detail fod ON fo.order_sn = fod.order_sn "
            "JOIN dim_product dp ON fod.product_id = dp.product_id JOIN dim_store ds ON fo.store_id = ds.store_id "
            "WHERE fo.order_status = '已完成' AND fo.pay_time >= '2025-01-01' AND fo.pay_time < '2026-01-01' "
            "GROUP BY ds.region, dp.category_level1) "
            "SELECT region, SUM(amt) AS sales FROM per_cat GROUP BY region ORDER BY sales DESC"
        )
        contract = actual(sql)
        self.assertEqual(contract["group_by"], [{"kind": "field", "field": "dim_store.region"}])
        q = expected("2025年各大区销售额是多少？", resolved_metrics=resolve("各大区销售额"))
        result = compare_query_semantics(q, contract, table_infos=tables(), resolved_metrics=resolve("各大区销售额"))
        self.assertEqual(result["status"], "passed", result["all_errors"])

    def test_unused_cte_condition_not_counted(self):
        sql = (
            "WITH unused AS (SELECT * FROM dim_store WHERE region = '华北') "
            "SELECT SUM(fo.pay_amount) AS sales FROM fact_order fo "
            "WHERE fo.order_status = '已完成' AND fo.pay_time >= '2025-01-01' AND fo.pay_time < '2026-01-01'"
        )
        contract = actual(sql)
        atom_fields = {atom.get("field") for group in contract["predicate_groups"] for clause in group["dnf"] for atom in clause}
        self.assertNotIn("dim_store.region", atom_fields)
        q = expected("2025年华北地区销售额是多少？", retrieved_values=[
            {"table_name": "dim_store", "column_name": "region", "value": "华北", "matched_text": "华北"},
        ])
        result = compare_query_semantics(q, contract, table_infos=tables())
        error_types = {error["error_type"] for error in result["errors"]}
        self.assertEqual(result["status"], "failed")
        self.assertIn("REQUIRED_FILTER_MISSING", error_types)

    def test_window_rank_global_group_and_limit_topn_extraction(self):
        global_sql = (
            "SELECT p.category_level1, SUM(d.total_sales_amount) AS sales, "
            "ROW_NUMBER() OVER (ORDER BY SUM(d.total_sales_amount) DESC) AS rn "
            "FROM fact_order o JOIN fact_order_detail d ON o.order_sn = d.order_sn "
            "JOIN dim_product p ON d.product_id = p.product_id "
            "WHERE o.pay_time >= '2026-01-01' AND o.pay_time < '2027-01-01' "
            "GROUP BY p.category_level1"
        )
        global_contract = actual("SELECT * FROM (" + global_sql + ") t WHERE rn <= 5")
        self.assertEqual(global_contract["topn"][0]["scope"], "global")
        self.assertEqual(global_contract["topn"][0]["count"], 5)
        self.assertEqual(global_contract["topn"][0]["function"], "ROW_NUMBER")

        group_sql = (
            "WITH ranked AS (SELECT ds.region, dp.category_level1, SUM(fod.total_sales_amount) AS amt, "
            "DENSE_RANK() OVER (PARTITION BY ds.region ORDER BY SUM(fod.total_sales_amount) DESC) AS rk "
            "FROM fact_order fo JOIN fact_order_detail fod ON fo.order_sn = fod.order_sn "
            "JOIN dim_product dp ON fod.product_id = dp.product_id JOIN dim_store ds ON fo.store_id = ds.store_id "
            "WHERE fo.pay_time >= '2026-01-01' AND fo.pay_time < '2027-01-01' "
            "GROUP BY ds.region, dp.category_level1) "
            "SELECT * FROM ranked WHERE rk <= 3"
        )
        group_contract = actual(group_sql)
        self.assertEqual(group_contract["topn"][0]["scope"], "group")
        self.assertEqual(group_contract["topn"][0]["function"], "DENSE_RANK")
        self.assertEqual(group_contract["topn"][0]["count"], 3)
        self.assertEqual(group_contract["topn"][0]["partition_by"], [{"kind": "field", "field": "dim_store.region"}])

        limit_contract = actual(
            "SELECT p.category_level1, SUM(d.total_sales_amount) AS sales FROM fact_order o "
            "JOIN fact_order_detail d ON o.order_sn = d.order_sn JOIN dim_product p ON d.product_id = p.product_id "
            "WHERE o.pay_time >= '2026-01-01' AND o.pay_time < '2027-01-01' "
            "GROUP BY p.category_level1 ORDER BY sales DESC LIMIT 10"
        )
        self.assertEqual(limit_contract["limit"], 10)
        self.assertEqual(limit_contract["topn"][0]["source"], "limit")
        self.assertEqual(limit_contract["topn"][0]["scope"], "global")

    def test_dnf_boolean_parsing_and_having(self):
        sql = (
            "SELECT ds.region, SUM(fo.pay_amount) AS sales FROM fact_order fo "
            "JOIN dim_store ds ON fo.store_id = ds.store_id "
            "WHERE (fo.order_status = '已完成' AND ds.region = '华北') OR ds.region = '华东' "
            "GROUP BY ds.region HAVING SUM(fo.pay_amount) > 100"
        )
        contract = actual(sql)
        where_groups = [group for group in contract["predicate_groups"] if group["clause"] == "where"]
        having_groups = [group for group in contract["predicate_groups"] if group["clause"] == "having"]
        self.assertEqual(len(where_groups[0]["dnf"]), 2)
        self.assertEqual(len(having_groups), 1)
        self.assertIn("HAVING", "HAVING")

    def test_shared_parsed_structure_reuse(self):
        sql = "SELECT p.category_level1, SUM(d.total_sales_amount) FROM fact_order o JOIN fact_order_detail d ON o.order_sn=d.order_sn JOIN dim_product p ON d.product_id=p.product_id GROUP BY p.category_level1"
        parsed = parse_sql_structure(sql)
        contract = build_actual_query_contract(sql=sql, parsed=parsed, table_infos=tables())
        self.assertEqual(contract["status"], "parsed")
        self.assertIsNotNone(parsed.query)


# ---------------------------------------------------------------------------
# Task 5: Semantic Comparator 错误注入 / 正确回归
# ---------------------------------------------------------------------------


class ComparatorErrorInjectionTest(unittest.TestCase):
    QUERY = "2025年华北地区各一级商品类目的销售额是多少？请按销售额从高到低排序。"

    def setUp(self):
        self.resolved = resolve("各一级类目的销售额")
        self.contract = expected(
            self.QUERY,
            resolved_metrics=self.resolved,
            retrieved_values=[
                {"table_name": "dim_store", "column_name": "region", "value": "华北", "matched_text": "华北"},
            ],
        )
        # 已发布口径固定过滤 order_status='已完成'，不按用户未提及的额外限制处理
        self.assertIn("fact_order.order_status", [item["column"] for item in self.resolved[0]["filters"]])

    def assert_error(self, result, error_type, reason=None, status="failed"):
        errors = [error for error in result["all_errors"] if error["error_type"] == error_type and error.get("status") == status]
        self.assertTrue(errors, msg=f"expected {error_type} {status}, got {result['all_errors']}")
        if reason:
            self.assertIn(reason, [error["details"].get("reason") for error in errors])

    def test_reference_sql_passes(self):
        result = compare(self.contract, DETAIL_SQL, resolved_metrics=self.resolved)
        self.assertEqual(result["status"], "passed", result["all_errors"])
        self.assertEqual(result["constraint_coverage"]["failed"], [])
        self.assertIn("time_range", result["constraint_coverage"]["verified"])
        self.assertIn("filters", result["constraint_coverage"]["verified"])
        self.assertIn("group_by", result["constraint_coverage"]["verified"])
        self.assertIn("order_by", result["constraint_coverage"]["verified"])

    def test_wrong_time_year_and_wrong_time_field(self):
        wrong_year = DETAIL_SQL.replace("2026-01-01", "2027-01-01").replace("2025-01-01", "2026-01-01")
        result = compare(self.contract, wrong_year, resolved_metrics=self.resolved)
        self.assertEqual(result["status"], "failed")
        self.assert_error(result, "TIME_RANGE_MISMATCH", "time_range_shrunk_start")

        wrong_field = DETAIL_SQL.replace("fo.pay_time", "fo.cancel_time")
        result = compare(self.contract, wrong_field, resolved_metrics=self.resolved)
        self.assert_error(result, "TIME_RANGE_MISMATCH", "time_field_mismatch")

    def test_wrong_filter_missing_filter_and_extra_restriction(self):
        wrong_region = DETAIL_SQL.replace("ds.region = '华北'", "ds.region = '华东'")
        result = compare(self.contract, wrong_region, resolved_metrics=self.resolved)
        self.assertEqual(result["status"], "failed")
        self.assert_error(result, "FILTER_VALUE_MISMATCH", "expanded_or_wrong")

        missing_region = DETAIL_SQL.replace(" AND ds.region = '华北'", "")
        result = compare(self.contract, missing_region, resolved_metrics=self.resolved)
        self.assert_error(result, "REQUIRED_FILTER_MISSING", "required_filter_missing")

        extra = DETAIL_SQL.replace("AND ds.region = '华北'", "AND ds.region = '华北' AND ds.channel_type = '线上'")
        result = compare(self.contract, extra, resolved_metrics=self.resolved)
        self.assert_error(result, "UNEXPECTED_FILTER_RESTRICTION", "unexpected_filter_restriction")

    def test_wrong_grouping_and_time_bucket_grain(self):
        wrong_group_sql = DETAIL_SQL.replace("category_level1", "category_level2")
        result = compare(self.contract, wrong_group_sql, resolved_metrics=self.resolved)
        self.assert_error(result, "GROUP_BY_MISMATCH", "group_by_missing_or_wrong")

        extra_group_sql = DETAIL_SQL.replace(
            "GROUP BY dp.category_level1", "GROUP BY dp.category_level1, dp.category_level2"
        ).replace(
            "SELECT dp.category_level1, SUM(fod.total_sales_amount)",
            "SELECT dp.category_level1, dp.category_level2, SUM(fod.total_sales_amount)",
        )
        result = compare(self.contract, extra_group_sql, resolved_metrics=self.resolved)
        self.assert_error(result, "GROUP_BY_MISMATCH", "group_by_extra_dimension")

    def test_wrong_order_direction_missing_order_and_leading_extra_sort(self):
        wrong_direction = DETAIL_SQL.replace("ORDER BY sales_amount DESC", "ORDER BY sales_amount ASC")
        result = compare(self.contract, wrong_direction, resolved_metrics=self.resolved)
        self.assert_error(result, "ORDER_DIRECTION_MISMATCH", "direction_mismatch")

        missing_order = DETAIL_SQL.replace(" ORDER BY sales_amount DESC", "")
        result = compare(self.contract, missing_order, resolved_metrics=self.resolved)
        self.assert_error(result, "ORDER_BY_MISMATCH", "order_target_missing")

        leading = DETAIL_SQL.replace("ORDER BY sales_amount DESC", "ORDER BY dp.category_level1, sales_amount DESC")
        result = compare(self.contract, leading, resolved_metrics=self.resolved)
        self.assert_error(result, "ORDER_BY_MISMATCH", "extra_leading_order_term")

    def test_or_expanded_filter_and_time(self):
        or_region = DETAIL_SQL.replace(
            "AND ds.region = '华北'", "AND (ds.region = '华北' OR ds.region = '华东')"
        )
        result = compare(self.contract, or_region, resolved_metrics=self.resolved)
        self.assert_error(result, "FILTER_VALUE_MISMATCH", "expanded_or_wrong")

        or_time = DETAIL_SQL.replace(
            "AND fo.pay_time >= '2025-01-01 00:00:00' AND fo.pay_time < '2026-01-01 00:00:00' AND ds.region = '华北'",
            "AND (fo.pay_time >= '2025-01-01 00:00:00' AND fo.pay_time < '2026-01-01 00:00:00' OR ds.region = '华北')",
        )
        result = compare(self.contract, or_time, resolved_metrics=self.resolved)
        self.assert_error(result, "TIME_RANGE_MISMATCH", "time_range_or_expanded")
        self.assert_error(result, "FILTER_VALUE_MISMATCH", "or_expanded_scope")

    def test_condition_only_in_unrelated_cte_does_not_pass(self):
        sql = (
            "WITH unused_region AS (SELECT store_id FROM dim_store WHERE region = '华北'), "
            "base AS (SELECT fo.order_sn, fo.store_id FROM fact_order fo "
            "WHERE fo.order_status='已完成' AND fo.pay_time >= '2025-01-01' AND fo.pay_time < '2026-01-01') "
            "SELECT dp.category_level1, SUM(fod.total_sales_amount) AS sales_amount FROM base b "
            "JOIN fact_order_detail fod ON b.order_sn = fod.order_sn "
            "JOIN dim_product dp ON fod.product_id = dp.product_id "
            "WHERE b.store_id IN (SELECT store_id FROM unused_region) "
            "GROUP BY dp.category_level1 ORDER BY sales_amount DESC"
        )
        result = compare(self.contract, sql, resolved_metrics=self.resolved)
        self.assertEqual(result["status"], "failed")
        self.assert_error(result, "REQUIRED_FILTER_MISSING")

    def test_wrong_metric_field_and_aggregation_are_caught_by_metric_semantic_validator(self):
        from app.service.sql_validation_service import SQLValidationService
        service = SQLValidationService()
        # 错误度量字段：使用订单金额替代商品明细销售额
        wrong_field = DETAIL_SQL.replace("SUM(fod.total_sales_amount)", "SUM(fo.pay_amount)")
        result = service.validate_metric_semantics(
            wrong_field, self.resolved, validator_relations(), tables()
        )
        self.assertEqual(result["status"], "failed")
        self.assertTrue(any(str(error.get("error_type", "")).startswith("METRIC_") for error in result["errors"]))
        # 错误聚合方式：AVG 替代 SUM
        wrong_agg = DETAIL_SQL.replace("SUM(fod.total_sales_amount)", "AVG(fod.total_sales_amount)")
        result = service.validate_metric_semantics(
            wrong_agg, self.resolved, validator_relations(), tables()
        )
        self.assertEqual(result["status"], "failed")
        self.assertIn("METRIC_AGGREGATION_MISMATCH", {error.get("error_type") for error in result["errors"]})

    def test_topn_count_scope_missing_and_tie_rule_not_forced(self):
        q = "2026年销售额排名前5的一级类目"
        resolved = self.resolved
        contract = expected(q, resolved_metrics=resolved)
        self.assertEqual(contract["top_n"]["value"], 5)
        self.assertEqual(contract["top_n"]["scope"], "global")
        base = (
            "SELECT dp.category_level1, SUM(fod.total_sales_amount) AS sales FROM fact_order fo "
            "JOIN fact_order_detail fod ON fo.order_sn = fod.order_sn JOIN dim_product dp ON fod.product_id = dp.product_id "
            "WHERE fo.pay_time >= '2026-01-01' AND fo.pay_time < '2027-01-01' "
            "AND fo.order_status = '已完成' GROUP BY dp.category_level1 ORDER BY sales DESC"
        )
        good = base + " LIMIT 5"
        result = compare(contract, good, resolved_metrics=resolved)
        self.assertEqual(result["status"], "passed", result["all_errors"])
        wrong_count = compare(contract, base + " LIMIT 4", resolved_metrics=resolved)
        self.assertEqual(wrong_count["status"], "failed")
        self.assertIn("TOPN_VALUE_MISMATCH", {e["error_type"] for e in wrong_count["errors"]})
        missing = compare(contract, base, resolved_metrics=resolved)
        self.assertIn("TOPN_MISSING", {e["error_type"] for e in missing["errors"]})

        # 分组 TopN 的 scope / 数量 / 并列规则
        q_group = "2026年各大区每个自然月商品销售额排名前三的一级类目"
        group_contract = expected(q_group, resolved_metrics=resolved)
        group_base = (
            "WITH ranked AS (SELECT ds.region, DATE_FORMAT(fo.pay_time, '%Y-%m') AS month, dp.category_level1, "
            "SUM(fod.total_sales_amount) AS sales, {rank_fn} OVER (PARTITION BY ds.region, DATE_FORMAT(fo.pay_time, '%Y-%m') "
            "ORDER BY SUM(fod.total_sales_amount) DESC, dp.category_level1 ASC) AS rn "
            "FROM fact_order fo JOIN fact_order_detail fod ON fo.order_sn = fod.order_sn "
            "JOIN dim_product dp ON fod.product_id = dp.product_id JOIN dim_store ds ON fo.store_id = ds.store_id "
            "WHERE fo.pay_time >= '2026-01-01' AND fo.pay_time < '2027-01-01' "
            "GROUP BY ds.region, DATE_FORMAT(fo.pay_time, '%Y-%m'), dp.category_level1) "
            "SELECT region, month, category_level1, sales FROM ranked WHERE rn <= 3"
        )
        good_group = group_base.format(rank_fn="ROW_NUMBER()")
        result = compare(group_contract, good_group, resolved_metrics=resolved)
        self.assertEqual(result["status"], "passed", result["all_errors"])
        self.assertIn("topn_tie_rule_unspecified_not_forced", result["boundary_notes"])
        # 并列规则未发布：不强制某一种排名函数写法，只记录边界
        dense_group = group_base.format(rank_fn="DENSE_RANK()")
        result = compare(group_contract, dense_group, resolved_metrics=resolved)
        self.assertEqual(result["status"], "passed", result["all_errors"])
        self.assertIn("topn_tie_rule_unspecified_not_forced", result["boundary_notes"])
        wrong_count = compare(group_contract, group_base.format(rank_fn="ROW_NUMBER()").replace("rn <= 3", "rn <= 2"),
                              resolved_metrics=resolved)
        self.assertIn("TOPN_VALUE_MISMATCH", {e["error_type"] for e in wrong_count["errors"]})
        global_scope = compare(
            group_contract,
            group_base.format(rank_fn="ROW_NUMBER()").replace(
                "PARTITION BY ds.region, DATE_FORMAT(fo.pay_time, '%Y-%m')", ""
            ),
            resolved_metrics=resolved,
        )
        self.assertIn("TOPN_SCOPE_MISMATCH", {e["error_type"] for e in global_scope["errors"]})


class ComparatorCorrectRegressionTest(unittest.TestCase):
    def setUp(self):
        self.resolved = resolve("各一级类目的销售额")
        self.query = "2025年华北地区各一级商品类目的销售额是多少？请按销售额从高到低排序。"
        self.contract = expected(
            self.query,
            resolved_metrics=self.resolved,
            retrieved_values=[{"table_name": "dim_store", "column_name": "region", "value": "华北", "matched_text": "华北"}],
        )

    def test_equivalent_forms_alias_case_in_vs_equal_condition_order_aggregate_order(self):
        sql = (
            "select p.category_level1 as c, sum(d.total_sales_amount) as total_sales "
            "from fact_order as o join fact_order_detail as d on o.order_sn=d.order_sn "
            "join dim_product as p on d.product_id=p.product_id join dim_store as s on o.store_id=s.store_id "
            "where s.region in ('华北') and o.pay_time >= '2025-01-01' and o.pay_time < '2026-01-01' "
            "and o.order_status = '已完成' group by p.category_level1 "
            "order by sum(d.total_sales_amount) desc, p.category_level1 asc"
        )
        result = compare(self.contract, sql, resolved_metrics=self.resolved)
        self.assertEqual(result["status"], "passed", result["all_errors"])
        self.assertIn("extra_stable_tiebreaker_order_allowed", result["boundary_notes"])

    def test_date_and_datetime_boundary_semantics(self):
        query = "2025年销售额是多少？"
        contract = expected(query)
        base = "SELECT SUM(fo.pay_amount) FROM fact_order fo WHERE "
        good = base + "fo.pay_time >= '2025-01-01' AND fo.pay_time < '2026-01-01'"
        self.assertEqual(compare(contract, good)["status"], "passed")
        # DATETIME 列 <= 2025-12-31 00:00:00 丢失 12 月 31 日其余时间，不能等价于左闭右开
        bad_datetime = base + "fo.pay_time >= '2025-01-01' AND fo.pay_time <= '2025-12-31'"
        result = compare(contract, bad_datetime)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["errors"][0]["error_type"], "TIME_RANGE_MISMATCH")
        # DATE 列 <= '2025-12-31' 覆盖整个 12-31，可等价为 [2025-01-01, 2026-01-01)
        date_tables = copy.deepcopy(tables())
        for table in date_tables:
            if table["name"] == "fact_order":
                for column in table["columns"]:
                    if column["name"] == "pay_time":
                        column["type"] = "DATE"
        date_contract = expected(query, table_infos=date_tables)
        result = compare(date_contract, bad_datetime, table_infos=date_tables)
        self.assertEqual(result["status"], "passed", result["all_errors"])
        between_date = base + "fo.pay_time BETWEEN '2025-01-01' AND '2025-12-31'"
        result = compare(date_contract, between_date, table_infos=date_tables)
        self.assertEqual(result["status"], "passed", result["all_errors"])
        # DATETIME BETWEEN 包含 12-31 00:00:00 但不包含后续时间，保守判不通过
        result = compare(contract, between_date)
        self.assertEqual(result["status"], "failed")
        # 23:59:59 末边界无法严格证明与次日 00:00 等价 -> not_verified
        close_bound = base + "fo.pay_time >= '2025-01-01' AND fo.pay_time <= '2025-12-31 23:59:59'"
        result = compare(contract, close_bound)
        self.assertEqual(result["status"], "not_verified")
        self.assertIn("datetime_inclusive_upper_precision_unknown", result["boundary_notes"])
        # 类型未知时 <= 日期末天不直接判通过
        unknown_tables = copy.deepcopy(tables())
        for table in unknown_tables:
            if table["name"] == "fact_order":
                for column in table["columns"]:
                    if column["name"] == "pay_time":
                        column["type"] = ""
        unknown_contract = expected(query, table_infos=unknown_tables)
        result = compare(unknown_contract, bad_datetime, table_infos=unknown_tables)
        self.assertEqual(result["status"], "not_verified")
        self.assertIn("time_column_type_unknown_inclusive_upper", result["boundary_notes"])

    def test_year_function_filter_and_legal_preaggregation_cte(self):
        query = "2025年华北地区各一级商品类目的销售额是多少？"
        contract = expected(query, resolved_metrics=self.resolved, retrieved_values=[
            {"table_name": "dim_store", "column_name": "region", "value": "华北", "matched_text": "华北"},
        ])
        sql = (
            "WITH per_cat AS (SELECT ds.region AS region, dp.category_level1 AS category_level1, "
            "SUM(fod.total_sales_amount) AS amt FROM fact_order fo JOIN fact_order_detail fod ON fo.order_sn=fod.order_sn "
            "JOIN dim_product dp ON fod.product_id=dp.product_id JOIN dim_store ds ON fo.store_id=ds.store_id "
            "WHERE fo.order_status='已完成' AND YEAR(fo.pay_time) = 2025 AND ds.region='华北' "
            "GROUP BY ds.region, dp.category_level1) "
            "SELECT category_level1, SUM(amt) AS sales FROM per_cat GROUP BY category_level1"
        )
        result = compare(contract, sql, resolved_metrics=self.resolved)
        self.assertEqual(result["status"], "passed", result["all_errors"])

    def test_legal_extra_stable_order_and_unrequested_order_not_required(self):
        query = "2025年华北地区各一级商品类目的销售额是多少？"
        contract = expected(query, resolved_metrics=self.resolved, retrieved_values=[
            {"table_name": "dim_store", "column_name": "region", "value": "华北", "matched_text": "华北"},
        ])
        base = DETAIL_SQL.replace(" ORDER BY sales_amount DESC", "")
        result = compare(contract, base, resolved_metrics=self.resolved)
        self.assertEqual(result["status"], "passed", result["all_errors"])
        ordered = base + " ORDER BY sales_amount DESC, dp.category_level1 ASC, dp.brand ASC"
        result = compare(contract, ordered, resolved_metrics=self.resolved)
        self.assertEqual(result["status"], "passed", result["all_errors"])

    def test_complex_multi_period_is_not_verified_and_ambiguous_contract_is_ambiguous(self):
        contract = expected(
            "2026年各一级类目销售额相比2025年同期增长了多少？",
            resolved_metrics=self.resolved,
        )
        sql = (
            "SELECT dp.category_level1, SUM(CASE WHEN fo.pay_time >= '2026-01-01' AND fo.pay_time < '2027-01-01' "
            "THEN fod.total_sales_amount END) AS s26, SUM(CASE WHEN fo.pay_time >= '2025-01-01' AND fo.pay_time < '2026-01-01' "
            "THEN fod.total_sales_amount END) AS s25 FROM fact_order fo JOIN fact_order_detail fod ON fo.order_sn=fod.order_sn "
            "JOIN dim_product dp ON fod.product_id=dp.product_id WHERE fo.order_status='已完成' GROUP BY dp.category_level1"
        )
        result = compare(contract, sql, resolved_metrics=self.resolved)
        self.assertEqual(result["status"], "not_verified")
        self.assertIn("comparative_or_multi_period_time_conservative", result["boundary_notes"])

        ambiguous = {"version": "1.0", "status": "ambiguous", "warnings": ["ambiguous_constraint"]}
        result = compare(ambiguous, DETAIL_SQL)
        self.assertEqual(result["status"], "ambiguous")
        self.assertTrue(result["requires_clarification"])
        self.assertFalse(result["fixable"])
        self.assertEqual(classify_sql_error(QuerySemanticAmbiguityError("x")), "query_semantic_ambiguous")

    def test_referenced_entity_combinations_exact_and_cross_product_rejected(self):
        q = "那这些类目相比2025年同期增长了多少？"
        rewritten = "2026年各大区排名前三的类目（华北-手机数码、华北-家用电器、华南-手机数码）相比2025年同期增长了多少？"
        entities = [
            {"大区": "华北", "类目": "手机数码"},
            {"大区": "华北", "类目": "家用电器"},
            {"大区": "华南", "类目": "手机数码"},
        ]
        contract = expected(
            q, original_query=q, rewritten_query=rewritten,
            resolved_metrics=self.resolved, referenced_entities=entities,
        )
        exact_sql = (
            "WITH base AS (SELECT ds.region, dp.category_level1, "
            "SUM(CASE WHEN fo.pay_time >= '2026-01-01' AND fo.pay_time < '2027-01-01' THEN fod.total_sales_amount END) AS s26, "
            "SUM(CASE WHEN fo.pay_time >= '2025-01-01' AND fo.pay_time < '2026-01-01' THEN fod.total_sales_amount END) AS s25 "
            "FROM fact_order fo JOIN fact_order_detail fod ON fo.order_sn=fod.order_sn "
            "JOIN dim_product dp ON fod.product_id=dp.product_id JOIN dim_store ds ON fo.store_id=ds.store_id "
            "WHERE fo.order_status='已完成' AND ((ds.region='华北' AND dp.category_level1='手机数码') "
            "OR (ds.region='华北' AND dp.category_level1='家用电器') OR (ds.region='华南' AND dp.category_level1='手机数码')) "
            "GROUP BY ds.region, dp.category_level1) SELECT region, category_level1, s26-s25 AS growth FROM base"
        )
        result = compare(contract, exact_sql, resolved_metrics=self.resolved)
        self.assertEqual(result["checks"]["referenced_entities"]["status"], "passed", result["all_errors"])
        self.assertEqual(result["status"], "not_verified")  # 多周期时间保守未验证，不伪报完全通过
        self.assertIn("referenced_entities", result["constraint_coverage"]["verified"])
        cross_sql = exact_sql.replace(
            "((ds.region='华北' AND dp.category_level1='手机数码') OR (ds.region='华北' AND dp.category_level1='家用电器') "
            "OR (ds.region='华南' AND dp.category_level1='手机数码'))",
            "(ds.region IN ('华北','华南') AND dp.category_level1 IN ('手机数码','家用电器'))",
        )
        result = compare(contract, cross_sql, resolved_metrics=self.resolved)
        self.assertEqual(result["checks"]["referenced_entities"]["status"], "failed")
        self.assertIn("REFERENCED_ENTITY_MISMATCH", {e["error_type"] for e in result["checks"]["referenced_entities"]["errors"]})
        missing_sql = exact_sql.replace(
            "OR (ds.region='华南' AND dp.category_level1='手机数码')", ""
        )
        result = compare(contract, missing_sql, resolved_metrics=self.resolved)
        self.assertEqual(result["checks"]["referenced_entities"]["status"], "failed")
        tuple_sql = exact_sql.replace(
            "((ds.region='华北' AND dp.category_level1='手机数码') OR (ds.region='华北' AND dp.category_level1='家用电器') "
            "OR (ds.region='华南' AND dp.category_level1='手机数码'))",
            "(ds.region, dp.category_level1) IN (('华北','手机数码'),('华北','家用电器'),('华南','手机数码'))",
        )
        result = compare(contract, tuple_sql, resolved_metrics=self.resolved)
        self.assertEqual(result["checks"]["referenced_entities"]["status"], "passed", result["all_errors"])


# ---------------------------------------------------------------------------
# Task 6/7: validate_sql + Generate/Correct 集成
# ---------------------------------------------------------------------------


class FakeDW:
    async def validate_sql(self, sql):
        return None

    async def get_used_columns_from_sql(self, sql):
        used = set()
        for table in tables():
            for column in table["columns"]:
                if re.search(rf"(?<![A-Za-z0-9_]){re.escape(column['name'])}(?![A-Za-z0-9_])", sql, re.IGNORECASE):
                    used.add(column["name"])
        return used

    async def get_all_table_names(self):
        return [table["name"] for table in tables()]


def runtime_stub(repo=None):
    return SimpleNamespace(
        stream_writer=lambda event: None,
        context={"dw_mysql_repository": repo or FakeDW()},
    )


SIMPLE_QUERY = "2025年华北地区销售额是多少？"
SIMPLE_CONTRACT = expected(SIMPLE_QUERY, retrieved_values=[
    {"table_name": "dim_store", "column_name": "region", "value": "华北", "matched_text": "华北"},
])
GOOD_SIMPLE_SQL = (
    "SELECT SUM(fo.pay_amount) AS sales FROM fact_order fo "
    "JOIN dim_store ds ON fo.store_id = ds.store_id "
    "WHERE fo.pay_time >= '2025-01-01' AND fo.pay_time < '2026-01-01' AND ds.region = '华北'"
)
BAD_SIMPLE_SQL = (
    "SELECT SUM(fo.pay_amount) AS sales FROM fact_order fo "
    "JOIN dim_store ds ON fo.store_id = ds.store_id "
    "WHERE fo.pay_time >= '2025-01-01' AND fo.pay_time < '2026-01-01'"
)


class ValidateSqlSemanticIntegrationTest(unittest.IsolatedAsyncioTestCase):
    async def _validate(self, sql, contract=None, extra_state=None):
        state = {
            "sql": sql,
            "query": SIMPLE_QUERY,
            "table_infos": tables(),
            "table_relations": validator_relations(),
            "retrieved_values": [],
            "resolved_metrics": [],
            "query_contract": copy.deepcopy(contract if contract is not None else SIMPLE_CONTRACT),
            "retry_count": 0,
        }
        state.update(extra_state or {})
        return await validate_sql(state, runtime_stub())

    async def test_query_semantic_failure_is_repairable_and_success_after_fix(self):
        failed = await self._validate(BAD_SIMPLE_SQL)
        self.assertEqual(failed["sql_error_kind"], "repairable")
        self.assertEqual(failed["sql_query_semantic_status"], "failed")
        self.assertEqual(failed["sql_semantic_status"], "not_applicable")
        self.assertEqual(failed["retry_count"], 1)
        self.assertEqual(failed["sql_query_semantic_errors"][0]["error_type"], "REQUIRED_FILTER_MISSING")
        self.assertEqual(failed["sql_semantic_report"]["overall_status"], "failed")
        self.assertFalse(failed["sql_semantic_report"]["semantic_complete"])

        passed = await self._validate(GOOD_SIMPLE_SQL, extra_state={"retry_count": 1})
        self.assertIsNone(passed["error"])
        self.assertIsNone(passed["sql_error_kind"])
        self.assertEqual(passed["sql_query_semantic_status"], "passed")
        self.assertEqual(passed["sql_semantic_report"]["overall_status"], "passed")
        self.assertTrue(passed["sql_semantic_report"]["semantic_complete"])

    async def test_metric_and_query_semantic_statuses_recorded_separately(self):
        query = "2025年各一级类目的销售额是多少？请按销售额从高到低排序。"
        resolved = resolve("各一级类目的销售额")
        contract = expected(query, resolved_metrics=resolved)
        sql = (
            "SELECT dp.category_level1, AVG(fod.total_sales_amount) AS sales FROM fact_order fo "
            "JOIN fact_order_detail fod ON fo.order_sn = fod.order_sn "
            "JOIN dim_product dp ON fod.product_id = dp.product_id "
            "JOIN dim_store ds ON fo.store_id = ds.store_id "
            "WHERE fo.order_status = '已完成' AND fo.pay_time >= '2025-01-01' AND fo.pay_time < '2026-01-01' "
            "GROUP BY dp.category_level1 ORDER BY sales DESC"
        )
        result = await validate_sql({
            "sql": sql, "query": query, "table_infos": tables(),
            "table_relations": validator_relations(), "retrieved_values": [],
            "resolved_metrics": resolved, "query_contract": contract, "retry_count": 0,
        }, runtime_stub())
        self.assertEqual(result["sql_semantic_status"], "failed")
        self.assertTrue(result["sql_semantic_errors"])
        self.assertEqual(result["sql_query_semantic_status"], "passed")
        report = result["sql_semantic_report"]
        self.assertEqual(report["metric_status"], "failed")
        self.assertEqual(report["query_status"], "passed")
        self.assertEqual(report["overall_status"], "failed")

    async def test_not_verified_is_exposed_not_reported_as_complete_pass(self):
        query = "2026年各一级类目销售额相比2025年同期增长了多少？"
        contract = expected(query, resolved_metrics=resolve("各一级类目的销售额"))
        sql = (
            "SELECT dp.category_level1, SUM(CASE WHEN fo.pay_time >= '2026-01-01' AND fo.pay_time < '2027-01-01' "
            "THEN fod.total_sales_amount END) AS s26, SUM(CASE WHEN fo.pay_time >= '2025-01-01' AND fo.pay_time < '2026-01-01' "
            "THEN fod.total_sales_amount END) AS s25 FROM fact_order fo JOIN fact_order_detail fod ON fo.order_sn=fod.order_sn "
            "JOIN dim_product dp ON fod.product_id=dp.product_id WHERE fo.order_status='已完成' GROUP BY dp.category_level1"
        )
        result = await validate_sql({
            "sql": sql, "query": query, "table_infos": tables(), "table_relations": validator_relations(),
            "retrieved_values": [], "resolved_metrics": resolve("各一级类目的销售额"),
            "query_contract": contract, "retry_count": 0,
        }, runtime_stub())
        self.assertIsNone(result["error"])
        self.assertEqual(result["sql_query_semantic_status"], "not_verified")
        self.assertEqual(result["sql_semantic_report"]["overall_status"], "not_verified")
        self.assertFalse(result["sql_semantic_report"]["semantic_complete"])

    async def test_ambiguous_contract_fails_safely_without_repair(self):
        ambiguous = {"version": "1.0", "status": "ambiguous", "warnings": ["ambiguous_time"]}
        result = await self._validate(GOOD_SIMPLE_SQL, contract=ambiguous)
        self.assertEqual(result["sql_error_kind"], "query_semantic_ambiguous")
        self.assertEqual(result["retry_count"], 0)
        self.assertEqual(result["sql_query_semantic_status"], "ambiguous")
        self.assertEqual(result["sql_semantic_report"]["requires_clarification" if False else "overall_status"], "ambiguous")


class GenerateAndCorrectPromptContractTest(unittest.IsolatedAsyncioTestCase):
    async def test_generate_sql_receives_compact_contract_and_no_extra_semantic_injection(self):
        captured = {}

        def model_response(prompt):
            captured["prompt"] = prompt.to_string()
            return AIMessage(content="SELECT 1 AS x")

        state = {
            "query": "怎么回答",
            "original_query": SIMPLE_QUERY,
            "table_infos": tables(),
            "table_relations": [],
            "metric_infos": [],
            "resolved_metrics": [],
            "retrieved_values": [],
            "query_contract": copy.deepcopy(SIMPLE_CONTRACT),
            "date_info": {"date": "2026-12-24", "quarter": "Q4"},
            "db_info": {"dialect": "mysql", "version": "8.0.46"},
        }
        with patch("app.agent.data_agent.nodes.generate_sql.get_context_llm",
                   return_value=RunnableLambda(model_response)):
            result = await generate_sql(state, runtime_stub())
        self.assertEqual(result["sql"], "SELECT 1 AS x")
        self.assertIn("用户查询约束契约", captured["prompt"])
        self.assertIn("dim_store.region", captured["prompt"])
        self.assertIn("fact_order.pay_time", captured["prompt"])
        # 紧凑视图不含内部审计字段
        self.assertNotIn("deferred_to_referenced_entities", captured["prompt"])

    async def test_generate_sql_stops_on_ambiguous_contract_without_llm_call(self):
        mock_llm = Mock()
        ambiguous = {"version": "1.0", "status": "ambiguous", "warnings": ["ambiguous_time"]}
        state = {
            "query": SIMPLE_QUERY, "original_query": SIMPLE_QUERY,
            "table_infos": tables(), "table_relations": [], "metric_infos": [],
            "resolved_metrics": [], "retrieved_values": [], "query_contract": ambiguous,
        }
        with patch("app.agent.data_agent.nodes.generate_sql.get_context_llm", mock_llm):
            result = await generate_sql(state, runtime_stub())
        self.assertEqual(result["sql"], "")
        self.assertEqual(result["sql_error_kind"], "query_semantic_ambiguous")
        mock_llm.assert_not_called()

    async def test_correct_sql_receives_structured_query_errors_and_preserves_contract(self):
        captured = {}

        def model_response(prompt):
            captured["prompt"] = prompt.to_string()
            return AIMessage(content=GOOD_SIMPLE_SQL)

        contract = copy.deepcopy(SIMPLE_CONTRACT)
        before = json.dumps(contract, sort_keys=True, ensure_ascii=False)
        state = {
            "query": SIMPLE_QUERY, "sql": BAD_SIMPLE_SQL, "error": "SQL 查询语义校验失败：required_filter_missing",
            "table_infos": tables(), "table_relations": [], "metric_infos": [],
            "resolved_metrics": [], "retrieved_values": [],
            "query_contract": contract,
            "sql_semantic_errors": [],
            "sql_query_semantic_errors": [{
                "error_type": "REQUIRED_FILTER_MISSING", "expected": {"field": "dim_store.region", "values": "华北"},
                "actual": {"field": "dim_store.region", "allowed_values": None},
                "field": "dim_store.region", "repairable": True, "status": "failed",
            }],
            "date_info": {"date": "2026-12-24", "quarter": "Q4"},
            "db_info": {"dialect": "mysql", "version": "8.0.46"},
        }
        with patch("app.agent.data_agent.nodes.correct_sql.get_context_llm",
                   return_value=RunnableLambda(model_response)):
            result = await correct_sql(state, runtime_stub())
        self.assertEqual(result["sql"], GOOD_SIMPLE_SQL)
        self.assertIn("结构化查询语义错误", captured["prompt"])
        self.assertIn("REQUIRED_FILTER_MISSING", captured["prompt"])
        self.assertIn("Expected Query Contract", captured["prompt"])
        self.assertIn("dim_store.region", captured["prompt"])
        self.assertEqual(json.dumps(contract, sort_keys=True, ensure_ascii=False), before)


class GraphRoutingIntegrationTest(unittest.IsolatedAsyncioTestCase):
    async def _run_graph(self, initial_sql, corrected_sql, contract=None):
        events = {"correct": 0, "execute": 0, "translate": 0, "executed_sql": [], "saw_contract": []}

        async def stub_correct(state):
            events["correct"] += 1
            events["saw_contract"].append(copy.deepcopy(state.get("query_contract")))
            return {"sql": corrected_sql, "sql_evidence": corrected_sql}

        async def stub_execute(state):
            events["execute"] += 1
            events["executed_sql"].append(state.get("sql"))
            return {"sql_result": [{"sales": 1}]}

        async def stub_translate(state):
            events["translate"] += 1
            return {"error_response": str(state.get("error"))}

        builder = StateGraph(DataAgentState, context_schema=DataAgentContext)
        builder.add_node("validate_sql", validate_sql)
        builder.add_node("correct_sql", stub_correct)
        builder.add_node("execute_sql", stub_execute)
        builder.add_node("translate_error", stub_translate)
        builder.add_edge(START, "validate_sql")
        builder.add_conditional_edges("validate_sql", route_after_validation, {
            "execute_sql": "execute_sql", "correct_sql": "correct_sql", "translate_error": "translate_error",
        })
        builder.add_edge("correct_sql", "validate_sql")
        builder.add_edge("execute_sql", END)
        builder.add_edge("translate_error", END)
        state = {
            "query": SIMPLE_QUERY, "sql": initial_sql, "table_infos": tables(),
            "table_relations": validator_relations(), "retrieved_values": [], "resolved_metrics": [],
            "query_contract": copy.deepcopy(contract if contract is not None else SIMPLE_CONTRACT),
            "retry_count": 0,
        }
        graph = builder.compile()
        final = await graph.ainvoke(state, context={"dw_mysql_repository": FakeDW()})
        return final, events

    async def test_semantic_error_enters_correction_then_executes(self):
        final, events = await self._run_graph(BAD_SIMPLE_SQL, GOOD_SIMPLE_SQL)
        self.assertEqual(events["correct"], 1)
        self.assertEqual(events["execute"], 1)
        self.assertEqual(events["executed_sql"], [GOOD_SIMPLE_SQL])
        self.assertEqual(events["saw_contract"], [SIMPLE_CONTRACT])
        self.assertIsNone(final["error"])
        self.assertEqual(final["sql_query_semantic_status"], "passed")

    async def test_retry_limit_terminates_without_execution(self):
        final, events = await self._run_graph(BAD_SIMPLE_SQL, BAD_SIMPLE_SQL)
        self.assertEqual(events["execute"], 0)
        self.assertEqual(events["correct"], 2)
        self.assertEqual(events["translate"], 1)
        self.assertGreaterEqual(final["retry_count"], 3)
        self.assertEqual(final["sql_error_kind"], "repairable")

    async def test_ambiguous_contract_does_not_enter_correction(self):
        ambiguous = {"version": "1.0", "status": "ambiguous", "warnings": ["ambiguous_time"]}
        final, events = await self._run_graph(GOOD_SIMPLE_SQL, GOOD_SIMPLE_SQL, contract=ambiguous)
        self.assertEqual(events["correct"], 0)
        self.assertEqual(events["execute"], 0)
        self.assertEqual(events["translate"], 1)
        self.assertEqual(final["sql_error_kind"], "query_semantic_ambiguous")

    async def test_safety_rejection_never_bypasses_to_correction(self):
        final, events = await self._run_graph("DELETE FROM fact_order", GOOD_SIMPLE_SQL)
        self.assertEqual(events["correct"], 0)
        self.assertEqual(events["execute"], 0)
        self.assertEqual(events["translate"], 1)
        self.assertEqual(final["sql_error_kind"], "safety")

    def test_full_and_lean_graph_have_no_new_node_and_share_query_chain(self):
        from app.agent.data_agent.graph import graph as full_graph
        from app.agent.data_agent.query_graph import data_query_graph as lean_graph
        shared = [
            "extract_keywords", "column_recall", "value_recall", "metric_recall", "example_recall",
            "merge_retrieved_info", "build_schema_context", "add_context", "generate_sql",
            "validate_sql", "correct_sql", "execute_sql", "translate_error",
        ]
        for node_name in shared:
            self.assertIn(node_name, full_graph.nodes)
            self.assertIn(node_name, lean_graph.nodes)
            self.assertEqual(str(full_graph.nodes[node_name].bound), str(lean_graph.nodes[node_name].bound))
        self.assertNotIn("query_contract", full_graph.nodes)
        self.assertNotIn("query_contract", lean_graph.nodes)
        self.assertNotIn("semantic_compare", full_graph.nodes)
        self.assertNotIn("semantic_compare", lean_graph.nodes)


if __name__ == "__main__":
    unittest.main()
