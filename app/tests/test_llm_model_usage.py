"""辅助服务与请求内节点使用配置中心模型的 Mock 测试。"""
from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, patch

from langchain_core.runnables import RunnableLambda

from app.config.app_config import DEFAULT_LLM_MODEL, DEFAULT_LLM_PROVIDER
from app.core.datasource.base import ColumnProfile, TableProfile
from app.service.example_service import ExampleService
from app.service.meta_knowledge_service import MetaKnowledgeService
from app.service.result_format_service import ResultFormatService


def test_result_format_service_defaults_to_config_center_model():
    fake_llm = AsyncMock()
    fake_llm.ainvoke.return_value.content = json.dumps({"order_count": "订单数量"})
    with patch("app.service.result_format_service.get_llm", return_value=fake_llm) as get_llm_mock:
        result = asyncio.run(
            ResultFormatService.infer_column_names_by_llm("统计订单数量", ["order_count"])
        )

    kwargs = get_llm_mock.call_args.kwargs
    assert kwargs["provider"] == DEFAULT_LLM_PROVIDER
    assert kwargs["model_tier"] == DEFAULT_LLM_MODEL
    assert result == {"order_count": "订单数量"}


def test_result_format_service_uses_explicit_request_model():
    fake_llm = AsyncMock()
    fake_llm.ainvoke.return_value.content = json.dumps({"amount": "金额"})
    with patch("app.service.result_format_service.get_llm", return_value=fake_llm) as get_llm_mock:
        asyncio.run(
            ResultFormatService.infer_column_names_by_llm(
                "统计金额", ["amount"], provider="zhipu", model_tier="flagship"
            )
        )

    kwargs = get_llm_mock.call_args.kwargs
    assert kwargs["provider"] == "zhipu"
    assert kwargs["model_tier"] == "flagship"


def test_example_service_uses_config_center_default_model():
    fake_llm = AsyncMock()
    fake_llm.ainvoke.return_value.content = json.dumps(
        {"is_valid": True, "reason": "ok"}, ensure_ascii=False
    )
    with patch("app.service.example_service.get_llm", return_value=fake_llm) as get_llm_mock:
        result = asyncio.run(
            ExampleService().audit_and_enrich_single(
                "统计订单数量", "SELECT COUNT(*) FROM fact_order", ["fact_order"]
            )
        )

    assert get_llm_mock.call_args.kwargs == {"temperature": 0.0}
    assert result["is_valid"] is True


def test_meta_knowledge_service_uses_config_center_default_model():
    service = MetaKnowledgeService(
        connector=None,
        meta_mysql_repository=None,
        embedding_client=None,
        qdrant_client=None,
        es_client=None,
    )
    profile = TableProfile(
        table_name="fact_order",
        comment="订单事实表",
        columns=[
            ColumnProfile(name="order_id", data_type="VARCHAR", comment="订单ID"),
        ],
    )
    fake_llm = RunnableLambda(
        lambda _: json.dumps(
            {
                "table_name": "fact_order",
                "table_comment": "订单事实表",
                "columns": [{"name": "order_id", "chinese_name": "订单ID"}],
            },
            ensure_ascii=False,
        )
    )
    with patch("app.service.meta_knowledge_service.get_llm", return_value=fake_llm) as get_llm_mock:
        result = asyncio.run(service._enrich_table_semantics(profile))

    assert get_llm_mock.call_args.kwargs == {"temperature": 0.1, "streaming": False}
    assert result.table_name == "fact_order"
    assert result.columns[0].chinese_name == "订单ID"
