"""确定性多源证据驱动的动态 Schema 压缩节点。

核心步骤：
1. 融合字段语义、Meta 字段名/业务别名、枚举值、指标依赖、表关系、金标辅助与展示/城市意图；
2. 构造动态必需字段集合（业务必需字段永不被预算裁剪）；
3. 对非必需字段按证据相关度排序；
4. 根据候选 Schema 规模动态决定是否压缩及保留预算；
5. 补齐必需 JOIN 路径及关联字段；
6. 压缩后执行完整性校验；必需字段丢失时优先从压缩前候选 Schema 恢复，仍无法恢复则显式抛错。
"""
from __future__ import annotations

import math
from typing import Any

from langgraph.runtime import Runtime

from app.agent.data_agent.context import DataAgentContext
from app.agent.data_agent.schema_evidence import (
    build_schema_evidence,
    collect_required_fields,
    column_unique_id,
)
from app.agent.data_agent.state import DataAgentState
from app.core.logging import logger

KEY_ROLES = {"primary_key", "foreign_key"}
SMALL_SCHEMA_COLUMN_THRESHOLD = 24
MEDIUM_SCHEMA_COLUMN_THRESHOLD = 45
MEDIUM_SCHEMA_KEEP_RATIO = 0.8
LARGE_SCHEMA_KEEP_RATIO = 0.6


class SchemaCompletenessError(RuntimeError):
    """压缩后必需字段/必需 JOIN 路径无法恢复时的显式异常。"""

    def __init__(self, message: str, compression_info: dict[str, Any] | None = None):
        super().__init__(message)
        self.schema_compression_info = compression_info or {}


def _schema_snapshot(table_infos: list[dict[str, Any]]) -> dict[str, Any]:
    tables: list[dict[str, Any]] = []
    total = 0
    for table in sorted(table_infos or [], key=lambda item: str(item.get("name") or "")):
        table_name = str(table.get("name") or "")
        columns = sorted(
            str(column.get("name") or "")
            for column in (table.get("columns") or [])
            if isinstance(column, dict) and column.get("name")
        )
        total += len(columns)
        tables.append({"table": table_name, "column_count": len(columns), "columns": columns})
    return {
        "table_count": len(tables),
        "column_count": total,
        "table_names": [item["table"] for item in tables],
        "tables": tables,
    }


def _compact_field_evidence(schema_evidence: dict[str, Any]) -> list[dict[str, Any]]:
    compact: list[dict[str, Any]] = []
    for entry in (schema_evidence.get("columns") or {}).values():
        if not isinstance(entry, dict):
            continue
        compact.append({
            "id": entry.get("id"),
            "table_name": entry.get("table_name"),
            "column_name": entry.get("column_name"),
            "role": entry.get("role"),
            "in_candidate_schema": bool(entry.get("in_candidate_schema")),
            "sources": list(entry.get("sources") or []),
            "required": bool(entry.get("required")),
            "required_reasons": list(entry.get("required_reasons") or []),
            "relevance_score": entry.get("relevance_score"),
            "score_breakdown": dict(entry.get("score_breakdown") or {}),
            "semantic_max_score": entry.get("semantic_max_score"),
            "semantic_hit_count": entry.get("semantic_hit_count"),
            "semantic_best_rank": entry.get("semantic_best_rank"),
            "search_terms": list(entry.get("search_terms") or []),
            "search_term": entry.get("search_term"),
            "evidence": list(entry.get("evidence") or []),
            "enum_values": list(entry.get("enum_values") or []),
        })
    return compact


def _column_lookup(table_infos: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    lookup: dict[str, dict[str, Any]] = {}
    for table in table_infos:
        table_name = str(table.get("name") or "")
        for column in table.get("columns") or []:
            if table_name and column.get("name"):
                lookup[column_unique_id(table_name, str(column.get("name")))] = column
    return lookup


def _build_table_lookup(table_infos: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {
        str(table.get("name") or ""): table
        for table in table_infos
        if table.get("name")
    }


def _join_path_tables(
    essential_tables: set[str],
    candidate_tables: set[str],
    table_relations: list[dict[str, Any]],
) -> tuple[set[str], list[dict[str, Any]]]:
    """基于候选表关系图，计算连接必需表的中间表与 JOIN 路径。"""
    if len(essential_tables) <= 1:
        return set(), []
    adjacency: dict[str, set[str]] = {}
    relation_by_pair: dict[tuple[str, str], dict[str, Any]] = {}
    for relation in table_relations or []:
        if not isinstance(relation, dict):
            continue
        source_table = str(relation.get("source_table") or "").strip()
        target_table = str(relation.get("target_table") or "").strip()
        if source_table not in candidate_tables or target_table not in candidate_tables:
            continue
        if source_table == target_table:
            continue
        adjacency.setdefault(source_table, set()).add(target_table)
        adjacency.setdefault(target_table, set()).add(source_table)
        relation_by_pair[(source_table, target_table)] = relation
        relation_by_pair[(target_table, source_table)] = relation

    path_tables: set[str] = set()
    path_relations: dict[tuple[str, str], dict[str, Any]] = {}
    ordered_essentials = sorted(essential_tables)
    for index, source in enumerate(ordered_essentials):
        for target in ordered_essentials[index + 1:]:
            if source == target or target not in adjacency:
                continue
            # 确定性 BFS，按表名排序邻居。
            queue: list[list[str]] = [[source]]
            visited = {source}
            found_path: list[str] | None = None
            while queue:
                path = queue.pop(0)
                node = path[-1]
                if node == target:
                    found_path = path
                    break
                for neighbor in sorted(adjacency.get(node, set())):
                    if neighbor in visited:
                        continue
                    visited.add(neighbor)
                    queue.append(path + [neighbor])
            if not found_path:
                continue
            for table_name in found_path:
                path_tables.add(table_name)
            for left, right in zip(found_path, found_path[1:]):
                relation = relation_by_pair.get((left, right))
                if relation is not None:
                    key = tuple(sorted((left, right)))
                    path_relations[key] = relation
    return path_tables, [path_relations[key] for key in sorted(path_relations)]


def _relation_records(table_relations: list[dict[str, Any]], candidate_tables: set[str]) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for relation in table_relations or []:
        if not isinstance(relation, dict):
            continue
        source_table = str(relation.get("source_table") or "").strip()
        target_table = str(relation.get("target_table") or "").strip()
        source_column = str(relation.get("source_column") or "").strip()
        target_column = str(relation.get("target_column") or "").strip()
        if (
            source_table in candidate_tables
            and target_table in candidate_tables
            and source_table
            and target_table
            and source_column
            and target_column
        ):
            records.append({
                "source_table": source_table,
                "source_column": source_column,
                "target_table": target_table,
                "target_column": target_column,
                "operator": relation.get("operator") or "=",
                "cardinality": relation.get("cardinality") or "UNKNOWN",
            })
    records.sort(key=lambda item: (item["source_table"], item["target_table"], item["source_column"], item["target_column"]))
    return records


def _join_path_completion_status(
    compressed: list[dict[str, Any]],
    join_relations: list[dict[str, Any]],
) -> dict[str, Any]:
    compressed_columns = {
        table_name: {str(column.get("name") or "") for column in table.get("columns") or []}
        for table_name, table in _build_table_lookup(compressed).items()
    }
    missing: list[dict[str, str]] = []
    complete_paths: list[dict[str, Any]] = []
    for relation in join_relations:
        source_table = relation["source_table"]
        target_table = relation["target_table"]
        if source_table not in compressed_columns or target_table not in compressed_columns:
            continue
        source_ok = relation["source_column"] in compressed_columns[source_table]
        target_ok = relation["target_column"] in compressed_columns[target_table]
        if not source_ok:
            missing.append({"table": source_table, "column": relation["source_column"], "relation": f"{source_table}-{target_table}"})
        if not target_ok:
            missing.append({"table": target_table, "column": relation["target_column"], "relation": f"{source_table}-{target_table}"})
        if source_ok and target_ok:
            complete_paths.append(dict(relation))
    return {
        "required_join_paths": complete_paths,
        "missing_join_columns": missing,
        "complete": len(missing) == 0,
    }


async def filter_table_info(
    state: DataAgentState,
    runtime: Runtime[DataAgentContext],
) -> dict:
    writer = getattr(runtime, "stream_writer", None)
    if writer:
        writer({"stage": "压缩候选表结构"})

    query = state.get("query", "") or ""
    keywords = state.get("keywords", []) or []
    pre_table_infos = state.get("table_infos", []) or []
    retrieved_values = state.get("retrieved_values", []) or []
    metric_infos = state.get("metric_infos", []) or []
    table_relations = state.get("table_relations", []) or []
    retrieved_columns = state.get("retrieved_columns", []) or []
    retrieved_examples = state.get("retrieved_examples", []) or []

    before_snapshot = _schema_snapshot(pre_table_infos)
    before_columns = before_snapshot["column_count"]
    candidate_tables = {str(table.get("name") or "") for table in pre_table_infos if table.get("name")}

    # 1. 多源证据融合（包含 resolve_table_relations 产出的关系证据与展示/城市意图）。
    schema_evidence = build_schema_evidence(
        query=query,
        keywords=keywords,
        retrieved_columns=retrieved_columns,
        retrieved_values=retrieved_values,
        metric_infos=metric_infos,
        table_infos=pre_table_infos,
        table_relations=table_relations,
        retrieved_examples=retrieved_examples,
    )

    required_by_table_raw, missing_metadata_required = collect_required_fields(schema_evidence)
    required_refs: dict[str, dict[str, Any]] = {}
    for records in required_by_table_raw.values():
        for record in records:
            required_refs[record["id"]] = {
                "id": record["id"],
                "table_name": record["table_name"],
                "column_name": record["column_name"],
                "sources": list(record["sources"]),
                "required_reasons": list(record["required_reasons"]),
                "relevance_score": record["relevance_score"],
            }

    essential_tables = {record["table_name"] for record in required_refs.values()}
    pre_lookup = _column_lookup(pre_table_infos)
    join_relations = _relation_records(table_relations, candidate_tables)

    # 2. 必需 JOIN 路径补齐：只在业务必需表之间构建路径，补齐中间表与关联字段。
    path_tables, path_relations = _join_path_tables(essential_tables, candidate_tables, join_relations)
    required_join_relations = list(path_relations)
    key_required_tables = set(essential_tables) | set(path_tables)
    for relation in path_relations:
        for table_name, column_name in (
            (relation["source_table"], relation["source_column"]),
            (relation["target_table"], relation["target_column"]),
        ):
            ref = column_unique_id(table_name, column_name)
            evidence_entry = schema_evidence["columns"].get(ref) or {}
            if ref not in required_refs:
                required_refs[ref] = {
                    "id": ref,
                    "table_name": table_name,
                    "column_name": column_name,
                    "sources": list(evidence_entry.get("sources") or ["table_relation"]),
                    "required_reasons": [f"join_path:{relation['source_table']}-{relation['target_table']}"],
                    "relevance_score": evidence_entry.get("relevance_score", 0.0),
                }

    for table in pre_table_infos:
        table_name = str(table.get("name") or "")
        if table_name not in key_required_tables:
            continue
        for column in table.get("columns") or []:
            column_name = str(column.get("name") or "")
            role = str(column.get("role") or "")
            if column_name and role in KEY_ROLES:
                ref = column_unique_id(table_name, column_name)
                if ref in pre_lookup and ref not in required_refs:
                    required_refs[ref] = {
                        "id": ref,
                        "table_name": table_name,
                        "column_name": column_name,
                        "sources": ["key_role"],
                        "required_reasons": [f"key_role:{role}"],
                        "relevance_score": (schema_evidence["columns"].get(ref) or {}).get("relevance_score", 0.0),
                    }
        # 必需字段也作为必需表（即使只有关系字段）参与路径计算。

    # 3. 动态压缩预算：小 Schema 不破坏性压缩；中等/大 Schema 按规模动态裁剪非必需字段。
    total_required = len(required_refs)
    if before_columns == 0:
        compressed: list[dict[str, Any]] = []
        mode = "empty_candidate_schema"
        allowed_total = 0
        selected_optional: set[str] = set()
    elif before_columns <= SMALL_SCHEMA_COLUMN_THRESHOLD:
        compressed = [dict(table, columns=list(table.get("columns") or [])) for table in pre_table_infos]
        mode = "unchanged_small_schema"
        allowed_total = before_columns
        selected_optional = set()
    elif not required_refs:
        # 没有任何强证据时保持候选 Schema，避免无故裁空；同时仍记录可观测信息。
        compressed = [dict(table, columns=list(table.get("columns") or [])) for table in pre_table_infos]
        mode = "unchanged_no_required_evidence"
        allowed_total = before_columns
        selected_optional = set()
    else:
        if before_columns <= MEDIUM_SCHEMA_COLUMN_THRESHOLD:
            ratio = MEDIUM_SCHEMA_KEEP_RATIO
        else:
            ratio = LARGE_SCHEMA_KEEP_RATIO
        allowed_total = max(total_required, min(before_columns, int(math.ceil(before_columns * ratio))))
        if total_required >= before_columns:
            allowed_total = total_required
        # 4. 非必需字段按多源证据相关度排序。
        optional_candidates: list[tuple[float, int, str, str, dict[str, Any]]] = []
        for table in pre_table_infos:
            table_name = str(table.get("name") or "")
            for column in table.get("columns") or []:
                column_name = str(column.get("name") or "")
                if not table_name or not column_name:
                    continue
                ref = column_unique_id(table_name, column_name)
                if ref in required_refs:
                    continue
                evidence_entry = schema_evidence["columns"].get(ref) or {}
                relevance = float(evidence_entry.get("relevance_score") or 0.0)
                if relevance <= 0.0:
                    continue
                optional_candidates.append((
                    -relevance,
                    -int(evidence_entry.get("semantic_hit_count") or 0),
                    table_name,
                    column_name,
                    column,
                ))
        optional_candidates.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
        optional_budget = max(0, allowed_total - total_required)
        selected_optional = {
            column_unique_id(item[2], item[3])
            for item in optional_candidates[:optional_budget]
        }
        keep_refs = set(required_refs.keys()) | selected_optional
        compressed = []
        for table in pre_table_infos:
            table_name = str(table.get("name") or "")
            columns = [
                dict(column)
                for column in table.get("columns") or []
                if column_unique_id(table_name, str(column.get("name") or "")) in keep_refs
            ]
            if columns:
                new_table = dict(table)
                new_table["columns"] = columns
                compressed.append(new_table)
        mode = "dynamic_trim"

    # 5. 压缩后完整性检查：必需字段与必需 JOIN 路径。
    recovered_fields: list[dict[str, Any]] = []
    pre_table_lookup = _build_table_lookup(pre_table_infos)

    def _refs_in_compressed() -> dict[str, set[str]]:
        return {
            table_name: {str(column.get("name") or "") for column in table.get("columns") or []}
            for table_name, table in _build_table_lookup(compressed).items()
        }

    compressed_refs = _refs_in_compressed()
    to_recover: list[dict[str, Any]] = []
    for ref, record in sorted(required_refs.items()):
        if record["column_name"] not in compressed_refs.get(record["table_name"], set()):
            to_recover.append(record)

    for record in to_recover:
        table_name = record["table_name"]
        column_name = record["column_name"]
        pre_column = pre_lookup.get(record["id"])
        if pre_column is not None and table_name in pre_table_lookup:
            # 从压缩前候选 Schema 恢复，优先补齐字段。
            target_table = next((t for t in compressed if str(t.get("name")) == table_name), None)
            if target_table is None:
                original_table = dict(pre_table_lookup[table_name])
                original_table["columns"] = [dict(pre_column)]
                compressed.append(original_table)
            else:
                target_table.setdefault("columns", []).append(dict(pre_column))
            recovered_fields.append({
                "id": record["id"],
                "table_name": table_name,
                "column_name": column_name,
                "required_reasons": record["required_reasons"],
                "recovery_source": "pre_compression_candidate_schema",
            })
        # 压缩前候选 Schema 也不存在时，保留在 missing_required_fields 中并显式报错。

    compressed_refs = _refs_in_compressed()

    # 补齐压缩后仍保留表之间的必需 JOIN 路径端点字段（若缺失尝试从压缩前恢复）。
    join_missing_recovery: list[dict[str, Any]] = []
    for relation in required_join_relations:
        source_table = relation["source_table"]
        target_table = relation["target_table"]
        if source_table not in compressed_refs or target_table not in compressed_refs:
            continue
        for table_name, column_name in (
            (source_table, relation["source_column"]),
            (target_table, relation["target_column"]),
        ):
            if column_name in compressed_refs.get(table_name, set()):
                continue
            ref = column_unique_id(table_name, column_name)
            pre_column = pre_lookup.get(ref)
            if pre_column is not None:
                target_table_obj = next((t for t in compressed if str(t.get("name")) == table_name), None)
                if target_table_obj is not None:
                    target_table_obj.setdefault("columns", []).append(dict(pre_column))
                compressed_refs[table_name].add(column_name)
                recovered_fields.append({
                    "id": ref,
                    "table_name": table_name,
                    "column_name": column_name,
                    "required_reasons": [f"join_path:{source_table}-{target_table}"],
                    "recovery_source": "pre_compression_candidate_schema",
                })
            else:
                join_missing_recovery.append({
                    "id": ref,
                    "table_name": table_name,
                    "column_name": column_name,
                    "required_reasons": [f"join_path:{source_table}-{target_table}"],
                    "in_candidate_schema": False,
                })

    # 最终检查必需字段（含元数据缺失项）与 JOIN 路径。
    compressed_refs = _refs_in_compressed()
    missing_required: list[dict[str, Any]] = []
    for record in missing_metadata_required:
        missing_required.append({
            "id": record["id"],
            "table_name": record["table_name"],
            "column_name": record["column_name"],
            "required_reasons": record["required_reasons"],
            "sources": record["sources"],
            "reason": "missing_from_pre_compression_candidate_schema",
        })
    for record in required_refs.values():
        if record["column_name"] not in compressed_refs.get(record["table_name"], set()):
            missing_required.append({
                "id": record["id"],
                "table_name": record["table_name"],
                "column_name": record["column_name"],
                "required_reasons": record["required_reasons"],
                "sources": record["sources"],
                "reason": "required_field_missing_after_compression",
            })
    missing_required.extend(join_missing_recovery)
    missing_required_ids = {item["id"] for item in missing_required}

    after_snapshot = _schema_snapshot(compressed)
    join_status = _join_path_completion_status(compressed, required_join_relations)

    required_field_records: list[dict[str, Any]] = []
    retained_count = 0
    for ref, record in sorted(required_refs.items()):
        retained = record["column_name"] in compressed_refs.get(record["table_name"], set())
        if retained:
            retained_count += 1
        required_field_records.append({
            **record,
            "retained": retained,
            "recovery": "restored_from_pre_compression"
            if any(item["id"] == ref for item in recovered_fields)
            else "none",
        })

    # 保留/删除原因可观测记录（基于最终压缩结果）。
    kept_decisions: list[dict[str, Any]] = []
    deleted_decisions: list[dict[str, Any]] = []
    compressed_lookup = _column_lookup(compressed)
    for ref, column in pre_lookup.items():
        table_name, column_name = ref.split(".", 1)
        evidence_entry = schema_evidence["columns"].get(ref) or {}
        if ref in compressed_lookup:
            if ref in required_refs:
                reason = "required_protected"
            elif mode in {"unchanged_small_schema", "unchanged_no_required_evidence"}:
                reason = mode
            elif ref in selected_optional:
                reason = "optional_selected_by_relevance"
            elif any(item["id"] == ref for item in recovered_fields):
                reason = "recovered_required_field"
            else:
                reason = "optional_join_path_completion" if ref in compressed_lookup else "kept"
            kept_decisions.append({
                "id": ref,
                "reason": reason,
                "required": ref in required_refs,
                "relevance_score": evidence_entry.get("relevance_score", 0.0),
                "sources": list(evidence_entry.get("sources") or []),
            })
        else:
            deleted_decisions.append({
                "id": ref,
                "reason": "optional_budget_trimmed_or_low_relevance",
                "required": False,
                "relevance_score": evidence_entry.get("relevance_score", 0.0),
                "sources": list(evidence_entry.get("sources") or []),
            })

    compression_ratio = round(after_snapshot["column_count"] / before_columns, 4) if before_columns else None
    compression_ratio_reduction = (
        round(1.0 - after_snapshot["column_count"] / before_columns, 4) if before_columns else None
    )
    recovery_used = bool(recovered_fields)
    schema_completeness_status = "PASSED" if not missing_required and join_status["complete"] else "FAILED"
    recovery_status = (
        "not_needed"
        if not recovery_used and not missing_required
        else ("restored_from_pre_compression" if not missing_required else "failed")
    )

    compression_info: dict[str, Any] = {
        "query": query,
        "mode": mode,
        "schema_size": {
            "before_table_count": before_snapshot["table_count"],
            "before_column_count": before_snapshot["column_count"],
            "after_table_count": after_snapshot["table_count"],
            "after_column_count": after_snapshot["column_count"],
            "budget_column_count": allowed_total,
        },
        "before_schema": before_snapshot,
        "after_schema": after_snapshot,
        "compression_ratio": compression_ratio,
        "compression_ratio_reduction": compression_ratio_reduction,
        "required_fields": required_field_records,
        "required_field_count": len(required_field_records),
        "required_fields_retained_count": retained_count,
        "required_field_retention_rate": (
            round(retained_count / len(required_field_records), 4) if required_field_records else 1.0
        ),
        "required_join_paths": join_status["required_join_paths"],
        "join_path_completion": join_status,
        "missing_required_fields": missing_required,
        "missing_required_field_ids": sorted(missing_required_ids),
        "recovery": {
            "required": recovery_used or bool(missing_required),
            "status": recovery_status,
            "restored_fields": recovered_fields,
            "degraded": bool(missing_required),
            "error": (
                "必需字段无法从压缩前候选 Schema 恢复：" + ", ".join(sorted(missing_required_ids))
                if missing_required else None
            ),
        },
        "schema_evidence_summary": schema_evidence.get("summary") or {},
        "metadata_warnings": list(schema_evidence.get("metadata_warnings") or []),
        "field_evidence": _compact_field_evidence(schema_evidence),
        "retention_decisions": {
            "kept": kept_decisions,
            "deleted": deleted_decisions,
        },
    }

    if missing_required or not join_status["complete"]:
        message = "Schema 压缩完整性校验失败，必需字段或 JOIN 路径无法恢复："
        if missing_required_ids:
            message += "；缺失字段=" + ", ".join(sorted(missing_required_ids))
        if not join_status["complete"]:
            message += "；缺失JOIN字段=" + str(join_status["missing_join_columns"])
        logger.error(f"❌ [FilterTable] {message}")
        raise SchemaCompletenessError(message, compression_info)

    logger.info(
        f"📋 [FilterTable] 压缩完成 mode={mode} "
        f"before={before_snapshot['column_count']} cols after={after_snapshot['column_count']} cols "
        f"ratio={compression_ratio} required_retained={retained_count}/{len(required_field_records)}"
    )
    return {
        "table_infos": compressed,
        "schema_evidence": schema_evidence,
        "schema_compression_info": compression_info,
        "schema_compression_ratio": compression_ratio,
        "schema_completeness_status": schema_completeness_status,
        "schema_recovery_status": recovery_status,
        "schema_missing_required_fields": missing_required,
    }
