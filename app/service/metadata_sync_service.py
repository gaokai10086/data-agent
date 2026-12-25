"""启动式元数据巡检与知识索引增量同步编排服务。"""
from dataclasses import dataclass
from typing import Any

from app.core.datasource.base import BaseDatasourceConnector
from app.core.datasource.schema_snapshot import (
    SchemaDiff,
    SchemaSnapshot,
    compute_schema_hash,
    diff_schemas,
)
from app.models.mysql.schema_snapshot_mysql import SchemaSnapshotMySQL
from app.models.mysql.metric_info_mysql import MetricInfoMySQL
from app.models.mysql.golden_sql_mysql import GoldenSqlMySQL
from app.repositories.mysql.meta_mysql_repository import MetaMySQLRepository
from app.repositories.mysql.dw_mysql_repository import DWMySQLRepository
from app.service.schema_sync_service import (
    SchemaDiffApplyReport,
    SchemaSyncReport,
    SchemaSyncService,
)
from app.service.schema_impact_analysis import ImpactAnalysis, analyze_impact
from app.service.column_index_rebuild_service import (
    ColumnIndexRebuildReport,
    ColumnIndexRebuildService,
)
from app.service.metric_index_rebuild_service import (
    MetricIndexRebuildReport,
    MetricIndexRebuildService,
)
from app.service.value_index_rebuild_service import (
    ValueIndexRebuildReport,
    ValueIndexRebuildService,
)
from app.service.golden_sql_service import GoldenSqlService, GoldenSqlSyncReport


@dataclass
class MetadataSyncReport:
    schema_changed: bool = False
    schema_diff: SchemaDiff | None = None
    impact: ImpactAnalysis | None = None
    schema_apply: SchemaDiffApplyReport | None = None
    full_sync: SchemaSyncReport | None = None
    enum_fields_changed: int = 0
    column_index: ColumnIndexRebuildReport | None = None
    metric_index: MetricIndexRebuildReport | None = None
    value_index: ValueIndexRebuildReport | None = None
    golden: GoldenSqlSyncReport | None = None
    golden_validated: int = 0
    golden_invalidated: int = 0
    snapshot_hash: str = ""


class MetadataSyncService:
    def __init__(
        self,
        connector: BaseDatasourceConnector,
        meta_repository: MetaMySQLRepository,
        dw_repository: DWMySQLRepository,
        embedding_client: Any,
        qdrant_client: Any,
        es_client: Any,
        *,
        column_collection: str = "data_agent_column",
        metric_collection: str = "data_agent_metric",
        golden_collection: str = "data_agent_sql_examples",
        es_index: str = "data_agent",
        vector_size: int = 1024,
        embedding_model_version: str = "embedding-3@1024",
    ):
        self.connector = connector
        self.meta_repository = meta_repository
        self.dw_repository = dw_repository
        self.embedding_client = embedding_client
        self.qdrant_client = qdrant_client
        self.es_client = es_client
        self.column_collection = column_collection
        self.metric_collection = metric_collection
        self.golden_collection = golden_collection
        self.es_index = es_index
        self.vector_size = vector_size
        self.embedding_model_version = embedding_model_version

    async def run(self) -> MetadataSyncReport:
        report = MetadataSyncReport()
        live_snapshot = await self.connector.get_schema_snapshot()
        current = await self.meta_repository.get_current_schema_snapshot(live_snapshot.database)

        if current is None:
            # 首次启动：以幂等全量同步建立基线，不把“历史缺失”误判为删除。
            sync_service = SchemaSyncService(self.connector, self.meta_repository)
            report.full_sync = await sync_service.sync()
            report.schema_changed = True
            report.impact = analyze_impact(
                SchemaDiff(
                    old_database=live_snapshot.database,
                    new_database=live_snapshot.database,
                    old_hash="",
                    new_hash=compute_schema_hash(live_snapshot),
                    changed=True,
                )
            )
        else:
            old_snapshot = SchemaSnapshot.model_validate(current.payload)
            diff = diff_schemas(old_snapshot, live_snapshot)
            report.schema_diff = diff
            report.schema_changed = diff.changed
            if diff.changed:
                report.schema_apply = await SchemaSyncService(
                    self.connector, self.meta_repository
                ).apply_diff(diff, old_snapshot, live_snapshot)
            report.impact = await self._analyze(diff)
            await self._apply_invalidations(report.impact)

        # 独立于 Schema 变化的枚举值同步。
        report.enum_fields_changed = await self._sync_enum_values()

        # 增量索引：字段、指标、金标 SQL。
        report.column_index = await ColumnIndexRebuildService(
            self.meta_repository,
            self.embedding_client,
            self.qdrant_client,
            collection_name=self.column_collection,
            vector_size=self.vector_size,
            embedding_model_version=self.embedding_model_version,
        ).sync()
        report.metric_index = await MetricIndexRebuildService(
            self.meta_repository,
            self.embedding_client,
            self.qdrant_client,
            collection_name=self.metric_collection,
            vector_size=self.vector_size,
            embedding_model_version=self.embedding_model_version,
        ).sync()

        golden_service = GoldenSqlService(
            self.meta_repository,
            self.embedding_client,
            self.qdrant_client,
            collection_name=self.golden_collection,
            embedding_model_version=self.embedding_model_version,
        )
        # 历史金标资产只存在于 Qdrant 时，先恢复到 Meta 权威库。
        if current is None:
            await golden_service.import_from_qdrant()
        if current is None or report.schema_changed:
            report.golden_validated, report.golden_invalidated = await self._validate_golden_sql()
        else:
            # Schema 未变化时不再重复 EXPLAIN，直接按 Meta 权威状态统计。
            for golden in await self.meta_repository.list_all_golden_sql():
                if golden.status == "invalidated":
                    report.golden_invalidated += 1
                else:
                    report.golden_validated += 1
        report.golden = await golden_service.sync_to_qdrant()

        # 发布新快照基线；内容未变化时保留既有 current 快照，避免重复记录。
        new_hash = compute_schema_hash(live_snapshot)
        if current is None or current.content_hash != new_hash:
            await self.meta_repository.supersede_schema_snapshots(live_snapshot.database)
            await self.meta_repository.save_schema_snapshot(SchemaSnapshotMySQL(
                database=live_snapshot.database,
                content_hash=new_hash,
                payload=live_snapshot.model_dump(mode="json"),
                status="current",
            ))
        report.snapshot_hash = new_hash
        return report

    async def _analyze(self, diff: SchemaDiff) -> ImpactAnalysis:
        relations: list[dict[str, Any]] = []
        for relation in await self.meta_repository.list_active_relations():
            source_table = await self.meta_repository.get_table_by_id(relation.source_table_id)
            target_table = await self.meta_repository.get_table_by_id(relation.target_table_id)
            source_column = await self.meta_repository.get_column_by_id(relation.source_column_id)
            target_column = await self.meta_repository.get_column_by_id(relation.target_column_id)
            if not all((source_table, target_table, source_column, target_column)):
                continue
            relations.append({
                "relation_key": str(relation.id),
                "source_table": source_table.name,
                "source_column": source_column.name,
                "target_table": target_table.name,
                "target_column": target_column.name,
            })

        metrics: list[dict[str, Any]] = []
        for metric in await self.meta_repository.list_metrics_by_status("published"):
            metrics.append(self._metric_to_dict(metric))

        goldens: list[dict[str, Any]] = []
        for golden in await self.meta_repository.list_all_golden_sql():
            goldens.append({
                "id": golden.id,
                "tables": list(golden.tables or []),
                "column_deps": list(golden.column_deps or []),
            })
        return analyze_impact(diff, relations, metrics, goldens)

    @staticmethod
    def _metric_to_dict(metric: MetricInfoMySQL) -> dict[str, Any]:
        return {
            "metric_key": metric.metric_key or metric.name,
            "name": metric.name,
            "fact_table": metric.fact_table,
            "measure_column": metric.measure_column,
            "time_column": metric.time_column,
            "filters": list(metric.filters or []),
            "dimensions": list(metric.dimensions or []),
            "relevant_columns": list(metric.relevant_columns or []),
            "decomposition": getattr(metric, "decomposition", None),
            "implementations": list(getattr(metric, "implementations", None) or []),
            "default_implementation": getattr(metric, "default_implementation", None),
        }

    async def _apply_invalidations(self, impact: ImpactAnalysis) -> None:
        for item in impact.affected_metrics:
            if not item.invalidated:
                continue
            metric = await self.meta_repository.get_metric_by_key(item.metric_key)
            if metric is not None and metric.status != "invalidated":
                metric.status = "invalidated"
                metric.invalid_reason = "；".join(item.reasons)
                await self.meta_repository.save_metric(metric)
        for item in impact.affected_golden_sql:
            if not item.invalidated:
                continue
            golden = await self.meta_repository.get_golden_sql(item.golden_id)
            if golden is not None and golden.status != "invalidated":
                golden.status = "invalidated"
                golden.invalid_reason = "；".join(item.reasons)
                await self.meta_repository.save_golden_sql(golden)

    async def _sync_enum_values(self) -> int:
        """对生效的封闭枚举字段重新采样并更新 Meta，返回变化的字段数。"""
        changed = 0
        table_columns = await self.meta_repository.list_columns_with_tables()
        for table, column in table_columns:
            if (column.value_type or "open") != "closed":
                continue
            values = await self.dw_repository.get_column_values(table.name, column.name or "", 200)
            normalized = sorted(str(v) for v in values)
            existing_examples = sorted(str(v) for v in (column.examples or []))
            if existing_examples != normalized:
                column.examples = normalized
                await self.meta_repository.save_column(column)
                changed += 1
        # 变化后重建对应字段的 ES 值索引；首轮通过全量字段级同步兜底。
        if changed:
            await ValueIndexRebuildService(
                self.meta_repository, self.es_client, self.es_index
            ).rebuild()
        return changed

    async def _validate_golden_sql(self) -> tuple[int, int]:
        validated = invalidated = 0
        for golden in await self.meta_repository.list_all_golden_sql():
            ok, reason = await GoldenSqlService.validate(
                golden, self.meta_repository, self.dw_repository
            )
            if ok:
                if golden.status == "invalidated":
                    golden.status = "active"
                    golden.invalid_reason = None
                    await self.meta_repository.save_golden_sql(golden)
                validated += 1
            else:
                if golden.status != "invalidated":
                    golden.status = "invalidated"
                    golden.invalid_reason = reason
                    await self.meta_repository.save_golden_sql(golden)
                invalidated += 1
        return validated, invalidated
