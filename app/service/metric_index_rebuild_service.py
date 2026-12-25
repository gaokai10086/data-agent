"""从 Meta 已发布指标增量同步 Qdrant 指标语义索引（不先删集合）。"""
from dataclasses import dataclass
from typing import Any

from qdrant_client.http import models as rest_models

from app.repositories.mysql.meta_mysql_repository import MetaMySQLRepository
from app.service.index_sync_common import (
    content_hash,
    embed_in_batches,
    normalize_point_id,
    payload_hash,
)


@dataclass
class MetricIndexRebuildReport:
    metrics_indexed: int = 0
    vectors_created: int = 0
    vectors_reused: int = 0
    payload_only_updated: int = 0
    unchanged: int = 0
    stale_removed: int = 0


class MetricIndexRebuildService:
    def __init__(
        self,
        meta_repository: MetaMySQLRepository,
        embedding_client: Any,
        qdrant_client: Any,
        collection_name: str = "data_agent_metric",
        vector_size: int = 1024,
        embedding_model_version: str = "embedding-3@1024",
    ):
        self.meta_repository = meta_repository
        self.embedding_client = embedding_client
        self.qdrant_client = qdrant_client
        self.collection_name = collection_name
        self.vector_size = vector_size
        self.embedding_model_version = embedding_model_version

    def build_points(self, metrics) -> tuple[list[str], list[str], list[dict[str, Any]]]:
        ids: list[str] = []
        texts: list[str] = []
        payloads: list[dict[str, Any]] = []
        for metric in metrics:
            alias_text = "、".join(str(item) for item in (metric.alias or [])) or "无"
            semantic_text = (
                f"指标名称: {metric.name}, "
                f"指标定义: {metric.description or ''}, "
                f"业务别名: [{alias_text}], "
                f"计算公式: {metric.formula or ''}, "
                f"事实表: {metric.fact_table or ''}, "
                f"度量字段: {metric.measure_column or ''}"
            )
            payload = {
                "id": metric.id,
                "name": metric.name,
                "description": metric.description or "",
                "relevant_columns": list(metric.relevant_columns or []),
                "alias": list(metric.alias or []),
                "metric_key": metric.metric_key or "",
                "formula": metric.formula or "",
                "fact_table": metric.fact_table or "",
                "measure_column": metric.measure_column or "",
                "aggregation": metric.aggregation or "",
                "time_column": metric.time_column or "",
                "filters": list(metric.filters or []),
                "dimensions": list(metric.dimensions or []),
                "decomposition": getattr(metric, "decomposition", None),
                "implementations": list(getattr(metric, "implementations", None) or []),
                "default_implementation": getattr(metric, "default_implementation", None),
            }
            payload["embedding_content_hash"] = content_hash(semantic_text)
            payload["payload_hash"] = payload_hash(payload)
            payload["embedding_model_version"] = self.embedding_model_version
            ids.append(metric.id)
            texts.append(semantic_text)
            payloads.append(payload)
        return ids, texts, payloads

    async def sync(self) -> MetricIndexRebuildReport:
        report = MetricIndexRebuildReport()
        metrics = await self.meta_repository.list_metrics_by_status("published")
        if not metrics:
            return report

        ids, texts, payloads = self.build_points(metrics)
        desired = {
            normalize_point_id(point_id): (text, payload)
            for point_id, text, payload in zip(ids, texts, payloads)
        }

        if not await self.qdrant_client.collection_exists(self.collection_name):
            await self.qdrant_client.create_collection(
                collection_name=self.collection_name,
                vectors_config=rest_models.VectorParams(
                    size=self.vector_size,
                    distance=rest_models.Distance.COSINE,
                ),
            )

        existing: dict[str, tuple[dict[str, Any], list[float] | None]] = {}
        offset = None
        if hasattr(self.qdrant_client, "scroll"):
            while True:
                records, offset = await self.qdrant_client.scroll(
                    collection_name=self.collection_name,
                    limit=512,
                    offset=offset,
                    with_payload=True,
                    with_vectors=True,
                )
                for record in records:
                    payload = dict(record.payload) if record.payload else {}
                    vector = list(record.vector) if record.vector is not None else None
                    existing[normalize_point_id(record.id)] = (payload, vector)
                if offset is None:
                    break

        to_embed_ids: list[str] = []
        to_embed_texts: list[str] = []
        points_to_upsert: list[rest_models.PointStruct] = []

        for point_id, (text, payload) in desired.items():
            old_payload, old_vector = existing.get(point_id, (None, None))
            same_content = bool(
                old_payload
                and old_payload.get("embedding_content_hash") == payload["embedding_content_hash"]
                and old_payload.get("embedding_model_version") == self.embedding_model_version
            )
            same_payload = bool(
                old_payload and old_payload.get("payload_hash") == payload["payload_hash"]
            )
            if same_content and same_payload and old_vector is not None:
                report.unchanged += 1
                continue
            if same_content and old_vector is not None:
                points_to_upsert.append(
                    rest_models.PointStruct(id=point_id, vector=old_vector, payload=payload)
                )
                report.payload_only_updated += 1
                continue
            to_embed_ids.append(point_id)
            to_embed_texts.append(text)

        if to_embed_texts:
            vectors = await embed_in_batches(self.embedding_client, to_embed_texts)
            if len(vectors) != len(to_embed_ids):
                raise RuntimeError("指标向量数量与待向量化指标数不一致")
            for point_id, vector in zip(to_embed_ids, vectors):
                points_to_upsert.append(
                    rest_models.PointStruct(
                        id=point_id,
                        vector=vector,
                        payload=desired[point_id][1],
                    )
                )
                report.vectors_created += 1

        if points_to_upsert:
            await self.qdrant_client.upsert(
                collection_name=self.collection_name,
                points=points_to_upsert,
            )

        stale_ids = [point_id for point_id in existing if point_id not in desired]
        if stale_ids:
            await self.qdrant_client.delete(
                collection_name=self.collection_name,
                points_selector=stale_ids,
            )
            report.stale_removed = len(stale_ids)

        report.metrics_indexed = len(ids)
        return report

    async def rebuild(self) -> MetricIndexRebuildReport:
        """兼容旧入口：等同于全量增量同步，不再删除集合。"""
        return await self.sync()
