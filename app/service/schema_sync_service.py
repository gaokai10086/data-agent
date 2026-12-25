"""将 DW 的可验证物理 Schema 幂等同步到 Meta 数据库。"""
from dataclasses import dataclass
from datetime import datetime, timezone

from app.core.datasource.base import BaseDatasourceConnector, ForeignKeyProfile
from app.core.datasource.schema_snapshot import SchemaDiff, SchemaSnapshot
from app.core.meta.table_relation_cardinality import infer_cardinality_from_uniqueness
from app.models.mysql.column_info_mysql import ColumnInfoMySQL
from app.models.mysql.table_info_mysql import TableInfoMySQL
from app.models.mysql.table_relation_mysql import TableRelationMySQL
from app.repositories.mysql.meta_mysql_repository import MetaMySQLRepository


@dataclass
class SchemaSyncReport:
    tables_created: int = 0
    tables_updated: int = 0
    columns_created: int = 0
    columns_updated: int = 0
    relations_created: int = 0
    relations_existing: int = 0


@dataclass
class SchemaDiffApplyReport:
    tables_created: int = 0
    tables_dropped: int = 0
    columns_created: int = 0
    columns_updated: int = 0
    columns_dropped: int = 0
    relations_created: int = 0
    relations_dropped: int = 0


class SchemaSyncService:
    """只同步物理事实，不覆盖人工维护的业务语义。"""

    def __init__(self, connector: BaseDatasourceConnector, meta_repository: MetaMySQLRepository):
        self.connector = connector
        self.meta_repository = meta_repository

    @staticmethod
    def _table_role(table_name: str) -> str:
        if table_name.startswith("fact_"):
            return "fact"
        if table_name.startswith("dim_"):
            return "dimension"
        return "unknown"

    @staticmethod
    def _column_role(
        table_name: str,
        column_name: str,
        is_primary_key: bool,
        foreign_key_columns: set[tuple[str, str]],
    ) -> str:
        if is_primary_key:
            return "primary_key"
        if (table_name, column_name) in foreign_key_columns:
            return "foreign_key"
        if any(name in column_name for name in ("amount", "price", "cost", "profit", "quantity", "count", "rate")):
            return "measure"
        return "dimension"

    async def sync(self) -> SchemaSyncReport:
        report = SchemaSyncReport()
        table_names = await self.connector.get_all_table_names()
        foreign_key_profiles = await self.connector.get_foreign_keys()
        foreign_key_columns = {(fk.source_table, fk.source_column) for fk in foreign_key_profiles}
        tables: dict[str, TableInfoMySQL] = {}
        columns: dict[tuple[str, str], ColumnInfoMySQL] = {}
        unique_columns: set[tuple[str, str]] = set()
        table_profiles = {}
        for table_name in table_names:
            table_profiles[table_name] = await self.connector.get_table_profile(table_name)

        for table_name in table_names:
            profile = table_profiles[table_name]
            for column_profile in profile.columns:
                if column_profile.is_primary_key or getattr(column_profile, "is_unique", False):
                    unique_columns.add((table_name, column_profile.name))
            table_record = await self.meta_repository.get_table_by_name(table_name)
            if table_record is None:
                table_record = TableInfoMySQL(
                    name=table_name,
                    role=self._table_role(table_name),
                    description=profile.comment or table_name,
                )
                await self.meta_repository.save_table(table_record)
                report.tables_created += 1
            else:
                # 表名和表级 DDL 注释属于物理事实；只在描述尚为空时补齐，避免覆盖人工语义。
                if not table_record.description and profile.comment:
                    table_record.description = profile.comment
                    await self.meta_repository.save_table(table_record)
                    report.tables_updated += 1
            tables[table_name] = table_record

            for column_profile in profile.columns:
                column_record = await self.meta_repository.get_column(table_record.id, column_profile.name)
                derived_role = self._column_role(
                    table_name,
                    column_profile.name,
                    column_profile.is_primary_key,
                    foreign_key_columns,
                )
                if column_record is None:
                    column_record = ColumnInfoMySQL(
                        name=column_profile.name,
                        type=column_profile.data_type,
                        role=derived_role,
                        examples=[],
                        description=column_profile.comment or column_profile.name,
                        alias=[],
                        table_id=table_record.id,
                    )
                    await self.meta_repository.save_column(column_record)
                    report.columns_created += 1
                else:
                    changed = False
                    if column_record.type != column_profile.data_type:
                        column_record.type = column_profile.data_type
                        changed = True
                    if column_profile.is_primary_key and column_record.role != "primary_key":
                        column_record.role = "primary_key"
                        changed = True
                    elif (table_name, column_profile.name) in foreign_key_columns and column_record.role != "primary_key" and column_record.role != "foreign_key":
                        column_record.role = "foreign_key"
                        changed = True
                    if not column_record.description and column_profile.comment:
                        column_record.description = column_profile.comment
                        changed = True
                    if changed:
                        await self.meta_repository.save_column(column_record)
                        report.columns_updated += 1
                columns[(table_name, column_profile.name)] = column_record

        for fk in foreign_key_profiles:
            source_table = tables.get(fk.source_table)
            target_table = tables.get(fk.target_table)
            source_column = columns.get((fk.source_table, fk.source_column))
            target_column = columns.get((fk.target_table, fk.target_column))
            if not all((source_table, target_table, source_column, target_column)):
                raise RuntimeError(
                    f"外键同步失败：无法定位 {fk.source_table}.{fk.source_column} → "
                    f"{fk.target_table}.{fk.target_column}"
                )
            relation = await self.meta_repository.get_table_relation(
                source_table.id, source_column.id, target_table.id, target_column.id
            )
            cardinality = infer_cardinality_from_uniqueness(
                source_unique=(fk.source_table, fk.source_column) in unique_columns,
                target_unique=(fk.target_table, fk.target_column) in unique_columns,
            )
            if relation is None:
                await self.meta_repository.save_table_relation(TableRelationMySQL(
                    source_table_id=source_table.id,
                    source_column_id=source_column.id,
                    target_table_id=target_table.id,
                    target_column_id=target_column.id,
                    relation_type="foreign_key",
                    join_operator="=",
                    cardinality=cardinality,
                ))
                report.relations_created += 1
            else:
                if (getattr(relation, "cardinality", None) or "UNKNOWN") != cardinality:
                    relation.cardinality = cardinality
                    await self.meta_repository.save_table_relation(relation)
                report.relations_existing += 1

        return report

    async def apply_diff(
        self,
        diff: SchemaDiff,
        old_snapshot: SchemaSnapshot,
        new_snapshot: SchemaSnapshot,
    ) -> SchemaDiffApplyReport:
        """根据差异增量同步 Meta，并逻辑失效被删除的表、字段与关系。

        只更新可验证的物理事实；description、alias、examples 等人工维护语义
        一律保留。删除采用 status='dropped' 逻辑失效，不物理删除历史记录。
        """
        report = SchemaDiffApplyReport()
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        new_tables = {t.name: t for t in new_snapshot.tables}
        old_fks = {f.constraint_name: f for f in old_snapshot.foreign_keys}
        new_fks = {f.constraint_name: f for f in new_snapshot.foreign_keys}

        # 1. 新增表及其字段。
        for table_name in diff.tables_added:
            profile = new_tables[table_name]
            table_record = await self.meta_repository.get_table_by_name(table_name)
            if table_record is None:
                table_record = TableInfoMySQL(
                    name=table_name,
                    role=self._table_role(table_name),
                    description=profile.comment or table_name,
                    status="active",
                )
                await self.meta_repository.save_table(table_record)
                report.tables_created += 1
            else:
                table_record.status = "active"
                table_record.dropped_at = None
                await self.meta_repository.save_table(table_record)
            for column_profile in profile.columns:
                if await self.meta_repository.get_column(table_record.id, column_profile.name) is not None:
                    continue
                column = ColumnInfoMySQL(
                    name=column_profile.name,
                    type=column_profile.data_type,
                    role=self._column_role(
                        table_name,
                        column_profile.name,
                        column_profile.is_primary_key,
                        {(fk.source_table, fk.source_column) for fk in new_snapshot.foreign_keys},
                    ),
                    examples=[],
                    description=column_profile.comment or column_profile.name,
                    alias=[],
                    table_id=table_record.id,
                    status="active",
                )
                await self.meta_repository.save_column(column)
                report.columns_created += 1

        # 2. 逻辑失效已删除的表及其字段与关系。
        for table_name in diff.tables_deleted:
            table_record = await self.meta_repository.get_table_by_name(table_name)
            if table_record is None:
                continue
            table_record.status = "dropped"
            table_record.dropped_at = now
            await self.meta_repository.save_table(table_record)
            report.tables_dropped += 1
            for column in await self.meta_repository.list_columns_by_table_id(table_record.id):
                column.status = "dropped"
                column.dropped_at = now
                await self.meta_repository.save_column(column)
            for relation in await self.meta_repository.list_relations_by_table_ids([table_record.id]):
                if relation.status == "active":
                    relation.status = "dropped"
                    report.relations_dropped += 1

        # 3. 共同表：新增/失效/修改字段，并更新主键角色。
        common_tables = sorted(
            {t.name for t in old_snapshot.tables}
            & {t.name for t in new_snapshot.tables}
        )
        for table_name in common_tables:
            table_record = await self.meta_repository.get_table_by_name(table_name)
            if table_record is None:
                continue
            profile = new_tables[table_name]
            pk_names = {c.name for c in profile.columns if c.is_primary_key}

            for column_change in diff.columns_added:
                if column_change.table != table_name:
                    continue
                profile_column = next(
                    (c for c in profile.columns if c.name == column_change.column), None
                )
                if profile_column is None:
                    continue
                if await self.meta_repository.get_column(table_record.id, profile_column.name) is not None:
                    continue
                await self.meta_repository.save_column(ColumnInfoMySQL(
                    name=profile_column.name,
                    type=profile_column.data_type,
                    role=self._column_role(
                        table_name,
                        profile_column.name,
                        profile_column.is_primary_key,
                        {(fk.source_table, fk.source_column) for fk in new_snapshot.foreign_keys},
                    ),
                    examples=[],
                    description=profile_column.comment or profile_column.name,
                    alias=[],
                    table_id=table_record.id,
                    status="active",
                ))
                report.columns_created += 1

            for column_change in diff.columns_deleted:
                if column_change.table != table_name:
                    continue
                column = await self.meta_repository.get_column(table_record.id, column_change.column)
                if column is not None and column.status == "active":
                    column.status = "dropped"
                    column.dropped_at = now
                    await self.meta_repository.save_column(column)
                    report.columns_dropped += 1

            for column_change in diff.columns_modified:
                if column_change.table != table_name:
                    continue
                profile_column = next(
                    (c for c in profile.columns if c.name == column_change.column), None
                )
                column = await self.meta_repository.get_column(table_record.id, column_change.column)
                if column is None or profile_column is None:
                    continue
                changed = False
                if column.type != profile_column.data_type:
                    column.type = profile_column.data_type
                    changed = True
                if profile_column.is_primary_key and column.role != "primary_key":
                    column.role = "primary_key"
                    changed = True
                if changed:
                    await self.meta_repository.save_column(column)
                    report.columns_updated += 1

            # 主键集合变化时，刷新该表全部字段的角色。
            old_table = next(t for t in old_snapshot.tables if t.name == table_name)
            old_pk = {c.name for c in old_table.columns if c.is_primary_key}
            if old_pk != pk_names:
                for profile_column in profile.columns:
                    column = await self.meta_repository.get_column(table_record.id, profile_column.name)
                    if column is None or column.status != "active":
                        continue
                    new_role = "primary_key" if profile_column.is_primary_key else column.role
                    if new_role == "primary_key" and column.role != "primary_key":
                        column.role = new_role
                        await self.meta_repository.save_column(column)
                        report.columns_updated += 1

        # 4. 外键关系：新增、失效、变更。
        removed_fks = set(old_fks) - set(new_fks)
        added_fks = set(new_fks) - set(old_fks)
        modified_fks = {
            name for name in set(old_fks) & set(new_fks)
            if (old_fks[name].source_table, old_fks[name].source_columns,
                old_fks[name].target_table, old_fks[name].target_columns)
            != (new_fks[name].source_table, new_fks[name].source_columns,
                new_fks[name].target_table, new_fks[name].target_columns)
        }

        async def drop_relation(fk) -> None:
            source_table = await self.meta_repository.get_table_by_name(fk.source_table)
            target_table = await self.meta_repository.get_table_by_name(fk.target_table)
            if source_table is None or target_table is None:
                return
            for source_column_name, target_column_name in zip(fk.source_columns, fk.target_columns):
                source_column = await self.meta_repository.get_column(source_table.id, source_column_name)
                target_column = await self.meta_repository.get_column(target_table.id, target_column_name)
                if source_column is None or target_column is None:
                    continue
                relation = await self.meta_repository.get_table_relation(
                    source_table.id, source_column.id, target_table.id, target_column.id
                )
                if relation is not None and relation.status == "active":
                    relation.status = "dropped"
                    report.relations_dropped += 1

        for name in removed_fks | modified_fks:
            await drop_relation(old_fks[name])

        async def create_relation(fk) -> None:
            source_table = await self.meta_repository.get_table_by_name(fk.source_table)
            target_table = await self.meta_repository.get_table_by_name(fk.target_table)
            if source_table is None or target_table is None:
                return
            for source_column_name, target_column_name in zip(fk.source_columns, fk.target_columns):
                source_column = await self.meta_repository.get_column(source_table.id, source_column_name)
                target_column = await self.meta_repository.get_column(target_table.id, target_column_name)
                if source_column is None or target_column is None:
                    continue
                source_table_snapshot = new_tables.get(fk.source_table)
                target_table_snapshot = new_tables.get(fk.target_table)
                source_profile = next(
                    (c for c in (source_table_snapshot.columns if source_table_snapshot else []) if c.name == source_column_name),
                    None,
                )
                target_profile = next(
                    (c for c in (target_table_snapshot.columns if target_table_snapshot else []) if c.name == target_column_name),
                    None,
                )
                cardinality = infer_cardinality_from_uniqueness(
                    source_unique=(
                        (source_profile.is_primary_key or source_profile.is_unique)
                        if source_profile is not None else None
                    ),
                    target_unique=(
                        (target_profile.is_primary_key or target_profile.is_unique)
                        if target_profile is not None else None
                    ),
                )
                relation = await self.meta_repository.get_table_relation(
                    source_table.id, source_column.id, target_table.id, target_column.id
                )
                if relation is None:
                    await self.meta_repository.save_table_relation(TableRelationMySQL(
                        source_table_id=source_table.id,
                        source_column_id=source_column.id,
                        target_table_id=target_table.id,
                        target_column_id=target_column.id,
                        relation_type="foreign_key",
                        join_operator="=",
                        cardinality=cardinality,
                        status="active",
                    ))
                    report.relations_created += 1
                elif relation.status == "dropped":
                    relation.status = "active"
                    relation.cardinality = cardinality
                    await self.meta_repository.save_table_relation(relation)
                    report.relations_created += 1
                elif (getattr(relation, "cardinality", None) or "UNKNOWN") != cardinality:
                    relation.cardinality = cardinality
                    await self.meta_repository.save_table_relation(relation)

        for name in added_fks | modified_fks:
            await create_relation(new_fks[name])

        return report
