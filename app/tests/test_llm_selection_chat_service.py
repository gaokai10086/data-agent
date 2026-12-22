"""请求级模型选择通过 Runtime Context 传递的 Mock 测试。"""
from __future__ import annotations

import asyncio

import pytest

from app.core.llm import ModelNotFoundError
from app.service.chat_service import ChatService


class RecordingGraph:
    def __init__(self):
        self.contexts = []

    async def ainvoke(self, *, input, context):
        self.contexts.append(context)
        return {"intent": "direct_answer", "agent_result": {"error": None}}

    async def astream(self, *, input, context, stream_mode):
        self.contexts.append(context)
        yield "custom", {"type": "session", "session_id": "s"}
        yield "values", {"intent": "direct_answer", "agent_result": {"error": None}}


def make_service(graph):
    return ChatService(graph, None, None, None, None, None, None, None)


def test_request_model_selection_is_passed_to_graph_context():
    graph = RecordingGraph()
    service = make_service(graph)
    asyncio.run(service.run_once("查询销售额", session_id="s", provider="zhipu", model_tier="flagship"))
    assert graph.contexts[0]["llm_provider"] == "zhipu"
    assert graph.contexts[0]["llm_model_tier"] == "flagship"


def test_legacy_model_identifier_is_normalized_before_context():
    graph = RecordingGraph()
    service = make_service(graph)
    asyncio.run(service.run_once("查询销售额", session_id="s", provider="deepseek", model_tier="deepseek-v4-flash"))
    assert graph.contexts[0]["llm_provider"] == "deepseek"
    assert graph.contexts[0]["llm_model_tier"] == "flash"


def test_invalid_request_model_fails_before_graph_execution():
    graph = RecordingGraph()
    service = make_service(graph)
    with pytest.raises(ModelNotFoundError, match="不支持模型标识"):
        asyncio.run(service.run_once("查询销售额", session_id="s", provider="deepseek", model_tier="removed-model"))
    assert graph.contexts == []


def test_stream_chat_passes_same_selection_to_graph():
    graph = RecordingGraph()
    service = make_service(graph)

    async def collect():
        return [item async for item in service.stream_chat(
            "查询销售额", session_id="s", provider="deepseek", model_tier="pro"
        )]

    asyncio.run(collect())
    assert graph.contexts[0]["llm_provider"] == "deepseek"
    assert graph.contexts[0]["llm_model_tier"] == "pro"
