"""JOIN 关系结构化校验 V2.0 确定性单元测试（不调用真实模型/数据库）。"""
from __future__ import annotations

import copy
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda
from langgraph.graph import END, START, StateGraph

from app.agent.data_agent.context import DataAgentContext
from app.agent.data_agent.nodes.correct_sql import correct_sql
from app.agent.data_agent.nodes.validate_sql import validate_sql
from app.agent.data_agent.sql_routing import route_after_validation
from app.agent.data_agent.state import DataAgentState
from app.service.sql_error_handling import classify_sql_error
from app.service.sql_join_validation import SQLJoinRelationError, validate_join_relations
from app.service.sql_validation_service import SQLValidationService


def join_tables() -> list[dict]:
    def columns(names: list[str]) -> list[dict]:
        return [{"name": name} for name in names]

    return [
        {"name": "fact_order", "columns": columns([
            "order_sn", "store_id", "user_id", "promo_id", "order_status",
            "pay_time", "pay_amount", "total_item_quantity",
        ])},
        {"name": "fact_order_detail", "columns": columns([
            "detail_id", "order_sn", "product_id", "total_sales_amount", "buy_quantity",
        ])},
        {"name": "dim_product", "columns": columns([
            "product_id", "product_name", "category_level1", "brand",
        ])},
        {"name": "dim_store", "columns": columns([
            "store_id", "region", "city", "channel_type",
        ])},
        {"name": "dim_user", "columns": columns(["user_id", "user_level"])},
        {"name": "dim_promotion", "columns": columns(["promo_id", "promo_type"])},
    ]


def join_relations() -> list[dict]:
    return [
        {"source_table": "fact_order", "source_column": "store_id",
         "target_table": "dim_store", "target_column": "store_id",
         "operator": "=", "cardinality": "MANY_TO_ONE"},
        {"source_table": "fact_order", "source_column": "user_id",
         "target_table": "dim_user", "target_column": "user_id",
         "operator": "=", "cardinality": "MANY_TO_ONE"},
        {"source_table": "fact_order", "source_column": "promo_id",
         "target_table": "dim_promotion", "target_column": "promo_id",
         "operator": "=", "cardinality": "MANY_TO_ONE"},
        {"source_table": "fact_order_detail", "source_column": "order_sn",
         "target_table": "fact_order", "target_column": "order_sn",
         "operator": "=", "cardinality": "MANY_TO_ONE"},
        {"source_table": "fact_order_detail", "source_column": "product_id",
         "target_table": "dim_product", "target_column": "product_id",
         "operator": "=", "cardinality": "MANY_TO_ONE"},
    ]


CORRECT_JOIN_SQL = (
    "SELECT SUM(fod.total_sales_amount) AS sales "
    "FROM fact_order_detail fod "
    "JOIN dim_product dp ON fod.product_id = dp.product_id"
)
F04_WRONG_SQL = (
    "SELECT SUM(fod.total_sales_amount) AS sales "
    "FROM fact_order_detail fod "
    "JOIN dim_product dp ON fod.order_sn = dp.product_id"
)
MULTI_TABLE_SQL = (
    "SELECT dp.category_level1 AS 一级商品类目, SUM(fod.total_sales_amount) AS 销售额 "
    "FROM fact_order fo "
    "JOIN dim_store ds ON fo.store_id = ds.store_id "
    "JOIN fact_order_detail fod ON fo.order_sn = fod.order_sn "
    "JOIN dim_product dp ON fod.product_id = dp.product_id "
    "WHERE fo.order_status = '已完成' "
    "AND fo.pay_time >= '2025-01-01 00:00:00' AND fo.pay_time < '2026-01-01 00:00:00' "
    "AND ds.region = '华北' GROUP BY dp.category_level1 ORDER BY 销售额 DESC"
)


def validate(sql: str, relations: list[dict] | None = None) -> dict:
    return validate_join_relations(
        sql=sql,
        table_relations=join_relations() if relations is None else relations,
        table_infos=join_tables(),
    )


class JoinRelationValidationTest(unittest.TestCase):
    def test_j01_correct_join_relation_passes(self):
        result = validate(CORRECT_JOIN_SQL)
        self.assertEqual(result["status"], "passed", result)
        self.assertEqual(result["errors"], [])
        self.assertEqual(len(result["actual_relations"]), 1)
        self.assertEqual(result["actual_relations"][0]["source_table"], "fact_order_detail")
        self.assertEqual(result["actual_relations"][0]["source_column"], "product_id")
        self.assertEqual(result["actual_relations"][0]["target_table"], "dim_product")
        self.assertEqual(result["actual_relations"][0]["target_column"], "product_id")

    def test_j02_f04_wrong_relation_fields_fail_with_structured_error(self):
        result = validate(F04_WRONG_SQL)
        self.assertEqual(result["status"], "failed", result)
        self.assertEqual(len(result["errors"]), 1)
        error = result["errors"][0]
        self.assertEqual(error["error_type"], "JOIN_RELATION_MISMATCH")
        self.assertEqual(error["status"], "failed")
        self.assertTrue(error["repairable"])
        self.assertEqual(error["actual_relation"], {
            "source_table": "fact_order_detail",
            "source_column": "order_sn",
            "target_table": "dim_product",
            "target_column": "product_id",
            "operator": "=",
        })
        expected = error["expected_relations"]
        self.assertTrue(any(
            item["source_table"] == "fact_order_detail"
            and item["source_column"] == "product_id"
            and item["target_table"] == "dim_product"
            and item["target_column"] == "product_id"
            for item in expected
        ))
        self.assertIn("JOIN关系与已确认", error["reason"])
        with self.assertRaises(SQLJoinRelationError) as caught:
            raise SQLJoinRelationError(result["errors"])
        self.assertIn("fact_order_detail.order_sn", str(caught.exception))
        self.assertIn("fact_order_detail.product_id", str(caught.exception))

    def test_j03_alias_variation_and_case_insensitive_identifiers_pass(self):
        for sql in (
            CORRECT_JOIN_SQL.replace("fod", "d").replace("dp", "p"),
            "SELECT SUM(d.total_sales_amount) FROM FACT_ORDER_DETAIL d "
            "JOIN DIM_PRODUCT p ON d.product_id = p.product_id",
            "SELECT SUM(d.total_sales_amount) FROM `fact_order_detail` AS d "
            "LEFT JOIN `dim_product` AS p ON d.product_id = p.product_id",
        ):
            with self.subTest(sql=sql):
                result = validate(sql)
                self.assertEqual(result["status"], "passed", result)

    def test_j04_swapped_equality_operands_pass(self):
        sql = CORRECT_JOIN_SQL.replace(
            "fod.product_id = dp.product_id",
            "dp.product_id = fod.product_id",
        )
        self.assertEqual(validate(sql)["status"], "passed")
        # 可信关系本身反向存储时也应视为等价。
        reversed_relations = copy.deepcopy(join_relations())
        for relation in reversed_relations:
            if relation["source_table"] == "fact_order_detail" and relation["target_table"] == "dim_product":
                relation["source_table"], relation["target_table"] = relation["target_table"], relation["source_table"]
                relation["source_column"], relation["target_column"] = relation["target_column"], relation["source_column"]
        result = validate(CORRECT_JOIN_SQL, reversed_relations)
        self.assertEqual(result["status"], "passed", result)

    def test_j05_correct_left_join_passes(self):
        sql = CORRECT_JOIN_SQL.replace("JOIN dim_product", "LEFT JOIN dim_product")
        self.assertEqual(validate(sql)["status"], "passed")

    def test_j06_correct_multi_table_join_passes(self):
        result = validate(MULTI_TABLE_SQL)
        self.assertEqual(result["status"], "passed", result)
        self.assertEqual(len(result["actual_relations"]), 3)
        self.assertEqual(len(result["verified_relations"]), 3)

    def test_j07_legal_constant_filters_in_on_do_not_fail(self):
        for sql in (
            CORRECT_JOIN_SQL + " AND dp.brand = '华为'",
            CORRECT_JOIN_SQL + " AND dp.brand IN ('华为', '小米')",
            CORRECT_JOIN_SQL + " AND fod.buy_quantity > 0",
            CORRECT_JOIN_SQL + " AND (dp.brand = '华为') AND (fod.order_sn BETWEEN 'a' AND 'b')",
        ):
            with self.subTest(sql=sql):
                result = validate(sql)
                self.assertEqual(result["status"], "passed", result)
                self.assertEqual(len(result["actual_relations"]), 1)

    def test_j08_correct_relation_plus_wrong_cross_table_condition_fails(self):
        sql = CORRECT_JOIN_SQL + " AND fod.order_sn = dp.product_id"
        result = validate(sql)
        self.assertEqual(result["status"], "failed", result)
        self.assertEqual(len(result["errors"]), 1)
        self.assertEqual(result["errors"][0]["actual_relation"]["source_column"], "order_sn")
        self.assertEqual(len(result["verified_relations"]), 1)

    def test_j09_missing_trusted_relation_is_not_verified_not_passed(self):
        result = validate(CORRECT_JOIN_SQL, relations=[])
        self.assertEqual(result["status"], "not_verified", result)
        self.assertEqual(result["errors"], [])
        self.assertTrue(any("no_confirmed_join_relation" in note for note in result["boundary_notes"]))
        self.assertEqual(result["unverified_relations"][0]["reason"], "no_confirmed_join_relation")

        partial = validate("SELECT SUM(d.total_sales_amount) FROM fact_order_detail d JOIN dim_user u ON d.order_sn = u.user_id")
        self.assertEqual(partial["status"], "not_verified", partial)
        self.assertEqual(partial["errors"], [])

    def test_j10_unsupported_join_forms_are_not_verified(self):
        cases = {
            "using": (
                "SELECT SUM(fod.total_sales_amount) FROM fact_order_detail fod "
                "JOIN dim_product dp USING (product_id)"
            ),
            "natural": "SELECT * FROM fact_order_detail NATURAL JOIN dim_product",
            "or_condition": (
                "SELECT SUM(fod.total_sales_amount) FROM fact_order_detail fod "
                "JOIN dim_product dp ON fod.product_id = dp.product_id OR dp.product_id = '1'"
            ),
            "complex_expression": (
                "SELECT SUM(fod.total_sales_amount) FROM fact_order_detail fod "
                "JOIN dim_product dp ON fod.product_id = dp.product_id "
                "AND COALESCE(dp.brand, '') = '华为'"
            ),
            "derived_cte": (
                "WITH d AS (SELECT product_id FROM fact_order_detail) "
                "SELECT * FROM d JOIN dim_product dp ON d.product_id = dp.product_id"
            ),
            "no_on": "SELECT * FROM fact_order_detail JOIN dim_product",
            "filter_only": "SELECT * FROM fact_order_detail JOIN dim_product ON dp.brand = '华为'",
        }
        for name, sql in cases.items():
            with self.subTest(name=name):
                result = validate(sql)
                self.assertEqual(result["status"], "not_verified", result)
                self.assertEqual(result["errors"], [])
                self.assertTrue(result["boundary_notes"], result)

    def test_j11_repeated_physical_table_join_wrong_is_not_masked(self):
        both_correct = (
            "SELECT SUM(fod.total_sales_amount) FROM fact_order_detail fod "
            "JOIN dim_product dp1 ON fod.product_id = dp1.product_id "
            "JOIN dim_product dp2 ON fod.product_id = dp2.product_id"
        )
        self.assertEqual(validate(both_correct)["status"], "passed")
        one_wrong = (
            "SELECT SUM(fod.total_sales_amount) FROM fact_order_detail fod "
            "JOIN dim_product dp1 ON fod.product_id = dp1.product_id "
            "JOIN dim_product dp2 ON fod.order_sn = dp2.product_id"
        )
        result = validate(one_wrong)
        self.assertEqual(result["status"], "failed", result)
        self.assertEqual(len(result["errors"]), 1)
        self.assertEqual(result["errors"][0]["join_index"], 1)
        self.assertEqual(result["errors"][0]["actual_relation"]["source_column"], "order_sn")
        self.assertEqual(len(result["verified_relations"]), 1)

    def test_j12_single_table_query_does_not_trigger_join_validation(self):
        result = validate("SELECT SUM(pay_amount) FROM fact_order")
        self.assertEqual(result["status"], "not_applicable")
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["boundary_notes"], [])

    def test_multiple_expected_candidates_are_all_returned_for_repair(self):
        relations = copy.deepcopy(join_relations())
        relations.append({
            "source_table": "fact_order_detail", "source_column": "detail_id",
            "target_table": "dim_product", "target_column": "product_id",
            "operator": "=", "cardinality": "MANY_TO_ONE",
        })
        result = validate(F04_WRONG_SQL, relations)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(len(result["errors"][0]["expected_relations"]), 2)
        self.assertTrue(any(note.startswith("multiple_expected_join_relations") for note in result["warnings"]))

    def test_error_is_classified_repairable_and_service_wrapper_exposes_validator(self):
        result = validate(F04_WRONG_SQL)
        self.assertEqual(classify_sql_error(SQLJoinRelationError(result["errors"])), "repairable")
        service = SQLValidationService(dw_repository=SimpleNamespace())
        wrapped = service.validate_join_relations(
            sql=F04_WRONG_SQL,
            table_relations=join_relations(),
            table_infos=join_tables(),
        )
        self.assertEqual(wrapped["status"], "failed")


class FakeDW:
    async def validate_sql(self, sql):
        return None

    async def get_used_columns_from_sql(self, sql):
        return {column["name"] for table in join_tables() for column in table["columns"]}

    async def get_all_table_names(self):
        return [table["name"] for table in join_tables()]


def runtime_stub(repo=None):
    return SimpleNamespace(
        stream_writer=lambda event: None,
        context={"dw_mysql_repository": repo or FakeDW()},
    )


def base_state(sql: str, **overrides) -> dict:
    state = {
        "sql": sql,
        "query": "",
        "table_infos": join_tables(),
        "table_relations": join_relations(),
        "retrieved_values": [],
        "resolved_metrics": [],
        "retry_count": 0,
    }
    state.update(overrides)
    return state


class ValidateSqlJoinIntegrationTest(unittest.IsolatedAsyncioTestCase):
    async def test_f04_join_failure_is_repairable_and_exposes_structured_error(self):
        result = await validate_sql(base_state(F04_WRONG_SQL), runtime_stub())
        self.assertEqual(result["sql_error_kind"], "repairable")
        self.assertEqual(result["sql_error_stage"], "validate")
        self.assertEqual(result["retry_count"], 1)
        self.assertIn("SQL JOIN 关系校验失败", result["error"])
        self.assertEqual(result["sql_join_relation_status"], "failed")
        self.assertEqual(result["sql_join_relation_errors"][0]["error_type"], "JOIN_RELATION_MISMATCH")
        report = result["sql_semantic_report"]
        self.assertEqual(report["overall_status"], "failed")
        self.assertEqual(report["join_status"], "failed")
        self.assertEqual(report["join_error_count"], 1)
        self.assertFalse(report["semantic_complete"])
        self.assertEqual(route_after_validation(result), "correct_sql")

    async def test_correct_join_passes_and_reports_passed(self):
        result = await validate_sql(base_state(CORRECT_JOIN_SQL), runtime_stub())
        self.assertIsNone(result["error"])
        self.assertIsNone(result["sql_error_kind"])
        self.assertEqual(result["sql_join_relation_status"], "passed")
        self.assertEqual(result["sql_join_relation_errors"], [])
        self.assertEqual(result["sql_semantic_report"]["join_status"], "passed")
        self.assertEqual(result["sql_semantic_report"]["overall_status"], "passed")
        self.assertTrue(result["sql_semantic_report"]["semantic_complete"])

    async def test_not_verified_join_does_not_trigger_correction_but_is_not_reported_passed(self):
        result = await validate_sql(base_state(CORRECT_JOIN_SQL, table_relations=[]), runtime_stub())
        self.assertIsNone(result["error"])
        self.assertIsNone(result["sql_error_kind"])
        self.assertEqual(result.get("retry_count", 0), 0)
        self.assertEqual(result["sql_join_relation_status"], "not_verified")
        self.assertEqual(result["sql_semantic_report"]["overall_status"], "not_verified")
        self.assertFalse(result["sql_semantic_report"]["semantic_complete"])
        self.assertTrue(result["sql_join_relation_validation"]["boundary_notes"])

    async def test_join_failure_enters_existing_correction_loop_and_recovers(self):
        events = {"correct": 0, "execute": 0, "saw_join_errors": []}

        async def stub_correct(state):
            events["correct"] += 1
            events["saw_join_errors"].append(copy.deepcopy(state.get("sql_join_relation_errors")))
            return {"sql": CORRECT_JOIN_SQL, "sql_evidence": CORRECT_JOIN_SQL}

        async def stub_execute(state):
            events["execute"] += 1
            return {"sql_result": [{"sales": 1}]}

        async def stub_translate(state):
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
        graph = builder.compile()
        final = await graph.ainvoke(base_state(F04_WRONG_SQL), context={"dw_mysql_repository": FakeDW()})
        self.assertEqual(events["correct"], 1)
        self.assertEqual(events["execute"], 1)
        self.assertEqual(events["saw_join_errors"][0][0]["error_type"], "JOIN_RELATION_MISMATCH")
        self.assertIsNone(final["error"])
        self.assertEqual(final["sql"], CORRECT_JOIN_SQL)
        self.assertEqual(final["sql_join_relation_status"], "passed")

    async def test_validate_references_no_longer_uses_field_existence_as_join_check(self):
        service = SQLValidationService(dw_repository=FakeDW())
        violations = await service.validate_references(
            sql=F04_WRONG_SQL,
            table_infos=join_tables(),
            table_relations=join_relations(),
            retrieved_values=[],
            query="",
        )
        self.assertEqual(violations, [])

    async def test_correct_sql_prompt_receives_structured_join_errors(self):
        captured = {}

        def model_response(prompt):
            captured["prompt"] = prompt.to_string()
            return AIMessage(content=CORRECT_JOIN_SQL)

        join_error = validate(F04_WRONG_SQL)
        state = {
            "query": "按商品类目统计销售额",
            "sql": F04_WRONG_SQL,
            "error": "SQL JOIN 关系校验失败：JOIN_RELATION_MISMATCH",
            "table_infos": join_tables(),
            "table_relations": join_relations(),
            "metric_infos": [],
            "resolved_metrics": [],
            "retrieved_values": [],
            "sql_semantic_errors": [],
            "sql_query_semantic_errors": [],
            "sql_join_relation_errors": join_error["errors"],
            "date_info": {"date": "2026-12-26", "quarter": "Q4"},
            "db_info": {"dialect": "mysql", "version": "8.0.46"},
        }
        with patch("app.agent.data_agent.nodes.correct_sql.get_context_llm",
                   return_value=RunnableLambda(model_response)):
            result = await correct_sql(state, runtime_stub())
        self.assertEqual(result["sql"], CORRECT_JOIN_SQL)
        prompt = captured["prompt"]
        self.assertIn("结构化 JOIN 关系错误", prompt)
        self.assertIn("JOIN_RELATION_MISMATCH", prompt)
        self.assertIn("fact_order_detail", prompt)
        self.assertIn("expected_relations", prompt)
        self.assertIn("actual_relation", prompt)


if __name__ == "__main__":
    unittest.main()
