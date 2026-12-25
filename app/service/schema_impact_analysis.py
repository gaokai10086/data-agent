"""Schema 变更后的知识依赖影响分析（纯函数，便于离线测试）。"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from app.core.datasource.schema_snapshot import SchemaDiff


class ImpactedMetric(BaseModel):
    metric_key: str
    invalidated: bool
    reasons: list[str] = Field(default_factory=list)


class ImpactedGoldenSql(BaseModel):
    golden_id: str
    invalidated: bool
    reasons: list[str] = Field(default_factory=list)


class ImpactedRelation(BaseModel):
    relation_key: str
    invalidated: bool
    reasons: list[str] = Field(default_factory=list)


class ImpactAnalysis(BaseModel):
    affected_tables: list[str] = Field(default_factory=list)
    affected_columns: list[str] = Field(default_factory=list)
    affected_relations: list[ImpactedRelation] = Field(default_factory=list)
    affected_metrics: list[ImpactedMetric] = Field(default_factory=list)
    affected_golden_sql: list[ImpactedGoldenSql] = Field(default_factory=list)

    @property
    def invalidated_metric_keys(self) -> list[str]:
        return [m.metric_key for m in self.affected_metrics if m.invalidated]

    @property
    def invalidated_golden_ids(self) -> list[str]:
        return [g.golden_id for g in self.affected_golden_sql if g.invalidated]


def _qualified(table: str | None, column: str | None) -> str | None:
    if not column:
        return None
    column = column.split(".")[-1]
    return f"{table}.{column}" if table else column


def _implementation_dependencies(implementation: dict[str, Any]) -> tuple[set[str], str | None]:
    """提取一个计算口径的直接依赖字段，并返回其事实表。"""
    fact_table = implementation.get("fact_table")
    deps: set[str] = set()

    def add(value: str | None) -> None:
        if not value:
            return
        text = str(value)
        if "." in text:
            deps.add(text)
            return
        qualified = _qualified(fact_table, text)
        if qualified:
            deps.add(qualified)

    add(implementation.get("measure_column"))
    add(implementation.get("time_column"))
    for collection_name in ("filters", "dimensions", "supported_dimensions", "required_columns"):
        for item in implementation.get(collection_name) or []:
            if isinstance(item, dict):
                add(item.get("column"))
            elif isinstance(item, str):
                add(item)
    for relation in implementation.get("required_relations") or []:
        if isinstance(relation, dict):
            for table, column in (
                (relation.get("source_table"), relation.get("source_column")),
                (relation.get("target_table"), relation.get("target_column")),
            ):
                if table and column:
                    deps.add(f"{table}.{column}")
    return deps, fact_table


def _metric_dependencies(metric: dict[str, Any]) -> set[str]:
    """提取指标直接依赖的 表.字段 集合（兼容旧单口径与多口径）。"""
    fact_table = metric.get("fact_table")
    deps: set[str] = set()

    def add(value: str | None) -> None:
        qualified = _qualified(fact_table, value)
        if qualified:
            deps.add(qualified)

    add(metric.get("measure_column"))
    add(metric.get("time_column"))
    for item in metric.get("filters") or []:
        if isinstance(item, dict):
            add(item.get("column"))
    for item in metric.get("dimensions") or []:
        if isinstance(item, dict):
            add(item.get("column"))
    for item in metric.get("relevant_columns") or []:
        # relevant_columns 已经形如 fact_table.measure_column，也可能只有字段名。
        if isinstance(item, str):
            if "." in item:
                deps.add(item)
            else:
                add(item)
    for implementation in metric.get("implementations") or []:
        if isinstance(implementation, dict):
            implementation_deps, _ = _implementation_dependencies(implementation)
            deps |= implementation_deps
    return deps


def _decomposition_metric_keys(metric: dict[str, Any]) -> set[str]:
    """提取指标拆解公式引用的其他指标 key。"""
    keys: set[str] = set()
    decomposition = metric.get("decomposition")
    if not isinstance(decomposition, dict):
        return keys
    factors = decomposition.get("factors") or decomposition.get("numerator") or {}
    if isinstance(factors, dict):
        for name, node in factors.items():
            if isinstance(node, dict):
                source = node.get("source") or {}
                if isinstance(source, dict) and source.get("metric_key"):
                    keys.add(source["metric_key"])
    return keys


def analyze_impact(
    diff: SchemaDiff,
    relations: list[dict[str, Any]] | None = None,
    metrics: list[dict[str, Any]] | None = None,
    golden_sql: list[dict[str, Any]] | None = None,
) -> ImpactAnalysis:
    """根据 Schema Diff 识别直接与间接受影响的知识。"""
    relations = relations or []
    metrics = metrics or []
    golden_sql = golden_sql or []

    dropped_tables = set(diff.tables_deleted)
    modified_tables = {c.table for c in diff.tables_modified}
    dropped_columns = {
        f"{c.table}.{c.column}" for c in diff.columns_deleted
    }
    modified_columns = {
        f"{c.table}.{c.column}" for c in diff.columns_modified
    }
    added_columns = {
        f"{c.table}.{c.column}" for c in diff.columns_added
    }

    affected_tables = sorted(
        set(diff.tables_added) | dropped_tables | modified_tables
    )
    affected_columns = sorted(
        dropped_columns | modified_columns | added_columns
    )

    # JOIN 关系影响：源/目标表或字段被删除，或外键发生变化。
    affected_relations: list[ImpactedRelation] = []
    fk_changes = [c for c in diff.constraints_changed if c.kind == "FOREIGN_KEY"]
    for relation in relations:
        key = relation.get("relation_key") or relation.get("id") or ""
        source_table = relation.get("source_table")
        source_column = relation.get("source_column")
        target_table = relation.get("target_table")
        target_column = relation.get("target_column")
        reasons: list[str] = []
        for table, column in ((source_table, source_column), (target_table, target_column)):
            if table in dropped_tables:
                reasons.append(f"关联表 [{table}] 已删除")
            if f"{table}.{column}" in dropped_columns:
                reasons.append(f"关联字段 [{table}.{column}] 已删除")
        if fk_changes:
            reasons.append("外键关系发生变化")
        if reasons:
            affected_relations.append(
                ImpactedRelation(relation_key=key, invalidated=True, reasons=reasons)
            )

    # 指标影响：直接依赖失效则失效；拆解指标间接受影响。
    affected_metrics: list[ImpactedMetric] = []
    invalidated_keys: set[str] = set()
    for metric in metrics:
        key = metric.get("metric_key") or metric.get("name") or ""
        deps = _metric_dependencies(metric)
        reasons: list[str] = []
        metric_tables = {
            table
            for table in [
                metric.get("fact_table"),
                *[
                    item.get("fact_table")
                    for item in metric.get("implementations") or []
                    if isinstance(item, dict)
                ],
            ]
            if table
        }
        dropped_table = sorted(metric_tables & dropped_tables)
        if dropped_table:
            reasons.append(f"事实表已删除：{', '.join(dropped_table)}")
        dropped = deps & dropped_columns
        if dropped:
            reasons.append(f"依赖字段已删除：{', '.join(sorted(dropped))}")
        modified = deps & modified_columns
        if modified:
            reasons.append(f"依赖字段已修改：{', '.join(sorted(modified))}")
        if reasons:
            invalidated = bool(dropped) or bool(dropped_table)
            if invalidated:
                invalidated_keys.add(key)
            affected_metrics.append(
                ImpactedMetric(metric_key=key, invalidated=invalidated, reasons=reasons)
            )

    # 拆解间接受影响：拆解源指标失效则当前指标也受影响（不循环展开）。
    for metric in metrics:
        key = metric.get("metric_key") or metric.get("name") or ""
        if key in {m.metric_key for m in affected_metrics}:
            continue
        indirect = _decomposition_metric_keys(metric) & invalidated_keys
        if indirect:
            affected_metrics.append(
                ImpactedMetric(
                    metric_key=key,
                    invalidated=False,
                    reasons=[f"拆解引用的指标失效：{', '.join(sorted(indirect))}"],
                )
            )

    # 金标 SQL 影响：引用表或字段被删除则失效，被修改则需复审。
    affected_golden: list[ImpactedGoldenSql] = []
    dropped_bare_by_table: dict[str, set[str]] = {}
    for qualified in dropped_columns:
        table, _, column = qualified.partition(".")
        dropped_bare_by_table.setdefault(table, set()).add(column)
    modified_bare_by_table: dict[str, set[str]] = {}
    for qualified in modified_columns:
        table, _, column = qualified.partition(".")
        modified_bare_by_table.setdefault(table, set()).add(column)

    for golden in golden_sql:
        golden_id = golden.get("id") or golden.get("golden_id") or ""
        tables = set(golden.get("tables") or [])
        column_deps = set(golden.get("column_deps") or [])
        reasons: list[str] = []
        if tables & dropped_tables:
            reasons.append(f"引用表已删除：{', '.join(sorted(tables & dropped_tables))}")
        dropped = column_deps & dropped_columns
        for table in tables:
            bare_dropped = dropped_bare_by_table.get(table, set()) & column_deps
            if bare_dropped:
                dropped |= {f"{table}.{col}" for col in bare_dropped}
        if dropped:
            reasons.append(f"引用字段已删除：{', '.join(sorted(dropped))}")
        modified = column_deps & modified_columns
        for table in tables:
            bare_modified = modified_bare_by_table.get(table, set()) & column_deps
            if bare_modified:
                modified |= {f"{table}.{col}" for col in bare_modified}
        if modified:
            reasons.append(f"引用字段已修改：{', '.join(sorted(modified))}")
        if reasons:
            invalidated = bool((tables & dropped_tables) or dropped)
            affected_golden.append(
                ImpactedGoldenSql(golden_id=golden_id, invalidated=invalidated, reasons=reasons)
            )

    return ImpactAnalysis(
        affected_tables=affected_tables,
        affected_columns=affected_columns,
        affected_relations=affected_relations,
        affected_metrics=affected_metrics,
        affected_golden_sql=affected_golden,
    )
