"""从 Meta 生效字段增量同步 Qdrant 字段语义索引（不先删集合）。"""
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
class ColumnIndexRebuildReport:
    columns_indexed: int = 0
    vectors_created: int = 0
    vectors_reused: int = 0
    payload_only_updated: int = 0
    unchanged: int = 0
    stale_removed: int = 0


class ColumnIndexRebuildService:
    def __init__(
        self,
        meta_repository: MetaMySQLRepository,
        embedding_client: Any,
        qdrant_client: Any,
        collection_name: str = "data_agent_column",
        vector_size: int = 1024,
        embedding_model_version: str = "embedding-3@1024",
    ):
        self.meta_repository = meta_repository
        self.embedding_client = embedding_client
        self.qdrant_client = qdrant_client
        self.collection_name = collection_name
        self.vector_size = vector_size
        self.embedding_model_version = embedding_model_version

    def build_points(self, table_columns) -> tuple[list[str], list[str], list[dict[str, Any]]]:
        ids: list[str] = []
        texts: list[str] = []
        payloads: list[dict[str, Any]] = []
        for table, column in table_columns:
            alias_text = "、".join(str(item) for item in (column.alias or [])) or "无"
            description = column.description or column.name or ""
            semantic_text = (
                f"表名: {table.name} ({table.description or table.name}), "
                f"字段名: {column.name}, 中文业务含义: {description}, "
                f"业务常用别名同义词: [{alias_text}], 物理类型: {column.type or ''}"
            )
            payload = {
                "id": column.id,
                "column_id": column.id,
                "table_id": table.id,
                "table_name": table.name,
                "column_name": column.name,
                "name": column.name,
                "comment": description,
                "description": description,
                "alias": column.alias or [],
                "examples": column.examples or [],
                "data_type": column.type or "",
                "role": column.role or "dimension",
            }
            payload["embedding_content_hash"] = content_hash(semantic_text)
            payload["payload_hash"] = payload_hash(payload)
            payload["embedding_model_version"] = self.embedding_model_version
            ids.append(column.id)
            texts.append(semantic_text)
            payloads.append(payload)
        return ids, texts, payloads

    async def sync(self) -> ColumnIndexRebuildReport:
        report = ColumnIndexRebuildReport()
        table_columns = await self.meta_repository.list_columns_with_tables()
        if not table_columns:
            return report

        ids, texts, payloads = self.build_points(table_columns)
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
                # 仅 Payload 变化，复用旧向量。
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
                raise RuntimeError(
                    f"向量数量 [{len(vectors)}] 与待向量化字段数 [{len(to_embed_ids)}] 不一致"
                )
            for point_id, vector in zip(to_embed_ids, vectors):
                points_to_upsert.append(
                    rest_models.PointStruct(
                        id=point_id,
                        vector=vector,
                        payload=desired[point_id][1],
                    )
                )
                report.vectors_created += 1
        else:
            report.vectors_created = 0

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

        report.columns_indexed = len(ids)
        return report

    async def rebuild(self) -> ColumnIndexRebuildReport:
        """兼容旧入口：等同于全量增量同步，不再删除集合。"""
        return await self.sync()
