"""Query Rewrite V2.0 会话存储、结果摘要与结果回流离线测试（不调用真实模型/数据库）。"""
from __future__ import annotations

import asyncio
import json
import unittest
from decimal import Decimal
from unittest import TestCase

from app.config.conversation_memory_config import ConversationMemoryConfig
from app.service.chat_service import ChatService
from app.service.conversation_context import (
    ConversationHistory,
    QueryResultSummary,
    conversation_history,
    conversation_store,
)
from app.service.query_result_summary import build_query_result_summary


def sample_state(*, rows=None, sql=None, error=None, intent="query_database", rewritten=None):
    contract = {
        "metric_key": "sales_amount",
        "name": "销售额",
        "status": "resolved",
        "implementation_key": "product_level",
        "aggregation": "SUM",
        "measure_ref": "fact_order_detail.total_sales_amount",
        "time_column": "fact_order.pay_time",
        "filters": [{"column": "fact_order.order_status", "operator": "=", "value": "已完成"}],
    }
    return {
        "intent": intent,
        "rewritten_query": rewritten or "2026年各区域销售额",
        "rewrite_status": "rewritten",
        "referenced_turn_id": None,
        "referenced_entities": [],
        "agent_result": {
            "error": error,
            "sql": sql or (
                "SELECT ds.region AS 大区, dp.category_level1 AS 类目, "
                "SUM(fod.total_sales_amount) AS 销售额, rn AS 排名 "
                "FROM fact_order_detail fod JOIN dim_store ds ON fod.order_id = ds.id "
                "WHERE fo.order_status = '已完成' AND fo.pay_time >= '2026-01-01' "
                "AND fo.pay_time < '2027-01-01'"
            ),
            "sql_result": rows if rows is not None else [
                {"大区": "华北", "类目": "手机数码", "销售额": Decimal("123.45"), "排名": 1},
                {"大区": "华北", "类目": "家用电器", "销售额": Decimal("100.00"), "排名": 2},
                {"大区": "华南", "类目": "手机数码", "销售额": Decimal("90.00"), "排名": 1},
            ],
            "resolved_metrics": [contract],
        },
    }


class FakeGraph:
    def __init__(self, state):
        self.state = state
        self.calls = []

    async def ainvoke(self, *, input, context):
        self.calls.append(input)
        return self.state

    async def astream(self, *, input, context, stream_mode):
        self.calls.append(input)
        yield "custom", {"type": "sse", "content": "ok"}
        yield "values", self.state


def service(graph):
    return ChatService(graph, None, None, None, None, None, None, None)


class ConversationStorageTest(TestCase):
    def setUp(self):
        conversation_history.clear_all()
        conversation_store.clear_all()

    def test_default_three_turn_sliding_window(self):
        history = ConversationHistory()
        self.assertEqual(history.max_turns, 3)
        for idx in range(4):
            history.record_turn(
                "s", original_query=f"q{idx}", rewritten_query=f"rw{idx}",
                intent="query_database", status="success",
            )
        turns = history.recent_turns("s")
        self.assertEqual([t.original_query for t in turns], ["q1", "q2", "q3"])
        self.assertEqual(history.recent("s"), ["rw1", "rw2", "rw3"])

    def test_fourth_turn_evicts_oldest_and_sessions_are_isolated(self):
        history = ConversationHistory()
        for idx in range(4):
            history.record_turn("a", original_query=f"a{idx}", rewritten_query=f"ra{idx}",
                                intent="query_database", status="success")
        history.record_turn("b", original_query="b0", rewritten_query="rb0",
                            intent="query_database", status="success")
        self.assertEqual([t.turn_id for t in history.recent_turns("a")][0],
                         history.recent_turns("a")[0].turn_id)
        self.assertNotIn("a0", [t.original_query for t in history.recent_turns("a")])
        self.assertEqual([t.original_query for t in history.recent_turns("b")], ["b0"])
        self.assertEqual(history.turn_count("a"), 3)
        history.clear("a")
        self.assertEqual(history.recent_turns("a"), [])
        self.assertEqual(history.turn_count("b"), 1)

    def test_turn_binds_question_and_result_summary(self):
        summary = build_query_result_summary(sample_state()["agent_result"])
        history = ConversationHistory()
        turn = history.record_turn(
            "s", original_query="原问题", rewritten_query="改写问题",
            intent="query_database", status="success", result_summary=summary,
            referenced_turn_id="turn_prev", referenced_entities=[{"大区": "华北"}],
        )
        stored = history.recent_turns("s")[0]
        self.assertEqual(stored.turn_id, turn.turn_id)
        self.assertEqual(stored.original_query, "原问题")
        self.assertEqual(stored.result_summary.row_count, 3)
        self.assertEqual(stored.referenced_turn_id, "turn_prev")
        self.assertEqual(stored.referenced_entities, ({"大区": "华北"},))

    def test_global_session_capacity(self):
        history = ConversationHistory(max_turns=3, max_sessions=2)
        history.record_turn("s1", original_query="q", rewritten_query="q", intent="query_database", status="success")
        history.record_turn("s2", original_query="q", rewritten_query="q", intent="query_database", status="success")
        history.record_turn("s3", original_query="q", rewritten_query="q", intent="query_database", status="success")
        self.assertEqual(history.session_count, 2)
        self.assertEqual(history.recent_turns("s1"), [])

    def test_legacy_history_interface(self):
        history = ConversationHistory()
        history.append("s", "查询华东销售额")
        self.assertEqual(history.recent("s"), ["查询华东销售额"])
        self.assertEqual(history.recent_turns("s")[0].rewritten_query, "查询华东销售额")
        history.append("s", "")
        history.append(None, "x")
        self.assertEqual(history.turn_count("s"), 1)
        conversation_history.append("legacy", "旧接口问题")
        self.assertEqual(conversation_history.recent("legacy"), ["旧接口问题"])
        conversation_history.clear_all()


class QueryResultSummaryTest(TestCase):
    def test_summary_extracts_contract_dimensions_filters_time_and_entities(self):
        summary = build_query_result_summary(sample_state()["agent_result"])
        self.assertIsNotNone(summary)
        self.assertEqual(summary.row_count, 3)
        self.assertFalse(summary.is_truncated)
        self.assertEqual(summary.completeness_status, "complete")
        self.assertEqual(summary.metric_contracts[0]["metric_key"], "sales_amount")
        self.assertEqual(summary.metric_contracts[0]["implementation_key"], "product_level")
        self.assertEqual(list(summary.dimensions), ["大区", "类目"])
        self.assertEqual(summary.time_ranges[0]["start"], "2026-01-01")
        self.assertEqual(summary.time_ranges[0]["end"], "2027-01-01")
        self.assertEqual(summary.time_ranges[0]["end_inclusive"], False)
        filter_values = {(f["column"], str(f["value"])) for f in summary.filters}
        self.assertIn(("fact_order.order_status", "已完成"), filter_values)
        # 保留原始行顺序、维度组合与排名
        entities = list(summary.result_entities)
        self.assertEqual([e["row_index"] for e in entities], [1, 2, 3])
        self.assertEqual(entities[0]["大区"], "华北")
        self.assertEqual(entities[0]["类目"], "手机数码")
        self.assertEqual(entities[0]["rank"], 1)
        self.assertEqual(entities[1]["类目"], "家用电器")
        self.assertEqual(entities[2]["大区"], "华南")
        self.assertEqual(entities[0]["销售额"], 123.45)

    def test_multidim_combinations_not_merged(self):
        rows = [
            {"大区": "华北", "类目": "手机数码", "销售额": 10},
            {"大区": "华北", "类目": "家用电器", "销售额": 9},
            {"大区": "华南", "类目": "手机数码", "销售额": 8},
        ]
        summary = build_query_result_summary(sample_state(rows=rows)["agent_result"])
        combos = [(e["大区"], e["类目"]) for e in summary.result_entities]
        self.assertEqual(combos, [("华北", "手机数码"), ("华北", "家用电器"), ("华南", "手机数码")])

    def test_large_result_truncation_keeps_original_row_count(self):
        rows = [
            {"大区": f"区{i}", "销售额": i}
            for i in range(75)
        ]
        summary = build_query_result_summary(sample_state(rows=rows)["agent_result"])
        self.assertEqual(summary.row_count, 75)
        self.assertEqual(len(summary.result_entities), 30)
        self.assertTrue(summary.is_truncated)
        self.assertEqual(summary.completeness_status, "truncated")
        self.assertLessEqual(summary.char_size, 4000)

    def test_char_budget_truncation(self):
        rows = [{"大区": f"区{i}", "类目": f"类目{i}", "销售额": i} for i in range(30)]
        config = ConversationMemoryConfig(max_result_entities_per_turn=30, max_summary_chars_per_turn=700)
        summary = build_query_result_summary(sample_state(rows=rows)["agent_result"], config=config)
        self.assertTrue(summary.is_truncated)
        self.assertEqual(summary.row_count, 30)
        self.assertLess(len(summary.result_entities), 30)
        self.assertLessEqual(summary.char_size, 700)

    def test_empty_result_is_complete_empty_not_failure(self):
        summary = build_query_result_summary(sample_state(rows=[])["agent_result"])
        self.assertIsNotNone(summary)
        self.assertEqual(summary.row_count, 0)
        self.assertEqual(summary.result_entities, ())
        self.assertFalse(summary.is_truncated)
        self.assertEqual(summary.completeness_status, "empty")

    def test_failed_or_unexecuted_result_has_no_summary(self):
        self.assertIsNone(build_query_result_summary(sample_state(error="db failed", rows=None)["agent_result"]))
        self.assertIsNone(build_query_result_summary({"error_response": "失败"}))
        self.assertIsNone(build_query_result_summary({"sql_result": None}))
        self.assertIsNone(build_query_result_summary(None))

    def test_summary_does_not_store_full_result_set(self):
        rows = [{"大区": f"区{i}", "销售额": i} for i in range(500)]
        summary = build_query_result_summary(sample_state(rows=rows)["agent_result"])
        payload = json.dumps(summary.to_dict(), ensure_ascii=False)
        self.assertNotIn("区499", payload)
        self.assertLessEqual(summary.char_size, 4000)

    def test_unknown_time_marked_when_no_time_predicate(self):
        state = sample_state(sql="SELECT ds.region AS 大区, SUM(pay_amount) AS 销售额 FROM fact_order fo WHERE order_status = '已完成'")
        summary = build_query_result_summary(state["agent_result"])
        self.assertIn("time_ranges", summary.unknown_items)
        self.assertEqual(summary.time_ranges, ())

    def test_multiple_or_time_windows_marked_unknown_not_bogus_range(self):
        sql = (
            "SELECT fo.order_status AS 大区, SUM(fo.pay_amount) AS 销售额 FROM fact_order fo "
            "WHERE fo.order_status = '已完成' AND ("
            "(fo.pay_time >= '2025-01-01' AND fo.pay_time < '2025-02-01') OR "
            "(fo.pay_time >= '2026-01-01' AND fo.pay_time < '2026-02-01'))"
        )
        summary = build_query_result_summary(sample_state(sql=sql)["agent_result"])
        self.assertEqual(summary.time_ranges, ())
        self.assertIn("time_ranges", summary.unknown_items)
        self.assertIn("time_ranges_multiple_windows", summary.unknown_items)
        # 契约过滤与 SQL 同列同意值不重复记录
        status_filters = [
            f for f in summary.filters if f["column"].split(".")[-1] == "order_status"
        ]
        self.assertEqual(len(status_filters), 1)


class ChatServiceBackflowTest(TestCase):
    def setUp(self):
        conversation_history.clear_all()
        conversation_store.clear_all()

    def test_stream_and_nonstream_record_same_structure(self):
        state = sample_state(rewritten="2026年各区域销售额")
        asyncio.run(service(FakeGraph(state)).run_once("2026年各区域销售额", session_id="run"))
        async def collect():
            return [event async for event in service(FakeGraph(state)).stream_chat(
                "2026年各区域销售额", session_id="stream")]
        events = asyncio.run(collect())
        self.assertEqual(events[0], {"type": "session", "session_id": "stream"})
        run_turn = conversation_history.recent_turns("run")[0]
        stream_turn = conversation_history.recent_turns("stream")[0]
        self.assertEqual(run_turn.status, "success")
        self.assertEqual(stream_turn.status, "success")
        self.assertEqual(run_turn.result_summary.to_dict(), stream_turn.result_summary.to_dict())
        self.assertEqual(conversation_history.turn_count("run"), 1)
        self.assertEqual(conversation_history.turn_count("stream"), 1)

    def test_failed_query_keeps_failed_status_without_summary_and_does_not_overwrite_success(self):
        asyncio.run(service(FakeGraph(sample_state())).run_once("查销售额", session_id="s"))
        failed = sample_state(error="数据库失败", rows=None)
        asyncio.run(service(FakeGraph(failed)).run_once("那华南呢", session_id="s"))
        turns = conversation_history.recent_turns("s")
        self.assertEqual(len(turns), 2)
        self.assertEqual(turns[0].status, "success")
        self.assertIsNotNone(turns[0].result_summary)
        self.assertEqual(turns[1].status, "failed")
        self.assertIsNone(turns[1].result_summary)
        # 兼容旧 conversation_store 行为：失败轮不覆盖
        self.assertEqual(conversation_store.get("s").original_query, "查销售额")

    def test_empty_result_recorded_as_empty(self):
        empty_rows = sample_state(rows=[])["agent_result"]
        asyncio.run(service(FakeGraph({
            "intent": "query_database", "agent_result": empty_rows,
        })).run_once("查空结果", session_id="empty"))
        turn = conversation_history.recent_turns("empty")[0]
        self.assertEqual(turn.status, "empty")
        self.assertIsNotNone(turn.result_summary)
        self.assertEqual(turn.result_summary.row_count, 0)
        self.assertEqual(turn.result_summary.completeness_status, "empty")

    def test_rewrite_metadata_is_stored_on_turn(self):
        state = sample_state()
        state["referenced_turn_id"] = "turn_x"
        state["referenced_entities"] = [{"大区": "华北", "类目": "手机数码"}]
        asyncio.run(service(FakeGraph(state)).run_once("这些类目", session_id="ref"))
        turn = conversation_history.recent_turns("ref")[0]
        self.assertEqual(turn.rewrite_status, "rewritten")
        self.assertEqual(turn.referenced_turn_id, "turn_x")
        self.assertEqual(turn.referenced_entities, ({"大区": "华北", "类目": "手机数码"},))

    def test_direct_answer_not_written_to_query_store(self):
        state = {"intent": "direct_answer", "agent_result": {"error": None}}
        asyncio.run(service(FakeGraph(state)).run_once("什么是RAG", session_id="knowledge"))
        self.assertIsNone(conversation_store.get("knowledge"))
        turn = conversation_history.recent_turns("knowledge")[0]
        self.assertEqual(turn.intent, "direct_answer")
        self.assertIsNone(turn.result_summary)

    def test_anomaly_request_still_supported(self):
        state = {
            "intent": "anomaly_analysis",
            "rewritten_query": "为什么7月销售额比6月下降？",
            "agent_result": {
                "error": None,
                "analysis_request": {
                    "metric": "销售额", "target_period": "2025-07",
                    "comparison_period": "2025-06", "expected_direction": "decrease",
                    "filters": [{"dimension": "城市", "value": "上海", "operator": "="}],
                },
            },
        }
        asyncio.run(service(FakeGraph(state)).run_once("为什么7月下降", session_id="anomaly"))
        stored = conversation_store.get("anomaly")
        self.assertIsNotNone(stored)
        self.assertEqual(stored.intent, "anomaly_analysis")
        self.assertEqual(stored.analysis_request["metric"], "销售额")


if __name__ == "__main__":
    unittest.main()
