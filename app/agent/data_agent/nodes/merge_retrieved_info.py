"""合并多路召回信息，并在节点内部完成指标口径解析与多源 Schema 证据构建。

处理顺序：
1. 聚合字段多关键词召回证据；
2. 识别逻辑指标并读取 Meta 多口径元数据；
3. 构建初步维度/Schema 证据；
4. 调用 Metric Resolver 解析计算口径；
5. 按已选口径补齐必需事实表、字段与关联端点；
6. 融合字段语义、别名、枚举、指标、关系与金标辅助证据。
"""
from __future__ import annotations

import copy
from typing import Any

from langgraph.runtime import Runtime

from app.agent.data_agent.context import DataAgentContext
from app.agent.data_agent.schema_evidence import (
    alias_in_query,
    build_schema_evidence,
    column_unique_id,
    parse_column_reference,
)
from app.agent.data_agent.state import ColumnInfoState, DataAgentState, MetricInfoState, TableInfoState
from app.core.logging import logger
from app.core.meta.display_intent import matches_display_pattern, required_display_patterns
from app.core.meta.geographic_intent import requires_city_fields
from app.core.meta.metric_resolver import (
    build_effective_metric_info,
    resolve_metric_contracts,
)
from app.core.meta.value_grounding import select_value_evidence
from app.models.mysql.column_info_mysql import ColumnInfoMySQL
from app.models.mysql.table_info_mysql import TableInfoMySQL
from app.models.qdrant.column_info_qdrant import ColumnInfoQdrant
from app.repositories.mysql.meta_mysql_repository import MetaMySQLRepository


def _merge_column_record(existing: dict, incoming: dict) -> None:
    """合并同一字段的重复召回记录，保留多命中证据。"""
    existing_score = float(existing.get("max_score", existing.get("score", 0.0)) or 0.0)
    incoming_score = float(incoming.get("max_score", incoming.get("score", 0.0)) or 0.0)
    existing["max_score"] = round(max(existing_score, incoming_score), 4)
    existing["score"] = existing["max_score"]
    if incoming.get("hit_count") is not None:
        existing["hit_count"] = int(existing.get("hit_count", 0) or 0) + int(incoming.get("hit_count") or 0)
    for term in incoming.get("search_terms") or []:
        if term and term not in (existing.get("search_terms") or []):
            existing.setdefault("search_terms", []).append(term)
    for hit in incoming.get("evidence") or []:
        if isinstance(hit, dict) and hit not in (existing.get("evidence") or []):
            existing.setdefault("evidence", []).append(hit)
    if not existing.get("column_id") and incoming.get("column_id"):
        existing["column_id"] = incoming.get("column_id")


def _get_meta_repository(runtime: Runtime[DataAgentContext]) -> MetaMySQLRepository | None:
    if runtime is None:
        return None
    context = getattr(runtime, "context", None)
    if isinstance(context, dict):
        return context.get("meta_mysql_repository")
    return getattr(context, "meta_mysql_repository", None)


async def merge_retrieved_info(state: DataAgentState, runtime: Runtime[DataAgentContext]):
    writer = getattr(runtime, "stream_writer", None)
    if writer:
        writer({"stage": "合并召回信息"})

    query = state.get("query", "") or ""
    original_query = state.get("original_query", "") or ""
    keywords = state.get("keywords", []) or []
    retrieved_columns = state.get("retrieved_columns", []) or []
    retrieved_values = state.get("retrieved_values", []) or []
    retrieved_metrics = state.get("retrieved_metrics", []) or []
    retrieved_examples = state.get("retrieved_examples", []) or []

    meta_mysql_repository = _get_meta_repository(runtime)
    if meta_mysql_repository is None:
        from app.clients.mysql_client import meta_client_manager

        meta_client_manager.init()
        meta_session = meta_client_manager.session_factory()
        meta_mysql_repository = MetaMySQLRepository(meta_session)
        logger.warning("⚠️ [自愈] 未检测到 meta_mysql_repository，已启用自愈初始化")

    # ---------------- 1. 字段召回去重聚合，唯一标识固定为 table.column ----------------
    id_to_column_map: dict[str, dict[str, Any]] = {}
    meta_column_id_to_key: dict[str, str] = {}
    for raw_column in retrieved_columns:
        if not isinstance(raw_column, dict):
            continue
        column = copy.deepcopy(raw_column)
        table_name = str(column.get("table_name") or "").strip()
        column_name = str(column.get("name") or column.get("column_name") or "").strip()
        if not table_name or not column_name:
            continue
        unique_id = column_unique_id(table_name, column_name)
        original_meta_id = str(column.get("column_id") or column.get("id") or "")
        column["id"] = unique_id
        column["unique_id"] = unique_id
        column["table_name"] = table_name
        column["name"] = column_name
        column["column_name"] = column_name
        if original_meta_id:
            column["column_id"] = original_meta_id
            meta_column_id_to_key[original_meta_id] = unique_id
        if unique_id in id_to_column_map:
            _merge_column_record(id_to_column_map[unique_id], column)
        else:
            id_to_column_map[unique_id] = column

    # ---------------- 2. 逻辑指标识别与 Meta 多口径元数据读取 ----------------
    selected_metrics = _select_metrics_by_relevance(retrieved_metrics, keywords, query=query)
    raw_metric_infos: list[MetricInfoState] = []
    for metric in selected_metrics:
        raw_metric_infos.append(await _build_metric_info_state(metric, meta_mysql_repository))

    # ---------------- 3. 初步候选表与维度证据 ----------------
    preliminary_table_infos = await _build_table_infos_from_columns(
        id_to_column_map, meta_mysql_repository
    )
    preliminary_evidence = build_schema_evidence(
        query=query,
        keywords=keywords,
        retrieved_columns=list(id_to_column_map.values()),
        retrieved_values=retrieved_values,
        metric_infos=raw_metric_infos,
        table_infos=preliminary_table_infos,
        table_relations=[],
        retrieved_examples=retrieved_examples,
    )

    # ---------------- 4. Metric Resolver 解析业务计算口径 ----------------
    resolution = resolve_metric_contracts(
        query=query,
        original_query=original_query,
        keywords=keywords,
        metric_infos=raw_metric_infos,
        schema_evidence=preliminary_evidence,
        table_infos=preliminary_table_infos,
    )
    resolved_metrics = resolution["resolved_metrics"]
    metric_infos: list[MetricInfoState] = [
        build_effective_metric_info(raw_metric, contract)
        for raw_metric, contract in zip(raw_metric_infos, resolved_metrics)
        if contract.get("status") == "resolved"
    ]
    logger.info(
        "🧭 [MetricResolver] status={} metrics={}".format(
            resolution["status"],
            [
                f"{item.get('metric_key')}:{item.get('implementation_key') or item.get('status')}"
                for item in resolved_metrics
            ],
        )
    )

    # ---------------- 5. 枚举值证据筛选与合并 ----------------
    retrieved_values = select_value_evidence(query, retrieved_values, metric_infos)
    for retrieved_value in retrieved_values:
        if not isinstance(retrieved_value, dict):
            continue
        column_id = str(retrieved_value.get("column_id") or "")
        value = retrieved_value.get("value")
        if not column_id or value is None:
            continue

        key = meta_column_id_to_key.get(column_id)
        if key is None:
            table_name = str(retrieved_value.get("table_name") or "").strip()
            column_name = str(retrieved_value.get("column_name") or "").strip()
            if table_name and column_name:
                key = column_unique_id(table_name, column_name)

        if key is not None and key in id_to_column_map:
            target_column = id_to_column_map[key]
        else:
            target_column = None
            try:
                column_info: ColumnInfoMySQL | None = await meta_mysql_repository.get_column_by_id(column_id)
                if column_info is None:
                    raise ValueError("值索引引用的字段不在 Metadata 中")
                column = _convert_column_info_from_mysql_to_qdrant(column_info)
                if not column.get("table_name"):
                    table_record = await meta_mysql_repository.get_table_by_id(column_info.table_id)
                    column["table_name"] = table_record.name if table_record else retrieved_value.get("table_name")
                table_name = str(column.get("table_name") or retrieved_value.get("table_name") or "").strip()
                column_name = str(column.get("name") or retrieved_value.get("column_name") or "").strip()
                if not table_name or not column_name:
                    raise ValueError("字段缺少表名或字段名")
                key = column_unique_id(table_name, column_name)
                column["id"] = key
                column["unique_id"] = key
                column["name"] = column_name
                column["column_name"] = column_name
                column["column_id"] = column_info.id
                column["examples"] = list(column_info.examples or [])
                target_column = id_to_column_map.get(key)
                if target_column is None:
                    id_to_column_map[key] = column
                    target_column = column
                meta_column_id_to_key[column_id] = key
            except Exception as e:
                logger.warning(f"⚠️ [MergeInfo] 加载字段 [{column_id}] 失败: {e}")
        if target_column is None:
            continue
        examples = list(target_column.get("examples") or [])
        if value not in examples:
            examples.append(value)
        target_column["examples"] = examples

    # ---------------- 6. 构建候选表并按已选口径补齐必需表/字段 ----------------
    table_infos = await _build_table_infos_from_columns(id_to_column_map, meta_mysql_repository)
    table_infos = await _ensure_resolved_metric_schema(
        table_infos, meta_mysql_repository, resolved_metrics
    )

    # ---------------- 7. 从 Meta 补齐主外键、指标字段、业务别名与金标辅助候选 ----------------
    table_infos = await _supplement_table_infos(
        table_infos,
        meta_mysql_repository,
        metric_infos,
        query,
        keywords=keywords,
        retrieved_examples=retrieved_examples,
        resolved_metrics=resolved_metrics,
    )

    # ---------------- 8. 最终多源证据融合（关系证据由 build_schema_context 补充） ----------------
    schema_evidence = build_schema_evidence(
        query=query,
        keywords=keywords,
        retrieved_columns=list(id_to_column_map.values()),
        retrieved_values=retrieved_values,
        metric_infos=metric_infos,
        table_infos=table_infos,
        table_relations=[],
        retrieved_examples=retrieved_examples,
    )

    logger.info(
        f"召回信息合并成功：候选表 {len(table_infos)} 张、"
        f"候选字段 {(schema_evidence.get('summary') or {}).get('candidate_schema_column_count')} 个、"
        f"必需字段 {(schema_evidence.get('summary') or {}).get('required_field_count')} 个、"
        f"指标解析={resolution['status']}"
    )
    return {
        "table_infos": table_infos,
        "metric_infos": metric_infos,
        "retrieved_values": retrieved_values,
        "schema_evidence": schema_evidence,
        "resolved_metrics": resolved_metrics,
        "metric_resolution_status": resolution["status"],
        "metric_resolution_error": resolution.get("error"),
        "metric_resolution_warnings": resolution.get("warnings") or [],
    }


async def _build_table_infos_from_columns(
    id_to_column_map: dict[str, dict[str, Any]],
    meta_mysql_repository: MetaMySQLRepository,
) -> list[TableInfoState]:
    table_to_columns_map: dict[str, list[dict[str, Any]]] = {}
    for column in id_to_column_map.values():
        table_name = str(column.get("table_name") or "").strip()
        if not table_name:
            continue
        table_to_columns_map.setdefault(table_name, []).append(column)

    table_infos: list[TableInfoState] = []
    for table_name in sorted(table_to_columns_map):
        columns = table_to_columns_map[table_name]
        try:
            table_info: TableInfoMySQL | None = await meta_mysql_repository.get_table_by_name(table_name)
            if table_info is None:
                raise ValueError(f"Meta 中缺少表 [{table_name}]")
            column_states: list[ColumnInfoState] = []
            seen_column_names: set[str] = set()
            for column in columns:
                column_name = str(column.get("name") or column.get("column_name") or "").strip()
                if not column_name or column_name in seen_column_names:
                    continue
                seen_column_names.add(column_name)
                column_states.append(_convert_column_info_from_qdrant_to_state(column))
            table_infos.append(
                TableInfoState(
                    name=table_info.name,
                    role=table_info.role,
                    description=table_info.description,
                    columns=column_states,
                )
            )
        except Exception as e:
            logger.warning(f"⚠️ [MergeInfo] 加载表 [{table_name}] 失败: {e}")
    return table_infos


async def _ensure_resolved_metric_schema(
    table_infos: list[TableInfoState],
    meta_repository: MetaMySQLRepository,
    resolved_metrics: list[dict[str, Any]],
) -> list[TableInfoState]:
    """补齐已选指标契约必需、但尚未被向量召回的事实表/维表与字段。"""
    required_by_table: dict[str, set[str]] = {}
    for contract in resolved_metrics or []:
        if contract.get("status") != "resolved":
            continue
        for reference in contract.get("required_columns") or []:
            table_name, column_name = parse_column_reference(
                reference, contract.get("fact_table") or ""
            )
            if table_name and column_name:
                required_by_table.setdefault(table_name, set()).add(column_name)
        for relation in contract.get("required_relations") or []:
            if not isinstance(relation, dict):
                continue
            for table_key, column_key in (
                ("source_table", "source_column"),
                ("target_table", "target_column"),
            ):
                table_name = str(relation.get(table_key) or "").strip()
                column_name = str(relation.get(column_key) or "").strip()
                if table_name and column_name:
                    required_by_table.setdefault(table_name, set()).add(column_name)

    tables_by_name = {str(table.get("name") or ""): table for table in table_infos}
    for table_name in sorted(required_by_table):
        table_info = tables_by_name.get(table_name)
        if table_info is None:
            meta_table = await meta_repository.get_table_by_name(table_name)
            if meta_table is None:
                logger.warning(f"⚠️ [MergeInfo] 指标必需表 [{table_name}] 不在 Meta 中")
                continue
            table_info = TableInfoState(
                name=meta_table.name,
                role=meta_table.role,
                description=meta_table.description,
                columns=[],
            )
            table_infos.append(table_info)
            tables_by_name[table_name] = table_info
        existing_names = {str(column.get("name") or "") for column in table_info.get("columns") or []}
        columns = list(table_info.get("columns") or [])
        meta_table = await meta_repository.get_table_by_name(table_name)
        if meta_table is None:
            continue
        if hasattr(meta_repository, "list_columns_by_table_id"):
            meta_columns = {
                column.name: column
                for column in await meta_repository.list_columns_by_table_id(meta_table.id)
            }
        else:
            meta_columns = {}
        for column_name in sorted(required_by_table[table_name]):
            if column_name in existing_names:
                continue
            meta_column = meta_columns.get(column_name)
            if meta_column is None and hasattr(meta_repository, "get_column"):
                meta_column = await meta_repository.get_column(meta_table.id, column_name)
            if meta_column is None:
                logger.warning(f"⚠️ [MergeInfo] 指标必需字段 [{table_name}.{column_name}] 不在 Meta 中")
                continue
            columns.append(_convert_column_info_from_mysql_to_state(meta_column))
            existing_names.add(column_name)
        table_info["columns"] = columns
    return table_infos


def _select_metrics_by_relevance(
    retrieved_metrics: list[dict], keywords: list[str], query: str = ""
) -> list[dict]:
    """用问题/关键词与指标名称、别名、英文标识的显式匹配筛选指标，避免无关指标保护字段。"""
    unique_metrics: dict[str, dict] = {}
    for metric in retrieved_metrics:
        if not isinstance(metric, dict):
            continue
        name = metric.get("name")
        if not name:
            continue
        current = unique_metrics.get(name)
        if current is None or float(metric.get("score", 0.0) or 0.0) > float(current.get("score", 0.0) or 0.0):
            unique_metrics[name] = metric

    if not unique_metrics:
        return []

    search_text = str(query or "").strip().casefold()
    if not search_text:
        search_text = " ".join(str(item) for item in (keywords or []) if item).casefold()

    ranked: list[tuple[tuple[int, int, float, str], dict]] = []
    for metric in unique_metrics.values():
        name = str(metric.get("name", ""))
        aliases = [str(alias) for alias in (metric.get("alias") or []) if alias]
        metric_key = str(metric.get("metric_key") or "")
        terms = [term for term in [name, metric_key, *aliases] if term and len(term) >= 2]
        matched_terms: set[str] = set()
        for term in terms:
            term_lower = term.casefold()
            if term_lower in search_text:
                matched_terms.add(term)
        if not matched_terms:
            continue
        score = float(metric.get("score", 0.0) or 0.0)
        ranked.append(((len(matched_terms), 1, score, name), metric))

    ranked.sort(key=lambda item: item[0], reverse=True)
    return [metric for _, metric in ranked[:3]]


async def _build_metric_info_state(metric: dict, meta_repository: MetaMySQLRepository) -> MetricInfoState:
    """优先从 Meta 取完整指标定义，向量召回 payload 只作为兜底。"""
    name = str(metric.get("name", ""))
    metric_record = await meta_repository.get_metric_by_name(name)
    if metric_record is None and metric.get("metric_key"):
        metric_record = await meta_repository.get_metric_by_key(metric.get("metric_key"))

    if metric_record is not None:
        return MetricInfoState(
            name=metric_record.name,
            description=metric_record.description or "",
            alias=list(metric_record.alias or []),
            metric_key=metric_record.metric_key or "",
            formula=metric_record.formula or "",
            fact_table=metric_record.fact_table or "",
            measure_column=metric_record.measure_column or "",
            aggregation=metric_record.aggregation or "",
            time_column=metric_record.time_column or "",
            filters=list(metric_record.filters or []),
            dimensions=list(metric_record.dimensions or []),
            relevant_columns=list(metric_record.relevant_columns or []),
            implementations=list(getattr(metric_record, "implementations", None) or []),
            default_implementation=getattr(metric_record, "default_implementation", None),
        )
    return MetricInfoState(
        name=name,
        description=str(metric.get("description", "")),
        alias=list(metric.get("alias", []) or []),
        metric_key=str(metric.get("metric_key", "") or ""),
        formula=str(metric.get("formula", "") or ""),
        fact_table=str(metric.get("fact_table", "") or ""),
        measure_column=str(metric.get("measure_column", "") or ""),
        aggregation=str(metric.get("aggregation", "") or ""),
        time_column=str(metric.get("time_column", "") or ""),
        filters=list(metric.get("filters") or []),
        dimensions=list(metric.get("dimensions") or []),
        relevant_columns=list(metric.get("relevant_columns") or []),
        implementations=list(metric.get("implementations") or []),
        default_implementation=metric.get("default_implementation"),
    )


def _metric_required_fields(metric: dict) -> dict[str, set[str]]:
    """提取已发布指标契约的直接依赖字段。"""
    required_by_table: dict[str, set[str]] = {}

    def add_reference(reference: Any, default_table: str) -> None:
        table_name, column_name = parse_column_reference(reference, default_table)
        if table_name and column_name:
            required_by_table.setdefault(table_name, set()).add(column_name)

    fact_table = str(metric.get("fact_table") or "").strip()
    for column in (metric.get("measure_column"), metric.get("time_column")):
        if column:
            add_reference(column, fact_table)
    for collection_name in ("filters", "relevant_columns"):
        for item in metric.get(collection_name) or []:
            if isinstance(item, dict) and item.get("column"):
                reference = str(item["column"])
            elif isinstance(item, str) and item:
                reference = item
            else:
                continue
            add_reference(reference, fact_table)
    for item in metric.get("dimensions") or []:
        if isinstance(item, dict) and item.get("column"):
            reference = str(item["column"])
            if "." in reference:
                add_reference(reference, fact_table)
    for relation in metric.get("required_relations") or []:
        if isinstance(relation, dict):
            for table_key, column_key in (
                ("source_table", "source_column"),
                ("target_table", "target_column"),
            ):
                if relation.get(table_key) and relation.get(column_key):
                    add_reference(
                        f"{relation[table_key]}.{relation[column_key]}", fact_table
                    )
    return required_by_table


async def _supplement_table_infos(
    table_infos: list[dict],
    meta_repository: MetaMySQLRepository,
    metric_infos: list[dict],
    query: str = "",
    keywords: list[str] | None = None,
    retrieved_examples: list[dict] | None = None,
    resolved_metrics: list[dict] | None = None,
) -> list[dict]:
    """补齐主外键、指标直接引用字段、显式业务别名字段与金标 SQL 辅助候选。"""
    required_by_table: dict[str, set[str]] = {}
    for metric in metric_infos:
        for table_name, columns in _metric_required_fields(metric).items():
            required_by_table.setdefault(table_name, set()).update(columns)
    for contract in resolved_metrics or []:
        if contract.get("status") != "resolved":
            continue
        for reference in contract.get("required_columns") or []:
            table_name, column_name = parse_column_reference(
                reference, contract.get("fact_table") or ""
            )
            if table_name and column_name:
                required_by_table.setdefault(table_name, set()).add(column_name)

    display_patterns = required_display_patterns(query)
    city_required_query = requires_city_fields(query)
    example_sqls = [
        str(example.get("sql") or "")
        for example in (retrieved_examples or [])
        if isinstance(example, dict) and example.get("sql")
    ]
    example_tables = {
        str(table).strip()
        for example in (retrieved_examples or [])
        if isinstance(example, dict)
        for table in (example.get("tables") or [])
        if str(table).strip()
    }

    supplemented: list[dict] = []
    for table in table_infos:
        table_name = str(table.get("name") or "")
        existing_names = {str(column.get("name")) for column in table.get("columns", [])}
        columns = list(table.get("columns", []))
        meta_table = await meta_repository.get_table_by_name(table_name)
        if meta_table is not None:
            required = required_by_table.get(table_name, set())
            for column in await meta_repository.list_columns_by_table_id(meta_table.id):
                if column.name in existing_names:
                    continue
                aliases = [str(alias) for alias in (column.alias or []) if str(alias).strip()]
                city_required = city_required_query and (
                    column.name == "city" or any("城市" in alias for alias in aliases)
                )
                alias_required = any(alias_in_query(alias, query)[0] for alias in aliases)
                display_required = bool(display_patterns) and matches_display_pattern(column.name, display_patterns)
                golden_auxiliary = (
                    table_name in example_tables
                    and any(_sql_mentions_column_name(sql, column.name) for sql in example_sqls)
                )
                if (
                    city_required
                    or alias_required
                    or display_required
                    or golden_auxiliary
                    or column.name in required
                    or column.role in {"primary_key", "foreign_key"}
                ):
                    columns.append(
                        {
                            "name": column.name,
                            "type": column.type or "",
                            "role": column.role or "dimension",
                            "description": column.description or "",
                            "alias": list(column.alias or []),
                            "examples": list(column.examples or []),
                        }
                    )
        new_table = dict(table)
        new_table["columns"] = columns
        supplemented.append(new_table)
    return supplemented


def _sql_mentions_column_name(sql: str, column_name: str) -> bool:
    if not sql or not column_name:
        return False
    import re

    return bool(
        re.search(
            rf"(?<![A-Za-z0-9_]){re.escape(column_name)}(?![A-Za-z0-9_])",
            sql,
            flags=re.IGNORECASE,
        )
    )


def _convert_column_info_from_mysql_to_qdrant(column_info: ColumnInfoMySQL) -> ColumnInfoQdrant:
    return ColumnInfoQdrant(
        id=column_info.id,
        name=column_info.name,
        type=column_info.type,
        role=column_info.role,
        examples=column_info.examples,
        description=column_info.description,
        alias=column_info.alias,
        table_id=column_info.table_id,
    )


def _convert_column_info_from_qdrant_to_state(column_info: dict) -> ColumnInfoState:
    return ColumnInfoState(
        name=column_info.get("name", ""),
        type=column_info.get("type", ""),
        role=column_info.get("role", "dimension"),
        description=column_info.get("description", ""),
        alias=column_info.get("alias", []),
        examples=column_info.get("examples", []),
    )


def _convert_column_info_from_mysql_to_state(column_info: ColumnInfoMySQL) -> ColumnInfoState:
    return ColumnInfoState(
        name=column_info.name,
        type=column_info.type,
        role=column_info.role,
        description=column_info.description,
        alias=column_info.alias,
        examples=column_info.examples,
    )
