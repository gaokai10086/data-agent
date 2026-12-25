"""合并后的 Schema 上下文构建节点。

内部按阶段执行表关系解析、必需 JOIN 路径补齐、必需字段保护、动态压缩与
完整性校验；保留原 ``resolve_table_relations`` / ``filter_table_info`` 模块
与测试能力，Graph 中只注册本节点。
"""
from __future__ import annotations

from langgraph.runtime import Runtime

from app.agent.data_agent.context import DataAgentContext
from app.agent.data_agent.nodes.filter_table_info import filter_table_info
from app.agent.data_agent.nodes.resolve_table_relations import resolve_table_relations
from app.agent.data_agent.state import DataAgentState
from app.core.logging import logger


async def build_schema_context(
    state: DataAgentState,
    runtime: Runtime[DataAgentContext],
) -> dict:
    writer = getattr(runtime, "stream_writer", None)
    if writer:
        writer({"stage": "构建候选 Schema 上下文"})

    # 阶段 1：解析候选表之间已确认的表关系与基数。
    relation_result = await resolve_table_relations(state, runtime)
    table_relations = relation_result.get("table_relations", [])

    # 阶段 2：复用既有 Schema Linking V2 压缩、JOIN 路径补齐与完整性校验。
    merged_state = dict(state)
    merged_state["table_relations"] = table_relations
    filter_result = await filter_table_info(merged_state, runtime)

    logger.info(
        f"🧱 [BuildSchemaContext] relations={len(table_relations)} "
        f"mode={(filter_result.get('schema_compression_info') or {}).get('mode')} "
        f"retention={(filter_result.get('schema_compression_info') or {}).get('required_field_retention_rate')}"
    )
    return {
        **relation_result,
        **filter_result,
    }
