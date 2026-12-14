"""从 Meta 生效字段增量同步 Elasticsearch 枚举值索引（不整库删除）。"""
from dataclasses import dataclass, field

from app.core.meta.value_sampling_policy import is_safe_to_index
from app.models.es.value_info_es import ValueInfoES
from app.repositories.mysql.meta_mysql_repository import MetaMySQLRepository
from app.repositories.es.value_es_repository import ValueESRepository
from app.core.meta.value_grounding import city_value_aliases


@dataclass
class ValueIndexRebuildReport:
    indexed_values: int = 0
    removed_values: int = 0
    skipped_columns: list[str] = field(default_factory=list)


class ValueIndexRebuildService:
    """增量同步 ES 枚举值索引，并继续遵守字段采样安全策略。"""

    def __init__(
        self,
        meta_repository: MetaMySQLRepository,
        es_client,
        index_name: str = "data_agent",
    ):
        self.meta_repository = meta_repository
        self.es_client = es_client
        self.index_name = index_name

    @staticmethod
    def build_documents(table_columns) -> tuple[list[ValueInfoES], ValueIndexRebuildReport]:
        documents: list[ValueInfoES] = []
        report = ValueIndexRebuildReport()

        for table, column in table_columns:
            qualified_name = f"{table.name}.{column.name}"
            if (column.value_type or "open") != "closed":
                report.skipped_columns.append(f"{qualified_name}: 非封闭枚举字段，不建立值索引")
                continue

            safety = is_safe_to_index(table.name, column.name or "", column.type or "")
            if not safety.allowed:
                report.skipped_columns.append(f"{qualified_name}: {safety.reason}")
                continue

            examples = column.examples or []
            if isinstance(examples, str):
                examples = [examples]
            if not examples:
                report.skipped_columns.append(f"{qualified_name}: 已标记封闭枚举但未维护枚举值")
                continue
            for raw_value in examples:
                value = str(raw_value).strip()
                if not value:
                    continue
                documents.append(
                    ValueInfoES(
                        id=f"{column.id}:{value}",
                        value=value,
                        aliases=city_value_aliases(value) if column.name == "city" else [],
                        type="enum",
                        column_id=column.id,
                        column_name=column.name or "",
                        table_id=str(table.id),
                        table_name=table.name,
                    )
                )

        return documents, report

    async def _remove_stale_documents(self, column_ids: list[str], keep_ids: set[str]) -> int:
        """先写入新文档、刷新后，再删除这些字段下不再存在的旧文档。"""
        if not column_ids:
            return 0
        stale_ids: list[str] = []
        search_after = None
        while True:
            resp = await self.es_client.search(
                index=self.index_name,
                query={"terms": {"column_id": column_ids}},
                size=1000,
                _source=False,
                sort=[{"_shard_doc": "asc"}],
                search_after=search_after,
            )
            hits = resp.get("hits", {}).get("hits", [])
            if not hits:
                break
            for hit in hits:
                if hit["_id"] not in keep_ids:
                    stale_ids.append(hit["_id"])
            search_after = hits[-1].get("sort")
            if len(hits) < 1000:
                break
        if stale_ids:
            await self.es_client.delete_by_query(
                index=self.index_name,
                query={"ids": {"values": stale_ids}},
                refresh=True,
            )
        return len(stale_ids)

    async def sync_fields(self, table_columns) -> ValueIndexRebuildReport:
        """先写入后清理地同步指定字段，保留其他字段和整个索引。"""
        documents, report = self.build_documents(table_columns)
        column_ids = [column.id for _, column in table_columns]
        if not column_ids:
            return report
        repository = ValueESRepository(self.es_client)
        await repository.ensure_index()
        if documents:
            await repository.batch_index(documents)
        await self.es_client.indices.refresh(index=self.index_name)
        keep_ids = {doc["id"] for doc in documents}
        report.removed_values = await self._remove_stale_documents(column_ids, keep_ids)
        report.indexed_values = len(documents)
        return report

    async def rebuild(self) -> ValueIndexRebuildReport:
        """全量同步等价于对所有生效字段做字段级增量，不删除整个索引。"""
        table_columns = await self.meta_repository.list_columns_with_tables()
        repository = ValueESRepository(self.es_client)
        await repository.ensure_index()
        return await self.sync_fields(table_columns)
