"""启动式元数据巡检与知识索引增量同步入口。"""
import asyncio
import sys
import time

from sqlalchemy import text

from app.clients.mysql_client import dw_client_manager, meta_client_manager
from app.clients.qdrant_client import qdrant_client_manager
from app.clients.es_client import es_client_manager
from app.clients.embedding_client import embedding_client_manager
from app.core.datasource.mysql_connector import MySQLConnector
from app.config.app_config import app_config
from app.repositories.mysql.dw_mysql_repository import DWMySQLRepository
from app.repositories.mysql.meta_mysql_repository import MetaMySQLRepository
from app.service.metadata_sync_service import MetadataSyncService, MetadataSyncReport


async def health_check() -> None:
    """只读探活四类基础服务；失败直接抛出，禁止在服务异常时继续同步。"""
    async with dw_client_manager.session_factory() as session:
        await session.execute(text("SELECT 1"))
    async with meta_client_manager.session_factory() as session:
        await session.execute(text("SELECT 1"))
    await qdrant_client_manager.client.get_collections()
    await es_client_manager.client.info()


def render_report(report: MetadataSyncReport) -> str:
    lines = ["[Metadata Sync] 元数据巡检完成"]
    lines.append(f"[Schema Diff] 是否变化：{'是' if report.schema_changed else '否'}")
    if report.full_sync is not None:
        lines.append(
            f"  首次基线：新增表 {report.full_sync.tables_created}，"
            f"新增字段 {report.full_sync.columns_created}，"
            f"新增关系 {report.full_sync.relations_created}"
        )
    if report.schema_diff is not None:
        lines.append(
            f"  新增表：{', '.join(report.schema_diff.tables_added) or '无'}"
            f"；删除表：{', '.join(report.schema_diff.tables_deleted) or '无'}"
        )
        lines.append(
            f"  新增字段：{len(report.schema_diff.columns_added)}；"
            f"修改字段：{len(report.schema_diff.columns_modified)}；"
            f"删除字段：{len(report.schema_diff.columns_deleted)}；"
            f"约束变化：{len(report.schema_diff.constraints_changed)}"
        )
    if report.impact is not None:
        lines.append(
            f"[Impact Analysis] 受影响指标：{len(report.impact.affected_metrics)}，"
            f"受影响 JOIN：{len(report.impact.affected_relations)}，"
            f"受影响金标 SQL：{len(report.impact.affected_golden_sql)}，"
            f"受影响字段：{len(report.impact.affected_columns)}"
        )
    if report.column_index is not None:
        lines.append(
            f"[Index Sync] 字段向量：新增 {report.column_index.vectors_created}，"
            f"复用 {report.column_index.unchanged}，"
            f"仅更新 Payload {report.column_index.payload_only_updated}，"
            f"清理陈旧 {report.column_index.stale_removed}"
        )
    if report.metric_index is not None:
        lines.append(
            f"  指标向量：新增 {report.metric_index.vectors_created}，"
            f"复用 {report.metric_index.unchanged}，"
            f"仅更新 Payload {report.metric_index.payload_only_updated}，"
            f"清理陈旧 {report.metric_index.stale_removed}"
        )
    if report.golden is not None:
        lines.append(
            f"  金标 SQL：新增向量 {report.golden.vectors_created}，"
            f"复用 {report.golden.unchanged}，"
            f"清理陈旧 {report.golden.stale_removed}"
        )
    lines.append(
        f"[Validation] 枚举字段变化 {report.enum_fields_changed}，"
        f"金标 SQL 有效 {report.golden_validated}，失效 {report.golden_invalidated}"
    )
    lines.append(f"[Publish] Schema Hash：{report.snapshot_hash}")
    return "\n".join(lines)


async def sync_metadata_and_indexes() -> int:
    started = time.perf_counter()
    print("[Metadata Sync] 开始元数据巡检")
    dw_client_manager.init()
    meta_client_manager.init()
    qdrant_client_manager.init()
    es_client_manager.init()
    embedding_client_manager.init()

    connector = MySQLConnector(
        host=app_config.db_dw.host,
        port=app_config.db_dw.port,
        user=app_config.db_dw.user,
        password=app_config.db_dw.password,
        database=app_config.db_dw.database,
    )
    try:
        print("[Health] 检查 MySQL / Qdrant / Elasticsearch ...")
        await health_check()
        print("[Health] MySQL DW: OK | MySQL Meta: OK | Qdrant: OK | Elasticsearch: OK")

        async with meta_client_manager.session_factory() as meta_session, dw_client_manager.session_factory() as dw_session:
            service = MetadataSyncService(
                connector=connector,
                meta_repository=MetaMySQLRepository(meta_session),
                dw_repository=DWMySQLRepository(dw_session),
                embedding_client=embedding_client_manager.client,
                qdrant_client=qdrant_client_manager.client,
                es_client=es_client_manager.client,
            )
            report = await service.run()
            await meta_session.commit()
        print(render_report(report))
        elapsed = time.perf_counter() - started
        print(f"[Success] 元数据及索引同步完成，耗时 {elapsed:.2f}s")
        return 0
    except Exception as exc:
        print(f"[Failure] 元数据同步失败：{exc}")
        return 1
    finally:
        await connector.close()
        await dw_client_manager.close()
        await meta_client_manager.close()
        await qdrant_client_manager.close()
        await es_client_manager.close()


if __name__ == "__main__":
    sys.exit(asyncio.run(sync_metadata_and_indexes()))
