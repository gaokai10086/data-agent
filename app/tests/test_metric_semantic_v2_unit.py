"""指标语义层 V2.0 离线单元测试（不调用真实模型/Embedding/数据库）。"""
from __future__ import annotations

import copy
import unittest
from types import SimpleNamespace

from pydantic import ValidationError

from app.agent.data_agent.nodes.build_schema_context import build_schema_context
from app.agent.data_agent.nodes.filter_table_info import filter_table_info
from app.agent.data_agent.nodes.generate_sql import generate_sql
from app.agent.data_agent.nodes.merge_retrieved_info import merge_retrieved_info
from app.agent.data_agent.nodes.resolve_table_relations import resolve_table_relations
from app.agent.data_agent.nodes.validate_sql import validate_sql
from app.core.meta.metric_resolver import (
    normalize_metric_implementations,
    resolve_metric_contracts,
)
from app.core.meta.metric_semantic_config import (
    SALES_AMOUNT_DEFAULT_IMPLEMENTATION,
    sales_amount_implementations,
)
from app.core.meta.table_relation_cardinality import (
    MANY_TO_MANY,
    MANY_TO_ONE,
    ONE_TO_MANY,
    ONE_TO_ONE,
    UNKNOWN,
    infer_cardinality_from_uniqueness,
    inverse_cardinality,
)
from app.schemas.metric_management import MetricSubmitRequest
from app.service.sql_error_handling import MetricResolutionError, classify_sql_error
from app.service.sql_semantic_validator import (
    SQLSemanticValidationError,
    SqlSemanticValidator,
)
from app.service.sql_validation_service import SQLValidationService


def sales_metric() -> dict:
    return {
        "metric_key": "sales_amount",
        "name": "销售额",
        "description": "已完成订单实付金额",
        "alias": ["销售金额", "成交金额", "实付金额"],
        "formula": "SUM(fact_order.pay_amount)",
        "fact_table": "fact_order",
        "measure_column": "pay_amount",
        "aggregation": "SUM",
        "time_column": "pay_time",
        "filters": [{"column": "fact_order.order_status", "operator": "=", "value": "已完成"}],
        "dimensions": [],
        "relevant_columns": ["fact_order.pay_amount"],
        "implementations": sales_amount_implementations(),
        "default_implementation": SALES_AMOUNT_DEFAULT_IMPLEMENTATION,
    }


def order_count_metric() -> dict:
    return {
        "metric_key": "order_count",
        "name": "订单数量",
        "description": "已完成去重订单数",
        "alias": ["完成订单数", "成交订单数"],
        "formula": "COUNT(DISTINCT fact_order.order_sn)",
        "fact_table": "fact_order",
        "measure_column": "order_sn",
        "aggregation": "COUNT_DISTINCT",
        "time_column": "pay_time",
        "filters": [{"column": "fact_order.order_status", "operator": "=", "value": "已完成"}],
        "dimensions": [],
        "relevant_columns": ["fact_order.order_sn"],
    }


class ResolverTest(unittest.TestCase):
    def resolve(self, query, metrics=None):
        return resolve_metric_contracts(
            query=query,
            metric_infos=metrics if metrics is not None else [sales_metric()],
            schema_evidence={},
        )

    def test_default_order_level(self):
        result = self.resolve("2025年销售额是多少")
        self.assertEqual(result["status"], "resolved")
        contract = result["resolved_metrics"][0]
        self.assertEqual(contract["implementation_key"], "order_level")
        self.assertEqual(contract["selection_rule"], "default_implementation")
        self.assertEqual(contract["measure_ref"], "fact_order.pay_amount")

    def test_product_category_and_brand_dimensions(self):
        for query, expected_dims in [
            ("各一级商品类目的销售额是多少", ["dim_product.category_level1"]),
            ("2025年华北地区各一级商品类目的销售额", ["dim_product.category_level1"]),
            ("各渠道、各品牌销售额是多少", ["dim_product.brand", "dim_store.channel_type"]),
        ]:
            with self.subTest(query=query):
                contract = self.resolve(query)["resolved_metrics"][0]
                self.assertEqual(contract["implementation_key"], "product_level")
                self.assertEqual(contract["fact_table"], "fact_order_detail")
                self.assertEqual(contract["measure_ref"], "fact_order_detail.total_sales_amount")
                self.assertEqual(contract["requested_dimensions"], expected_dims)
                self.assertEqual(contract["time_column"], "fact_order.pay_time")
                self.assertEqual(contract["filters"][0]["column"], "fact_order.order_status")
                excluded = next(c for c in contract["candidates"] if not c["compatible"])
                self.assertIn("explicit_product_level_intent", excluded["excluded_reason"])

    def test_product_filter_does_not_switch_order_amount(self):
        contract = self.resolve("购买过手机的订单总支付金额是多少")["resolved_metrics"][0]
        self.assertEqual(contract["implementation_key"], "order_level")
        product_candidate = next(c for c in contract["candidates"] if c["implementation_key"] == "product_level")
        self.assertFalse(product_candidate["compatible"])
        self.assertIn("explicit_order_level_intent", product_candidate["excluded_reason"])

    def test_product_itself_uses_product_level(self):
        contract = self.resolve("手机商品本身的销售额是多少")["resolved_metrics"][0]
        self.assertEqual(contract["implementation_key"], "product_level")

    def test_no_compatible_implementation_is_unsupported(self):
        metric = sales_metric()
        metric["implementations"] = [metric["implementations"][0]]  # 仅订单口径
        result = self.resolve("各一级商品类目的销售额", [metric])
        self.assertEqual(result["status"], "blocked")
        contract = result["resolved_metrics"][0]
        self.assertEqual(contract["status"], "unsupported")
        self.assertIsNone(contract["implementation_key"])
        self.assertIn("没有与当前业务意图", contract["selection_reason"])
        self.assertIn("停止生成猜测性 SQL", result["error"])

    def test_ambiguous_implementations_are_not_guessed(self):
        metric = sales_metric()
        metric["implementations"] = [
            {**copy.deepcopy(metric["implementations"][0]), "implementation_key": "order_a"},
            {**copy.deepcopy(metric["implementations"][0]), "implementation_key": "order_b"},
        ]
        metric["default_implementation"] = None
        result = self.resolve("各渠道销售额", [metric])
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["resolved_metrics"][0]["status"], "ambiguous")

    def test_legacy_single_implementation_compatible(self):
        metric = order_count_metric()
        normalized = normalize_metric_implementations(metric)
        self.assertEqual(len(normalized), 1)
        self.assertTrue(normalized[0]["is_legacy"])
        result = self.resolve("2026年各渠道订单数量", [metric])
        contract = result["resolved_metrics"][0]
        self.assertEqual(contract["status"], "resolved")
        self.assertEqual(contract["implementation_key"], "legacy_default")
        self.assertEqual(contract["formula"], "COUNT(DISTINCT fact_order.order_sn)")
        self.assertEqual(contract["aggregation"], "COUNT_DISTINCT")

    def test_schema_validation_rejects_duplicate_or_missing_default(self):
        base = {
            "metric_key": "m1", "name": "指标", "description": "d", "formula": "SUM(fact_order.pay_amount)",
            "fact_table": "fact_order", "measure_column": "pay_amount", "aggregation": "SUM",
        }
        implementation = {
            "implementation_key": "a", "description": "a", "grain": "order",
            "fact_table": "fact_order", "measure_column": "pay_amount", "aggregation": "SUM",
            "formula": "SUM(fact_order.pay_amount)",
        }
        with self.assertRaises(ValidationError):
            MetricSubmitRequest(**base, implementations=[implementation, implementation],
                                default_implementation="a")
        with self.assertRaises(ValidationError):
            MetricSubmitRequest(**base, implementations=[implementation])


class CardinalityTest(unittest.TestCase):
    def test_inference_and_inverse(self):
        self.assertEqual(infer_cardinality_from_uniqueness(source_unique=False, target_unique=True), MANY_TO_ONE)
        self.assertEqual(infer_cardinality_from_uniqueness(source_unique=True, target_unique=True), ONE_TO_ONE)
        self.assertEqual(infer_cardinality_from_uniqueness(source_unique=True, target_unique=False), ONE_TO_MANY)
        self.assertEqual(infer_cardinality_from_uniqueness(source_unique=False, target_unique=False), MANY_TO_MANY)
        self.assertEqual(infer_cardinality_from_uniqueness(source_unique=None, target_unique=True), UNKNOWN)
        self.assertEqual(inverse_cardinality(ONE_TO_MANY), MANY_TO_ONE)
        self.assertEqual(inverse_cardinality(MANY_TO_ONE), ONE_TO_MANY)
        self.assertEqual(inverse_cardinality(UNKNOWN), UNKNOWN)


# ------------------------------ Schema 与 Graph Fake ------------------------------


class FakeColumn:
    def __init__(self, column_id, table_id, name, role="dimension", description="", alias=None, examples=None):
        self.id = column_id
        self.table_id = table_id
        self.name = name
        self.type = "VARCHAR"
        self.role = role
        self.description = description
        self.alias = alias or []
        self.examples = examples or []


class FakeTable:
    def __init__(self, table_id, name, role="fact", description=""):
        self.id = table_id
        self.name = name
        self.role = role
        self.description = description


class FakeMetric:
    def __init__(self, data: dict):
        for key, value in data.items():
            setattr(self, key, value)
        self.id = f"metric-{data['metric_key']}"


class FakeMetaRepository:
    def __init__(self):
        self.tables = {
            "fact_order": FakeTable(1, "fact_order"),
            "fact_order_detail": FakeTable(2, "fact_order_detail"),
            "dim_product": FakeTable(3, "dim_product", "dimension"),
            "dim_store": FakeTable(4, "dim_store", "dimension"),
            "dim_user": FakeTable(5, "dim_user", "dimension"),
            "dim_promotion": FakeTable(6, "dim_promotion", "dimension"),
        }
        raw_columns = {
            1: [
                ("order_sn", "primary_key"), ("user_id", "foreign_key"), ("store_id", "foreign_key"),
                ("promo_id", "foreign_key"), ("order_status", "dimension"), ("pay_time", "dimension"),
                ("cancel_time", "dimension"), ("pay_amount", "measure"), ("discount_amount", "measure"),
                ("total_item_quantity", "measure"), ("original_amount", "measure"),
            ],
            2: [
                ("detail_id", "primary_key"), ("order_sn", "foreign_key"), ("product_id", "foreign_key"),
                ("total_sales_amount", "measure"), ("buy_quantity", "measure"), ("gross_profit", "measure"),
                ("unit_price", "measure"), ("unit_cost", "measure"), ("total_cost_amount", "measure"),
            ],
            3: [
                ("product_id", "primary_key"), ("product_name", "dimension"), ("category_level1", "dimension"),
                ("category_level2", "dimension"), ("brand", "dimension"),
            ],
            4: [
                ("store_id", "primary_key"), ("store_name", "dimension"), ("channel_type", "dimension"),
                ("region", "dimension"), ("city", "dimension"),
            ],
            5: [
                ("user_id", "primary_key"), ("user_level", "dimension"), ("city", "dimension"),
                ("user_name", "dimension"),
            ],
            6: [
                ("promo_id", "primary_key"), ("promo_name", "dimension"), ("promo_type", "dimension"),
            ],
        }
        self.columns = {
            table_id: [FakeColumn(f"c-{table_id}-{name}", table_id, name, role) for name, role in rows]
            for table_id, rows in raw_columns.items()
        }
        self.metrics = {
            "sales_amount": FakeMetric(sales_metric()),
            "order_count": FakeMetric(order_count_metric()),
        }
        self.relations = [
            ("fact_order", "user_id", "dim_user", "user_id", MANY_TO_ONE),
            ("fact_order", "store_id", "dim_store", "store_id", MANY_TO_ONE),
            ("fact_order", "promo_id", "dim_promotion", "promo_id", MANY_TO_ONE),
            ("fact_order_detail", "order_sn", "fact_order", "order_sn", MANY_TO_ONE),
            ("fact_order_detail", "product_id", "dim_product", "product_id", MANY_TO_ONE),
        ]

    async def get_metric_by_name(self, name):
        return next((m for m in self.metrics.values() if m.name == name), None)

    async def get_metric_by_key(self, key):
        return self.metrics.get(key)

    async def get_table_by_name(self, name):
        return self.tables.get(name)

    async def get_table_by_id(self, table_id):
        return next((t for t in self.tables.values() if t.id == table_id), None)

    async def list_columns_by_table_id(self, table_id):
        return list(self.columns.get(table_id, []))

    async def get_column(self, table_id, column_name):
        return next((c for c in self.columns.get(table_id, []) if c.name == column_name), None)

    async def get_column_by_id(self, column_id):
        for columns in self.columns.values():
            for column in columns:
                if column.id == column_id:
                    return column
        return None

    async def list_relations_for_tables(self, table_names):
        names = set(table_names)
        relations = []
        for source_table, source_column, target_table, target_column, cardinality in self.relations:
            if source_table in names and target_table in names:
                relations.append({
                    "source_table": source_table, "source_column": source_column,
                    "target_table": target_table, "target_column": target_column,
                    "operator": "=", "cardinality": cardinality,
                })
        return relations


class _Writer:
    def __call__(self, event):
        pass


class RuntimeStub:
    def __init__(self, context):
        self.context = context
        self.stream_writer = _Writer()


class SchemaContextTest(unittest.IsolatedAsyncioTestCase):
    async def test_product_metric_supplements_unrecalled_fact_table_and_protects_fields(self):
        repo = FakeMetaRepository()
        runtime = RuntimeStub({"meta_mysql_repository": repo})
        state = {
            "query": "2025年各一级类目的销售额分别是多少？",
            "keywords": ["一级类目", "销售额"],
            "retrieved_columns": [{
                "table_name": "dim_product", "column_name": "category_level1",
                "column_id": "c-3-category_level1", "score": 0.55, "alias": ["一级类目"],
            }],
            "retrieved_values": [{
                "table_name": "fact_order", "column_name": "order_status",
                "column_id": "c-1-order_status", "value": "已完成", "matched_text": "已完成",
            }],
            "retrieved_metrics": [{
                "name": "销售额", "metric_key": "sales_amount", "alias": ["销售金额"], "score": 0.7,
            }],
            "retrieved_examples": [],
        }
        merged = await merge_retrieved_info(state, runtime)
        self.assertEqual(merged["metric_resolution_status"], "resolved")
        contract = merged["resolved_metrics"][0]
        self.assertEqual(contract["implementation_key"], "product_level")
        state.update(merged)
        built = await build_schema_context(state, runtime)
        table_names = {table["name"] for table in built["table_infos"]}
        self.assertIn("fact_order_detail", table_names)
        self.assertIn("fact_order", table_names)
        self.assertIn("dim_product", table_names)
        info = built["schema_compression_info"]
        self.assertEqual(info["required_field_retention_rate"], 1.0)
        self.assertTrue(info["join_path_completion"]["complete"])
        required_ids = {item["id"] for item in info["required_fields"]}
        self.assertIn("fact_order_detail.total_sales_amount", required_ids)
        self.assertIn("fact_order.pay_time", required_ids)
        self.assertIn("fact_order.order_status", required_ids)
        self.assertIn("dim_product.category_level1", required_ids)
        self.assertEqual(built["schema_completeness_status"], "PASSED")
        self.assertEqual(built["schema_recovery_status"], "not_needed")
        relation_cards = {
            (r["source_table"], r["target_table"]): r["cardinality"] for r in built["table_relations"]
        }
        self.assertEqual(relation_cards[("fact_order_detail", "fact_order")], MANY_TO_ONE)

    async def test_build_schema_context_matches_legacy_two_node_chain(self):
        repo = FakeMetaRepository()
        runtime = RuntimeStub({"meta_mysql_repository": repo})
        state = {
            "query": "2025年各一级类目的销售额分别是多少？",
            "keywords": ["一级类目", "销售额"],
            "retrieved_columns": [
                {"table_name": "dim_product", "column_name": "category_level1", "score": 0.55},
                {"table_name": "fact_order", "column_name": "pay_amount", "score": 0.7},
            ],
            "retrieved_values": [],
            "retrieved_metrics": [{"name": "销售额", "metric_key": "sales_amount", "alias": ["销售金额"], "score": 0.7}],
            "retrieved_examples": [],
        }
        merged = await merge_retrieved_info(state, runtime)
        state.update(merged)
        legacy_relations = await resolve_table_relations(copy.deepcopy(state), runtime)
        legacy_state = {**state, **legacy_relations}
        legacy_filtered = await filter_table_info(legacy_state, runtime)
        combined = await build_schema_context(copy.deepcopy(state), runtime)
        self.assertEqual(combined["table_infos"], legacy_filtered["table_infos"])
        self.assertEqual(combined["schema_compression_info"], legacy_filtered["schema_compression_info"])
        self.assertEqual(combined["table_relations"], legacy_relations["table_relations"])

    async def test_blocked_resolution_does_not_call_llm(self):
        repo = FakeMetaRepository()
        runtime = RuntimeStub({"meta_mysql_repository": repo})
        state = {
            "query": "各一级类目的销售额是多少？",
            "keywords": ["一级类目", "销售额"],
            "retrieved_columns": [{"table_name": "dim_product", "column_name": "category_level1", "score": 0.8}],
            "retrieved_values": [],
            "retrieved_metrics": [{"name": "销售额", "metric_key": "sales_amount", "alias": ["销售金额"], "score": 0.9}],
            "retrieved_examples": [],
        }
        metric = sales_metric()
        metric["implementations"] = [metric["implementations"][0]]
        repo.metrics["sales_amount"] = FakeMetric(metric)
        merged = await merge_retrieved_info(state, runtime)
        self.assertEqual(merged["metric_resolution_status"], "blocked")
        state.update(merged)
        result = await generate_sql(state, runtime)
        self.assertEqual(result["sql"], "")
        self.assertEqual(result["sql_error_kind"], "metric_semantic")
        self.assertIn("停止生成猜测性 SQL", result["error"])

    def test_full_and_lean_graph_compatibility_and_anomaly_metric_legacy(self):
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
        for old_node in ("resolve_table_relations", "filter_table_info"):
            self.assertNotIn(old_node, full_graph.nodes)
            self.assertNotIn(old_node, lean_graph.nodes)
        for presentation_node in (
            "result_analysis", "chart_decision", "chart_generate", "insight_generation",
            "followup_suggestions", "join_final_outputs", "present_result",
        ):
            self.assertIn(presentation_node, full_graph.nodes)
            self.assertNotIn(presentation_node, lean_graph.nodes)
        # 异动分析依赖的销售额顶层旧字段保持订单口径兼容。
        self.assertEqual(sales_metric()["fact_table"], "fact_order")
        self.assertEqual(sales_metric()["measure_column"], "pay_amount")
        self.assertEqual(sales_metric()["formula"], "SUM(fact_order.pay_amount)")
        self.assertEqual(sales_metric()["default_implementation"], "order_level")


# ------------------------------ SQL 语义校验 ------------------------------


def validator_tables() -> list[dict]:
    return [
        {"name": "fact_order", "columns": [{"name": c} for c in [
            "order_sn", "user_id", "store_id", "promo_id", "order_status", "pay_time",
            "cancel_time", "pay_amount", "discount_amount", "total_item_quantity",
        ]]},
        {"name": "fact_order_detail", "columns": [{"name": c} for c in [
            "detail_id", "order_sn", "product_id", "total_sales_amount", "buy_quantity", "gross_profit",
        ]]},
        {"name": "dim_product", "columns": [{"name": c} for c in [
            "product_id", "product_name", "category_level1", "category_level2", "brand",
        ]]},
        {"name": "dim_store", "columns": [{"name": c} for c in [
            "store_id", "channel_type", "region", "city",
        ]]},
        {"name": "dim_promotion", "columns": [{"name": c} for c in [
            "promo_id", "promo_name", "promo_type",
        ]]},
        {"name": "dim_user", "columns": [{"name": c} for c in [
            "user_id", "user_level",
        ]]},
    ]


def validator_relations(cardinality_overrides: dict | None = None) -> list[dict]:
    relations = [
        {"source_table": "fact_order", "source_column": "store_id", "target_table": "dim_store",
         "target_column": "store_id", "cardinality": MANY_TO_ONE},
        {"source_table": "fact_order", "source_column": "promo_id", "target_table": "dim_promotion",
         "target_column": "promo_id", "cardinality": MANY_TO_ONE},
        {"source_table": "fact_order_detail", "source_column": "order_sn", "target_table": "fact_order",
         "target_column": "order_sn", "cardinality": MANY_TO_ONE},
        {"source_table": "fact_order_detail", "source_column": "product_id", "target_table": "dim_product",
         "target_column": "product_id", "cardinality": MANY_TO_ONE},
    ]
    for relation in relations:
        key = (relation["source_table"], relation["target_table"])
        if cardinality_overrides and key in cardinality_overrides:
            relation["cardinality"] = cardinality_overrides[key]
    return relations


def resolve(query: str, metrics: list[dict] | None = None) -> list[dict]:
    result = resolve_metric_contracts(
        query=query,
        metric_infos=metrics if metrics is not None else [sales_metric()],
        schema_evidence={},
    )
    return result["resolved_metrics"]


def validate(query: str, sql: str, metrics=None, relations=None):
    contracts = resolve(query, metrics)
    return SqlSemanticValidator().validate(
        sql=sql,
        resolved_metrics=contracts,
        table_relations=relations if relations is not None else validator_relations(),
        table_infos=validator_tables(),
    )


class SqlSemanticValidatorTest(unittest.TestCase):
    def test_rejects_order_amount_after_one_to_many_join(self):
        result = validate(
            "各渠道销售额",
            "SELECT s.channel_type, SUM(o.pay_amount) FROM fact_order o "
            "JOIN fact_order_detail d ON o.order_sn = d.order_sn "
            "JOIN dim_store s ON o.store_id = s.store_id "
            "WHERE o.order_status = '已完成' GROUP BY s.channel_type",
        )
        self.assertEqual(result["status"], "failed")
        self.assertIn("METRIC_ORDER_DUPLICATION_RISK", {e["error_type"] for e in result["errors"]})

    def test_passes_product_detail_sales_amount(self):
        result = validate(
            "各一级类目的销售额",
            "SELECT p.category_level1, SUM(d.total_sales_amount) AS sales_amount "
            "FROM fact_order o JOIN fact_order_detail d ON o.order_sn = d.order_sn "
            "JOIN dim_product p ON d.product_id = p.product_id "
            "WHERE o.order_status = '已完成' AND o.pay_time >= '2025-01-01' AND o.pay_time < '2026-01-01' "
            "GROUP BY p.category_level1",
        )
        self.assertEqual(result["status"], "passed", result)
        self.assertEqual(result["verified_metrics"][0]["expected_measure"], "fact_order_detail.total_sales_amount")

    def test_passes_order_level_sales_amount_and_alias_recognition(self):
        result = validate(
            "各渠道销售额",
            "SELECT s.channel_type, SUM(o.pay_amount) FROM fact_order AS o "
            "JOIN dim_store s ON o.store_id = s.store_id "
            "WHERE o.order_status = '已完成' GROUP BY s.channel_type",
        )
        self.assertEqual(result["status"], "passed", result)
        self.assertIn("o", result["parsed"]["table_aliases"])

    def test_passes_count_distinct_order_count(self):
        result = validate(
            "订单数量",
            "SELECT COUNT(DISTINCT o.order_sn) FROM fact_order o WHERE o.order_status = '已完成'",
            metrics=[order_count_metric()],
        )
        self.assertEqual(result["status"], "passed", result)

    def test_passes_exists_filter_without_duplication(self):
        result = validate(
            "购买过手机的订单总支付金额",
            "SELECT SUM(o.pay_amount) FROM fact_order o "
            "WHERE o.order_status = '已完成' AND EXISTS ("
            "SELECT 1 FROM fact_order_detail d JOIN dim_product p ON d.product_id = p.product_id "
            "WHERE d.order_sn = o.order_sn AND p.product_name = '手机')",
        )
        self.assertEqual(result["status"], "passed", result)

    def test_passes_safe_order_preaggregation(self):
        result = validate(
            "购买过手机的订单总支付金额",
            "SELECT SUM(t.pay_amount) FROM ("
            "SELECT o.order_sn, o.pay_amount FROM fact_order o "
            "JOIN fact_order_detail d ON o.order_sn = d.order_sn "
            "WHERE o.order_status = '已完成' GROUP BY o.order_sn, o.pay_amount) t",
        )
        self.assertEqual(result["status"], "passed", result)
        self.assertIn("cte_or_subquery_parsed_by_ast", result["boundary_notes"])

    def test_rejects_metric_grain_mismatch_with_structured_error(self):
        result = validate(
            "各一级类目的销售额",
            "SELECT p.category_level1, SUM(o.pay_amount) FROM fact_order o "
            "JOIN fact_order_detail d ON o.order_sn = d.order_sn "
            "JOIN dim_product p ON d.product_id = p.product_id "
            "WHERE o.order_status = '已完成' GROUP BY p.category_level1",
        )
        self.assertEqual(result["status"], "failed")
        error = next(e for e in result["errors"] if e["error_type"] == "METRIC_GRAIN_MISMATCH")
        self.assertEqual(error["metric_key"], "sales_amount")
        self.assertEqual(error["expected_measure"], "fact_order_detail.total_sales_amount")
        self.assertEqual(error["actual_measure"], "fact_order.pay_amount")
        self.assertIn("粒度不匹配", error["reason"])

    def test_rejects_non_standard_amount_allocation(self):
        sql = """
        WITH order_category AS (
            SELECT fo.order_sn, fo.pay_amount, dp.category_level1,
                   SUM(fod.total_sales_amount) AS category_amount
            FROM fact_order fo
            JOIN fact_order_detail fod ON fo.order_sn = fod.order_sn
            JOIN dim_product dp ON fod.product_id = dp.product_id
            WHERE fo.order_status = '已完成'
            GROUP BY fo.order_sn, fo.pay_amount, dp.category_level1
        ), order_total AS (
            SELECT order_sn, SUM(category_amount) AS total_amount FROM order_category GROUP BY order_sn
        )
        SELECT oc.category_level1,
               SUM(fo.pay_amount * oc.category_amount / ot.total_amount) AS sales_amount
        FROM order_category oc
        JOIN order_total ot ON oc.order_sn = ot.order_sn
        JOIN fact_order fo ON oc.order_sn = fo.order_sn
        GROUP BY oc.category_level1
        """
        result = validate("各一级类目的销售额", sql)
        self.assertEqual(result["status"], "failed")
        error_types = {e["error_type"] for e in result["errors"]}
        self.assertIn("NON_STANDARD_AMOUNT_ALLOCATION", error_types)

    def test_rejects_sum_distinct_pay_amount_as_general_dedup(self):
        result = validate(
            "各渠道销售额",
            "SELECT s.channel_type, SUM(DISTINCT o.pay_amount) FROM fact_order o "
            "JOIN fact_order_detail d ON o.order_sn = d.order_sn "
            "JOIN dim_store s ON o.store_id = s.store_id "
            "WHERE o.order_status = '已完成' GROUP BY s.channel_type",
        )
        self.assertEqual(result["status"], "failed")
        self.assertIn("FORBIDDEN_DISTINCT_AMOUNT_DEDUP", {e["error_type"] for e in result["errors"]})

    def test_fixed_filter_and_time_constraints(self):
        wrong_filter = validate(
            "各一级类目的销售额",
            "SELECT p.category_level1, SUM(d.total_sales_amount) FROM fact_order o "
            "JOIN fact_order_detail d ON o.order_sn = d.order_sn "
            "JOIN dim_product p ON d.product_id = p.product_id "
            "WHERE o.order_status = '已发货' GROUP BY p.category_level1",
        )
        self.assertIn("METRIC_FILTER_VIOLATION", {e["error_type"] for e in wrong_filter["errors"]})
        in_filter = validate(
            "各一级类目的销售额",
            "SELECT p.category_level1, SUM(d.total_sales_amount) FROM fact_order o "
            "JOIN fact_order_detail d ON o.order_sn = d.order_sn "
            "JOIN dim_product p ON d.product_id = p.product_id "
            "WHERE o.order_status IN ('已完成','已发货') GROUP BY p.category_level1",
        )
        self.assertIn("METRIC_FILTER_VIOLATION", {e["error_type"] for e in in_filter["errors"]})
        missing_filter = validate(
            "各一级类目的销售额",
            "SELECT p.category_level1, SUM(d.total_sales_amount) FROM fact_order o "
            "JOIN fact_order_detail d ON o.order_sn = d.order_sn "
            "JOIN dim_product p ON d.product_id = p.product_id GROUP BY p.category_level1",
        )
        self.assertIn("METRIC_FILTER_MISSING", {e["error_type"] for e in missing_filter["errors"]})
        wrong_time = validate(
            "各一级类目的销售额",
            "SELECT p.category_level1, SUM(d.total_sales_amount) FROM fact_order o "
            "JOIN fact_order_detail d ON o.order_sn = d.order_sn "
            "JOIN dim_product p ON d.product_id = p.product_id "
            "WHERE o.order_status = '已完成' AND o.cancel_time >= '2025-01-01' GROUP BY p.category_level1",
        )
        self.assertIn("METRIC_TIME_COLUMN_MISMATCH", {e["error_type"] for e in wrong_time["errors"]})

    def test_aggregation_mismatch(self):
        result = validate(
            "各一级类目的销售额",
            "SELECT p.category_level1, AVG(d.total_sales_amount) FROM fact_order o "
            "JOIN fact_order_detail d ON o.order_sn = d.order_sn "
            "JOIN dim_product p ON d.product_id = p.product_id "
            "WHERE o.order_status = '已完成' GROUP BY p.category_level1",
        )
        self.assertEqual(result["status"], "failed")
        self.assertIn("METRIC_AGGREGATION_MISMATCH", {e["error_type"] for e in result["errors"]})

    def test_unknown_cardinality_and_complex_structure_are_not_verified(self):
        unknown = validate(
            "各渠道销售额",
            "SELECT s.channel_type, SUM(o.pay_amount) FROM fact_order o "
            "JOIN fact_order_detail d ON o.order_sn = d.order_sn "
            "JOIN dim_store s ON o.store_id = s.store_id "
            "WHERE o.order_status = '已完成' GROUP BY s.channel_type",
            relations=validator_relations({("fact_order_detail", "fact_order"): UNKNOWN}),
        )
        self.assertEqual(unknown["status"], "not_verified")
        self.assertTrue(any(note.startswith("join_cardinality_unknown") for note in unknown["boundary_notes"]))
        union = validate(
            "各一级类目的销售额",
            "SELECT p.category_level1, SUM(d.total_sales_amount) FROM fact_order o "
            "JOIN fact_order_detail d ON o.order_sn = d.order_sn JOIN dim_product p ON d.product_id=p.product_id "
            "WHERE o.order_status='已完成' GROUP BY p.category_level1 UNION SELECT 'x', 1",
        )
        self.assertEqual(union["status"], "not_verified")
        self.assertTrue(any(note.startswith("sql_parse_unsupported") for note in union["boundary_notes"]))

    def test_service_wrapper_and_error_classification(self):
        service = SQLValidationService(dw_repository=SimpleNamespace())
        result = service.validate_metric_semantics(
            "SELECT SUM(o.pay_amount) FROM fact_order o WHERE o.order_status='已完成'",
            resolve("2025年销售额是多少"),
            validator_relations(),
            validator_tables(),
        )
        self.assertEqual(result["status"], "passed")
        self.assertTrue(issubclass(SQLSemanticValidationError, ValueError))
        self.assertEqual(classify_sql_error(MetricResolutionError("ambiguous")), "metric_semantic")


class ValidateSqlIntegrationTest(unittest.IsolatedAsyncioTestCase):
    async def test_semantic_failure_enters_existing_correction_loop_with_structured_error(self):
        class FakeDW:
            async def validate_sql(self, sql):
                return None

            async def get_used_columns_from_sql(self, sql):
                return {"category_level1", "pay_amount", "order_sn", "product_id", "order_status"}

            async def get_all_table_names(self):
                return ["fact_order", "fact_order_detail", "dim_product", "dim_store"]

        runtime = SimpleNamespace(
            stream_writer=lambda event: None,
            context={"dw_mysql_repository": FakeDW()},
        )
        contracts = resolve("各一级类目的销售额")
        state = {
            "sql": (
                "SELECT p.category_level1, SUM(o.pay_amount) FROM fact_order o "
                "JOIN fact_order_detail d ON o.order_sn = d.order_sn "
                "JOIN dim_product p ON d.product_id = p.product_id "
                "WHERE o.order_status = '已完成' GROUP BY p.category_level1"
            ),
            "query": "各一级类目的销售额",
            "table_infos": validator_tables(),
            "table_relations": validator_relations(),
            "retrieved_values": [],
            "resolved_metrics": contracts,
            "retry_count": 0,
        }
        result = await validate_sql(state, runtime)
        self.assertEqual(result["sql_error_kind"], "repairable")
        self.assertEqual(result["sql_semantic_status"], "failed")
        self.assertEqual(result["sql_semantic_errors"][0]["error_type"], "METRIC_GRAIN_MISMATCH")
        self.assertEqual(result["retry_count"], 1)

    async def test_blocked_metric_resolution_does_not_enter_correction(self):
        runtime = SimpleNamespace(
            stream_writer=lambda event: None,
            context={"dw_mysql_repository": SimpleNamespace()},
        )
        state = {
            "sql": "",
            "query": "各一级类目的销售额",
            "metric_resolution_status": "blocked",
            "metric_resolution_error": "指标口径无法可靠确定",
            "retry_count": 0,
        }
        result = await validate_sql(state, runtime)
        self.assertEqual(result["sql_error_kind"], "metric_semantic")
        self.assertEqual(result["retry_count"], 0)
        self.assertIsNone(result["sql_result"])


if __name__ == "__main__":
    unittest.main()
