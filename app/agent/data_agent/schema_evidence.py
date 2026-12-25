"""多源 Schema 检索证据融合与相关度计算。

本模块是纯函数实现，不发起 Embedding、LLM 或数据库调用，保证：
1. 输入相同则输出完全确定；
2. 字段唯一标识固定为 ``table_name.column_name``；
3. 保留每个字段的来源、召回词、分数、排名、命中次数与必需原因；
4. 金标 SQL 只提供弱辅助相关度，不把 SQL 中出现的每一列升级为必需字段。
"""
from __future__ import annotations

import re
from typing import Any

from app.core.meta.display_intent import matches_display_pattern, required_display_patterns
from app.core.meta.geographic_intent import requires_city_fields


def column_unique_id(table_name: str, column_name: str) -> str:
    """字段唯一标识：表名 + 字段名。"""
    return f"{str(table_name or '').strip()}.{str(column_name or '').strip()}"


def stable_unique(items: list[Any]) -> list[Any]:
    """按首次出现顺序去重，避免 set 导致的顺序漂移。"""
    seen: set[Any] = set()
    result: list[Any] = []
    for item in items:
        if item in seen:
            continue
        seen.add(item)
        result.append(item)
    return result


def parse_column_reference(reference: Any, fact_table: str = "") -> tuple[str, str]:
    """解析 ``table.column`` 或相对主事实表的字段引用。"""
    text = str(reference or "").strip()
    if "." in text:
        table_name, column_name = text.split(".", 1)
        return table_name.strip(), column_name.strip()
    return str(fact_table or "").strip(), text


def _normalize_text(value: Any) -> str:
    return str(value or "").strip().casefold()


def _is_cjk_only(text: str) -> bool:
    return bool(text) and all("\u4e00" <= char <= "\u9fff" for char in text)


def _alias_in_query(alias: str, query: str) -> tuple[bool, str]:
    """显式业务别名匹配。

    先做连续子串匹配；对中文别名额外允许中间插入不超过 2 个修饰词，例如
    “一级类目” 可匹配 “一级商品类目”，但仍要求字符顺序一致，避免宽泛误命中。
    """
    normalized_alias = _normalize_text(alias)
    normalized_query = _normalize_text(query)
    if not normalized_alias or not normalized_query or len(normalized_alias) < 2:
        return False, ""
    if normalized_alias in normalized_query:
        return True, "exact"
    if len(normalized_alias) >= 3 and _is_cjk_only(normalized_alias):
        search_from = 0
        matched_chars: list[int] = []
        for char in normalized_alias:
            found = normalized_query.find(char, search_from)
            if found < 0:
                return False, ""
            matched_chars.append(found)
            search_from = found + 1
        if all(
            current - previous - 1 <= 2
            for previous, current in zip(matched_chars, matched_chars[1:])
        ):
            return True, "ordered_fuzzy"
    return False, ""


def alias_in_query(alias: str, query: str) -> tuple[bool, str]:
    """公开的显式业务别名匹配接口，供候选 Schema 补齐阶段复用。"""
    return _alias_in_query(alias, query)


def _column_name_in_query(column_name: str, query: str) -> bool:
    name = _normalize_text(column_name)
    if len(name) < 3:
        return False
    return bool(
        re.search(
            rf"(?<![a-z0-9_]){re.escape(name)}(?![a-z0-9_])",
            _normalize_text(query),
        )
    )


def _sql_mentions_column(sql: str, column_name: str) -> bool:
    if not sql or not column_name:
        return False
    return bool(
        re.search(
            rf"(?<![A-Za-z0-9_]){re.escape(column_name)}(?![A-Za-z0-9_])",
            sql,
            flags=re.IGNORECASE,
        )
    )


def _new_entry(
    table_name: str,
    column_name: str,
    metadata: dict[str, Any] | None,
    in_candidate_schema: bool,
) -> dict[str, Any]:
    meta = metadata or {}
    return {
        "id": column_unique_id(table_name, column_name),
        "table_name": table_name,
        "column_name": column_name,
        "column_id": str(meta.get("column_id") or meta.get("id") or ""),
        "role": str(meta.get("role") or "dimension"),
        "description": str(meta.get("description") or ""),
        "alias": list(meta.get("alias") or []),
        "in_candidate_schema": in_candidate_schema,
        "sources": [],
        "required": False,
        "required_reasons": [],
        "source_evidence": {},
        "evidence": [],
        "search_terms": [],
        "search_term": "",
        "semantic_score": 0.0,
        "semantic_max_score": 0.0,
        "semantic_recall_score": 0.0,
        "semantic_hit_count": 0,
        "semantic_best_rank": None,
        "enum_values": [],
        "relevance_score": 0.0,
        "score_breakdown": {},
    }


def _add_source(
    entry: dict[str, Any],
    source: str,
    weight: float,
    detail: Any = None,
    *,
    required: bool = False,
    reason: str | None = None,
) -> None:
    if source not in entry["sources"]:
        entry["sources"].append(source)
    if required:
        entry["required"] = True
        if reason and reason not in entry["required_reasons"]:
            entry["required_reasons"].append(reason)
    breakdown = entry["score_breakdown"]
    breakdown[source] = round(max(float(breakdown.get(source, 0.0)), float(weight)), 4)
    if detail is not None:
        entry["source_evidence"].setdefault(source, []).append(detail)


def _finalize_entry(entry: dict[str, Any]) -> None:
    entry["sources"] = stable_unique(entry["sources"])
    entry["required_reasons"] = stable_unique(entry["required_reasons"])
    entry["search_terms"] = stable_unique(entry["search_terms"])
    if not entry["search_term"] and entry["search_terms"]:
        entry["search_term"] = entry["search_terms"][0]
    total = sum(float(value) for value in entry["score_breakdown"].values())
    entry["relevance_score"] = round(min(1.0, total), 4)
    entry["semantic_score"] = round(float(entry["semantic_score"]), 4)
    entry["semantic_max_score"] = round(float(entry["semantic_max_score"]), 4)
    entry["semantic_recall_score"] = round(float(entry["semantic_recall_score"]), 4)


def build_schema_evidence(
    query: str,
    keywords: list[str] | None = None,
    retrieved_columns: list[dict[str, Any]] | None = None,
    retrieved_values: list[dict[str, Any]] | None = None,
    metric_infos: list[dict[str, Any]] | None = None,
    table_infos: list[dict[str, Any]] | None = None,
    table_relations: list[dict[str, Any]] | None = None,
    retrieved_examples: list[dict[str, Any]] | None = None,
    existing_evidence: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """融合六类证据并返回可序列化的证据字典。

    证据来源：
    - column_semantic：字段语义向量召回（保留召回词、排名、最高分、命中次数）
    - meta_alias / meta_name / meta_description：Meta 字段名、业务别名、描述
    - enum_value：枚举值精确/全文召回
    - metric_dependency / metric_dimension：已发布指标依赖字段与维度
    - table_relation：已确认 JOIN 关系字段
    - golden_sql：金标 SQL 弱辅助证据（永不单独标记为必需）
    - display_intent / city_intent：用户显式展示字段与城市过滤意图
    """
    query = str(query or "")
    keywords = [str(item).strip() for item in (keywords or []) if str(item).strip()]
    retrieved_columns = retrieved_columns or []
    retrieved_values = retrieved_values or []
    metric_infos = metric_infos or []
    table_infos = table_infos or []
    table_relations = table_relations or []
    retrieved_examples = retrieved_examples or []

    warnings: list[str] = []
    entries: dict[str, dict[str, Any]] = {}

    # 如果已有上游融合结果，先复制其元信息，保证再次融合时可叠加关系与意图证据。
    if isinstance(existing_evidence, dict):
        for key, value in (existing_evidence.get("columns") or {}).items():
            if isinstance(value, dict):
                entries[str(key)] = dict(value)

    candidate_keys: set[str] = set()
    candidate_table_names: set[str] = set()
    for table in table_infos:
        if not isinstance(table, dict):
            continue
        table_name = str(table.get("name") or "").strip()
        if not table_name:
            continue
        candidate_table_names.add(table_name)
        for column in table.get("columns") or []:
            if not isinstance(column, dict):
                continue
            column_name = str(column.get("name") or "").strip()
            if not column_name:
                continue
            key = column_unique_id(table_name, column_name)
            candidate_keys.add(key)
            existing = entries.get(key)
            metadata = {
                "column_id": existing.get("column_id") if existing else "",
                "id": existing.get("id") if existing else "",
                "role": column.get("role"),
                "description": column.get("description"),
                "alias": column.get("alias"),
            }
            if existing is None:
                entries[key] = _new_entry(table_name, column_name, metadata, True)
            else:
                existing["in_candidate_schema"] = True
                existing["role"] = str(column.get("role") or existing.get("role") or "dimension")
                existing["description"] = str(column.get("description") or existing.get("description") or "")
                existing["alias"] = list(column.get("alias") or existing.get("alias") or [])
                if not existing.get("column_id") and column.get("column_id"):
                    existing["column_id"] = str(column.get("column_id"))

    # 兼容对 filter_table_info 的直接调用：状态里可能只有 retrieved_columns，没有 table_infos 元信息。
    for column in retrieved_columns:
        if not isinstance(column, dict):
            continue
        table_name = str(column.get("table_name") or "").strip()
        column_name = str(column.get("column_name") or column.get("name") or "").strip()
        if not table_name or not column_name:
            continue
        key = column_unique_id(table_name, column_name)
        if key not in entries:
            entries[key] = _new_entry(
                table_name,
                column_name,
                {
                    "column_id": column.get("column_id") or column.get("id"),
                    "role": column.get("role"),
                    "description": column.get("description") or column.get("comment"),
                    "alias": column.get("alias"),
                },
                key in candidate_keys,
            )
        elif column.get("column_id"):
            entries[key]["column_id"] = str(column.get("column_id"))

    # ---------- 1. 字段语义召回证据聚合 ----------
    semantic_aggregate: dict[str, dict[str, Any]] = {}
    for column in retrieved_columns:
        if not isinstance(column, dict):
            continue
        table_name = str(column.get("table_name") or "").strip()
        column_name = str(column.get("column_name") or column.get("name") or "").strip()
        if not table_name or not column_name:
            warnings.append("retrieved_column_missing_table_or_name")
            continue
        key = column_unique_id(table_name, column_name)
        aggregate = semantic_aggregate.setdefault(
            key, {"hits": [], "search_terms": [], "max_score": 0.0, "hit_count": 0, "best_rank": None}
        )
        raw_hits = column.get("evidence")
        normalized_hits: list[dict[str, Any]] = []
        if isinstance(raw_hits, list) and raw_hits:
            for hit in raw_hits:
                if not isinstance(hit, dict):
                    continue
                score = hit.get("score", hit.get("recall_score", 0.0))
                normalized_hits.append({
                    "source": str(hit.get("source") or "column_semantic"),
                    "search_term": str(hit.get("search_term") or column.get("search_term") or ""),
                    "score": round(float(score or 0.0), 4),
                    "rank": hit.get("rank"),
                })
        else:
            score = column.get("score", column.get("max_score", 0.0))
            normalized_hits.append({
                "source": "column_semantic",
                "search_term": str(column.get("search_term") or ""),
                "score": round(float(score or 0.0), 4),
                "rank": column.get("rank"),
            })
        for hit in normalized_hits:
            aggregate["hits"].append(hit)
            if hit["search_term"]:
                aggregate["search_terms"].append(hit["search_term"])
            aggregate["max_score"] = max(aggregate["max_score"], float(hit.get("score") or 0.0))
            if hit.get("rank") is not None:
                rank_value = int(hit["rank"])
                aggregate["best_rank"] = (
                    rank_value if aggregate["best_rank"] is None else min(aggregate["best_rank"], rank_value)
                )
        for term in column.get("search_terms") or []:
            if term:
                aggregate["search_terms"].append(str(term))
        raw_max = column.get("max_score", column.get("score", 0.0))
        aggregate["max_score"] = max(aggregate["max_score"], float(raw_max or 0.0))
        raw_hit_count = column.get("hit_count")
        if raw_hit_count is not None:
            aggregate["hit_count"] += int(raw_hit_count)
        else:
            aggregate["hit_count"] += max(1, len(normalized_hits))
        if column.get("rank") is not None:
            rank_value = int(column["rank"])
            aggregate["best_rank"] = (
                rank_value if aggregate["best_rank"] is None else min(aggregate["best_rank"], rank_value)
            )

    for key, aggregate in semantic_aggregate.items():
        entry = entries.get(key)
        if entry is None:
            continue
        entry["evidence"].extend(aggregate["hits"])
        entry["search_terms"].extend(aggregate["search_terms"])
        entry["search_terms"] = stable_unique(entry["search_terms"])
        if aggregate["search_terms"]:
            entry["search_term"] = aggregate["search_terms"][0]
        entry["semantic_max_score"] = round(float(aggregate["max_score"]), 4)
        entry["semantic_recall_score"] = round(float(aggregate["max_score"]), 4)
        entry["semantic_hit_count"] = int(aggregate["hit_count"])
        entry["semantic_best_rank"] = aggregate["best_rank"]
        entry["semantic_score"] = entry["semantic_max_score"]
        semantic_weight = min(
            0.55,
            entry["semantic_max_score"] * 0.55 + min(entry["semantic_hit_count"], 3) * 0.05,
        )
        _add_source(
            entry,
            "column_semantic",
            semantic_weight,
            {
                "max_score": entry["semantic_max_score"],
                "hit_count": entry["semantic_hit_count"],
                "search_terms": entry["search_terms"],
                "best_rank": entry["semantic_best_rank"],
            },
        )

    # ---------- 2. Meta 字段名、业务别名、描述 ----------
    for entry in entries.values():
        aliases = [str(alias).strip() for alias in entry.get("alias") or [] if str(alias).strip()]
        for alias in aliases:
            matched, match_type = _alias_in_query(alias, query)
            if matched:
                _add_source(
                    entry,
                    "meta_alias",
                    0.5,
                    {"matched_alias": alias, "match_type": match_type},
                    required=True,
                    reason=f"business_alias:{alias}",
                )
                break
        column_name = entry["column_name"]
        if _column_name_in_query(column_name, query):
            _add_source(
                entry,
                "meta_name",
                0.42,
                {"matched_column_name": column_name},
                required=True,
                reason=f"column_name:{column_name}",
            )
        description = _normalize_text(entry.get("description"))
        if description:
            matched_keywords = [
                keyword
                for keyword in keywords
                if len(keyword) >= 2 and _normalize_text(keyword) in description
            ]
            if matched_keywords:
                _add_source(
                    entry,
                    "meta_description",
                    0.1,
                    {"matched_keywords": stable_unique(matched_keywords)},
                )

    # ---------- 3. 枚举值召回证据 ----------
    for value in retrieved_values:
        if not isinstance(value, dict):
            continue
        table_name = str(value.get("table_name") or "").strip()
        column_name = str(value.get("column_name") or "").strip()
        if not table_name or not column_name:
            warnings.append("retrieved_value_missing_table_or_column")
            continue
        key = column_unique_id(table_name, column_name)
        entry = entries.get(key)
        if entry is None:
            warnings.append(f"enum_value_column_not_in_retrieved_schema:{key}")
            continue
        value_text = str(value.get("value") or "")
        matched_text = str(value.get("matched_text") or value_text)
        if value_text and value_text not in entry["enum_values"]:
            entry["enum_values"].append(value_text)
        _add_source(
            entry,
            "enum_value",
            0.5,
            {
                "value": value_text,
                "matched_text": matched_text,
                "search_term": value.get("search_term"),
                "hit_count": value.get("hit_count"),
                "rank": value.get("rank"),
            },
            required=True,
            reason=f"enum_value:{matched_text or value_text}",
        )

    # ---------- 4. 已发布指标依赖 ----------
    for metric in metric_infos:
        if not isinstance(metric, dict):
            continue
        metric_name = str(metric.get("name") or metric.get("metric_key") or "")
        fact_table = str(metric.get("fact_table") or "").strip()
        measure_column = str(metric.get("measure_column") or "").strip()
        time_column = str(metric.get("time_column") or "").strip()
        filters = metric.get("filters") or []
        dimensions = metric.get("dimensions") or []
        relevant_columns = metric.get("relevant_columns") or []
        if not fact_table and not measure_column and not filters and not dimensions:
            warnings.append(f"metric_missing_dependency_metadata:{metric_name or 'unknown'}")
            continue

        required_refs: list[tuple[str, str, str]] = []
        if measure_column:
            measure_table, measure_name = parse_column_reference(measure_column, fact_table)
            if measure_table and measure_name:
                required_refs.append(("measure_column", measure_table, measure_name))
        if time_column:
            time_table, time_name = parse_column_reference(time_column, fact_table)
            if time_table and time_name:
                required_refs.append(("time_column", time_table, time_name))
        if isinstance(filters, list):
            for item in filters:
                if isinstance(item, dict) and item.get("column"):
                    table_name, column_name = parse_column_reference(item["column"], fact_table)
                    if table_name and column_name:
                        required_refs.append(("filter", table_name, column_name))
        if isinstance(relevant_columns, list):
            for reference in relevant_columns:
                if reference:
                    table_name, column_name = parse_column_reference(reference, fact_table)
                    if table_name and column_name:
                        required_refs.append(("relevant_column", table_name, column_name))

        for dep_role, table_name, column_name in required_refs:
            key = column_unique_id(table_name, column_name)
            entry = entries.get(key)
            if entry is None:
                entry = _new_entry(
                    table_name,
                    column_name,
                    {"role": "measure" if dep_role == "measure_column" else "dimension"},
                    False,
                )
                entries[key] = entry
            _add_source(
                entry,
                "metric_dependency",
                0.45 if dep_role == "measure_column" else 0.4,
                {"metric": metric_name, "dependency": dep_role},
                required=True,
                reason=f"metric_dependency:{metric_name}:{dep_role}",
            )

        if isinstance(dimensions, list):
            for item in dimensions:
                if not isinstance(item, dict) or not item.get("column"):
                    continue
                table_name, column_name = parse_column_reference(item["column"], fact_table)
                if not table_name or not column_name:
                    continue
                key = column_unique_id(table_name, column_name)
                entry = entries.get(key)
                if entry is None:
                    entry = _new_entry(table_name, column_name, {"role": "dimension"}, False)
                    entries[key] = entry
                dimension_labels = [str(item.get("name") or "")]
                dimension_labels.extend(str(alias) for alias in (item.get("aliases") or []))
                explicitly_requested = any(
                    label and _alias_in_query(label, query)[0]
                    for label in dimension_labels
                )
                _add_source(
                    entry,
                    "metric_dimension",
                    0.25 if explicitly_requested else 0.1,
                    {
                        "metric": metric_name,
                        "dimension": str(item.get("name") or ""),
                        "explicitly_requested": explicitly_requested,
                    },
                    required=explicitly_requested,
                    reason=f"metric_dimension:{metric_name}:{item.get('name') or column_name}"
                    if explicitly_requested else None,
                )

    # ---------- 5. 表关系 / JOIN 字段 ----------
    for relation in table_relations:
        if not isinstance(relation, dict):
            continue
        source_table = str(relation.get("source_table") or "").strip()
        source_column = str(relation.get("source_column") or "").strip()
        target_table = str(relation.get("target_table") or "").strip()
        target_column = str(relation.get("target_column") or "").strip()
        if not (source_table and source_column and target_table and target_column):
            warnings.append("table_relation_missing_endpoint")
            continue
        pair_label = f"{source_table}-{target_table}"
        for table_name, column_name, endpoint in (
            (source_table, source_column, "source"),
            (target_table, target_column, "target"),
        ):
            if table_name not in candidate_table_names:
                warnings.append(f"relation_table_not_in_candidate:{table_name}")
                continue
            key = column_unique_id(table_name, column_name)
            entry = entries.get(key)
            if entry is None:
                entry = _new_entry(table_name, column_name, {"role": "foreign_key"}, False)
                entries[key] = entry
            _add_source(
                entry,
                "table_relation",
                0.35,
                {
                    "relation": pair_label,
                    "endpoint": endpoint,
                    "operator": relation.get("operator") or "=",
                    "cardinality": relation.get("cardinality") or "UNKNOWN",
                },
                required=False,
            )

    # ---------- 6. 金标 SQL 弱辅助证据（非必需） ----------
    for example in retrieved_examples:
        if not isinstance(example, dict):
            continue
        sql = str(example.get("sql") or "")
        if not sql:
            continue
        example_id = str(example.get("id") or example.get("question") or "")
        example_score = float(example.get("score") or 0.0)
        matched_columns: list[str] = []
        for key, entry in entries.items():
            if not entry.get("in_candidate_schema"):
                continue
            if _sql_mentions_column(sql, entry["column_name"]):
                matched_columns.append(key)
                _add_source(
                    entry,
                    "golden_sql",
                    0.06,
                    {
                        "example_id": example_id,
                        "example_score": round(example_score, 4),
                    },
                    required=False,
                )
        if matched_columns:
            # 金标证据只在示例级别记录匹配列，便于审计；不改变必需字段集合。
            pass

    # ---------- 7. 显式展示意图与城市过滤意图 ----------
    patterns = required_display_patterns(query)
    if patterns:
        for entry in entries.values():
            if not entry.get("in_candidate_schema"):
                continue
            if matches_display_pattern(entry["column_name"], patterns):
                _add_source(
                    entry,
                    "display_intent",
                    0.4,
                    {"patterns": list(patterns)},
                    required=True,
                    reason="display_intent:" + ",".join(patterns),
                )

    if requires_city_fields(query):
        for entry in entries.values():
            if not entry.get("in_candidate_schema"):
                continue
            aliases = entry.get("alias") or []
            if entry["column_name"] == "city" or any("城市" in str(alias) for alias in aliases):
                _add_source(
                    entry,
                    "city_intent",
                    0.25,
                    {"query_requires_city_field": True},
                    required=True,
                    reason="city_intent",
                )

    for entry in entries.values():
        _finalize_entry(entry)

    table_summary: dict[str, dict[str, Any]] = {}
    for entry in entries.values():
        table_name = entry["table_name"]
        bucket = table_summary.setdefault(
            table_name,
            {"table_name": table_name, "columns": [], "required_columns": [], "sources": []},
        )
        bucket["columns"].append(entry["column_name"])
        if entry["required"]:
            bucket["required_columns"].append(entry["column_name"])
        for source in entry["sources"]:
            if source not in bucket["sources"]:
                bucket["sources"].append(source)

    required_entries = [entry for entry in entries.values() if entry["required"]]
    return {
        "query": query,
        "columns": entries,
        "tables": table_summary,
        "metadata_warnings": stable_unique(warnings),
        "summary": {
            "column_count": len(entries),
            "required_field_count": len(required_entries),
            "required_fields": [entry["id"] for entry in required_entries],
            "candidate_schema_column_count": len(candidate_keys),
        },
    }


def collect_required_fields(
    schema_evidence: dict[str, Any],
) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]]]:
    """返回按表分组的必需字段记录与缺失元数据的必需字段。"""
    required_by_table: dict[str, list[dict[str, Any]]] = {}
    missing_required: list[dict[str, Any]] = []
    for entry in (schema_evidence.get("columns") or {}).values():
        if not isinstance(entry, dict) or not entry.get("required"):
            continue
        record = {
            "id": entry.get("id"),
            "table_name": entry.get("table_name"),
            "column_name": entry.get("column_name"),
            "sources": list(entry.get("sources") or []),
            "required_reasons": list(entry.get("required_reasons") or []),
            "relevance_score": entry.get("relevance_score"),
            "in_candidate_schema": bool(entry.get("in_candidate_schema")),
        }
        if record["in_candidate_schema"]:
            required_by_table.setdefault(record["table_name"], []).append(record)
        else:
            missing_required.append(record)
    for records in required_by_table.values():
        records.sort(key=lambda item: item["column_name"])
    missing_required.sort(key=lambda item: str(item["id"]))
    return required_by_table, missing_required
