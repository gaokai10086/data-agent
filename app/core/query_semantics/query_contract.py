"""Expected Query Contract 构建（SQL Semantic Validation V2.0）。

将用户问题中**明确表达**的时间、筛选、分组、排序、TopN 与历史固定实体约束
转化为确定性结构化契约，供生成 SQL、纠错与 Actual Contract 比对复用。

约束：
- 不调用 LLM / Embedding / 数据库；
- 不把向量召回字段或未在问题中表达的条件设为必需；
- 保留每条约束的来源、原始表达、明确性与歧义标记；
- 复杂/无法可靠解析的时间表达保守标记为 ambiguous/unknown，不构造虚假约束。
"""
from __future__ import annotations

import calendar
import re
from datetime import date, datetime, timedelta
from typing import Any

from app.agent.data_agent.schema_evidence import alias_in_query
from app.core.meta.metric_resolver import prompt_resolved_metrics_contract

CONTRACT_VERSION = "1.0"

_COMPARATIVE_WORDS = ("同比", "相比", "同期", "增长", "下降", "变化", "环比")
_ORDER_DIRECTIONS = {
    "从高到低": "DESC",
    "降序": "DESC",
    "倒序": "DESC",
    "从低到高": "ASC",
    "升序": "ASC",
    "正序": "ASC",
}
_CN_DIGITS = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
_TIME_BUCKET_PATTERNS = (
    (re.compile(r"每个?自然月|每个?月|按月|各(?:个)?月|月度|分月|月份维度"), "month"),
    (re.compile(r"每个?自然日|每天|按日|每日"), "day"),
    (re.compile(r"每个?季度|按季度|分季度|季度维度"), "quarter"),
)


def _norm(text: Any) -> str:
    return str(text or "").strip().casefold()


def _parse_cn_number(text: str) -> int | None:
    text = str(text or "").strip()
    if text.isdigit():
        return int(text)
    if not text or any(ch not in _CN_DIGITS for ch in text):
        return None
    if text == "十":
        return 10
    if "十" in text:
        left, _, right = text.partition("十")
        tens = _CN_DIGITS.get(left, 1) if left else 1
        ones = _CN_DIGITS.get(right, 0) if right else 0
        return tens * 10 + ones
    value = 0
    for ch in text:
        value = value * 10 + _CN_DIGITS[ch]
    return value


def _description_labels(description: str) -> list[str]:
    """从字段描述提取有限的业务短语作为别名补充（不把整段描述当标签）。"""
    labels: list[str] = []
    text = str(description or "").strip()
    if not text:
        return labels
    for pattern in (
        r"用于按([^，。；;]{2,18}?)(?:维度|进行|分析|分组)",
        r"用于([^，。；;]{2,12}?)(?:分析|统计|识别)",
        r"按([^，。；;]{2,16}?)(?:维度)?分析",
    ):
        for match in re.finditer(pattern, text):
            label = match.group(1).strip()
            if label and not any(word in label for word in ("字段", "记录", "标识", "表示")):
                labels.append(label)
    return labels


def _build_catalog(
    table_infos: list[dict[str, Any]] | None,
    resolved_metrics: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    columns: dict[str, dict[str, Any]] = {}
    for table in table_infos or []:
        table_name = str(table.get("name") or "").strip()
        if not table_name:
            continue
        for column in table.get("columns") or []:
            column_name = str(column.get("name") or "").strip()
            if not column_name:
                continue
            field = f"{table_name}.{column_name}"
            labels = []
            for alias in column.get("alias") or []:
                alias = str(alias or "").strip()
                if alias:
                    labels.append(alias)
            description = str(column.get("description") or "")
            labels.extend(_description_labels(description))
            if column_name:
                labels.append(column_name)
            examples = [str(item) for item in (column.get("examples") or []) if str(item or "").strip()]
            columns[field] = {
                "field": field,
                "table": table_name,
                "column": column_name,
                "role": str(column.get("role") or "dimension"),
                "description": description,
                "labels": list(dict.fromkeys(label for label in labels if len(label) >= 2 or re.search(r"[\u4e00-\u9fff]", label))),
                "examples": examples,
                "sources": ["table_infos"],
            }
    # resolved_metrics 提供已发布的维度别名（最高优先级，补充 Meta 可能有缺口的业务别名）。
    for contract in resolved_metrics or []:
        if not isinstance(contract, dict) or contract.get("status") not in {None, "resolved"}:
            continue
        for dimension in contract.get("dimensions") or []:
            if isinstance(dimension, str):
                dimension = {"column": dimension}
            if not isinstance(dimension, dict):
                continue
            field = str(dimension.get("column") or "").strip()
            if not field:
                continue
            entry = columns.setdefault(field, {
                "field": field,
                "table": field.split(".", 1)[0],
                "column": field.split(".", 1)[-1],
                "role": "dimension",
                "description": "",
                "labels": [],
                "examples": [],
                "sources": [],
            })
            entry["labels"] = list(dict.fromkeys([
                *(entry.get("labels") or []),
                str(dimension.get("name") or "").strip(),
                *[str(alias).strip() for alias in (dimension.get("aliases") or [])],
            ]))
            entry["labels"] = [label for label in entry["labels"] if label]
            if "resolved_metrics" not in entry["sources"]:
                entry["sources"].append("resolved_metrics")
    return {"columns": columns}


def _field_exists_in_schema(field: str, table_infos: list[dict[str, Any]] | None) -> bool:
    if "." not in field:
        return False
    table_name, column_name = field.split(".", 1)
    for table in table_infos or []:
        if str(table.get("name") or "") != table_name:
            continue
        return any(str(col.get("name") or "") == column_name for col in table.get("columns") or [])
    return False


def _choose_time_field(
    table_infos: list[dict[str, Any]] | None,
    resolved_metrics: list[dict[str, Any]] | None,
) -> str:
    for contract in resolved_metrics or []:
        if isinstance(contract, dict) and contract.get("status") == "resolved":
            time_ref = str(contract.get("time_column") or "").strip()
            if time_ref:
                return time_ref
    candidates: list[tuple[int, str]] = []
    for table in table_infos or []:
        table_name = str(table.get("name") or "").strip()
        for column in table.get("columns") or []:
            column_name = str(column.get("name") or "").strip()
            lowered = column_name.casefold()
            role = str(column.get("role") or "")
            if not (lowered.endswith("_time") or lowered.endswith("_date") or lowered in {"pay_time", "order_date"}):
                continue
            if role == "measure":
                continue
            score = 0
            if column_name.casefold() == "pay_time":
                score += 100
            if table_name == "fact_order":
                score += 20
            if "支付" in str(column.get("description") or "") or "支付" in " ".join(column.get("alias") or []):
                score += 30
            if any(word in lowered for word in ("cancel", "refund", "created", "opened", "register")):
                score -= 40
            candidates.append((score, f"{table_name}.{column_name}"))
    if not candidates:
        return ""
    candidates.sort(key=lambda item: (-item[0], item[1]))
    return candidates[0][1]


def _time_metadata(time_ranges: list[dict[str, Any]], region: str, matched: str) -> dict[str, Any]:
    return {
        "field": region,
        "matched_text": matched,
        "start": time_ranges[0] if time_ranges else None,
    }


def _add_year_range(year: int) -> tuple[str, str]:
    return f"{year:04d}-01-01", f"{year + 1:04d}-01-01"


def _month_range(year: int, month: int) -> tuple[str, str]:
    if month == 12:
        return f"{year:04d}-12-01", f"{year + 1:04d}-01-01"
    return f"{year:04d}-{month:02d}-01", f"{year:04d}-{month + 1:02d}-01"


def _quarter_range(year: int, quarter: int) -> tuple[str, str]:
    start_month = (quarter - 1) * 3 + 1
    end_month = start_month + 3
    start = f"{year:04d}-{start_month:02d}-01"
    if end_month > 12:
        end = f"{year + 1:04d}-01-01"
    else:
        end = f"{year:04d}-{end_month:02d}-01"
    return start, end


def _extract_time_ranges(
    query_text: str,
    time_field: str,
    date_info: dict[str, Any] | None,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], list[str], list[str]]:
    """返回 (单一 time_range, 全部候选 time_ranges, warnings, boundary_notes)。"""
    text = query_text or ""
    candidates: list[dict[str, Any]] = []
    consumed_spans: list[tuple[int, int]] = []

    # 1) 年+月（优先于年份）
    for match in re.finditer(r"(20\d{2})\s*年\s*(\d{1,2})\s*月", text):
        year, month = int(match.group(1)), int(match.group(2))
        if 1 <= month <= 12:
            start, end = _month_range(year, month)
            candidates.append({
                "field": time_field, "start": start, "end": end, "end_inclusive": False,
                "granularity": "month", "source": "query_text", "evidence": match.group(0),
                "required": True, "confidence": "explicit", "ambiguous": False,
            })
            consumed_spans.append(match.span())

    # 2) 年+季度（支持 Q1 / 第1季度）
    for match in re.finditer(r"(20\d{2})\s*年\s*(?:Q|第)?\s*([1-4一二三四])\s*(?:季度|季)?", text, flags=re.IGNORECASE):
        span = match.span()
        if any(start <= span[0] < end for start, end in consumed_spans):
            continue
        q_text = match.group(2)
        quarter = int(q_text) if q_text.isdigit() else _CN_DIGITS.get(q_text, 0)
        if 1 <= quarter <= 4:
            year = int(match.group(1))
            start, end = _quarter_range(year, quarter)
            candidates.append({
                "field": time_field, "start": start, "end": end, "end_inclusive": False,
                "granularity": "quarter", "source": "query_text", "evidence": match.group(0),
                "required": True, "confidence": "explicit", "ambiguous": False,
            })
            consumed_spans.append(span)

    # 3) 年份
    for match in re.finditer(r"(?<!\d)(20\d{2})\s*(?:年|年度|全年)", text):
        span = match.span()
        if any(start <= span[0] < end for start, end in consumed_spans):
            continue
        year = int(match.group(1))
        start, end = _add_year_range(year)
        candidates.append({
            "field": time_field, "start": start, "end": end, "end_inclusive": False,
            "granularity": "year", "source": "query_text", "evidence": match.group(0),
            "required": True, "confidence": "explicit", "ambiguous": False,
        })
        consumed_spans.append(span)

    # 4) 常见相对时间（使用 date_info；没有锚点时不猜测）
    today: date | None = None
    if isinstance(date_info, dict) and date_info.get("date"):
        try:
            today = datetime.strptime(str(date_info["date"]), "%Y-%m-%d").date()
        except ValueError:
            today = None
    if today is not None and not candidates:
        relative_specs = [
            (r"今年|本年度", "year", today.year),
            (r"去年|上一年度", "year", today.year - 1),
            (r"本月|这个月", "month", (today.year, today.month)),
            (r"上个月|上月", "prev_month", (today.year, today.month)),
        ]
        for pattern, kind, value in relative_specs:
            match = re.search(pattern, text)
            if not match:
                continue
            if kind == "year":
                start, end = _add_year_range(int(value))
                granularity = "year"
            elif kind == "month":
                start, end = _month_range(int(value[0]), int(value[1]))
                granularity = "month"
            else:
                year, month = int(value[0]), int(value[1]) - 1
                if month == 0:
                    year, month = year - 1, 12
                start, end = _month_range(year, month)
                granularity = "month"
            candidates.append({
                "field": time_field, "start": start, "end": end, "end_inclusive": False,
                "granularity": granularity, "source": "date_info", "evidence": match.group(0),
                "required": True, "confidence": "explicit", "ambiguous": False,
            })
            break
        recent = re.search(r"最近\s*(\d+)\s*天", text)
        if recent:
            days = max(1, int(recent.group(1)))
            start_date = today - timedelta(days=days - 1)
            end_date = today + timedelta(days=1)
            candidates.append({
                "field": time_field, "start": start_date.isoformat(), "end": end_date.isoformat(),
                "end_inclusive": False, "granularity": "day", "source": "date_info",
                "evidence": recent.group(0), "required": True, "confidence": "explicit", "ambiguous": False,
            })

    # 去重并保留出现顺序
    unique: list[dict[str, Any]] = []
    seen: set[tuple] = set()
    for item in candidates:
        key = (item["field"], item["start"], item["end"], item["granularity"])
        if key not in seen:
            seen.add(key)
            unique.append(item)
    warnings: list[str] = []
    boundaries: list[str] = []
    if not unique:
        # 存在含糊时间表达但无法可靠解析时显式记录，不构造虚假约束。
        if re.search(r"近年|最近一段时间|某年|某月|季度内|期间", text):
            boundaries.append("time_expression_unresolved")
        return None, [], warnings, boundaries
    comparative = any(word in text for word in _COMPARATIVE_WORDS)
    if comparative or len(unique) > 1:
        for item in unique:
            item = dict(item)
            item["required"] = False
            item["confidence"] = "ambiguous"
            item["ambiguous"] = True
            item["status"] = "ambiguous"
        unique = [dict(item, required=False, confidence="ambiguous", ambiguous=True, status="ambiguous") for item in unique]
        boundaries.append("comparative_or_multi_period_time_conservative")
        warnings.append("multiple_or_comparative_time_periods_not_forced")
        return None, unique, warnings, boundaries
    only = dict(unique[0])
    only["status"] = "explicit"
    return only, [only], warnings, boundaries


def _find_label_occurrences(text: str, catalog: dict[str, Any]) -> list[dict[str, Any]]:
    """返回按位置排序的最长、非重叠业务标签匹配。"""
    entries = [
        entry for entry in catalog["columns"].values()
        if entry.get("role") != "measure"
        and not str(entry.get("column") or "").casefold().endswith(("_time", "_date"))
    ]
    candidates: list[tuple[int, int, str, dict[str, Any]]] = []
    folded = text.casefold()
    for entry in entries:
        for label in entry.get("labels") or []:
            label_folded = _norm(label)
            if len(label_folded) < 2:
                continue
            start = 0
            while True:
                index = folded.find(label_folded, start)
                if index < 0:
                    break
                candidates.append((index, index + len(label_folded), str(label), entry))
                start = index + 1
    # 最长优先；同位置按字段名稳定排序
    candidates.sort(key=lambda item: (-(item[1] - item[0]), item[0], item[3]["field"], item[2]))
    chosen: list[dict[str, Any]] = []
    occupied: list[tuple[int, int]] = []
    for start, end, label, entry in candidates:
        if any(start < o_end and end > o_start for o_start, o_end in occupied):
            continue
        occupied.append((start, end))
        chosen.append({"start": start, "end": end, "label": label, "entry": entry})
    chosen.sort(key=lambda item: item["start"])
    return chosen


def _mask_spans(text: str, spans: list[tuple[int, int]]) -> str:
    chars = list(text)
    for start, end in spans:
        for index in range(max(0, start), min(len(chars), end)):
            chars[index] = " "
    return "".join(chars)


def _extract_filters(
    query_text: str,
    catalog: dict[str, Any],
    retrieved_values: list[dict[str, Any]] | None,
    table_infos: list[dict[str, Any]] | None,
) -> tuple[list[dict[str, Any]], list[str], list[str], list[tuple[int, int]]]:
    """提取明确业务值筛选。返回 filters, warnings, boundary_notes, masked_spans。"""
    filters: list[dict[str, Any]] = []
    warnings: list[str] = []
    boundaries: list[str] = []
    masked_spans: list[tuple[int, int]] = []
    seen: dict[str, dict[str, Any]] = {}

    def add_filter(field: str, value: str, evidence: str, source: str, span: tuple[int, int] | None = None):
        entry = catalog["columns"].get(field)
        if not entry:
            return
        value = str(value)
        if not value:
            return
        existing = seen.get(field)
        if existing:
            if value not in existing["values"]:
                existing["values"].append(value)
            if span:
                masked_spans.append(span)
            return
        item = {
            "field": field,
            "operator": "=",
            "values": [value],
            "source": source,
            "evidence": evidence,
            "matched_text": evidence,
            "required": True,
            "confidence": "explicit",
            "ambiguous": False,
        }
        seen[field] = item
        filters.append(item)
        if span:
            masked_spans.append(span)

    # 1) 显式值证据优先（ES/Meta 召回，带 table.column 与业务值）
    for value_item in retrieved_values or []:
        if not isinstance(value_item, dict):
            continue
        table_name = str(value_item.get("table_name") or "").strip()
        column_name = str(value_item.get("column_name") or "").strip()
        if not table_name or not column_name:
            continue
        field = f"{table_name}.{column_name}"
        entry = catalog["columns"].get(field)
        if entry is None or entry.get("role") == "measure":
            continue
        canonical = str(value_item.get("value") or "").strip()
        matched_text = str(value_item.get("matched_text") or canonical).strip() or canonical
        if not canonical or not matched_text:
            continue
        index = query_text.casefold().find(matched_text.casefold())
        if index < 0:
            if canonical and canonical.casefold() in query_text.casefold():
                matched_text = canonical
                index = query_text.casefold().find(canonical.casefold())
            else:
                continue
        span = (index, index + len(matched_text))
        add_filter(field, canonical, matched_text, "retrieved_value_evidence", span)

    # 2) 字段 examples 匹配（无 ES 证据时仍可识别明确枚举；多字段命中保持歧义不强制）
    for entry in sorted(catalog["columns"].values(), key=lambda item: item["field"]):
        if entry.get("role") == "measure":
            continue
        examples = entry.get("examples") or []
        if not examples or len(examples) > 30:
            continue
        for example in examples:
            if len(example) < 2:
                continue
            index = query_text.casefold().find(example.casefold())
            if index < 0:
                continue
            span = (index, index + len(example))
            if any(span[0] < end and span[1] > start for start, end in masked_spans):
                continue
            # 同名值可能出现在多个列（如城市），先收集候选再决定是否唯一。
            same_value_fields = []
            for other in catalog["columns"].values():
                if other.get("role") == "measure":
                    continue
                if example in (other.get("examples") or []):
                    same_value_fields.append(other["field"])
            if len(same_value_fields) > 1 and entry["field"] not in seen:
                if field_is_retrieved(entry["field"], retrieved_values):
                    add_filter(entry["field"], example, example, "column_examples", span)
                else:
                    note = f"ambiguous_filter_field:{example}:" + ",".join(sorted(same_value_fields))
                    if note not in warnings:
                        warnings.append(note)
                        boundaries.append(note)
                continue
            add_filter(entry["field"], example, example, "column_examples", span)

    for item in filters:
        if len(item["values"]) > 1:
            item["operator"] = "IN"
        if item["operator"] == "=":
            item["value"] = item["values"][0]
        else:
            item["value"] = list(item["values"])
        item["matched_text"] = "、".join(item["values"])
    # 保持字段顺序稳定（按首次出现或字段名）；按当前列表顺序即可。
    return filters, warnings, boundaries, masked_spans


def field_is_retrieved(field: str, retrieved_values: list[dict[str, Any]] | None) -> bool:
    return any(
        isinstance(item, dict)
        and f"{item.get('table_name')}.{item.get('column_name')}" == field
        for item in (retrieved_values or [])
    )


def _trigger_before(text: str, start: int) -> bool:
    prefix = text[max(0, start - 12):start]
    patterns = (
        r"各\s*$", r"各(?:个)?\s*$", r"每(?:个|一)?\s*$", r"不同\s*$", r"按\s*$", r"分(?:组|类|别)?\s*$",
        r"依\s*$", r"以\s*$",
        r"(?:排名|排行)\s*(?:前[一二三四五六七八九十\d]+(?:名|位|个)?|top\s*\d+)\s*的?\s*$",
        r"前[一二三四五六七八九十\d]+(?:名|位|个)?\s*的\s*$",
        r"top\s*\d+\s*(?:名|个)?\s*的?\s*$",
    )
    return any(re.search(pattern, prefix, flags=re.IGNORECASE) for pattern in patterns)


def _extract_group_by(
    query_text: str,
    masked_text: str,
    catalog: dict[str, Any],
    time_field: str,
) -> tuple[list[dict[str, Any]], list[str]]:
    group_by: list[dict[str, Any]] = []
    boundaries: list[str] = []
    seen_fields: set[str] = set()

    # 时间粒度分组（“每个自然月/按月/月度”等），只有明确表达才加入。
    for pattern, grain in _TIME_BUCKET_PATTERNS:
        match = pattern.search(query_text)
        if not match or not time_field:
            continue
        entry_field = time_field
        if entry_field not in seen_fields:
            seen_fields.add(entry_field)
            group_by.append({
                "kind": "time_bucket",
                "field": entry_field,
                "grain": grain,
                "source": "query_text",
                "evidence": match.group(0),
                "matched_text": match.group(0),
                "required": True,
                "confidence": "explicit",
                "ambiguous": False,
            })
        break

    for occurrence in _find_label_occurrences(masked_text, catalog):
        entry = occurrence["entry"]
        field = entry["field"]
        if field == time_field and field in seen_fields:
            continue
        if field in seen_fields:
            continue
        if not _trigger_before(masked_text, occurrence["start"]):
            continue
        seen_fields.add(field)
        group_by.append({
            "kind": "field",
            "field": field,
            "source": "query_text_dimension_match",
            "evidence": occurrence["label"],
            "matched_text": query_text[occurrence["start"]:occurrence["end"]],
            "required": True,
            "confidence": "explicit",
            "ambiguous": False,
        })
    return group_by, boundaries


def _resolve_order_item(
    item_text: str,
    catalog: dict[str, Any],
    resolved_contracts: list[dict[str, Any]],
) -> dict[str, Any] | None:
    text = str(item_text or "").strip()
    if not text:
        return None
    lowered = _norm(text)
    # 1) 已发布指标
    for contract in resolved_contracts:
        labels = [
            contract.get("name"), contract.get("metric_key"),
            *[str(alias) for alias in (contract.get("aliases") or [])],
        ]
        if any(label and (_norm(label) == lowered or _norm(label) in lowered or lowered in _norm(label)) for label in labels):
            measure_ref = contract.get("measure_ref") or (
                f"{contract.get('fact_table')}.{contract.get('measure_column')}" if contract.get("fact_table") and contract.get("measure_column") else ""
            )
            return {
                "kind": "metric",
                "metric_key": contract.get("metric_key"),
                "field": measure_ref,
                "aggregation": contract.get("aggregation"),
            }
    # 2) 业务维度标签
    matches = _find_label_occurrences(text, catalog)
    dim_matches = [match for match in matches if match["entry"].get("role") != "measure"]
    if dim_matches:
        longest = max(dim_matches, key=lambda match: match["end"] - match["start"])
        return {"kind": "field", "field": longest["entry"]["field"], "aggregation": None}
    # 3) 度量字段别名/名称（允许“销售额”匹配“商品销售额”等描述缩写）
    for entry in sorted(catalog["columns"].values(), key=lambda item: item["field"]):
        if entry.get("role") != "measure":
            continue
        labels = [entry.get("column"), *entry.get("labels", [])]
        if any(
            label
            and (
                _norm(label) == lowered
                or _norm(label) in lowered
                or (len(lowered) >= 3 and lowered in _norm(label))
            )
            for label in labels
        ):
            return {"kind": "field", "field": entry["field"], "aggregation": None}
    return None


def _extract_order_by(
    query_text: str,
    catalog: dict[str, Any],
    resolved_contracts: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[str]]:
    order_by: list[dict[str, Any]] = []
    boundaries: list[str] = []
    seen: set[tuple] = set()
    direction_matches = list(re.finditer("|".join(map(re.escape, _ORDER_DIRECTIONS)), query_text))
    previous_end = 0
    for match in direction_matches:
        direction = _ORDER_DIRECTIONS[match.group(0)]
        before = query_text[:match.start()]
        last_an = before.rfind("按")
        if last_an >= previous_end:
            segment_start = last_an + 1
        else:
            segment_start = previous_end
            # 取最近一个分隔符之后（避免把“请”等前缀带入）
            for delimiter in "，,。；;：:":
                pos = query_text.rfind(delimiter, segment_start, match.start())
                if pos >= segment_start:
                    segment_start = pos + 1
        segment = query_text[segment_start:match.start()]
        segment = re.sub(r"^(?:请|并|且|及|和|与|以|再|以及)+", "", segment.strip())
        segment = re.sub(r"^(?:按|并且|并)+", "", segment).strip()
        raw_items = [item.strip() for item in re.split(r"[、,，]|及|和|与|并", segment) if item.strip()]
        resolved_items = []
        for raw in raw_items:
            resolved = _resolve_order_item(raw, catalog, resolved_contracts)
            if resolved:
                resolved_items.append((raw, resolved))
            else:
                note = f"order_by_term_unresolved:{raw}"
                if note not in boundaries:
                    boundaries.append(note)
        def _is_measure_order_item(item: dict[str, Any]) -> bool:
            if item.get("kind") == "metric":
                return True
            field = str(item.get("field") or "").split(".")[-1].lower()
            return field.endswith(("_amount", "_quantity", "_qty", "_count"))

        has_measure = any(_is_measure_order_item(item) for _, item in resolved_items)
        has_dimension = any(not _is_measure_order_item(item) for _, item in resolved_items)
        for raw, resolved in resolved_items:
            item_direction = direction
            if direction == "DESC" and has_measure and has_dimension and not _is_measure_order_item(resolved):
                # “按大区、促销类型、销售额从高到低”：维度在度量前，常为分组展示顺序；
                # 不把“从高到低”强行绑定到维度（方向交语义校验按未指定处理）。
                item_direction = None
            key = (resolved.get("kind"), resolved.get("metric_key"), resolved.get("field"), item_direction)
            if key in seen:
                continue
            seen.add(key)
            entry = {
                **resolved,
                "direction": item_direction,
                "source": "query_text",
                "evidence": raw,
                "matched_text": match.group(0),
                "required": True,
                "confidence": "explicit",
                "ambiguous": False,
            }
            if item_direction is None:
                entry["direction_unspecified"] = True
            order_by.append(entry)
        previous_end = match.end()
    return order_by, boundaries


def _extract_top_n(
    query_text: str,
    group_by: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, list[str]]:
    match = re.search(
        r"(?:排名|排行)\s*前([零一二两三四五六七八九十\d]+)(?:名|位|个)?|前([零一二两三四五六七八九十\d]+)(?:名|位|个)?(?:的)?|\btop\s*(\d+)\b",
        query_text,
        flags=re.IGNORECASE,
    )
    if not match:
        return None, []
    raw_value = next(group for group in match.groups() if group)
    value = _parse_cn_number(raw_value)
    if not value or value <= 0:
        return None, ["topn_value_unresolved"]
    # 找到 TopN 后面的排名对象维度（例如“前三的一级类目”）
    target_field = None
    best_position = None
    search_start = match.end()
    tail = query_text[search_start:search_start + 24]
    for group in group_by:
        if group.get("kind") != "field":
            continue
        evidence = str(group.get("evidence") or "")
        if not evidence:
            continue
        position = tail.find(evidence)
        if position >= 0 and (best_position is None or position < best_position):
            best_position = position
            target_field = group["field"]
    partition_by = []
    for group in group_by:
        if group.get("kind") == "time_bucket":
            partition_by.append({"kind": "time_bucket", "field": group["field"], "grain": group["grain"]})
        elif group.get("kind") == "field" and group.get("field") != target_field:
            partition_by.append({"kind": "field", "field": group["field"]})
    scope = "group" if partition_by else "global"
    return {
        "value": value,
        "scope": scope,
        "partition_by": partition_by,
        "target_field": target_field,
        "source": "query_text",
        "evidence": match.group(0),
        "matched_text": query_text[match.start():match.end()],
        "required": True,
        "confidence": "explicit",
        "ambiguous": False,
        "tie_rule": "unspecified",
    }, []


def _map_referenced_entities(
    referenced_entities: list[dict[str, Any]] | None,
    catalog: dict[str, Any],
    preferred_fields: list[str] | None = None,
) -> tuple[list[dict[str, Any]], list[str], list[str]]:
    entities = [dict(item) for item in (referenced_entities or []) if isinstance(item, dict) and item]
    if not entities:
        return [], [], []
    key_to_field: dict[str, str] = {}
    ignored_keys: list[str] = []
    ambiguous_keys: list[str] = []
    all_keys = []
    for entity in entities:
        for key in entity:
            if key not in all_keys:
                all_keys.append(key)
    for key in all_keys:
        if key in {"row_index", "rank", "排名", "序号"}:
            ignored_keys.append(key)
            continue
        matches = []
        for entry in catalog["columns"].values():
            if entry.get("role") == "measure" or str(entry.get("column") or "").casefold().endswith(("_time", "_date", "id", "_sn", "_key")):
                continue
            labels = [entry.get("column"), *entry.get("labels", [])]
            if any(alias_in_query(str(key), str(label))[0] or (_norm(key) and _norm(key) in _norm(label)) for label in labels if label):
                matches.append(entry["field"])
        matches = sorted(set(matches))
        preferred = [field for field in matches if field in set(preferred_fields or [])]
        if len(preferred) == 1:
            key_to_field[key] = preferred[0]
        elif len(matches) == 1:
            key_to_field[key] = matches[0]
        elif len(matches) > 1:
            ambiguous_keys.append(key)
        else:
            ignored_keys.append(key)
    warnings: list[str] = []
    boundaries: list[str] = []
    if ambiguous_keys:
        boundaries.append("referenced_entity_key_ambiguous:" + ",".join(ambiguous_keys))
    if not key_to_field:
        boundaries.append("referenced_entities_not_mapped_to_dimension_fields")
        return [], warnings, boundaries
    normalized_rows = []
    for entity in entities:
        row = {}
        for key, field in key_to_field.items():
            if key in entity:
                row[field] = str(entity.get(key))
        if row:
            normalized_rows.append(row)
    # 去重并保留组合
    unique_rows = []
    seen = set()
    for row in normalized_rows:
        key = tuple(sorted(row.items()))
        if key not in seen:
            seen.add(key)
            unique_rows.append(row)
    return unique_rows, warnings, boundaries


def build_query_contract(
    *,
    original_query: str = "",
    rewritten_query: str = "",
    resolved_metrics: list[dict[str, Any]] | None = None,
    table_infos: list[dict[str, Any]] | None = None,
    retrieved_values: list[dict[str, Any]] | None = None,
    schema_evidence: dict[str, Any] | None = None,
    referenced_entities: list[dict[str, Any]] | None = None,
    referenced_turn_id: str | None = None,
    date_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """构建 Expected Contract；确定性、可审计、不调用 LLM/DB。"""
    query_text = str(rewritten_query or original_query or "").strip()
    original_text = str(original_query or query_text).strip()
    catalog = _build_catalog(table_infos, resolved_metrics)
    resolved_contracts = prompt_resolved_metrics_contract(resolved_metrics or [])
    warnings: list[str] = []
    boundaries: list[str] = []

    time_field = _choose_time_field(table_infos, resolved_metrics)
    filters, filter_warnings, filter_boundaries, filter_spans = _extract_filters(
        query_text, catalog, retrieved_values, table_infos
    )
    warnings.extend(filter_warnings)
    boundaries.extend(filter_boundaries)

    time_range, time_ranges, time_warnings, time_boundaries = _extract_time_ranges(
        query_text, time_field, date_info
    )
    warnings.extend(time_warnings)
    boundaries.extend(time_boundaries)
    if time_ranges and not time_field:
        for item in time_ranges:
            item["status"] = "unverified"
            item["required"] = False
            item["confidence"] = "unknown"
        boundaries.append("time_field_unknown")
        time_range = None

    masked_spans = list(filter_spans)
    # 掩码年份/季度/月份表达，避免它们与业务维度标签冲突（一般不会，但保证确定性）。
    for match in re.finditer(r"20\d{2}\s*年(?:\s*\d{1,2}\s*月)?", query_text):
        masked_spans.append(match.span())
    masked_query = _mask_spans(query_text, masked_spans)

    group_by, group_boundaries = _extract_group_by(query_text, masked_query, catalog, time_field)
    boundaries.extend(group_boundaries)
    order_by, order_boundaries = _extract_order_by(masked_query, catalog, resolved_contracts)
    boundaries.extend(order_boundaries)
    if not order_by and re.search(r"排序|排列|升序|降序|从高到低|从低到高", query_text):
        boundaries.append("order_by_direction_or_field_unresolved")
    top_n, topn_boundaries = _extract_top_n(query_text, group_by)
    boundaries.extend(topn_boundaries)
    entity_preferred_fields = [str(item.get("field")) for item in group_by if item.get("field")]
    for contract in resolved_contracts:
        for dimension in contract.get("dimensions") or []:
            if isinstance(dimension, str) and dimension not in entity_preferred_fields:
                entity_preferred_fields.append(dimension)
    mapped_entities, entity_warnings, entity_boundaries = _map_referenced_entities(
        referenced_entities,
        catalog,
        preferred_fields=entity_preferred_fields,
    )
    warnings.extend(entity_warnings)
    boundaries.extend(entity_boundaries)

    if mapped_entities:
        # 历史结果实体组合由 referenced_entities 校验；这些字段上的单值来源不再作为独立必需筛选，
        # 避免把固定组合误判成“全表统一 region=华北 且 category=手机数码”。
        entity_field_set = {
            str(field) for row in mapped_entities for field in row.keys()
        }
        for filter_item in filters:
            if str(filter_item.get("field")) in entity_field_set:
                filter_item["required"] = False
                filter_item["deferred_to_referenced_entities"] = True
        # 固定组合的维度应体现在最终输出粒度中（如 region + category 各组合一行），
        # 同时保持各字段组合绑定，而不是只按单个字段分组。
        existing_group_fields = {str(item.get("field")) for item in group_by if item.get("field")}
        entity_fields = []
        for row in mapped_entities:
            for field in row.keys():
                if field not in entity_fields:
                    entity_fields.append(field)
        for field in entity_fields:
            if field in existing_group_fields:
                continue
            group_by.append({
                "kind": "field",
                "field": field,
                "source": "referenced_entities",
                "evidence": field,
                "matched_text": field,
                "required": True,
                "confidence": "explicit",
                "ambiguous": False,
            })
            existing_group_fields.add(field)
    # 上一轮“排名前三”等描述只是历史结果说明；本轮原始问题若未明确要求排名/重排，
    # 不把改写问题中的历史排名描述升级为本轮必需 TopN 约束。
    original_asks_ranking = bool(re.search(
        r"排名|排行|前[零一二两三四五六七八九十\d]+(?:名|位|个)?|\btop\s*\d+\b|重新排|重排",
        original_text,
        flags=re.IGNORECASE,
    ))
    if not original_asks_ranking and top_n:
        top_n = None
        note = (
            "referenced_entity_historical_topn_not_required"
            if mapped_entities else "rewritten_historical_ranking_not_required"
        )
        if note not in boundaries:
            boundaries.append(note)

    metric_refs = [
        item.get("metric_key") for item in resolved_contracts if item.get("metric_key")
    ]
    # 显式冲突检测（同字段同时要求互斥筛选/排序方向等）
    ambiguous = False
    boundary_set = list(dict.fromkeys(boundaries))
    if any(note in {"comparative_or_multi_period_time_conservative", "time_expression_unresolved"} for note in boundary_set):
        # 复杂多周期/无法解析时间：整体保持可执行但标记 not_verified 边界
        pass
    if ambiguous:
        status = "ambiguous"
    elif metric_refs or filters or time_range or time_ranges or group_by or order_by or top_n or mapped_entities:
        status = "ready"
    else:
        status = "not_applicable"
    contract = {
        "version": CONTRACT_VERSION,
        "query_text": query_text,
        "original_query": original_text,
        "metric_refs": metric_refs,
        "group_by": group_by,
        "filters": filters,
        "time_range": time_range,
        "time_ranges": time_ranges,
        "order_by": order_by,
        "top_n": top_n,
        "referenced_entities": mapped_entities,
        "referenced_turn_id": referenced_turn_id,
        "status": status,
        "ambiguous": ambiguous,
        "warnings": list(dict.fromkeys(warnings)),
        "boundary_notes": boundary_set,
        "table_metadata_source": "table_infos + resolved_metrics(alias/dimensions)",
        "schema_evidence_summary": (schema_evidence or {}).get("summary") if isinstance(schema_evidence, dict) else None,
    }
    return contract


def prompt_query_contract(contract: dict[str, Any] | None) -> dict[str, Any]:
    """生成给 Generate SQL / Correct SQL 的紧凑契约视图。"""
    contract = contract or {}
    return {
        "status": contract.get("status"),
        "metric_refs": contract.get("metric_refs") or [],
        "group_by": [
            {key: item.get(key) for key in ("kind", "field", "grain", "required", "confidence", "evidence") if item.get(key) is not None}
            for item in (contract.get("group_by") or [])
        ],
        "filters": [
            {key: item.get(key) for key in ("field", "operator", "value", "required", "confidence", "evidence", "matched_text") if item.get(key) is not None}
            for item in (contract.get("filters") or [])
            if not item.get("deferred_to_referenced_entities")
        ],
        "time_range": contract.get("time_range"),
        "time_ranges": contract.get("time_ranges") or [],
        "order_by": [
            {key: item.get(key) for key in ("kind", "metric_key", "field", "aggregation", "direction", "required", "evidence") if item.get(key) is not None}
            for item in (contract.get("order_by") or [])
        ],
        "top_n": contract.get("top_n"),
        "referenced_entities": contract.get("referenced_entities") or [],
        "warnings": contract.get("warnings") or [],
        "boundary_notes": contract.get("boundary_notes") or [],
    }


def ensure_query_contract_from_state(state: dict[str, Any] | None) -> dict[str, Any]:
    """优先复用前置节点已构建的 Expected Contract；缺失时确定性补建（不调用 LLM/DB）。"""
    state = state or {}
    existing = state.get("query_contract")
    if isinstance(existing, dict):
        return existing
    return build_query_contract(
        original_query=state.get("original_query") or state.get("query") or "",
        rewritten_query=state.get("query") or "",
        resolved_metrics=state.get("resolved_metrics") or [],
        table_infos=state.get("table_infos") or [],
        retrieved_values=state.get("retrieved_values") or [],
        schema_evidence=state.get("schema_evidence"),
        referenced_entities=state.get("referenced_entities") or [],
        referenced_turn_id=state.get("referenced_turn_id"),
        date_info=state.get("date_info") or {},
    )
