"""只读捕获 DW 物理 Schema 快照。"""
from app.core.datasource.base import BaseDatasourceConnector
from app.core.datasource.schema_snapshot import SchemaSnapshot


class SchemaScanError(RuntimeError):
    """Schema 扫描失败或不完整，禁止据此判定任何删除事件。"""


class SchemaSnapshotService:
    """封装快照采集，并保证「完整扫描成功」是差异检测的前置条件。"""

    def __init__(self, connector: BaseDatasourceConnector):
        self.connector = connector

    async def capture(self) -> SchemaSnapshot:
        try:
            snapshot = await self.connector.get_schema_snapshot()
        except Exception as exc:
            raise SchemaScanError(
                f"Schema 扫描未完整完成，已中止（避免将扫描缺失误判为真实删除）：{exc}"
            ) from exc
        if not snapshot.tables:
            raise SchemaScanError(
                f"Schema 扫描结果为空（数据库 {snapshot.database} 未发现任何表），"
                "已中止以避免误判删除。"
            )
        return snapshot
