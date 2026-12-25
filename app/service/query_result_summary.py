"""确定性查询结果摘要生成（Query Rewrite V2.0）。

从 Data-Agent 成功执行后的最终 State 中提取：
- 已解析指标口径（resolved_metrics）；
- 实际结果列中的分析维度与结果实体（保留原始行顺序与维度组合）；
- 实际 SQL 中可可靠识别的时间与筛选条件；
- 原始结果行数、是否截断与完整性状态。

约束：
- 不调用 LLM / Embedding / 数据库；
- 不保存完整 SQL 结果集、图表配置或分析报告；
- 无法可靠提取时显式标记 unknown，不新增复杂 SQL 解析器强行推断；
- 截断时保留原始 row_count 并显式标记 is_truncated。
"""
from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from app.config.conversation_memory_config import (
    ConversationMemoryConfig,
    get_conversation_memory_config,
)
from app.service.conversation_context import QueryResultSummary

_RANK_COLUMN_HINTS = frozenset({
    "rank", "ranking", "rn", "row_number", "row_num", "名次", "排名",
})
_TIME_COLUMN_KEYWORDS = ("time", "date", "datetime", "dt", "day", "month", "year", "created_at", "updated_at")
_TIME_COLUMN_CJK = ("时间", "日期", "月份", "年份", "月", "日")

_DATE_VALUE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2})?)?$")
_COMPARISON_RE = re.compile(
    r"(?P<col>(?:`?[A-Za-z_]\w*`?\.)?`?[A-Za-z_]\w*`?)\s*"
    r"(?P<op>>=|<=|>|<|=)\s*"
    r"'(?P<val>\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2})?)?)'"
)
_BETWEEN_RE = re.compile(
    r"(?P<col>(?:`?[A-Za-z_]\w*`?\.)?`?[A-Za-z_]\w*`?)\s+BETWEEN\s+"
    r"'(?P<start>[^']+)'\s+AND\s+'(?P<end>[^']+)'",
    re.IGNORECASE,
)
_YEAR_EQ_RE = re.compile(
    r"YEAR\s*\(\s*(?P<col>(?:`?[A-Za-z_]\w*`?\.)?`?[A-Za-z_]\w*`?)\s*\)\s*=\s*(?P<year>\d{4})",
    re.IGNORECASE,
)
_STRING_EQ_RE = re.compile(
    r"(?P<col>(?:`?[A-Za-z_]\w*`?\.)?`?[A-Za-z_]\w*`?)\s*=\s*'(?P<val>[^']*)'"
)
_STRING_IN_RE = re.compile(
    r"(?P<col>(?:`?[A-Za-z_]\w*`?\.)?`?[A-Za-z_]\w*`?)\s+IN\s*\((?P<vals>[^()]*)\)",
    re.IGNORECASE,
)
_QUOTED_RE = re.compile(r"'([^']*)'")


def _strip_identifier(value: str) -> str:
    return value.replace("`", "").strip()


def _is_numeric(value: Any) -> bool:
    return isinstance(value, (int, float, Decimal)) and not isinstance(value, bool)


def _is_time_column(column: str) -> bool:
    text = str(column or "")
    lowered = text.lower()
    if any(keyword in lowered for keyword in _TIME_COLUMN_KEYWORDS):
        return True
    return any(keyword in text for keyword in _TIME_COLUMN_CJK)


def _is_rank_column(column: str) -> bool:
    return str(column or "").strip().lower() in _RANK_COLUMN_HINTS


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return str(value)[:200]


def _truncate_text(value: Any, limit: int = 80) -> Any:
    if isinstance(value, str) and len(value) > limit:
        return value[:limit] + "…"
    return value


def _extract_metric_contracts(result: dict[str, Any]) -> list[dict[str, Any]]:
    contracts: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for contract in result.get("resolved_metrics") or []:
        if not isinstance(contract, dict):
            continue
        status = contract.get("status")
        if status not in (None, "resolved"):
            continue
        metric_key = str(contract.get("metric_key") or "")
        implementation_key = str(contract.get("implementation_key") or "")
        if not metric_key or not implementation_key:
            continue
        key = (metric_key, implementation_key)
        if key in seen:
            continue
        seen.add(key)
        filters = []
        for item in contract.get("filters") or []:
            if not isinstance(item, dict) or not item.get("column"):
                continue
            filters.append({
                "column": _strip_identifier(str(item.get("column"))),
                "operator": str(item.get("operator") or "="),
                "value": _truncate_text(_json_safe(item.get("value"))),
            })
        contracts.append({
            "metric_key": metric_key,
            "name": _truncate_text(contract.get("name") or metric_key),
            "implementation_key": implementation_key,
            "aggregation": str(contract.get("aggregation") or ""),
            "measure_ref": _truncate_text(contract.get("measure_ref") or "", 120),
            "time_column": _truncate_text(contract.get("time_column") or "", 120),
            "filters": filters[:8],
        })
        if len(contracts) >= 5:
            break
    return contracts


def _contract_dimension_names(result: dict[str, Any]) -> list[str]:
    names: list[str] = []
    for contract in result.get("resolved_metrics") or []:
        if not isinstance(contract, dict):
            continue
        for dim in contract.get("dimensions") or []:
            if not isinstance(dim, dict):
                continue
            name = str(dim.get("name") or "").strip()
            column = _strip_identifier(str(dim.get("column") or ""))
            label = name or (column.split(".")[-1] if column else "")
            if label and label not in names:
                names.append(label)
    return names


def _classify_columns(rows: list[dict[str, Any]], result_analysis: Any) -> tuple[list[str], list[str], list[str]]:
    """返回 (dimensions, metrics, rank_columns)，保持结果列顺序。"""
    columns: list[str] = []
    for row in rows[:5]:
        if isinstance(row, dict):
            for key in row.keys():
                if key not in columns:
                    columns.append(str(key))

    analysis_dims: set[str] = set()
    analysis_metrics: set[str] = set()
    if isinstance(result_analysis, dict):
        for name in result_analysis.get("dimensions") or []:
            analysis_dims.add(str(name))
        for name in result_analysis.get("metrics") or []:
            analysis_metrics.add(str(name))

    dimensions: list[str] = []
    metrics: list[str] = []
    ranks: list[str] = []
    for column in columns:
        if _is_rank_column(column):
            ranks.append(column)
            continue
        if analysis_dims or analysis_metrics:
            if column in analysis_metrics:
                metrics.append(column)
                continue
            if column in analysis_dims:
                dimensions.append(column)
                continue
        sample = next(
            (row.get(column) for row in rows if isinstance(row, dict) and row.get(column) is not None),
            None,
        )
        if _is_numeric(sample):
            metrics.append(column)
        else:
            dimensions.append(column)
    return dimensions, metrics, ranks


def _normalize_time_value(value: str) -> str:
    return value.replace("T", " ")


def _extract_sql_conditions(
    sql: str,
    contract_filters: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """保守提取 SQL 中的时间范围与字符串等值筛选；无法可靠识别时标记 unknown。"""
    unknown: list[str] = []
    time_ranges: list[dict[str, Any]] = []
    filters: list[dict[str, Any]] = []
    seen_filters: set[tuple[str, str, str]] = set()
    if not sql:
        return time_ranges, filters, ["time_ranges", "sql_filters"]

    # 1. 确定性的时间条件提取
    grouped: dict[str, dict[str, Any]] = {}
    for match in _COMPARISON_RE.finditer(sql):
        column = _strip_identifier(match.group("col"))
        op = match.group("op")
        value = _normalize_time_value(match.group("val"))
        entry = grouped.setdefault(column, {"bounds": [], "exact": None})
        if op == "=":
            entry["exact"] = value
        else:
            entry["bounds"].append((op, value))
    for match in _BETWEEN_RE.finditer(sql):
        column = _strip_identifier(match.group("col"))
        start, end = match.group("start").strip(), match.group("end").strip()
        if not (_DATE_VALUE_RE.match(start) and _DATE_VALUE_RE.match(end)):
            continue
        packed = grouped.setdefault(column, {"bounds": [], "exact": None})
        packed["bounds"].append((">=", _normalize_time_value(start)))
        packed["bounds"].append(("<=", _normalize_time_value(end)))
    for match in _YEAR_EQ_RE.finditer(sql):
        column = _strip_identifier(match.group("col"))
        year = int(match.group("year"))
        packed = grouped.setdefault(column, {"bounds": [], "exact": None})
        packed["bounds"].append((">=", f"{year}-01-01"))
        packed["bounds"].append(("<", f"{year + 1}-01-01"))

    for column in sorted(grouped):
        packed = grouped[column]
        item: dict[str, Any] = {"column": column, "source": "sql"}
        if packed.get("exact"):
            value = packed["exact"]
            item.update({
                "start": value,
                "end": value,
                "start_inclusive": True,
                "end_inclusive": True,
            })
        else:
            starts = [(op, val) for op, val in packed["bounds"] if op in (">=", ">")]
            ends = [(op, val) for op, val in packed["bounds"] if op in ("<=", "<")]
            distinct_starts = sorted({val for _, val in starts})
            distinct_ends = sorted({val for _, val in ends})
            # 多个不同起点/终点通常来自 OR 分支或 CASE WHEN 多期条件，
            # 不能用单一区间表示；按未知处理而不是错误合并。
            if len(distinct_starts) > 1 or len(distinct_ends) > 1:
                unknown.append("time_ranges_multiple_windows")
                continue
            if starts:
                op, val = starts[0]
                item.update({"start": val, "start_inclusive": op == ">="})
            if ends:
                op, val = ends[0]
                item.update({"end": val, "end_inclusive": op == "<="})
            if "start" in item and "end" in item and item["start"] > item["end"]:
                unknown.append("time_ranges_inconsistent")
                continue
            if "start" not in item and "end" not in item:
                continue
        time_ranges.append(item)
    if not time_ranges:
        unknown.append("time_ranges")

    # 2. 契约固定过滤条件（业务口径，高置信）
    for item in contract_filters:
        column = str(item.get("column") or "")
        operator = str(item.get("operator") or "=")
        value = item.get("value")
        key = (column, operator, str(value))
        if not column or key in seen_filters:
            continue
        if _DATE_VALUE_RE.match(str(value or "")):
            continue
        seen_filters.add(key)
        filters.append({
            "column": column,
            "operator": operator,
            "value": _truncate_text(_json_safe(value)),
            "source": "metric_contract",
        })

    # 3. SQL 中的字符串等值 / IN 筛选（排除时间字段与已由契约覆盖的列）
    contract_filter_keys = {
        (str(item.get("column") or "").split(".")[-1].lower(), str(item.get("operator") or "="), str(item.get("value")))
        for item in contract_filters
    }
    for match in _STRING_EQ_RE.finditer(sql):
        column = _strip_identifier(match.group("col"))
        value = match.group("val")
        if not value or _DATE_VALUE_RE.match(value) or _is_time_column(column):
            continue
        key = (column, "=", value)
        if key in seen_filters:
            continue
        simple_key = (column.split(".")[-1].lower(), "=", value)
        if simple_key in contract_filter_keys:
            continue
        seen_filters.add(key)
        filters.append({
            "column": column,
            "operator": "=",
            "value": _truncate_text(value),
            "source": "sql",
        })
    for match in _STRING_IN_RE.finditer(sql):
        column = _strip_identifier(match.group("col"))
        if _is_time_column(column):
            continue
        values = [item.strip() for item in _QUOTED_RE.findall(match.group("vals"))]
        values = [item for item in values if item and not _DATE_VALUE_RE.match(item)]
        if not values:
            continue
        key = (column, "IN", ",".join(values))
        if key in seen_filters:
            continue
        seen_filters.add(key)
        filters.append({
            "column": column,
            "operator": "IN",
            "value": [_truncate_text(item) for item in values[:10]],
            "source": "sql",
        })

    if re.search(r"\bWHERE\b", sql, flags=re.IGNORECASE) and not filters:
        unknown.append("sql_filters")
    return time_ranges, filters[:12], sorted(set(unknown))


def _build_entities(
    rows: list[dict[str, Any]],
    dimensions: list[str],
    metrics: list[str],
    rank_columns: list[str],
) -> list[dict[str, Any]]:
    entities: list[dict[str, Any]] = []
    for index, row in enumerate(rows[:50]):
        if not isinstance(row, dict):
            continue
        entity: dict[str, Any] = {"row_index": index + 1}
        dims_only = [col for col in dimensions if col in row]
        metrics_only = [col for col in metrics if col in row]
        for col in dims_only:
            entity[col] = _truncate_text(_json_safe(row.get(col)), 120)
        for col in metrics_only:
            entity[col] = _json_safe(row.get(col))
        for col in rank_columns:
            if col in row:
                key = "rank" if "rank" not in entity else col
                entity[key] = _json_safe(row.get(col))
        for col, value in row.items():
            if col not in entity and col not in dimensions and col not in metrics and col not in rank_columns:
                entity[str(col)] = _truncate_text(_json_safe(value), 120)
        entities.append(entity)
    return entities


def build_query_result_summary(
    result: dict[str, Any] | None,
    *,
    config: ConversationMemoryConfig | None = None,
) -> QueryResultSummary | None:
    """从成功的 Data-Agent 结果构建确定性摘要；失败或未执行返回 None。"""
    if not isinstance(result, dict):
        return None
    if result.get("error") or result.get("error_response"):
        return None
    rows = result.get("sql_result")
    if not isinstance(rows, list):
        return None

    cfg = config or get_conversation_memory_config()
    max_entities = cfg.max_result_entities_per_turn
    max_chars = cfg.max_summary_chars_per_turn

    contract_filters_all: list[dict[str, Any]] = []
    for contract in result.get("resolved_metrics") or []:
        if isinstance(contract, dict) and contract.get("status") in (None, "resolved") and contract.get("implementation_key"):
            for item in contract.get("filters") or []:
                if isinstance(item, dict) and item.get("column"):
                    contract_filters_all.append({
                        "column": _strip_identifier(str(item.get("column"))),
                        "operator": str(item.get("operator") or "="),
                        "value": item.get("value"),
                    })

    metric_contracts = _extract_metric_contracts(result)
    sql = str(result.get("sql") or "")
    time_ranges, filters, unknown_items = _extract_sql_conditions(sql, contract_filters_all)

    valid_rows = [row for row in rows if isinstance(row, dict)]
    row_count = len(rows)
    if valid_rows:
        dimensions, metrics, rank_columns = _classify_columns(valid_rows, result.get("result_analysis"))
        if not dimensions:
            unknown_items = sorted(set(unknown_items + ["dimension_mapping"]))
    else:
        dimensions = _contract_dimension_names(result)
        metrics = []
        rank_columns = []
        if not dimensions:
            unknown_items = sorted(set(unknown_items + ["dimension_mapping"]))

    all_entities = _build_entities(valid_rows, dimensions, metrics, rank_columns) if valid_rows else []

    truncated = row_count > max_entities or row_count > len(all_entities)
    kept_entities = all_entities[:max_entities]

    def _make(entities: list[dict[str, Any]], is_truncated: bool) -> QueryResultSummary:
        completeness = (
            "truncated" if is_truncated
            else ("empty" if row_count == 0 else "complete")
        )
        return QueryResultSummary(
            metric_contracts=tuple(metric_contracts),
            dimensions=tuple(dimensions),
            filters=tuple(filters),
            time_ranges=tuple(time_ranges),
            result_entities=tuple(entities),
            row_count=row_count,
            is_truncated=is_truncated,
            completeness_status=completeness,
            unknown_items=tuple(unknown_items),
        )

    summary = _make(kept_entities, truncated)
    while kept_entities and summary.char_size > max_chars:
        kept_entities = kept_entities[:-1]
        truncated = True
        summary = _make(kept_entities, truncated)
    if summary.char_size > max_chars:
        # 极端配置下基础元信息仍超预算：按固定顺序收缩非实体元信息并显式标记截断。
        shrunk_contracts = [
            {
                "metric_key": item.get("metric_key"),
                "name": item.get("name"),
                "implementation_key": item.get("implementation_key"),
                "filters": list(item.get("filters") or [])[:2],
            }
            for item in metric_contracts[:2]
        ]
        shrunk_dims = list(dimensions[:6])
        shrunk_filters = list(filters[:4])
        shrunk_times = list(time_ranges[:3])
        shrunk_unknown = list(unknown_items[:4])
        while True:
            summary = QueryResultSummary(
                metric_contracts=tuple(shrunk_contracts),
                dimensions=tuple(shrunk_dims),
                filters=tuple(shrunk_filters),
                time_ranges=tuple(shrunk_times),
                result_entities=(),
                row_count=row_count,
                is_truncated=True,
                completeness_status="truncated" if row_count > 0 else "empty",
                unknown_items=tuple(shrunk_unknown),
            )
            if summary.char_size <= max_chars:
                break
            if shrunk_filters:
                shrunk_filters.pop()
            elif shrunk_times:
                shrunk_times.pop()
            elif shrunk_contracts:
                shrunk_contracts.pop()
            elif shrunk_unknown:
                shrunk_unknown.pop()
            elif len(shrunk_dims) > 1:
                shrunk_dims.pop()
            else:
                break
    return summary
