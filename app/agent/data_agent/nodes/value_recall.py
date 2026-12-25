"""
================================================================================
模块名称：枚举值与关键词 Elasticsearch 召回节点 (自愈防御版)🔎
文件路径：app/data_agent/nodes/value_recall.py
================================================================================
"""
from typing import Any, List, Dict
from elasticsearch import AsyncElasticsearch
from app.config.app_config import app_config
from app.core.logging import logger
from app.agent.data_agent.progress import emit_node_result

_DEFAULT_ES_CLIENT = None


def get_default_es_client():
    """自愈初始化默认 Elasticsearch 客户端"""
    global _DEFAULT_ES_CLIENT
    if _DEFAULT_ES_CLIENT is None:
        logger.info("🔄 [ValueRecall] 正在按配置初始化默认 Elasticsearch 客户端...")
        _DEFAULT_ES_CLIENT = AsyncElasticsearch(
            hosts=[f"http://{app_config.elasticsearch.host}:{app_config.elasticsearch.port}"]
        )
    return _DEFAULT_ES_CLIENT


async def value_recall(state: Dict[str, Any], runtime: Any = None) -> Dict[str, Any]:
    """枚举值向量/倒排召回节点"""
    logger.info("🔎 [ValueRecall] 开始执行 Elasticsearch 枚举值与倒排索引召回...")

    value_es_repository = None
    if runtime is not None:
        context = getattr(runtime, "context", None)
        if isinstance(context, dict):
            value_es_repository = context.get("value_es_repository")

    keywords: List[str] = state.get("keywords", [])
    aggregated: Dict[str, Dict[str, Any]] = {}

    # 沿用每个关键词一次 ES 查询，仅在前端做多命中证据聚合。
    if value_es_repository is not None:
        for kw in keywords:
            if not kw or not kw.strip():
                continue
            try:
                matched = await value_es_repository.query(kw, limit=5)
                for rank, item in enumerate(matched, start=1):
                    payload = item if isinstance(item, dict) else dict(item)
                    key = payload.get("id") or (
                        f"{payload.get('table_name', '')}.{payload.get('column_name', '')}:{payload.get('value', '')}"
                    )
                    hit = {
                        "source": "enum_value",
                        "search_term": kw,
                        "rank": rank,
                        "score": payload.get("recall_score", payload.get("score")),
                        "matched_text": payload.get("matched_text"),
                    }
                    aggregate = aggregated.get(key)
                    if aggregate is None:
                        aggregate = dict(payload)
                        aggregate["source"] = "enum_value"
                        aggregate["sources"] = ["enum_value"]
                        aggregate["evidence"] = []
                        aggregate["search_terms"] = []
                        aggregate["hit_count"] = 0
                        aggregate["rank"] = rank
                        aggregate["search_term"] = kw
                        if payload.get("recall_score") is not None:
                            aggregate["recall_score"] = payload.get("recall_score")
                        aggregated[key] = aggregate
                    aggregate["evidence"].append(hit)
                    if kw not in aggregate["search_terms"]:
                        aggregate["search_terms"].append(kw)
                    aggregate["hit_count"] += 1
                    if aggregate.get("matched_text") is None and payload.get("matched_text") is not None:
                        aggregate["matched_text"] = payload.get("matched_text")
            except Exception as e:
                logger.warning(f"⚠️ [ValueRecall] 关键词 [{kw}] 检索波动: {e}")
    else:
        logger.info("ℹ️ [ValueRecall] 未检测到 value_es_repository 仓储，枚举值召回步骤优雅跳过。")

    recalled_values = list(aggregated.values())
    logger.info(f"✨ [ValueRecall] 枚举值召回完毕，共锁定 {len(recalled_values)} 个匹配项。")
    emit_node_result(runtime, f"枚举值：匹配 {len(recalled_values)} 个")

    return {
        "retrieved_values": recalled_values
    }
