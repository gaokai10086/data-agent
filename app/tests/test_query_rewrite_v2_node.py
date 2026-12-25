"""Query Rewrite V2.0 问题改写节点离线测试（Mock LLM，不消耗真实 Token）。"""
from __future__ import annotations

import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda

from app.agent.orchestrator.nodes.intent_detection import intent_detection
from app.agent.orchestrator.nodes.rewrite_question import (
    build_history_context,
    rewrite_question,
    validate_references,
)
from app.agent.orchestrator.nodes.run_direct_answer import run_direct_answer
from app.service.conversation_context import (
    QueryResultSummary,
    conversation_history,
)


def make_summary(entities, *, truncated=False, row_count=None, unknown=()):
    return QueryResultSummary(
        metric_contracts=({"metric_key": "sales_amount", "implementation_key": "product_level"},),
        dimensions=("大区", "类目"),
        filters=({"column": "order_status", "operator": "=", "value": "已完成"},),
        time_ranges=({"start": "2026-01-01", "end": "2027-01-01", "end_inclusive": False},),
        result_entities=tuple(entities),
        row_count=row_count if row_count is not None else len(entities),
        is_truncated=truncated,
        completeness_status="truncated" if truncated else "complete",
        unknown_items=tuple(unknown),
    )


ENTITIES = (
    {"row_index": 1, "大区": "华北", "类目": "手机数码", "销售额": 120.0, "rank": 1},
    {"row_index": 2, "大区": "华北", "类目": "家用电器", "销售额": 100.0, "rank": 2},
    {"row_index": 3, "大区": "华南", "类目": "手机数码", "销售额": 90.0, "rank": 1},
)


def seed_turn(session_id="s", *, original="2026年各大区销售额排名前三的商品类目分别是什么？",
              rewritten=None, entities=ENTITIES, truncated=False, row_count=None, status="success"):
    return conversation_history.record_turn(
        session_id,
        original_query=original,
        rewritten_query=rewritten or original,
        intent="query_database",
        status=status,
        result_summary=make_summary(list(entities), truncated=truncated, row_count=row_count),
    )


def runtime_with_events(events):
    return SimpleNamespace(stream_writer=events.append)


def fake_llm(reply: dict | str | Exception):
    if isinstance(reply, Exception):
        def _raise(_):
            raise reply
        return RunnableLambda(_raise)
    content = reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False)
    return RunnableLambda(lambda _: AIMessage(content=content))


class RewriteNodeTest(unittest.TestCase):
    def setUp(self):
        conversation_history.clear_all()

    def test_no_history_passthrough_without_llm(self):
        events = []
        with patch(
            "app.agent.orchestrator.nodes.rewrite_question.get_context_llm",
            side_effect=AssertionError("无历史不应调用 LLM"),
        ):
            result = asyncio.run(rewrite_question({"query": "2026年销售额是多少？", "session_id": "none"},
                                                  runtime_with_events(events)))
        self.assertEqual(result["rewritten_query"], "2026年销售额是多少？")
        self.assertEqual(result["rewrite_status"], "passthrough")
        self.assertIsNone(result["referenced_turn_id"])
        self.assertEqual(result["referenced_entities"], [])
        self.assertEqual(events, [])

    def test_region_replacement_rewrite(self):
        turn = seed_turn(entities=[{"row_index": 1, "大区": "华北", "销售额": 10.0}])
        events = []
        reply = {
            "rewritten_query": "2026年华南地区销售额是多少？",
            "rewrite_status": "rewritten",
            "referenced_turn_id": None,
            "referenced_entities": [],
        }
        with patch(
            "app.agent.orchestrator.nodes.rewrite_question.get_context_llm",
            return_value=fake_llm(reply),
        ):
            result = asyncio.run(rewrite_question(
                {"query": "那华南呢？", "session_id": "s"}, runtime_with_events(events)))
        self.assertEqual(result["rewritten_query"], "2026年华南地区销售额是多少？")
        self.assertEqual(result["rewrite_status"], "rewritten")
        self.assertEqual(events[0]["type"], "query_rewritten")
        self.assertEqual(events[0]["rewritten_query"], result["rewritten_query"])
        self.assertIsNotNone(turn.turn_id)

    def test_rank_reference_maps_to_real_second_entity(self):
        turn = seed_turn()
        reply = {
            "rewritten_query": "2026年华北地区第二名类目家用电器相比去年增长了多少？",
            "rewrite_status": "rewritten",
            "referenced_turn_id": turn.turn_id,
            "referenced_entities": [{"rank": 2}],
        }
        with patch(
            "app.agent.orchestrator.nodes.rewrite_question.get_context_llm",
            return_value=fake_llm(reply),
        ):
            result = asyncio.run(rewrite_question(
                {"query": "那第二名相比去年增长了多少？", "session_id": "s"}, runtime_with_events([])))
        self.assertEqual(result["rewrite_status"], "rewritten")
        self.assertEqual(result["referenced_turn_id"], turn.turn_id)
        self.assertEqual(len(result["referenced_entities"]), 1)
        self.assertEqual(result["referenced_entities"][0]["类目"], "家用电器")
        self.assertEqual(result["referenced_entities"][0]["大区"], "华北")

    def test_entity_set_reference_preserves_multidim_combinations(self):
        turn = seed_turn()
        reply = {
            "rewritten_query": "2026年各大区排名前三的类目（华北-手机数码、华北-家用电器、华南-手机数码）相比2025年同期增长了多少？",
            "rewrite_status": "rewritten",
            "referenced_turn_id": turn.turn_id,
            "referenced_entities": [
                {"大区": "华北", "类目": "手机数码"},
                {"大区": "华北", "类目": "家用电器"},
                {"大区": "华南", "类目": "手机数码"},
            ],
        }
        with patch(
            "app.agent.orchestrator.nodes.rewrite_question.get_context_llm",
            return_value=fake_llm(reply),
        ):
            result = asyncio.run(rewrite_question(
                {"query": "那这些类目相比2025年同期增长了多少？", "session_id": "s"},
                runtime_with_events([])))
        combos = [(e["大区"], e["类目"]) for e in result["referenced_entities"]]
        self.assertEqual(combos, [("华北", "手机数码"), ("华北", "家用电器"), ("华南", "手机数码")])
        self.assertEqual(result["referenced_turn_id"], turn.turn_id)
        # 不应生成错误交叉组合
        self.assertNotIn(("华南", "家用电器"), combos)

    def test_cross_turn_reference_to_earlier_result(self):
        first = seed_turn(
            original="查询销售额排名前三的渠道", status="success",
            entities=(),
        )
        # 用带实体摘要的较早轮次模拟跨轮引用
        history = conversation_history
        history.clear("s")
        old_turn = history.record_turn(
            "s", original_query="查询销售额排名前三的渠道", rewritten_query="查询销售额排名前三的渠道",
            intent="query_database", status="success",
            result_summary=make_summary([
                {"row_index": 1, "渠道": "线上", "销售额": 100.0, "rank": 1},
                {"row_index": 2, "渠道": "线下", "销售额": 80.0, "rank": 2},
            ]),
        )
        history.record_turn(
            "s", original_query="分析第一名同比增长", rewritten_query="分析第一名同比增长",
            intent="query_database", status="success",
            result_summary=make_summary([{"row_index": 1, "渠道": "线上", "同比增长率": 0.2}]),
        )
        history.record_turn(
            "s", original_query="那第二名呢？", rewritten_query="那第二名呢？",
            intent="query_database", status="success",
            result_summary=make_summary([{"row_index": 1, "渠道": "线下", "同比增长率": 0.1}]),
        )
        reply = {
            "rewritten_query": "2026年第二名渠道线下的销售额是多少？",
            "rewrite_status": "rewritten",
            "referenced_turn_id": old_turn.turn_id,
            "referenced_entities": [{"rank": 2}],
        }
        with patch(
            "app.agent.orchestrator.nodes.rewrite_question.get_context_llm",
            return_value=fake_llm(reply),
        ):
            result = asyncio.run(rewrite_question(
                {"query": "那第二名呢？", "session_id": "s"}, runtime_with_events([])))
        self.assertEqual(result["referenced_turn_id"], old_turn.turn_id)
        self.assertEqual(result["referenced_entities"][0]["渠道"], "线下")
        self.assertIsNotNone(first)

    def test_unverifiable_reference_degrades_safely(self):
        turn = seed_turn()
        reply = {
            "rewritten_query": "2026年华北地区排名第一的运动户外类目是什么？",
            "rewrite_status": "rewritten",
            "referenced_turn_id": turn.turn_id,
            "referenced_entities": [{"大区": "华北", "类目": "运动户外"}],
        }
        events = []
        with patch(
            "app.agent.orchestrator.nodes.rewrite_question.get_context_llm",
            return_value=fake_llm(reply),
        ):
            result = asyncio.run(rewrite_question(
                {"query": "那第一名呢？", "session_id": "s"}, runtime_with_events(events)))
        self.assertEqual(result["rewrite_status"], "degraded")
        self.assertEqual(result["rewritten_query"], "那第一名呢？")
        self.assertEqual(result["referenced_entities"], [])
        self.assertIsNone(result["referenced_turn_id"])
        self.assertEqual(events, [])

    def test_truncated_summary_clarification_uses_direct_answer_path(self):
        seed_turn(truncated=True, row_count=60)
        reply = {
            "rewritten_query": "请问“这些类目”是指上一轮返回的全部 60 个类目，还是其中某几个大区的类目？",
            "rewrite_status": "clarification_required",
            "referenced_turn_id": None,
            "referenced_entities": [],
        }
        with patch(
            "app.agent.orchestrator.nodes.rewrite_question.get_context_llm",
            return_value=fake_llm(reply),
        ):
            result = asyncio.run(rewrite_question(
                {"query": "这些类目相比去年增长了多少？", "session_id": "s"}, runtime_with_events([])))
        self.assertEqual(result["rewrite_status"], "clarification_required")
        events = []
        with patch(
            "app.agent.orchestrator.nodes.intent_detection.get_context_llm",
            side_effect=AssertionError("澄清路径不应调用意图 LLM"),
        ):
            intent_result = asyncio.run(intent_detection(
                {"query": "这些类目相比去年增长了多少？", "rewritten_query": result["rewritten_query"],
                 "rewrite_status": result["rewrite_status"]},
                runtime_with_events(events),
            ))
        self.assertEqual(intent_result, {"intent": "direct_answer"})
        token_events = []
        answer = asyncio.run(run_direct_answer(
            {"rewritten_query": result["rewritten_query"], "rewrite_status": "clarification_required"},
            runtime_with_events(token_events),
        ))
        self.assertEqual(answer["agent_result"]["final_answer"], result["rewritten_query"])
        self.assertTrue(answer["agent_result"]["clarification"])

    def test_clarification_without_question_uses_safe_default(self):
        seed_turn(truncated=True, row_count=60)
        reply = {
            "rewritten_query": "",
            "rewrite_status": "clarification_required",
            "referenced_turn_id": None,
            "referenced_entities": [],
        }
        with patch(
            "app.agent.orchestrator.nodes.rewrite_question.get_context_llm",
            return_value=fake_llm(reply),
        ):
            result = asyncio.run(rewrite_question(
                {"query": "那这些类目呢？", "session_id": "s"}, runtime_with_events([])))
        self.assertEqual(result["rewrite_status"], "clarification_required")
        self.assertIn("无法确定", result["rewritten_query"])

    def test_llm_exception_degrades_to_original_query(self):
        seed_turn()
        events = []
        with patch(
            "app.agent.orchestrator.nodes.rewrite_question.get_context_llm",
            return_value=fake_llm(RuntimeError("llm down")),
        ):
            result = asyncio.run(rewrite_question(
                {"query": "那华南呢？", "session_id": "s"}, runtime_with_events(events)))
        self.assertEqual(result["rewritten_query"], "那华南呢？")
        self.assertEqual(result["rewrite_status"], "degraded")
        self.assertEqual(result["referenced_entities"], [])
        self.assertEqual(events, [])

    def test_invalid_json_degrades(self):
        seed_turn()
        with patch(
            "app.agent.orchestrator.nodes.rewrite_question.get_context_llm",
            return_value=fake_llm("not-json"),
        ):
            result = asyncio.run(rewrite_question(
                {"query": "那华南呢？", "session_id": "s"}, runtime_with_events([])))
        self.assertEqual(result["rewritten_query"], "那华南呢？")
        self.assertEqual(result["rewrite_status"], "degraded")

    def test_explicit_rerank_and_time_consistency_rewrite_without_fixed_entities(self):
        seed_turn()
        reply = {
            "rewritten_query": "重新计算2026年各大区销售额排名前三的所有商品类目，不要限定上一轮结果",
            "rewrite_status": "rewritten",
            "referenced_turn_id": None,
            "referenced_entities": [],
        }
        with patch(
            "app.agent.orchestrator.nodes.rewrite_question.get_context_llm",
            return_value=fake_llm(reply),
        ):
            result = asyncio.run(rewrite_question(
                {"query": "重新排名，所有类目里前三是谁？", "session_id": "s"}, runtime_with_events([])))
        self.assertEqual(result["rewrite_status"], "rewritten")
        self.assertEqual(result["referenced_entities"], [])
        self.assertIsNone(result["referenced_turn_id"])

    def test_passthrough_and_independent_new_question_not_polluted(self):
        seed_turn()
        reply = {
            "rewritten_query": "2026年2月订单量是多少？",
            "rewrite_status": "rewritten",
            "referenced_turn_id": None,
            "referenced_entities": [],
        }
        with patch(
            "app.agent.orchestrator.nodes.rewrite_question.get_context_llm",
            return_value=fake_llm(reply),
        ):
            result = asyncio.run(rewrite_question(
                {"query": "2026年2月订单量是多少？", "session_id": "s"}, runtime_with_events([])))
        self.assertEqual(result["rewritten_query"], "2026年2月订单量是多少？")
        self.assertEqual(result["rewrite_status"], "passthrough")

    def test_reference_without_turn_id_resolves_unique_turn(self):
        turn = seed_turn()
        matched_turn, entities, issues = validate_references(
            conversation_history.recent_turns("s"), None,
            [{"大区": "华北", "类目": "家用电器"}],
        )
        self.assertEqual(matched_turn, turn.turn_id)
        self.assertEqual(len(entities), 1)
        self.assertEqual(entities[0]["类目"], "家用电器")
        self.assertEqual(issues, [])

    def test_ambiguous_entity_reference_is_rejected(self):
        entities = [
            {"row_index": 1, "大区": "华北", "类目": "手机数码", "销售额": 10.0},
            {"row_index": 2, "大区": "华南", "类目": "手机数码", "销售额": 9.0},
        ]
        turn = seed_turn(entities=entities)
        _, matched, issues = validate_references(
            conversation_history.recent_turns("s"), turn.turn_id, [{"类目": "手机数码"}],
        )
        self.assertEqual(matched, [])
        self.assertTrue(any(issue.startswith("ambiguous_reference_entity") for issue in issues))


class GraphCompatibilityTest(unittest.TestCase):
    def test_orchestrator_topology_unchanged_without_new_nodes(self):
        from app.agent.orchestrator.graph import orchestrator_graph
        nodes = set(orchestrator_graph.get_graph().nodes)
        self.assertEqual(
            nodes,
            {"__start__", "__end__", "rewrite_question", "intent_detection",
             "query_database", "anomaly_analysis", "direct_answer"},
        )

    def test_data_agent_adapter_passes_structured_reference_to_child_state(self):
        from app.agent.orchestrator.nodes.run_data_agent import run_data_agent
        seen = {}

        class FakeDataGraph:
            async def astream(self, *, input, context, stream_mode):
                seen.update(input=input)
                yield "values", {"sql": "SELECT 1"}

        events = []
        with patch(
            "app.agent.orchestrator.nodes.run_data_agent.data_agent_graph",
            FakeDataGraph(),
        ):
            asyncio.run(run_data_agent(
                {
                    "query": "这些类目",
                    "rewritten_query": "2026年华北手机数码等类目同比",
                    "referenced_turn_id": "turn_1",
                    "referenced_entities": [{"大区": "华北", "类目": "手机数码"}],
                },
                SimpleNamespace(context="ctx", stream_writer=events.append),
            ))
        self.assertEqual(seen["input"]["query"], "2026年华北手机数码等类目同比")
        self.assertEqual(seen["input"]["referenced_turn_id"], "turn_1")
        self.assertEqual(
            seen["input"]["referenced_entities"],
            [{"大区": "华北", "类目": "手机数码"}],
        )

    def test_generate_sql_prompt_contains_fixed_entity_guidance(self):
        from app.prompt.prompt_loader import load_prompt
        prompt = load_prompt("data_agent/generate_sql")
        self.assertIn("{referenced_entities}", prompt)
        self.assertIn("禁止重新计算 TopN", prompt)


class HistoryContextTest(unittest.TestCase):
    def setUp(self):
        conversation_history.clear_all()

    def test_history_context_includes_structured_summary_and_respects_budget(self):
        turn = seed_turn()
        turns = conversation_history.recent_turns("s")
        text, meta = build_history_context(turns)
        self.assertIn(turn.turn_id, text)
        self.assertIn("2026年各大区销售额排名前三的商品类目分别是什么？", text)
        self.assertIn("家用电器", text)
        self.assertIn("metric_contracts", text)
        self.assertEqual(meta["history_turns"], 1)
        self.assertGreater(meta["history_summary_chars"], 0)

        tight_text, tight_meta = build_history_context(turns, max_chars=260)
        self.assertLessEqual(len(tight_text), 400)
        self.assertTrue(tight_meta["summary_truncated"])

    def test_history_context_limits_three_turns_and_injection_budget(self):
        for idx in range(4):
            seed_turn(original=f"问题{idx}", entities=[
                {"row_index": 1, "大区": "华北", "类目": f"类目{idx}", "销售额": float(idx)},
            ])
        turns = conversation_history.recent_turns("s")
        self.assertEqual(len(turns), 3)
        text, meta = build_history_context(turns)
        self.assertNotIn("问题0", text)
        self.assertIn("问题3", text)
        self.assertLessEqual(meta["injected_chars"], 10000)


if __name__ == "__main__":
    unittest.main()
