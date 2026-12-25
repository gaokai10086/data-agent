"""
================================================================================
模块名称：字段向量与业务语义多路召回节点 🔍
文件路径：app/data_agent/nodes/column_recall.py
================================================================================
"""
import asyncio
from typing import Any, List, Dict
from app.clients.embedding_client import embedding_client_manager
from app.clients.qdrant_client import qdrant_client_manager
from app.repositories.qdrant.column_repository_qdrant import ColumnQdrantRepository
from app.core.logging import logger
from app.agent.data_agent.progress import emit_node_result

_DEFAULT_COLUMN_REPO = None
_EMBEDDING_CLIENT = None


def get_default_components():
    global _DEFAULT_COLUMN_REPO, _EMBEDDING_CLIENT
    if _DEFAULT_COLUMN_REPO is None:
        if not getattr(embedding_client_manager, "client", None):
            embedding_client_manager.init()
        _EMBEDDING_CLIENT = embedding_client_manager.client

        if not getattr(qdrant_client_manager, "client", None):
            qdrant_client_manager.init()
        _DEFAULT_COLUMN_REPO = ColumnQdrantRepository(qdrant_client_manager.client)
    return _DEFAULT_COLUMN_REPO, _EMBEDDING_CLIENT


async def column_recall(state: Dict[str, Any], runtime: Any = None) -> Dict[str, Any]:
    logger.info("🔍 [ColumnRecall] 开始执行物理字段与语义向量召回...")
    context = getattr(runtime, "context", None) or {}
    repo = context.get("column_qdrant_repository")
    embedding_client = context.get("embedding_client")
    if repo is None or embedding_client is None:
        repo, embedding_client = get_default_components()

    keywords: List[str] = state.get("keywords", [])
    query = state.get("query", "")

    # 优先使用短关键词检索，提升命中精度；保持稳定检索词顺序。
    valid_keywords = [kw for kw in keywords if kw and len(kw) < 15]
    search_terms = list(dict.fromkeys(valid_keywords + [query])) if valid_keywords else [query]

    # 以 table_name.column_name 作为唯一字段标识，多检索词命中聚合为一条证据记录。
    aggregated: Dict[str, Dict[str, Any]] = {}

    for term in search_terms:
        if not term or not term.strip():
            continue
        try:
            if hasattr(embedding_client, "aembed_documents"):
                query_vector = (await embedding_client.aembed_documents([term]))[0]
            else:
                query_vector = await asyncio.to_thread(embedding_client.embed_query, term)
            # 调用仓储检索；沿用既有每检索词一次 Embedding 与一次 Qdrant 查询，不新增调用。
            matched_items = await repo.search(query_vector, limit=10)

            for rank, item in enumerate(matched_items, start=1):
                payload = item if isinstance(item, dict) else getattr(item, "payload", {})
                score = payload.get("score", 0.0) if isinstance(item, dict) else getattr(item, "score", 0.0)
                try:
                    score = float(score or 0.0)
                except (TypeError, ValueError):
                    score = 0.0

                table_name = payload.get("table_name")
                column_name = payload.get("column_name") or payload.get("name")
                if not (table_name and column_name):
                    continue

                unique_id = f"{table_name}.{column_name}"
                hit = {
                    "source": "column_semantic",
                    "search_term": term,
                    "score": round(score, 4),
                    "rank": rank,
                }
                aggregate = aggregated.get(unique_id)
                if aggregate is None:
                    comment = payload.get("comment", "")
                    aggregate = {
                        "id": unique_id,
                        "unique_id": unique_id,
                        "column_id": payload.get("column_id", ""),
                        "table_id": payload.get("table_id", ""),
                        "table_name": table_name,
                        "name": column_name,
                        "column_name": column_name,
                        "type": payload.get("data_type", "VARCHAR"),
                        "role": payload.get("role", "dimension"),
                        "description": comment,
                        "comment": comment,
                        "alias": list(payload.get("alias") or []),
                        "examples": list(payload.get("examples") or []),
                        "source": "column_semantic",
                        "evidence": [],
                        "search_terms": [],
                        "max_score": 0.0,
                        "score": 0.0,
                        "hit_count": 0,
                        "rank": rank,
                        "search_term": term,
                    }
                    aggregated[unique_id] = aggregate

                aggregate["evidence"].append(hit)
                if term not in aggregate["search_terms"]:
                    aggregate["search_terms"].append(term)
                aggregate["hit_count"] += 1
                if score > aggregate["max_score"]:
                    aggregate["max_score"] = round(score, 4)
                    aggregate["score"] = round(score, 4)
                    aggregate["search_term"] = term
                    aggregate["rank"] = rank
                # 补齐首条 payload 可能缺失、后续命中存在的元信息。
                if not aggregate.get("column_id") and payload.get("column_id"):
                    aggregate["column_id"] = payload.get("column_id")
                if not aggregate.get("examples") and payload.get("examples"):
                    aggregate["examples"] = list(payload.get("examples") or [])
                if not aggregate.get("alias") and payload.get("alias"):
                    aggregate["alias"] = list(payload.get("alias") or [])
        except Exception as e:
            logger.warning(f"⚠️ [ColumnRecall] 词项 [{term}] 检索波动: {e}")

    recalled_columns: List[Dict[str, Any]] = []
    for aggregate in aggregated.values():
        aggregate["recall_score"] = aggregate["max_score"]
        aggregate["sources"] = ["column_semantic"]
        aggregate["score"] = aggregate["max_score"]
        recalled_columns.append(aggregate)

    # 采用确定性排序：最高分降序、命中次数降序、唯一标识升序。
    recalled_columns.sort(key=lambda item: (-float(item["max_score"]), -int(item["hit_count"]), item["id"]))

    logger.info(f"✨ [ColumnRecall] 召回成功，共锁定 {len(recalled_columns)} 个候选列")
    emit_node_result(runtime, f"候选字段：召回 {len(recalled_columns)} 个")
    return {"retrieved_columns": recalled_columns}
