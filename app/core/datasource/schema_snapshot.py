"""DW 物理 Schema 的只读快照与差异检测。

快照只来自 information_schema 等字典表的读操作，不写入 DW 与 Meta；
差异检测是纯函数：输入两个快照，输出结构化的变更事件。
"""
from __future__ import annotations

import hashlib
import json
from typing import Literal

from pydantic import BaseModel, Field


class ColumnSnapshot(BaseModel):
    """字段级物理快照，包含完整类型、可空性、默认值与约束标记。"""

    name: str
    column_type: str
    data_type: str
    is_nullable: bool
    column_default: str | None = None
    is_primary_key: bool = False
    is_unique: bool = False
    comment: str = ""
    ordinal_position: int = 0
    extra: str = ""


class UniqueConstraintSnapshot(BaseModel):
    """表级唯一约束（不含主键），支持复合唯一索引。"""

    name: str
    columns: list[str] = Field(default_factory=list)


class TableSnapshot(BaseModel):
    name: str
    comment: str = ""
    columns: list[ColumnSnapshot] = Field(default_factory=list)
    unique_constraints: list[UniqueConstraintSnapshot] = Field(default_factory=list)


class ForeignKeySnapshot(BaseModel):
    """外键快照，source_columns/target_columns 保持复合外键的列顺序。"""

    constraint_name: str
    source_table: str
    source_columns: list[str]
    target_table: str
    target_columns: list[str]


class SchemaSnapshot(BaseModel):
    database: str
    captured_at: str
    schema_version: str = "1.0"
    tables: list[TableSnapshot] = Field(default_factory=list)
    foreign_keys: list[ForeignKeySnapshot] = Field(default_factory=list)


class TableChange(BaseModel):
    table: str
    change_type: Literal["TABLE_ADDED", "TABLE_MODIFIED", "TABLE_DELETED"]
    details: list[str] = Field(default_factory=list)


class ColumnChange(BaseModel):
    table: str
    column: str
    change_type: Literal["COLUMN_ADDED", "COLUMN_MODIFIED", "COLUMN_DELETED"]
    details: list[str] = Field(default_factory=list)


class ConstraintChange(BaseModel):
    table: str
    kind: Literal["PRIMARY_KEY", "FOREIGN_KEY", "UNIQUE_CONSTRAINT"]
    change_type: Literal["ADDED", "MODIFIED", "DELETED"]
    details: list[str] = Field(default_factory=list)


class SchemaDiff(BaseModel):
    old_database: str
    new_database: str
    old_hash: str
    new_hash: str
    changed: bool
    tables_added: list[str] = Field(default_factory=list)
    tables_deleted: list[str] = Field(default_factory=list)
    tables_modified: list[TableChange] = Field(default_factory=list)
    columns_added: list[ColumnChange] = Field(default_factory=list)
    columns_deleted: list[ColumnChange] = Field(default_factory=list)
    columns_modified: list[ColumnChange] = Field(default_factory=list)
    constraints_changed: list[ConstraintChange] = Field(default_factory=list)


def compute_schema_hash(snapshot: SchemaSnapshot) -> str:
    """对快照做确定序列化后取 SHA-256。

    captured_at 是采集时间，不参与 Hash，因此两次采集结果若 Schema 完全一致，
    即使时间不同也得到相同 Hash。
    """
    payload = snapshot.model_dump(mode="json", exclude={"captured_at"})
    canonical = json.dumps(
        payload,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _column_change_details(old: ColumnSnapshot, new: ColumnSnapshot) -> list[str]:
    details: list[str] = []
    if old.column_type != new.column_type:
        details.append(f"column_type: {old.column_type!r} -> {new.column_type!r}")
    if old.data_type != new.data_type:
        details.append(f"data_type: {old.data_type!r} -> {new.data_type!r}")
    if old.is_nullable != new.is_nullable:
        details.append(f"is_nullable: {old.is_nullable} -> {new.is_nullable}")
    if old.column_default != new.column_default:
        details.append(f"column_default: {old.column_default!r} -> {new.column_default!r}")
    if old.is_primary_key != new.is_primary_key:
        details.append(f"is_primary_key: {old.is_primary_key} -> {new.is_primary_key}")
    if old.is_unique != new.is_unique:
        details.append(f"is_unique: {old.is_unique} -> {new.is_unique}")
    if old.comment != new.comment:
        details.append(f"comment: {old.comment!r} -> {new.comment!r}")
    if old.extra != new.extra:
        details.append(f"extra: {old.extra!r} -> {new.extra!r}")
    return details


def _diff_unique_constraints(
    table_name: str, old: TableSnapshot, new: TableSnapshot
) -> list[ConstraintChange]:
    changes: list[ConstraintChange] = []
    old_uc = {u.name: tuple(u.columns) for u in old.unique_constraints}
    new_uc = {u.name: tuple(u.columns) for u in new.unique_constraints}
    for name in sorted(set(new_uc) - set(old_uc)):
        changes.append(ConstraintChange(
            table=table_name, kind="UNIQUE_CONSTRAINT", change_type="ADDED",
            details=[f"{name}: {list(new_uc[name])}"],
        ))
    for name in sorted(set(old_uc) - set(new_uc)):
        changes.append(ConstraintChange(
            table=table_name, kind="UNIQUE_CONSTRAINT", change_type="DELETED",
            details=[f"{name}: {list(old_uc[name])}"],
        ))
    for name in sorted(set(old_uc) & set(new_uc)):
        if old_uc[name] != new_uc[name]:
            changes.append(ConstraintChange(
                table=table_name, kind="UNIQUE_CONSTRAINT", change_type="MODIFIED",
                details=[f"{name}: {list(old_uc[name])} -> {list(new_uc[name])}"],
            ))
    return changes


def _diff_foreign_keys(
    old: list[ForeignKeySnapshot], new: list[ForeignKeySnapshot]
) -> list[ConstraintChange]:
    changes: list[ConstraintChange] = []
    old_fk = {f.constraint_name: f for f in old}
    new_fk = {f.constraint_name: f for f in new}

    def describe(fk: ForeignKeySnapshot) -> str:
        return (
            f"{fk.constraint_name}: "
            f"{fk.source_table}({','.join(fk.source_columns)}) -> "
            f"{fk.target_table}({','.join(fk.target_columns)})"
        )

    for name in sorted(set(new_fk) - set(old_fk)):
        changes.append(ConstraintChange(
            table=new_fk[name].source_table, kind="FOREIGN_KEY",
            change_type="ADDED", details=[describe(new_fk[name])],
        ))
    for name in sorted(set(old_fk) - set(new_fk)):
        changes.append(ConstraintChange(
            table=old_fk[name].source_table, kind="FOREIGN_KEY",
            change_type="DELETED", details=[describe(old_fk[name])],
        ))
    for name in sorted(set(old_fk) & set(new_fk)):
        o, n = old_fk[name], new_fk[name]
        if (o.source_table, o.source_columns, o.target_table, o.target_columns) != (
            n.source_table, n.source_columns, n.target_table, n.target_columns
        ):
            changes.append(ConstraintChange(
                table=n.source_table, kind="FOREIGN_KEY", change_type="MODIFIED",
                details=[f"{describe(o)} -> {describe(n)}"],
            ))
    return changes


def diff_schemas(old: SchemaSnapshot, new: SchemaSnapshot) -> SchemaDiff:
    """比较两个快照，输出表、字段与约束的变更事件。

    约定：新增表整体记为 TABLE_ADDED，不再逐字段重复记为 COLUMN_ADDED；
    字段重命名不猜测，按「删除 + 新增」处理，由后续流程生成待确认候选。
    """
    old_tables = {t.name: t for t in old.tables}
    new_tables = {t.name: t for t in new.tables}

    tables_added = sorted(set(new_tables) - set(old_tables))
    tables_deleted = sorted(set(old_tables) - set(new_tables))
    tables_modified: list[TableChange] = []
    columns_added: list[ColumnChange] = []
    columns_deleted: list[ColumnChange] = []
    columns_modified: list[ColumnChange] = []
    constraints_changed: list[ConstraintChange] = []

    for name in sorted(set(old_tables) & set(new_tables)):
        old_table = old_tables[name]
        new_table = new_tables[name]
        table_details: list[str] = []
        if old_table.comment != new_table.comment:
            table_details.append(
                f"comment: {old_table.comment!r} -> {new_table.comment!r}"
            )

        old_pk = tuple(sorted(c.name for c in old_table.columns if c.is_primary_key))
        new_pk = tuple(sorted(c.name for c in new_table.columns if c.is_primary_key))
        if old_pk != new_pk:
            if not old_pk:
                pk_change_type = "ADDED"
            elif not new_pk:
                pk_change_type = "DELETED"
            else:
                pk_change_type = "MODIFIED"
            constraints_changed.append(ConstraintChange(
                table=name, kind="PRIMARY_KEY", change_type=pk_change_type,
                details=[f"primary_key: {list(old_pk)} -> {list(new_pk)}"],
            ))

        constraints_changed.extend(_diff_unique_constraints(name, old_table, new_table))

        old_cols = {c.name: c for c in old_table.columns}
        new_cols = {c.name: c for c in new_table.columns}
        for column_name in sorted(set(new_cols) - set(old_cols)):
            columns_added.append(ColumnChange(
                table=name, column=column_name, change_type="COLUMN_ADDED",
                details=[f"column_type: {new_cols[column_name].column_type!r}"],
            ))
        for column_name in sorted(set(old_cols) - set(new_cols)):
            columns_deleted.append(ColumnChange(
                table=name, column=column_name, change_type="COLUMN_DELETED",
                details=[f"column_type: {old_cols[column_name].column_type!r}"],
            ))
        for column_name in sorted(set(old_cols) & set(new_cols)):
            details = _column_change_details(old_cols[column_name], new_cols[column_name])
            if details:
                columns_modified.append(ColumnChange(
                    table=name, column=column_name, change_type="COLUMN_MODIFIED",
                    details=details,
                ))

        if table_details:
            tables_modified.append(TableChange(
                table=name, change_type="TABLE_MODIFIED", details=table_details,
            ))

    constraints_changed.extend(_diff_foreign_keys(old.foreign_keys, new.foreign_keys))

    old_hash = compute_schema_hash(old)
    new_hash = compute_schema_hash(new)
    return SchemaDiff(
        old_database=old.database,
        new_database=new.database,
        old_hash=old_hash,
        new_hash=new_hash,
        changed=old_hash != new_hash,
        tables_added=tables_added,
        tables_deleted=tables_deleted,
        tables_modified=tables_modified,
        columns_added=columns_added,
        columns_deleted=columns_deleted,
        columns_modified=columns_modified,
        constraints_changed=constraints_changed,
    )
