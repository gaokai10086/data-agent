"""指标语义层 V2.0：确定性的逻辑指标计算口径解析。

输入原始/改写问题、召回的指标元数据、Schema Linking 证据与显式分析维度，
输出可审计的已解析指标契约。解析过程不调用 LLM、Embedding 或数据库，也不
针对具体 Case ID 或金额硬编码。
"""
from __future__ import annotations

import re
from typing import Any

from app.core.meta.table_relation_cardinality import normalize_cardinality

_ORDER_INTENT_CUES = (
    "订单总支付",
    "订单支付金额",
    "订单支付总额",
    "订单实付",
    "订单总实付",
    "订单总金额",
    "订单的支付金额",
    "订单销售额",
    "订单销售金额",
    "订单成交金额",
    "整单支付",
    "整单金额",
    "每笔订单",
    "订单口径",
    "订单粒度",
)
_PRODUCT_INTENT_CUES = (
    "商品销售额",
    "商品销售金额",
    "商品本身的销售额",
    "商品自身",
    "商品口径",
    "商品粒度",
    "商品明细",
    "商品",
    "类目",
    "品牌",
    "品类",
    "货品",
)
_GENERIC_DIMENSION_LABELS = frozenset({"时间", "日期", "对象", "名称"})


def _normalize_text(value: Any) -> str:
    return str(value or "").strip().casefold()


def _is_cjk_only(text: str) -> bool:
    return bool(text) and all("\u4e00" <= char <= "\u9fff" for char in text)


def _alias_in_query(alias: str, query: str) -> bool:
    normalized_alias = _normalize_text(alias)
    normalized_query = _normalize_text(query)
    if not normalized_alias or not normalized_query or len(normalized_alias) < 2:
        return False
    if normalized_alias in normalized_query:
        return True
    if len(normalized_alias) >= 3 and _is_cjk_only(normalized_alias):
        search_from = 0
        matched: list[int] = []
        for char in normalized_alias:
            found = normalized_query.find(char, search_from)
            if found < 0:
                return False
            matched.append(found)
            search_from = found + 1
        if all(current - previous - 1 <= 2 for previous, current in zip(matched, matched[1:])):
            return True
    if len(normalized_alias) >= 3 and re.fullmatch(r"[a-z0-9_]+", normalized_alias):
        return bool(
            re.search(
                rf"(?<![a-z0-9_]){re.escape(normalized_alias)}(?![a-z0-9_])",
                normalized_query,
            )
        )
    return False


def _stable_unique(items: list[Any]) -> list[Any]:
    seen: set[Any] = set()
    result: list[Any] = []
    for item in items:
        if item in seen:
            continue
        seen.add(item)
        result.append(item)
    return result


def _column_ref(reference: Any, default_table: str = "") -> str:
    text = str(reference or "").strip()
    if not text:
        return ""
    if "." in text:
        table_name, column_name = text.split(".", 1)
        return f"{table_name.strip()}.{column_name.strip()}"
    return f"{str(default_table or '').strip()}.{text}"


def _normalize_filter(item: Any, fact_table: str) -> dict[str, Any] | None:
    if not isinstance(item, dict) or not item.get("column"):
        return None
    return {
        "column": _column_ref(item.get("column"), fact_table),
        "operator": str(item.get("operator") or "=").strip(),
        "value": item.get("value"),
    }


def _normalize_dimension(item: Any, fact_table: str) -> dict[str, Any] | None:
    if isinstance(item, str):
        item = {"column": item}
    if not isinstance(item, dict) or not item.get("column"):
        return None
    return {
        "column": _column_ref(item.get("column"), fact_table),
        "name": str(item.get("name") or "").strip() or None,
        "aliases": [str(alias).strip() for alias in (item.get("aliases") or []) if str(alias).strip()],
        "determines": [
            _column_ref(ref, fact_table) for ref in (item.get("determines") or []) if ref
        ],
    }


def _normalize_relation(item: Any) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    source_table = str(item.get("source_table") or "").strip()
    source_column = str(item.get("source_column") or "").strip()
    target_table = str(item.get("target_table") or "").strip()
    target_column = str(item.get("target_column") or "").strip()
    if not (source_table and source_column and target_table and target_column):
        return None
    return {
        "source_table": source_table,
        "source_column": source_column,
        "target_table": target_table,
        "target_column": target_column,
        "operator": str(item.get("operator") or "="),
    }


def _normalize_implementation(item: dict[str, Any], index: int = 0) -> dict[str, Any]:
    fact_table = str(item.get("fact_table") or "").strip()
    implementation_key = str(item.get("implementation_key") or f"implementation_{index + 1}").strip()
    measure_column = str(item.get("measure_column") or "").strip()
    filters = [
        normalized
        for normalized in (
            _normalize_filter(filter_item, fact_table)
            for filter_item in (item.get("filters") or [])
        )
        if normalized
    ]
    dimensions = [
        normalized
        for normalized in (
            _normalize_dimension(dim_item, fact_table)
            for dim_item in (item.get("supported_dimensions") or item.get("dimensions") or [])
        )
        if normalized
    ]
    required_columns = [
        _column_ref(reference, fact_table)
        for reference in (item.get("required_columns") or [])
        if reference
    ]
    relations = [
        normalized
        for normalized in (
            _normalize_relation(relation)
            for relation in (item.get("required_relations") or [])
        )
        if normalized
    ]
    return {
        "implementation_key": implementation_key,
        "description": str(item.get("description") or item.get("formula") or "").strip(),
        "grain": str(item.get("grain") or "").strip(),
        "fact_table": fact_table,
        "measure_column": measure_column,
        "measure_ref": _column_ref(measure_column, fact_table) if measure_column else "",
        "aggregation": str(item.get("aggregation") or "").strip().upper(),
        "formula": str(item.get("formula") or "").strip(),
        "supported_dimensions": dimensions,
        "time_column": _column_ref(item.get("time_column"), fact_table)
        if item.get("time_column") else "",
        "filters": filters,
        "required_columns": _stable_unique(required_columns),
        "required_relations": relations,
        "is_legacy": bool(item.get("is_legacy")),
    }


def normalize_metric_implementations(metric: dict[str, Any]) -> list[dict[str, Any]]:
    """把指标元数据归一化为口径列表；旧指标缺少 implementations 时回退单口径。"""
    raw_implementations = metric.get("implementations")
    if isinstance(raw_implementations, list) and raw_implementations:
        normalized = [
            _normalize_implementation(item, index)
            for index, item in enumerate(raw_implementations)
            if isinstance(item, dict)
        ]
        if normalized:
            return normalized

    fact_table = str(metric.get("fact_table") or "").strip()
    legacy = {
        "implementation_key": str(metric.get("default_implementation") or "legacy_default").strip(),
        "description": str(metric.get("description") or metric.get("formula") or "原有单口径指标").strip(),
        "grain": "legacy",
        "fact_table": fact_table,
        "measure_column": str(metric.get("measure_column") or "").strip(),
        "aggregation": str(metric.get("aggregation") or "").strip().upper(),
        "formula": str(metric.get("formula") or "").strip(),
        "supported_dimensions": list(metric.get("dimensions") or []),
        "time_column": metric.get("time_column"),
        "filters": list(metric.get("filters") or []),
        "required_columns": list(metric.get("relevant_columns") or []),
        "required_relations": [],
        "is_legacy": True,
    }
    return [_normalize_implementation(legacy)]


def _default_implementation_key(metric: dict[str, Any], implementations: list[dict[str, Any]]) -> str | None:
    default_key = str(metric.get("default_implementation") or "").strip()
    keys = [item["implementation_key"] for item in implementations]
    if default_key and default_key in keys:
        return default_key
    if len(implementations) == 1:
        return keys[0]
    return None


def _implementation_semantic_type(implementation: dict[str, Any]) -> str:
    if implementation.get("is_legacy"):
        return "legacy"
    grain = str(implementation.get("grain") or "").casefold()
    key = str(implementation.get("implementation_key") or "").casefold()
    fact_table = str(implementation.get("fact_table") or "").casefold()
    if fact_table == "fact_order_detail" or "detail" in grain or "product" in grain or "product" in key:
        return "product_level"
    if fact_table == "fact_order" or grain in {"order", "order_level", "fact_order"} or "order" in key:
        return "order_level"
    return "generic"


def _detect_intent(query_text: str) -> tuple[bool, bool]:
    order_intent = any(cue in query_text for cue in _ORDER_INTENT_CUES)
    product_intent = any(cue in query_text for cue in _PRODUCT_INTENT_CUES)
    return order_intent, product_intent


def _dimension_labels(
    dimension: dict[str, Any],
    schema_evidence: dict[str, Any] | None,
) -> list[str]:
    labels: list[str] = []
    if dimension.get("name"):
        labels.append(str(dimension["name"]))
    labels.extend(str(item) for item in dimension.get("aliases") or [])
    entry = ((schema_evidence or {}).get("columns") or {}).get(dimension["column"]) or {}
    labels.extend(str(item) for item in entry.get("alias") or [])
    if entry.get("column_name"):
        labels.append(str(entry["column_name"]))
    column_name = dimension["column"].split(".")[-1]
    if len(column_name) >= 3:
        labels.append(column_name)
    return _stable_unique(
        label for label in labels
        if len(label.strip()) >= 2 and label.strip() not in _GENERIC_DIMENSION_LABELS
    )


def _metric_explicitly_mentioned(metric: dict[str, Any], query_text: str) -> bool:
    normalized_query = _normalize_text(query_text)
    for term in [
        metric.get("name"),
        metric.get("metric_key"),
        *(metric.get("alias") or []),
    ]:
        term_text = _normalize_text(term)
        if len(term_text) >= 2 and term_text in normalized_query:
            return True
    return False


def _requested_dimensions(
    query_text: str,
    metric: dict[str, Any],
    implementations: list[dict[str, Any]],
    schema_evidence: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """只从已发布支持维度中识别用户显式分析维度，不把向量召回字段直接当维度。"""
    requested: dict[str, dict[str, Any]] = {}
    for implementation in implementations:
        for dimension in implementation.get("supported_dimensions") or []:
            ref = dimension["column"]
            if ref in requested:
                continue
            if any(_alias_in_query(label, query_text) for label in _dimension_labels(dimension, schema_evidence)):
                requested[ref] = {
                    "column": ref,
                    "name": dimension.get("name") or ref.split(".")[-1],
                    "aliases": list(dimension.get("aliases") or []),
                    "determines": list(dimension.get("determines") or []),
                }
    return [requested[key] for key in sorted(requested)]


def _candidate_record(
    implementation: dict[str, Any],
    *,
    compatible: bool,
    excluded_reason: str | None,
    selected: bool,
) -> dict[str, Any]:
    return {
        "implementation_key": implementation["implementation_key"],
        "description": implementation.get("description") or "",
        "grain": implementation.get("grain") or "",
        "fact_table": implementation.get("fact_table") or "",
        "measure_ref": implementation.get("measure_ref") or "",
        "aggregation": implementation.get("aggregation") or "",
        "semantic_type": _implementation_semantic_type(implementation),
        "compatible": compatible,
        "excluded_reason": excluded_reason,
        "selected": selected,
    }


def _resolve_one_metric(
    metric: dict[str, Any],
    *,
    query_text: str,
    schema_evidence: dict[str, Any] | None,
) -> dict[str, Any]:
    metric_key = str(metric.get("metric_key") or metric.get("name") or "")
    metric_name = str(metric.get("name") or metric_key)
    implementations = normalize_metric_implementations(metric)
    default_key = _default_implementation_key(metric, implementations)
    order_intent, product_intent = _detect_intent(query_text)
    requested_dimensions = _requested_dimensions(query_text, metric, implementations, schema_evidence)
    requested_refs = {item["column"] for item in requested_dimensions}

    candidates: list[dict[str, Any]] = []
    compatible: list[tuple[dict[str, Any], list[str]]] = []
    for implementation in implementations:
        reasons: list[str] = []
        semantic_type = _implementation_semantic_type(implementation)
        if not implementation.get("is_legacy"):
            supported_refs = {
                dimension["column"] for dimension in implementation.get("supported_dimensions") or []
            }
            unsupported_dimensions = sorted(requested_refs - supported_refs)
            if unsupported_dimensions:
                reasons.append("unsupported_dimension:" + ",".join(unsupported_dimensions))
            if order_intent:
                if semantic_type != "order_level":
                    reasons.append("explicit_order_level_intent")
            elif product_intent:
                if semantic_type != "product_level":
                    reasons.append("explicit_product_level_intent")
        # 只有唯一口径或兼容口径才可被选择，不把向量相似度作为业务口径依据。
        is_compatible = not reasons
        candidates.append(_candidate_record(
            implementation,
            compatible=is_compatible,
            excluded_reason=";".join(reasons) if reasons else None,
            selected=False,
        ))
        if is_compatible:
            compatible.append((implementation, reasons))

    selected: dict[str, Any] | None = None
    selection_rule = ""
    selection_reason = ""
    status = "resolved"
    warnings: list[str] = []

    if not implementations:
        status = "unsupported"
        selection_reason = "metric_missing_implementation_metadata"
    elif len(compatible) == 1:
        selected = compatible[0][0]
        selection_rule = "legacy_single_implementation" if selected.get("is_legacy") else "single_compatible_implementation"
        if selected.get("is_legacy"):
            selection_reason = "旧指标无 implementations，按原有单口径执行"
        else:
            reasons = []
            if order_intent:
                reasons.append("用户显式订单粒度意图")
            elif product_intent:
                reasons.append("用户显式商品/类目粒度意图")
            if requested_dimensions:
                reasons.append("分析维度=" + ",".join(sorted(requested_refs)))
            if not reasons:
                reasons.append("仅有一个兼容口径")
            selection_reason = "；".join(reasons)
    elif len(compatible) > 1:
        default_candidate = next(
            (item for item, _ in compatible if item["implementation_key"] == default_key),
            None,
        )
        if default_candidate is not None and default_key:
            selected = default_candidate
            selection_rule = "default_implementation"
            selection_reason = f"多个口径兼容，按已发布默认口径 {default_key} 选择"
        else:
            status = "ambiguous"
            selection_reason = "存在多个兼容口径，且缺少可用的默认口径规则"
    else:
        status = "unsupported"
        selection_reason = "没有与当前业务意图/分析维度兼容的指标计算口径"

    if selected is not None:
        for item in candidates:
            item["selected"] = item["implementation_key"] == selected["implementation_key"]
        implementation = selected
        measure_ref = implementation.get("measure_ref") or ""
        time_column = implementation.get("time_column") or ""
        required_columns = list(implementation.get("required_columns") or [])
        if measure_ref:
            required_columns.append(measure_ref)
        if time_column:
            required_columns.append(time_column)
        for filter_item in implementation.get("filters") or []:
            required_columns.append(filter_item["column"])
        for dimension_item in requested_dimensions:
            required_columns.append(dimension_item["column"])
        for relation in implementation.get("required_relations") or []:
            required_columns.extend([
                f"{relation['source_table']}.{relation['source_column']}",
                f"{relation['target_table']}.{relation['target_column']}",
            ])
        required_columns = _stable_unique(reference for reference in required_columns if reference)
        if not implementation.get("definition"):
            implementation["definition"] = implementation.get("description") or ""
        contract = {
            "metric_key": metric_key,
            "name": metric_name,
            "metric_description": str(metric.get("description") or ""),
            "implementation_key": implementation["implementation_key"],
            "definition": implementation.get("description") or "",
            "grain": implementation.get("grain") or "",
            "fact_table": implementation.get("fact_table") or "",
            "measure_column": implementation.get("measure_column") or "",
            "measure_ref": measure_ref,
            "aggregation": implementation.get("aggregation") or "",
            "formula": implementation.get("formula") or "",
            "dimensions": requested_dimensions,
            "requested_dimensions": sorted(requested_refs),
            "supported_dimensions": implementation.get("supported_dimensions") or [],
            "time_column": time_column,
            "filters": implementation.get("filters") or [],
            "required_columns": required_columns,
            "required_relations": implementation.get("required_relations") or [],
            "selection_rule": selection_rule,
            "selection_reason": selection_reason,
            "status": status,
            "candidates": candidates,
            "metadata_warnings": warnings,
            "semantic_intent": {
                "order_level": order_intent,
                "product_level": product_intent,
            },
        }
    else:
        contract = {
            "metric_key": metric_key,
            "name": metric_name,
            "metric_description": str(metric.get("description") or ""),
            "implementation_key": None,
            "definition": None,
            "grain": None,
            "fact_table": None,
            "measure_column": None,
            "measure_ref": None,
            "aggregation": None,
            "formula": None,
            "dimensions": requested_dimensions,
            "requested_dimensions": sorted(requested_refs),
            "supported_dimensions": [],
            "time_column": None,
            "filters": [],
            "required_columns": [],
            "required_relations": [],
            "selection_rule": selection_rule,
            "selection_reason": selection_reason,
            "status": status,
            "candidates": candidates,
            "metadata_warnings": warnings,
            "semantic_intent": {
                "order_level": order_intent,
                "product_level": product_intent,
            },
        }
    return contract


def resolve_metric_contracts(
    *,
    query: str,
    original_query: str = "",
    keywords: list[str] | None = None,
    metric_infos: list[dict[str, Any]] | None = None,
    schema_evidence: dict[str, Any] | None = None,
    table_infos: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """解析所有候选逻辑指标的计算口径，返回确定性、可追踪的契约。"""
    metric_infos = [item for item in (metric_infos or []) if isinstance(item, dict)]
    query_text = " ".join(
        part for part in (str(query or "").strip(), str(original_query or "").strip()) if part
    )
    mentioned_metrics = [
        metric for metric in metric_infos
        if _metric_explicitly_mentioned(metric, query_text)
    ]
    if mentioned_metrics:
        metric_infos = mentioned_metrics
    resolved_metrics: list[dict[str, Any]] = []
    for metric in metric_infos:
        resolved_metrics.append(_resolve_one_metric(
            metric,
            query_text=query_text,
            schema_evidence=schema_evidence,
        ))

    blocked = [item for item in resolved_metrics if item["status"] in {"unsupported", "ambiguous"}]
    if not resolved_metrics:
        overall_status = "no_metric"
        error = None
        warnings: list[str] = []
    elif blocked:
        overall_status = "blocked"
        details = [
            f"{item['metric_key']}:{item['status']}:{item['selection_reason']}"
            for item in blocked
        ]
        error = "指标口径无法可靠确定，停止生成猜测性 SQL：" + "；".join(details)
        warnings = details
    else:
        overall_status = "resolved"
        error = None
        warnings = [
            warning
            for item in resolved_metrics
            for warning in item.get("metadata_warnings") or []
        ]
    return {
        "status": overall_status,
        "resolved_metrics": resolved_metrics,
        "warnings": warnings,
        "error": error,
        "query": query,
        "original_query": original_query,
        "keywords": list(keywords or []),
    }


def build_effective_metric_info(metric: dict[str, Any], contract: dict[str, Any]) -> dict[str, Any]:
    """把逻辑指标与已选口径合并为供 Schema Linking / Prompt 使用的唯一指标定义。"""
    return {
        "name": metric.get("name") or contract.get("name") or "",
        "description": contract.get("definition") or metric.get("description") or "",
        "alias": list(metric.get("alias") or []),
        "metric_key": metric.get("metric_key") or contract.get("metric_key") or "",
        "formula": contract.get("formula") or "",
        "fact_table": contract.get("fact_table") or "",
        "measure_column": contract.get("measure_column") or "",
        "aggregation": contract.get("aggregation") or "",
        "time_column": contract.get("time_column") or "",
        "filters": list(contract.get("filters") or []),
        "dimensions": list(contract.get("dimensions") or []),
        "relevant_columns": list(contract.get("required_columns") or []),
        "implementation_key": contract.get("implementation_key"),
        "grain": contract.get("grain"),
        "required_relations": list(contract.get("required_relations") or []),
    }


def prompt_resolved_metrics_contract(resolved_metrics: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """裁剪为供 SQL 生成/纠错 Prompt 使用的契约（不暴露完整候选推导噪声）。"""
    contracts: list[dict[str, Any]] = []
    for contract in resolved_metrics or []:
        if not isinstance(contract, dict) or contract.get("status") != "resolved":
            continue
        contracts.append({
            "metric_key": contract.get("metric_key"),
            "name": contract.get("name"),
            "implementation_key": contract.get("implementation_key"),
            "definition": contract.get("definition"),
            "grain": contract.get("grain"),
            "fact_table": contract.get("fact_table"),
            "measure_column": contract.get("measure_column"),
            "measure_ref": contract.get("measure_ref"),
            "aggregation": contract.get("aggregation"),
            "formula": contract.get("formula"),
            "dimensions": [
                item.get("column") for item in contract.get("dimensions") or [] if item.get("column")
            ],
            "time_column": contract.get("time_column"),
            "filters": list(contract.get("filters") or []),
            "required_columns": list(contract.get("required_columns") or []),
            "required_relations": list(contract.get("required_relations") or []),
            "selection_reason": contract.get("selection_reason"),
        })
    return contracts
