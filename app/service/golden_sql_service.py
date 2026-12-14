"""金标 SQL 权威资产：MySQL 存原始资产，Qdrant 存可重建检索索引。"""
from dataclasses import dataclass
from typing import Any
import hashlib
import uuid

from qdrant_client.http import models as rest_models

from app.models.mysql.golden_sql_mysql import GoldenSqlMySQL
from app.repositories.mysql.meta_mysql_repository import MetaMySQLRepository
from app.repositories.mysql.dw_mysql_repository import DWMySQLRepository
from app.core.sql_safety import SQLSafetyPolicy
from app.service.index_sync_common import (
    content_hash,
    embed_in_batches,
    normalize_point_id,
    payload_hash,
)


def golden_id(question: str, sql: str) -> str:
    return uuid.uuid5(uuid.NAMESPACE_DNS, f"{question}\n{sql}").hex


def golden_content_hash(question: str, sql: str) -> str:
    return content_hash(f"{question}\n{sql}")


@dataclass
class GoldenSqlSyncReport:
    persisted: int = 0
    vectors_created: int = 0
    vectors_reused: int = 0
    payload_only_updated: int = 0
    unchanged: int = 0
    stale_removed: int = 0


class GoldenSqlService:
    def __init__(
        self,
        meta_repository: MetaMySQLRepository,
        embedding_client: Any = None,
        qdrant_client: Any = None,
        collection_name: str = "data_agent_sql_examples",
        embedding_model_version: str = "embedding-3@1024",
    ):
        self.meta_repository = meta_repository
        self.embedding_client = embedding_client
        self.qdrant_client = qdrant_client
        self.collection_name = collection_name
        self.embedding_model_version = embedding_model_version

    async def upsert(
        self,
        question: str,
        sql: str,
        *,
        pattern: str | None = None,
        tables: list[str] | None = None,
        column_deps: list[str] | None = None,
        dialect: str = "mysql",
        difficulty: str | None = None,
        status: str = "active",
        invalid_reason: str | None = None,
    ) -> GoldenSqlMySQL:
        record_id = golden_id(question, sql)
        content = golden_content_hash(question, sql)
        existing = await self.meta_repository.get_golden_sql(record_id)
        if existing is None:
            existing = GoldenSqlMySQL(
                id=record_id,
                question=question,
                sql=sql,
                pattern=pattern,
                tables=tables or [],
                column_deps=column_deps or [],
                dialect=dialect,
                difficulty=difficulty,
                status=status,
                invalid_reason=invalid_reason,
                version=1,
                content_hash=content,
            )
            await self.meta_repository.save_golden_sql(existing)
            return existing

        changed = False
        for field_name, value in (
            ("question", question),
            ("sql", sql),
            ("pattern", pattern),
            ("tables", tables or []),
            ("column_deps", column_deps or []),
            ("dialect", dialect),
            ("difficulty", difficulty),
        ):
            if getattr(existing, field_name) != value:
                setattr(existing, field_name, value)
                changed = True
        if existing.content_hash != content:
            existing.content_hash = content
            changed = True
        if existing.status != status or existing.invalid_reason != invalid_reason:
            existing.status = status
            existing.invalid_reason = invalid_reason
            changed = True
        if changed:
            existing.version = (existing.version or 0) + 1
            await self.meta_repository.save_golden_sql(existing)
        return existing

    async def sync_to_qdrant(self, status: str = "active") -> GoldenSqlSyncReport:
        report = GoldenSqlSyncReport()
        if self.embedding_client is None or self.qdrant_client is None:
            return report
        records = await self.meta_repository.list_golden_sql(status)
        desired: dict[str, tuple[str, dict[str, Any]]] = {}
        for record in records:
            payload = {
                "id": record.id,
                "question": record.question,
                "sql": record.sql,
                "pattern": record.pattern,
                "tables": list(record.tables or []),
                "column_deps": list(record.column_deps or []),
                "dialect": record.dialect or "mysql",
                "difficulty": record.difficulty,
                "version": record.version,
            }
            payload["embedding_content_hash"] = content_hash(record.question)
            payload["payload_hash"] = payload_hash(payload)
            payload["embedding_model_version"] = self.embedding_model_version
            desired[normalize_point_id(record.id)] = (record.question, payload)

        if not await self.qdrant_client.collection_exists(self.collection_name):
            await self.qdrant_client.create_collection(
                collection_name=self.collection_name,
                vectors_config=rest_models.VectorParams(size=1024, distance=rest_models.Distance.COSINE),
            )

        existing: dict[str, tuple[dict[str, Any], list[float] | None]] = {}
        offset = None
        while True:
            batch, offset = await self.qdrant_client.scroll(
                collection_name=self.collection_name,
                limit=512,
                offset=offset,
                with_payload=True,
                with_vectors=True,
            )
            for item in batch:
                payload = dict(item.payload) if item.payload else {}
                vector = list(item.vector) if item.vector is not None else None
                existing[normalize_point_id(item.id)] = (payload, vector)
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
            for point_id, vector in zip(to_embed_ids, vectors):
                points_to_upsert.append(
                    rest_models.PointStruct(id=point_id, vector=vector, payload=desired[point_id][1])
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
        return report

    async def import_from_qdrant(self) -> int:
        """从历史 Qdrant 恢复金标资产到 Meta 权威库（幂等）。"""
        if self.qdrant_client is None:
            return 0
        imported = 0
        offset = None
        while True:
            batch, offset = await self.qdrant_client.scroll(
                collection_name=self.collection_name,
                limit=512,
                offset=offset,
                with_payload=True,
                with_vectors=False,
            )
            for item in batch:
                payload = item.payload or {}
                question = str(payload.get("question") or "").strip()
                sql = str(payload.get("sql") or "").strip()
                if not question or not sql:
                    continue
                existing = await self.meta_repository.get_golden_sql(golden_id(question, sql))
                if existing is None:
                    await self.upsert(
                        question,
                        sql,
                        pattern=payload.get("pattern"),
                        tables=list(payload.get("tables") or []),
                        column_deps=list(payload.get("column_deps") or []),
                        dialect=payload.get("dialect") or "mysql",
                        difficulty=payload.get("difficulty"),
                    )
                    imported += 1
            if offset is None:
                break
        return imported

    @staticmethod
    async def validate(
        record: GoldenSqlMySQL,
        meta_repository: MetaMySQLRepository,
        dw_repository: DWMySQLRepository,
    ) -> tuple[bool, str]:
        """只读安全 + 表/字段存在性 + EXPLAIN 的基础可解析校验。"""
        try:
            SQLSafetyPolicy.ensure_read_only_sql(record.sql)
        except ValueError as exc:
            return False, f"只读安全检查失败：{exc}"

        referenced_tables = await dw_repository.extract_tables_from_sql(record.sql)
        active_tables = {t.name for t in await meta_repository.list_active_tables()}
        missing_tables = [t for t in referenced_tables if t not in active_tables]
        if missing_tables:
            return False, f"引用不存在的表：{', '.join(missing_tables)}"

        try:
            await dw_repository.validate_sql(record.sql)
        except Exception as exc:
            return False, f"EXPLAIN 校验失败：{exc}"
        return True, ""
