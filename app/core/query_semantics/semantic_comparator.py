"""Expected Query Contract 与 Actual Query Contract 的确定性语义比对。

第一版覆盖：
- 时间范围（左闭右开归一化、date/datetime 边界、缩小/扩大、多周期保守）
- 业务筛选（字段、值集合、OR 扩大范围、缺失、额外限制）
- 分组维度（最终结果粒度、时间分桶）
- 排序（目标与方向、额外稳定次级排序允许）
- TopN（数量、全局/分组作用域、LIMIT/排名函数）
- 多轮历史引用实体组合（避免交叉匹配）

不调用 LLM/DB；无法可靠证明时返回 not_verified 或 ambiguous，不冒充 passed。
"""
from __future__ import annotations

import itertools
from datetime import datetime, timedelta
from typing import Any

_STATUS_ORDER = {"not_applicable": 0, "passed": 1, "not_verified": 2, "ambiguous": 3, "failed": 4}


def _norm_field(field: Any) -> str:
    return str(field or "").strip().strip("`").casefold()


def _norm_column(field: Any) -> str:
    text = _norm_field(field)
    return text.split(".")[-1] if "." in text else text


def _norm_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    text = str(value).strip()
    try:
        number = float(text)
        if text.lower() not in {"nan", "inf", "-inf"}:
            if number.is_integer():
                return str(int(number))
            return format(number, ".15g")
    except ValueError:
        pass
    return text.casefold()


def _values_equal(left: Any, right: Any) -> bool:
    return _norm_value(left) == _norm_value(right)


def _run_status(statuses: list[str]) -> str:
    if not statuses:
        return "not_applicable"
    if any(status == "failed" for status in statuses):
        return "failed"
    if any(status == "ambiguous" for status in statuses):
        return "ambiguous"
    if any(status == "not_verified" for status in statuses):
        return "not_verified"
    if all(status == "not_applicable" for status in statuses):
        return "not_applicable"
    return "passed"


def _error(
    error_type: str,
    *,
    status: str = "failed",
    expected: Any = None,
    actual: Any = None,
    field: str | None = None,
    repairable: bool = True,
    message: str = "",
    check: str = "",
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "error_type": error_type,
        "status": status,
        "expected": expected,
        "actual": actual,
        "field": field,
        "repairable": bool(repairable) and status == "failed",
        "message": message,
        "check": check,
        "details": details or {},
    }


def _table_column_types(table_infos: list[dict[str, Any]] | None) -> dict[str, str]:
    result: dict[str, str] = {}
    for table in table_infos or []:
        table_name = str(table.get("name") or "")
        for column in table.get("columns") or []:
            field = _norm_field(f"{table_name}.{column.get('name')}")
            result[field] = str(column.get("type") or "").casefold()
    return result


def _is_date_only_type(column_type: str) -> bool:
    lowered = (column_type or "").casefold()
    return lowered == "date" or lowered.startswith("date(") or lowered.startswith("date ")


def _is_datetime_type(column_type: str) -> bool:
    lowered = (column_type or "").casefold()
    return any(token in lowered for token in ("datetime", "timestamp", "time"))


# ---------------------------------------------------------------------------
# DNF 约束求值
# ---------------------------------------------------------------------------


def _predicate_groups(actual: dict[str, Any]) -> list[dict[str, Any]]:
    return [group for group in (actual.get("predicate_groups") or []) if group.get("dnf")]


def _atom_allowed_values(atom: dict[str, Any]) -> set[str] | None:
    if atom.get("unparsed"):
        return None
    if atom.get("type") != "comparison":
        return None
    operator = str(atom.get("operator") or "").upper()
    if operator in {"=", "IN"} and not atom.get("negated"):
        values = atom.get("values") or []
        return {_norm_value(value) for value in values}
    return None


def _clause_field_values(clause: list[dict[str, Any]], field: str) -> set[str] | None:
    """返回单个 DNF clause 对 field 的允许值集合；未约束或无法判定返回 None。"""
    allowed: set[str] | None = None
    for atom in clause:
        if _norm_field(atom.get("field")) != field:
            continue
        atom_values = _atom_allowed_values(atom)
        if atom_values is None:
            return None
        if allowed is None:
            allowed = set(atom_values)
        else:
            allowed &= atom_values
    return allowed


def _group_field_values(group: dict[str, Any], field: str) -> tuple[set[str] | None, bool]:
    """返回 (group 对 field 的保证允许值集合, 是否存在部分/不确定约束)。"""
    clauses = group.get("dnf") or []
    if not clauses:
        return None, False
    union: set[str] = set()
    partial = False
    for clause in clauses:
        values = _clause_field_values(clause, field)
        if values is None:
            # 检查 clause 是否提到 field 但无法规范成等值约束（如 != / 复杂函数）
            mentioned = any(_norm_field(atom.get("field")) == field for atom in clause)
            if mentioned:
                partial = True
            return None, partial
        union |= values
    return union, partial


def _actual_allowed_values(actual: dict[str, Any], field: str) -> tuple[set[str] | None, bool]:
    """跨多个谓词组（AND）计算 field 的最终允许值集合。"""
    allowed: set[str] | None = None
    partial = False
    for group in _predicate_groups(actual):
        group_values, group_partial = _group_field_values(group, field)
        partial = partial or group_partial
        if group_values is None:
            if group_partial:
                # 其他组可能约束 field，但这一组不能证明，整体无法保证
                pass
            continue
        if allowed is None:
            allowed = set(group_values)
        else:
            allowed &= group_values
    return allowed, partial


def _field_mentioned_in_predicates(actual: dict[str, Any], field: str) -> bool:
    for group in _predicate_groups(actual):
        for clause in group.get("dnf") or []:
            for atom in clause:
                if _norm_field(atom.get("field")) == field:
                    return True
    return False


# ---------------------------------------------------------------------------
# 时间范围解析与归一化
# ---------------------------------------------------------------------------


def _parse_datetime(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    text = text.replace("T", " ")
    for fmt in (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d",
        "%Y/%m/%d %H:%M:%S",
        "%Y/%m/%d",
        "%Y%m%d",
    ):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def _bound_from_atom(atom: dict[str, Any], column_type: str) -> tuple[dict[str, Any] | None, str | None]:
    """将时间比较原子转为 lower/upper bound，返回 (bound, boundary_note)。"""
    if atom.get("negated"):
        return None, "negated_time_predicate"
    if atom.get("unparsed"):
        return None, "unparsed_time_predicate"
    operator = str(atom.get("operator") or "").upper()
    values = atom.get("values") or []
    if operator == "BETWEEN" and len(values) >= 2:
        left, right = _parse_datetime(values[0]), _parse_datetime(values[1])
        if not left or not right:
            return None, "time_literal_unparsed"
        return {"lower": (left, True), "upper": (right, True)}, None
    if operator in {"=", "IN"} and len(values) == 1:
        value = _parse_datetime(values[0])
        if not value:
            return None, "time_literal_unparsed"
        return {"lower": (value, True), "upper": (value, True)}, None
    if operator in {">", ">=", "<", "<="} and len(values) == 1:
        value = _parse_datetime(values[0])
        if not value:
            return None, "time_literal_unparsed"
        inclusive = operator.endswith("=")
        if operator.startswith(">"):
            return {"lower": (value, inclusive)}, None
        return {"upper": (value, inclusive)}, None
    return None, "time_operator_unsupported"


def _merge_bounds(items: list[dict[str, Any]]) -> dict[str, Any]:
    lower = None
    upper = None
    for item in items:
        if item.get("lower"):
            value, inclusive = item["lower"]
            if lower is None:
                lower = (value, inclusive)
            else:
                if value > lower[0]:
                    lower = (value, inclusive)
                elif value == lower[0]:
                    lower = (value, lower[1] and inclusive)
        if item.get("upper"):
            value, inclusive = item["upper"]
            if upper is None:
                upper = (value, inclusive)
            else:
                if value < upper[0]:
                    upper = (value, inclusive)
                elif value == upper[0]:
                    upper = (value, upper[1] and inclusive)
    return {"lower": lower, "upper": upper}


def _combine_bounds_with_and(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
    lower = None
    lower_candidates = [item for item in (left.get("lower"), right.get("lower")) if item]
    if lower_candidates:
        lower = max(lower_candidates, key=lambda item: (item[0], not item[1]))
    upper = None
    upper_candidates = [item for item in (left.get("upper"), right.get("upper")) if item]
    if upper_candidates:
        upper = min(upper_candidates, key=lambda item: (item[0], item[1]))
    return {"lower": lower, "upper": upper}


def _combine_bounds_with_or(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any] | None:
    """OR 的两个分支都约束时，取较弱边界（保证所有分支满足的交集语义）。"""
    if left.get("lower") is None and left.get("upper") is None:
        return None
    if right.get("lower") is None and right.get("upper") is None:
        return None
    if left.get("lower") is None or right.get("lower") is None:
        lower = None
    else:
        lower = min((left["lower"], right["lower"]), key=lambda item: (item[0], item[1]))
    if left.get("upper") is None or right.get("upper") is None:
        upper = None
    else:
        upper = max((left["upper"], right["upper"]), key=lambda item: (item[0], not item[1]))
    if lower is None and upper is None:
        return None
    return {"lower": lower, "upper": upper}


def _year_month_interval(year_atoms: list[int], month_atoms: list[int]) -> tuple[dict[str, Any] | None, str | None]:
    if year_atoms:
        year = year_atoms[0]
        months = month_atoms if month_atoms else None
    else:
        year = None
        months = month_atoms
    if year is not None:
        if months:
            month = months[0]
            if not 1 <= month <= 12:
                return None, "invalid_month"
            start = datetime(year, month, 1)
            end = datetime(year + 1, 1, 1) if month == 12 else datetime(year, month + 1, 1)
            return {"lower": (start, True), "upper": (end, False)}, None
        return {"lower": (datetime(year, 1, 1), True), "upper": (datetime(year + 1, 1, 1), False)}, None
    return None, "month_without_year_not_equivalent_to_year_month_range"


def _clause_time_bounds(
    clause: list[dict[str, Any]],
    field: str,
    column_type: str,
) -> tuple[dict[str, Any] | None, list[str], bool]:
    """返回 (clause 对时间字段的边界（None 表示该分支无约束）, boundary_notes, mentioned)。"""
    items: list[dict[str, Any]] = []
    notes: list[str] = []
    mention = False
    year_atoms: list[int] = []
    month_atoms: list[int] = []
    for atom in clause:
        if _norm_field(atom.get("field")) != field:
            continue
        mention = True
        operator = str(atom.get("operator") or "").upper()
        values = atom.get("values") or []
        if operator.startswith("YEAR_"):
            if operator == "YEAR_=" and values:
                try:
                    year_atoms.append(int(float(values[0])))
                except (TypeError, ValueError):
                    notes.append("year_literal_unparsed")
                continue
            if operator in {"YEAR_>=", "YEAR_>", "YEAR_<=", "YEAR_<"} and values:
                try:
                    year = int(float(values[0]))
                except (TypeError, ValueError):
                    notes.append("year_literal_unparsed")
                    continue
                if operator == "YEAR_>=":
                    items.append({"lower": (datetime(year, 1, 1), True)})
                elif operator == "YEAR_>":
                    items.append({"lower": (datetime(year + 1, 1, 1), True)})
                elif operator == "YEAR_<=":
                    items.append({"upper": (datetime(year + 1, 1, 1), False)})
                else:
                    items.append({"upper": (datetime(year, 1, 1), False)})
                continue
            notes.append(f"time_operator_unsupported:{operator}")
            continue
        if operator.startswith("MONTH_"):
            if operator == "MONTH_=" and values:
                try:
                    month_atoms.append(int(float(values[0])))
                except (TypeError, ValueError):
                    notes.append("month_literal_unparsed")
                continue
            notes.append(f"time_operator_unsupported:{operator}")
            continue
        if operator in {"IS_NULL", "IS_NOT_NULL"}:
            continue
        bound, note = _bound_from_atom(atom, column_type)
        if note:
            notes.append(note)
            continue
        if bound:
            items.append(bound)
    if year_atoms or month_atoms:
        interval, note = _year_month_interval(year_atoms, month_atoms)
        if note:
            notes.append(note)
        if interval:
            items.append(interval)
    if not items:
        return None, notes, mention
    # 同一分支内时间谓词通常为 AND，取交集（更紧边界）
    bounds = items[0]
    for item in items[1:]:
        bounds = _combine_bounds_with_and(bounds, item)
    return bounds, notes, mention


def _extract_actual_time_bounds(
    actual: dict[str, Any],
    field: str,
    column_type: str,
) -> tuple[dict[str, Any] | None, list[str], bool]:
    groups = _predicate_groups(actual)
    overall: dict[str, Any] | None = None
    notes: list[str] = []
    mentioned = False
    for group in groups:
        clauses = group.get("dnf") or []
        clause_results = []
        group_mentioned = False
        missing_branch_without_time_mention = False
        pre_mentioned = any(
            _norm_field(atom.get("field")) == field
            for clause in clauses for atom in clause
        )
        for clause in clauses:
            bounds, clause_notes, clause_mentions = _clause_time_bounds(clause, field, column_type)
            notes.extend(clause_notes)
            mentioned = mentioned or clause_mentions
            group_mentioned = group_mentioned or clause_mentions
            if bounds is None:
                if clause_mentions:
                    # 分支提到时间字段但无法解析出完整边界
                    notes.append("time_constraint_branch_unparsed")
                elif pre_mentioned or group_mentioned or any(item is not None for item in clause_results):
                    missing_branch_without_time_mention = True
                clause_results.append(None)
                continue
            clause_results.append(bounds)
        if not clause_results or any(item is None for item in clause_results):
            # 该 group 至少一个 OR 分支不约束时间字段，group 不能保证时间范围
            if group_mentioned and missing_branch_without_time_mention:
                notes.append("time_constraint_missing_in_or_branch")
            continue
        group_bounds = clause_results[0]
        for item in clause_results[1:]:
            group_bounds = _combine_bounds_with_or(group_bounds, item)
            if group_bounds is None:
                break
        if group_bounds is None:
            continue
        overall = group_bounds if overall is None else _combine_bounds_with_and(overall, group_bounds)
    return overall, list(dict.fromkeys(notes)), mentioned


def _normalize_expected_interval(time_range: dict[str, Any]) -> tuple[datetime, datetime] | None:
    start = _parse_datetime(time_range.get("start"))
    end = _parse_datetime(time_range.get("end"))
    if not start or not end:
        return None
    return start, end


def _compare_time_bounds(
    expected_start: datetime,
    expected_end: datetime,
    bounds: dict[str, Any],
    column_type: str,
) -> tuple[str, str, list[str]]:
    """返回 (result, reason, boundary_notes)。result: passed/failed/not_verified。"""
    notes: list[str] = []
    lower = bounds.get("lower")
    upper = bounds.get("upper")
    if lower is None or upper is None:
        reason = "time_range_missing_lower_bound" if lower is None else "time_range_missing_upper_bound"
        return "failed", reason, notes

    # 归一化下界到 [start, inclusive] 形式（DATE 列上 > D 等价于 >= D+1）
    lower_dt, lower_inclusive = lower
    if not lower_inclusive:
        if _is_date_only_type(column_type):
            lower_dt = lower_dt + timedelta(days=1)
            lower_inclusive = True
        elif _is_datetime_type(column_type):
            # datetime 列 > 某时刻不等于 >=；与索取起点比较
            if lower_dt == expected_start:
                return "failed", "time_range_start_exclusive_at_expected_start", notes
            if lower_dt > expected_start:
                return "failed", "time_range_shrunk_start", notes
            return "failed", "time_range_expanded_start", notes
        else:
            if lower_dt == expected_start:
                notes.append("time_column_type_unknown_exclusive_lower")
                return "not_verified", "time_lower_exclusive_type_unknown", notes
            if lower_dt > expected_start:
                return "failed", "time_range_shrunk_start", notes
            return "failed", "time_range_expanded_start", notes

    if lower_dt > expected_start:
        return "failed", "time_range_shrunk_start", notes
    if lower_dt < expected_start:
        return "failed", "time_range_expanded_start", notes

    # 归一化上界到 end_exclusive
    upper_dt, upper_inclusive = upper
    if upper_inclusive:
        if _is_date_only_type(column_type):
            upper_dt = upper_dt + timedelta(days=1)
            upper_inclusive = False
        elif _is_datetime_type(column_type):
            if upper_dt >= expected_end:
                return "failed", "time_range_expanded_end", notes
            # 23:59:59 这类秒级末边界无法证明与次日 00:00 严格等价
            if upper_dt + timedelta(seconds=1) == expected_end:
                notes.append("datetime_inclusive_upper_precision_unknown")
                return "not_verified", "datetime_inclusive_upper_not_proven", notes
            return "failed", "time_range_shrunk_end", notes
        else:
            # 类型未知：DATE 列可证明，datetime 列不可；仅当用户写的是日期且为月份/年范围时保持保守
            if upper_dt + timedelta(days=1) == expected_end:
                notes.append("time_column_type_unknown_inclusive_upper")
                return "not_verified", "time_column_type_unknown_inclusive_upper", notes
            if upper_dt >= expected_end:
                return "failed", "time_range_expanded_end", notes
            return "failed", "time_range_shrunk_end", notes

    if upper_dt > expected_end:
        return "failed", "time_range_expanded_end", notes
    if upper_dt < expected_end:
        return "failed", "time_range_shrunk_end", notes
    return "passed", "", notes


def _check_time_range(
    expected: dict[str, Any],
    actual: dict[str, Any],
    table_infos: list[dict[str, Any]] | None,
) -> tuple[dict[str, Any], list[str]]:
    check: dict[str, Any] = {"status": "not_applicable", "errors": [], "details": {}, "boundary_notes": []}
    errors: list[dict[str, Any]] = []
    notes: list[str] = []
    time_range = expected.get("time_range")
    time_ranges = expected.get("time_ranges") or []
    contract_boundaries = set(expected.get("boundary_notes") or [])

    if not time_range and not time_ranges:
        if "time_expression_unresolved" in contract_boundaries:
            check["status"] = "not_verified"
            check["boundary_notes"].append("time_expression_unresolved")
        return check, []

    if not time_range:
        # 多周期或同比/环比：第一版保守不进行等价证明
        check["status"] = "not_verified"
        check["boundary_notes"].append("comparative_or_multi_period_time_conservative")
        check["details"]["time_ranges"] = time_ranges
        return check, ["comparative_or_multi_period_time_conservative"]

    field = _norm_field(time_range.get("field"))
    if not field:
        check["status"] = "not_verified"
        check["boundary_notes"].append("time_field_unknown")
        return check, ["time_field_unknown"]

    parsed = _normalize_expected_interval(time_range)
    if parsed is None:
        check["status"] = "not_verified"
        check["boundary_notes"].append("expected_time_range_unparsed")
        return check, ["expected_time_range_unparsed"]
    expected_start, expected_end = parsed
    expected_payload = {
        "field": time_range.get("field"),
        "start": expected_start.isoformat(sep=" "),
        "end": expected_end.isoformat(sep=" "),
        "end_inclusive": bool(time_range.get("end_inclusive")),
        "granularity": time_range.get("granularity"),
    }

    column_types = _table_column_types(table_infos)
    column_type = column_types.get(field, "")
    bounds, parse_notes, mentioned = _extract_actual_time_bounds(actual, field, column_type)
    notes.extend(parse_notes)

    # 如果目标时间字段没有约束，但 SQL 对其他时间字段做了范围筛选，报告时间字段错误
    if bounds is None:
        other_fields = []
        for group in _predicate_groups(actual):
            for clause in group.get("dnf") or []:
                for atom in clause:
                    atom_field = _norm_field(atom.get("field"))
                    if not atom_field or atom_field == field:
                        continue
                    if atom_field.endswith(("_time", "_date", "_at")) and atom.get("values"):
                        other_fields.append(atom.get("field"))
        if other_fields:
            unique_other = list(dict.fromkeys(other_fields))
            error = _error(
                "TIME_RANGE_MISMATCH", expected=expected_payload,
                actual={"field": unique_other[0], "time_bounds": None},
                field=str(unique_other[0]), check="time_range",
                message=f"用户要求时间字段 {field} 的范围，但 SQL 未约束该字段，而是约束了 {unique_other[0]}",
                details={"reason": "time_field_mismatch", "expected_field": field, "actual_fields": unique_other},
            )
            errors.append(error)
            check["status"] = "failed"
            check["errors"].append(error)
            return check, notes
        if "time_constraint_missing_in_or_branch" in parse_notes:
            error = _error(
                "TIME_RANGE_MISMATCH", expected=expected_payload,
                actual={"field": field, "time_bounds": None, "or_branch_without_time_filter": True},
                field=field, check="time_range",
                message="SQL 的 OR 条件中存在未限制时间范围的分支，扩大了时间结果范围",
                details={"reason": "time_range_or_expanded"},
            )
            errors.append(error)
            check["status"] = "failed"
            check["errors"].append(error)
            check["details"] = {"expected": expected_payload, "actual": None, "reason": "time_range_or_expanded"}
            return check, [note for note in notes if note != "time_constraint_missing_in_or_branch"]
        if mentioned or parse_notes:
            check["status"] = "not_verified"
            check["boundary_notes"].extend(notes or ["time_predicate_not_verified"])
            return check, notes
        error = _error(
            "TIME_RANGE_MISMATCH", expected=expected_payload, actual={"time_bounds": None},
            field=field, check="time_range",
            message="SQL 缺少用户要求的明确时间范围筛选",
            details={"reason": "time_filter_missing"},
        )
        errors.append(error)
        check["status"] = "failed"
        check["errors"].append(error)
        return check, notes

    actual_payload = {
        "field": field,
        "lower": bounds["lower"][0].isoformat(sep=" ") if bounds.get("lower") else None,
        "lower_inclusive": bounds["lower"][1] if bounds.get("lower") else None,
        "upper": bounds["upper"][0].isoformat(sep=" ") if bounds.get("upper") else None,
        "upper_inclusive": bounds["upper"][1] if bounds.get("upper") else None,
        "column_type": column_type or None,
    }
    result, reason, compare_notes = _compare_time_bounds(expected_start, expected_end, bounds, column_type)
    notes.extend(compare_notes)
    check["details"] = {"expected": expected_payload, "actual": actual_payload, "reason": reason or None}

    if result == "passed":
        check["status"] = "passed"
        if _is_datetime_type(column_type) and bounds.get("upper") and bounds["upper"][1]:
            notes.append("topn_or_time_boundary_not_strict")
    elif result == "not_verified":
        check["status"] = "not_verified"
        check["boundary_notes"].extend(notes or ["time_range_boundary_not_verified"])
        error = _error(
            "TIME_RANGE_MISMATCH", status="not_verified", expected=expected_payload, actual=actual_payload,
            field=field, repairable=False, check="time_range",
            message=f"时间范围无法可靠证明等价：{reason}", details={"reason": reason, "boundary_notes": notes},
        )
        check["errors"].append(error)
    else:
        check["status"] = "failed"
        detail_reason = reason
        error = _error(
            "TIME_RANGE_MISMATCH", expected=expected_payload, actual=actual_payload,
            field=field, check="time_range",
            message=f"时间范围与用户查询不一致：{detail_reason}",
            details={"reason": detail_reason, "column_type": column_type or None},
        )
        errors.append(error)
        check["errors"].append(error)

    # 额外时间字段限制：如果 SQL 另外限制了其他时间字段，标记为不可验证或额外限制
    for group in _predicate_groups(actual):
        for clause in group.get("dnf") or []:
            for atom in clause:
                atom_field = _norm_field(atom.get("field"))
                if atom_field and atom_field != field and atom_field.endswith(("_time", "_date", "_at")):
                    if atom.get("values") and atom_field not in {n.split(":")[-1] for n in notes}:
                        note = f"additional_time_field_constraint:{atom_field}"
                        if note not in notes:
                            notes.append(note)
    check["boundary_notes"].extend(n for n in notes if n.startswith("additional_time_field_constraint"))
    return check, notes


# ---------------------------------------------------------------------------
# 筛选约束
# ---------------------------------------------------------------------------


def _check_filters(
    expected: dict[str, Any],
    actual: dict[str, Any],
    allowed_extra_fields: set[str],
) -> tuple[dict[str, Any], list[str]]:
    check: dict[str, Any] = {"status": "not_applicable", "errors": [], "details": {}, "boundary_notes": []}
    notes: list[str] = []
    filters = [item for item in (expected.get("filters") or []) if isinstance(item, dict)]
    required_filters = [
        item for item in filters
        if item.get("required", True) and not item.get("ambiguous")
        and str(item.get("source") or "") != "retrieved_value_evidence_partial"
    ]
    actual_constraints: dict[str, Any] = {}
    if not required_filters:
        # 仍检测实际 SQL 是否加入了未经用户要求的明确维度限制（仅在 expected 为 ready 时）
        pass
    else:
        for filter_item in required_filters:
            field = _norm_field(filter_item.get("field"))
            expected_values = {
                _norm_value(value)
                for value in (
                    filter_item.get("values")
                    or ([filter_item.get("value")] if filter_item.get("value") is not None else [])
                )
                if str(value) != ""
            }
            expected_payload = {
                "field": filter_item.get("field"),
                "operator": filter_item.get("operator") or "=",
                "values": sorted(expected_values) if len(expected_values) > 1 else next(iter(expected_values), ""),
                "source": filter_item.get("source"),
                "evidence": filter_item.get("evidence"),
            }
            allowed, partial = _actual_allowed_values(actual, field)
            mentioned = _field_mentioned_in_predicates(actual, field)
            actual_constraints[field] = sorted(allowed) if allowed is not None else None
            if allowed is not None:
                if allowed == expected_values:
                    continue
                kind = "narrower" if allowed < expected_values else "expanded_or_wrong"
                error = _error(
                    "FILTER_VALUE_MISMATCH", expected=expected_payload,
                    actual={"field": filter_item.get("field"), "allowed_values": sorted(allowed)},
                    field=str(filter_item.get("field")), check="filters",
                    message=f"业务筛选值不一致（{kind}）：用户要求 {sorted(expected_values)}，SQL 为 {sorted(allowed)}",
                    details={"reason": kind, "expected_values": sorted(expected_values), "actual_values": sorted(allowed)},
                )
                check["errors"].append(error)
                continue
            # allowed is None
            if mentioned or partial:
                if partial:
                    check["status"] = "not_verified"
                    note = f"filter_predicate_not_verified:{filter_item.get('field')}"
                    notes.append(note)
                    check["boundary_notes"].append(note)
                    check["errors"].append(_error(
                        "FILTER_VALUE_MISMATCH", status="not_verified", expected=expected_payload,
                        actual={"field": filter_item.get("field"), "partial_or_complex": True},
                        field=str(filter_item.get("field")), repairable=False, check="filters",
                        message="筛选条件包含复杂布尔/否定表达式，无法可靠证明与用户约束等价",
                        details={"reason": "complex_boolean_filter_not_verified"},
                    ))
                    continue
                # 字段被提到但并非在所有 OR 分支中生效（典型：OR 扩大范围）
                partial_values = []
                for group in _predicate_groups(actual):
                    for clause in group.get("dnf") or []:
                        for atom in clause:
                            if _norm_field(atom.get("field")) == field and atom.get("values"):
                                partial_values.extend(atom.get("values") or [])
                error = _error(
                    "FILTER_VALUE_MISMATCH", expected=expected_payload,
                    actual={"field": filter_item.get("field"), "partial_values": sorted(set(map(_norm_value, partial_values)))},
                    field=str(filter_item.get("field")), check="filters",
                    message="SQL 的筛选条件未覆盖所有 OR 分支，OR 扩大了结果范围",
                    details={"reason": "or_expanded_scope", "partial_values": partial_values},
                )
                check["errors"].append(error)
            else:
                error = _error(
                    "REQUIRED_FILTER_MISSING", expected=expected_payload,
                    actual={"field": filter_item.get("field"), "allowed_values": None},
                    field=str(filter_item.get("field")), check="filters",
                    message=f"SQL 缺少用户明确要求的业务筛选：{filter_item.get('field')} = {expected_payload['values']}",
                    details={"reason": "required_filter_missing"},
                )
                check["errors"].append(error)

    # 额外限制检测：实际 SQL 对未要求维度列做了明确值限制（并在所有分支生效）
    dimension_fields = {_norm_field(field) for field in (actual.get("dimension_fields") or [])}
    expected_filter_fields = {
        _norm_field(item.get("field"))
        for item in filters
        if item.get("field")
    }
    entity_fields = {
        _norm_field(field)
        for row in (expected.get("referenced_entities") or []) if isinstance(row, dict)
        for field in row.keys()
    }
    time_field = _norm_field((expected.get("time_range") or {}).get("field"))
    allowed = set(allowed_extra_fields) | expected_filter_fields | entity_fields | ({time_field} if time_field else set())
    # 指标口径自带的固定过滤字段允许存在
    for metric in expected.get("_metric_contracts") or []:
        for filter_item in metric.get("filters") or []:
            column = filter_item.get("column") if isinstance(filter_item, dict) else None
            if column:
                allowed.add(_norm_field(column))
    extra_restrictions = []
    for field in sorted(dimension_fields - allowed):
        allowed_values, _partial = _actual_allowed_values(actual, field)
        if allowed_values is not None and allowed_values:
            # 排除恒定式（如 IN 空）或非限制性 null 判断
            extra_restrictions.append(field)
            error = _error(
                "UNEXPECTED_FILTER_RESTRICTION", expected={"field": field, "restriction": None},
                actual={"field": field, "allowed_values": sorted(allowed_values)},
                field=field, check="filters",
                message=f"SQL 添加了用户未要求的明确业务限制：{field} IN {sorted(allowed_values)}",
                details={"reason": "unexpected_filter_restriction", "actual_values": sorted(allowed_values)},
            )
            check["errors"].append(error)
    if extra_restrictions:
        check["details"]["unexpected_restrictions"] = extra_restrictions

    statuses = [error["status"] for error in check["errors"]]
    check["status"] = _run_status(statuses) if statuses else ("not_applicable" if not required_filters else "passed")
    if required_filters and not check["errors"]:
        check["status"] = "passed"
    check["details"]["required_filters"] = len(required_filters)
    check["details"]["actual_allowed_values"] = actual_constraints
    check["boundary_notes"].extend(note for note in notes if note not in check["boundary_notes"])
    return check, notes


# ---------------------------------------------------------------------------
# 分组维度
# ---------------------------------------------------------------------------


def _normalize_group_item(item: dict[str, Any]) -> tuple[str, str, str | None]:
    kind = str(item.get("kind") or "field")
    field = _norm_field(item.get("field"))
    if kind == "time_bucket":
        grain = str(item.get("grain") or "").casefold()
        if grain == "day":
            grain = "day"
        elif grain in {"month", "monthly"}:
            grain = "month"
        elif grain in {"quarter", "quarterly"}:
            grain = "quarter"
        elif grain in {"year", "yearly"}:
            grain = "year"
        return ("time_bucket", field, grain)
    return ("field", field, None)


def _display_group_item(kind: str, field: str, grain: str | None) -> dict[str, Any]:
    return {"kind": kind, "field": field, "grain": grain} if kind == "time_bucket" else {"kind": kind, "field": field}


def _check_group_by(expected: dict[str, Any], actual: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    check: dict[str, Any] = {"status": "not_applicable", "errors": [], "details": {}, "boundary_notes": []}
    notes: list[str] = []
    expected_items = [
        item for item in (expected.get("group_by") or [])
        if isinstance(item, dict) and item.get("required", True) and not item.get("ambiguous")
    ]
    actual_items = [item for item in (actual.get("group_by") or []) if isinstance(item, dict)]
    if not expected_items:
        return check, notes

    if any(item.get("kind") == "unresolved" for item in actual_items):
        check["status"] = "not_verified"
        check["boundary_notes"].append("unresolved_group_by_lineage")
        check["errors"].append(_error(
            "GROUP_BY_MISMATCH", status="not_verified",
            expected=[_normalize_group_item(item) for item in expected_items],
            actual=actual_items, field=None, repairable=False, check="group_by",
            message="SQL 分组字段血缘无法可靠解析",
            details={"reason": "unresolved_group_by_lineage"},
        ))
        return check, notes
    if "unresolved_group_by_lineage" in (actual.get("boundary_notes") or []):
        check["status"] = "not_verified"
        check["boundary_notes"].append("unresolved_group_by_lineage")
        return check, notes

    expected_set = {_normalize_group_item(item) for item in expected_items}
    actual_set = {_normalize_group_item(item) for item in actual_items}
    if expected_set == actual_set:
        check["status"] = "passed"
        check["details"] = {
            "expected": [list(item) for item in sorted(expected_set, key=str)],
            "actual": [list(item) for item in sorted(actual_set, key=str)],
        }
        return check, notes

    missing = sorted(expected_set - actual_set, key=str)
    extra = sorted(actual_set - expected_set, key=str)
    normalized_expected = [list(item) for item in sorted(expected_set, key=str)]
    normalized_actual = [list(item) for item in sorted(actual_set, key=str)]
    if missing:
        reason = "group_by_missing_or_wrong"
    elif extra:
        reason = "group_by_extra_dimension"
    else:
        reason = "group_by_mismatch"
    # 时间桶粒度不一致单独标注
    exp_buckets = {field: grain for kind, field, grain in expected_set if kind == "time_bucket"}
    act_buckets = {field: grain for kind, field, grain in actual_set if kind == "time_bucket"}
    for field, grain in exp_buckets.items():
        if field in act_buckets and act_buckets[field] != grain:
            reason = "time_bucket_grain_mismatch"
    check["status"] = "failed"
    check["details"] = {
        "expected": normalized_expected, "actual": normalized_actual,
        "missing": missing, "extra": extra, "reason": reason,
    }
    error = _error(
        "GROUP_BY_MISMATCH",
        expected={"group_by": normalized_expected},
        actual={"group_by": normalized_actual},
        field=missing[0][1] if missing else (extra[0][1] if extra else None),
        check="group_by",
        message=f"SQL 最终分析粒度与用户要求不一致：{reason}",
        details={"reason": reason, "missing": missing, "extra": extra},
    )
    check["errors"].append(error)
    return check, notes


# ---------------------------------------------------------------------------
# 排序
# ---------------------------------------------------------------------------


def _order_entry_matches(expected_item: dict[str, Any], actual_item: dict[str, Any]) -> bool:
    expected_kind = str(expected_item.get("kind") or "")
    expected_field = _norm_field(expected_item.get("field"))
    actual_kind = str(actual_item.get("kind") or "")
    actual_fields = {
        _norm_field(field)
        for field in (
            ([actual_item.get("field")] if actual_item.get("field") else [])
            + list(actual_item.get("fields") or [])
            + list(actual_item.get("measure_fields") or [])
        )
        if field
    }
    if expected_kind == "metric":
        if actual_kind not in {"measure", "expression", "field_or_expression", "field"}:
            return False
        if expected_field and expected_field not in actual_fields:
            return False
        return True
    # field / dimension
    if not expected_field:
        return False
    if expected_field in actual_fields:
        return actual_kind not in {"rank", "rank_alias"}
    # 时间桶排序：按 field 匹配
    if actual_kind == "time_bucket" and _norm_field(actual_item.get("field")) == expected_field:
        return True
    return False


def _check_order_by(expected: dict[str, Any], actual: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    check: dict[str, Any] = {"status": "not_applicable", "errors": [], "details": {}, "boundary_notes": []}
    notes: list[str] = []
    expected_items = [
        item for item in (expected.get("order_by") or [])
        if isinstance(item, dict) and item.get("required", True) and not item.get("ambiguous")
    ]
    actual_items = [item for item in (actual.get("order_by") or []) if isinstance(item, dict)]
    if not expected_items:
        return check, notes
    if any(str(item.get("kind") or "") == "unknown" for item in actual_items):
        check["status"] = "not_verified"
        check["boundary_notes"].append("order_by_expression_unresolved")
        check["errors"].append(_error(
            "ORDER_BY_MISMATCH", status="not_verified",
            expected=[dict(item) for item in expected_items], actual=actual_items,
            field=None, repairable=False, check="order_by",
            message="SQL ORDER BY 表达式无法可靠解析",
            details={"reason": "order_by_expression_unresolved"},
        ))
        return check, notes

    matched_indices: list[int] = []
    existing_errors: list[dict[str, Any]] = []
    for expected_item in expected_items:
        raw_direction = expected_item.get("direction")
        direction_unspecified = not raw_direction or str(raw_direction).upper() in {"NONE", "ANY", "UNSPECIFIED"}
        expected_direction = "ASC" if direction_unspecified else str(raw_direction).upper()
        expected_field = expected_item.get("field")
        # 优先匹配方向一致的条目；若只存在方向相反条目仍记录为目标存在但方向错误
        candidates = [
            (index, item) for index, item in enumerate(actual_items)
            if _order_entry_matches(expected_item, item)
        ]
        if not candidates:
            # 排序目标缺失：如果是指标名称被写成另一种表达式，保守区分未验证
            error = _error(
                "ORDER_BY_MISMATCH",
                expected={
                    "kind": expected_item.get("kind"), "field": expected_field,
                    "metric_key": expected_item.get("metric_key"), "direction": expected_direction,
                },
                actual=[{"direction": item.get("direction"), "kind": item.get("kind"), "fields": item.get("fields") or [item.get("field")]} for item in actual_items],
                field=expected_field, check="order_by",
                message=f"SQL 缺少用户要求的排序目标 {expected_field or expected_item.get('metric_key')}",
                details={"reason": "order_target_missing"},
            )
            existing_errors.append(error)
            continue
        if direction_unspecified:
            index, item = candidates[0]
            matched_indices.append(index)
            continue
        same_direction = [(index, item) for index, item in candidates if str(item.get("direction") or "ASC").upper() == expected_direction]
        if not same_direction:
            index, item = candidates[0]
            matched_indices.append(index)
            error = _error(
                "ORDER_DIRECTION_MISMATCH",
                expected={"field": expected_field, "direction": expected_direction},
                actual={"field": item.get("field") or (item.get("measure_fields") or item.get("fields") or [None])[0], "direction": item.get("direction")},
                field=expected_field or (item.get("field") or None), check="order_by",
                message=f"SQL 排序方向错误：用户要求 {expected_direction}，SQL 为 {item.get('direction')}",
                details={"reason": "direction_mismatch"},
            )
            existing_errors.append(error)
            continue
        index, item = same_direction[0]
        matched_indices.append(index)

    if existing_errors:
        check["status"] = "failed"
        check["errors"] = existing_errors
        check["details"] = {
            "expected": [dict(item) for item in expected_items],
            "actual": [{"direction": item.get("direction"), "kind": item.get("kind"), "field": item.get("field"), "fields": item.get("fields")} for item in actual_items],
        }
        return check, notes

    # 目标都存在且方向正确；检查是否有未匹配条目位于期望排序之前（会改变语义顺序）
    if matched_indices:
        first_expected_index = min(matched_indices)
        leading_extra = [
            item for index, item in enumerate(actual_items)
            if index < first_expected_index and index not in matched_indices
        ]
        if leading_extra:
            extra_desc = [{"kind": item.get("kind"), "field": item.get("field") or (item.get("fields") or [None])[0], "direction": item.get("direction")} for item in leading_extra]
            check["status"] = "failed"
            error = _error(
                "ORDER_BY_MISMATCH",
                expected=[{"kind": item.get("kind"), "field": item.get("field"), "direction": item.get("direction")} for item in expected_items],
                actual=extra_desc,
                field=leading_extra[0].get("field") or None, check="order_by",
                message="SQL 在用户要求的排序目标前增加了其他排序键，改变了结果顺序",
                details={"reason": "extra_leading_order_term", "extra_terms": extra_desc},
            )
            check["errors"].append(error)
            return check, notes
        if matched_indices != sorted(matched_indices):
            check["status"] = "failed"
            error = _error(
                "ORDER_BY_MISMATCH",
                expected=[{"kind": item.get("kind"), "field": item.get("field"), "direction": item.get("direction")} for item in expected_items],
                actual=[{"direction": item.get("direction"), "kind": item.get("kind"), "field": item.get("field") or (item.get("measure_fields") or item.get("fields") or [None])[0]} for item in actual_items],
                field=expected_items[0].get("field") if expected_items else None, check="order_by",
                message="SQL 排序键的相对顺序与用户要求不一致",
                details={"reason": "order_target_sequence_mismatch"},
            )
            check["errors"].append(error)
            return check, notes
        trailing_extra = [
            item for index, item in enumerate(actual_items)
            if index > max(matched_indices) and index not in matched_indices
        ]
        if trailing_extra:
            note = "extra_stable_tiebreaker_order_allowed"
            notes.append(note)
            check["boundary_notes"].append(note)
    check["status"] = "passed"
    check["details"] = {
        "expected": [dict(item) for item in expected_items],
        "actual": [{"direction": item.get("direction"), "kind": item.get("kind"), "field": item.get("field"), "fields": item.get("fields")} for item in actual_items],
    }
    return check, notes


# ---------------------------------------------------------------------------
# TopN
# ---------------------------------------------------------------------------


def _normalize_partition_item(item: dict[str, Any]) -> tuple[str, str, str | None]:
    kind = str(item.get("kind") or "field")
    field = _norm_field(item.get("field"))
    if kind == "time_bucket":
        return ("time_bucket", field, str(item.get("grain") or "").casefold() or None)
    return ("field", field, None)


def _check_top_n(expected: dict[str, Any], actual: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    check: dict[str, Any] = {"status": "not_applicable", "errors": [], "details": {}, "boundary_notes": []}
    notes: list[str] = []
    top_n = expected.get("top_n")
    if not isinstance(top_n, dict):
        if actual.get("limit") is not None or actual.get("topn"):
            note = "extra_topn_without_user_requirement"
            notes.append(note)
            check["boundary_notes"].append(note)
        return check, notes

    expected_value = top_n.get("value") or top_n.get("count")
    expected_scope = str(top_n.get("scope") or "global")
    expected_partition_raw = [
        item for item in (top_n.get("partition_by") or []) if isinstance(item, dict)
    ]
    expected_partition = sorted(
        {_normalize_partition_item(item) for item in expected_partition_raw},
        key=str,
    )
    candidates = [item for item in (actual.get("topn") or []) if isinstance(item, dict)]
    actual_limit = actual.get("limit")
    if not candidates and actual_limit is not None:
        candidates = [{"source": "limit", "scope": "global", "count": actual_limit, "function": "LIMIT", "partition_by": []}]

    if not candidates:
        check["status"] = "failed"
        error = _error(
            "TOPN_MISSING", expected={"value": expected_value, "scope": expected_scope, "partition_by": [list(item) for item in expected_partition]},
            actual={"topn": [], "limit": actual_limit},
            field=top_n.get("target_field"), check="top_n",
            message=f"SQL 缺少用户要求的 TopN 限制（{expected_scope} Top {expected_value}）",
            details={"reason": "topn_missing"},
        )
        check["errors"].append(error)
        return check, notes

    if any(item.get("kind") == "unresolved" for item in expected_partition_raw):
        check["status"] = "not_verified"
        check["boundary_notes"].append("topn_partition_unresolved")
        return check, notes

    matched = None
    mismatch_value = None
    mismatch_scope = None
    for candidate in candidates:
        candidate_scope = str(candidate.get("scope") or "global")
        candidate_partition = sorted(
            {_normalize_partition_item(item) for item in (candidate.get("partition_by") or []) if isinstance(item, dict)},
            key=str,
        )
        try:
            candidate_count = int(candidate.get("count"))
        except (TypeError, ValueError):
            candidate_count = None
        if candidate_scope != expected_scope:
            mismatch_scope = candidate
            continue
        if candidate_scope == "group" and candidate_partition != expected_partition:
            mismatch_scope = candidate
            continue
        if candidate_count != int(expected_value):
            mismatch_value = candidate
            continue
        matched = candidate
        break

    if matched is not None:
        check["status"] = "passed"
        if str(top_n.get("tie_rule") or "unspecified") == "unspecified":
            note = "topn_tie_rule_unspecified_not_forced"
            notes.append(note)
            check["boundary_notes"].append(note)
        check["details"] = {
            "expected": {"value": expected_value, "scope": expected_scope, "partition_by": [list(item) for item in expected_partition]},
            "actual": matched,
        }
        return check, notes

    if mismatch_scope is not None:
        check["status"] = "failed"
        error = _error(
            "TOPN_SCOPE_MISMATCH",
            expected={"scope": expected_scope, "partition_by": [list(item) for item in expected_partition]},
            actual={"scope": mismatch_scope.get("scope"), "partition_by": mismatch_scope.get("partition_by"), "count": mismatch_scope.get("count")},
            field=top_n.get("target_field"), check="top_n",
            message="SQL TopN 的作用域/分组分区与用户要求不一致",
            details={"reason": "topn_scope_mismatch"},
        )
        check["errors"].append(error)
        return check, notes
    if mismatch_value is not None:
        check["status"] = "failed"
        error = _error(
            "TOPN_VALUE_MISMATCH",
            expected={"value": expected_value, "scope": expected_scope},
            actual={"count": mismatch_value.get("count"), "source": mismatch_value.get("source"), "function": mismatch_value.get("function")},
            field=top_n.get("target_field"), check="top_n",
            message=f"SQL TopN 数量与用户要求不一致：用户要求 {expected_value}，SQL 为 {mismatch_value.get('count')}",
            details={"reason": "topn_value_mismatch"},
        )
        check["errors"].append(error)
        return check, notes

    check["status"] = "failed"
    check["errors"].append(_error(
        "TOPN_MISSING", expected={"value": expected_value, "scope": expected_scope}, actual={"topn": candidates},
        field=top_n.get("target_field"), check="top_n",
        message="SQL 未满足用户要求的 TopN", details={"reason": "topn_unmatched"},
    ))
    return check, notes


# ---------------------------------------------------------------------------
# 历史引用实体组合
# ---------------------------------------------------------------------------


def _all_dnf_clauses(actual: dict[str, Any], limit: int = 256) -> tuple[list[list[dict[str, Any]]], bool]:
    """将各谓词组（AND）的 DNF 做交叉合并，得到整体 DNF（OR 分支）。"""
    groups = _predicate_groups(actual)
    if not groups:
        return [[]], False
    combined: list[list[dict[str, Any]]] = [[]]
    truncated = False
    for group in groups:
        new_combined = []
        clauses = group.get("dnf") or []
        for left in combined:
            for right in clauses:
                new_combined.append(left + list(right))
                if len(new_combined) > limit:
                    return [], True
        combined = new_combined
    return combined, truncated


def _check_referenced_entities(expected: dict[str, Any], actual: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    check: dict[str, Any] = {"status": "not_applicable", "errors": [], "details": {}, "boundary_notes": []}
    notes: list[str] = []
    expected_rows = [row for row in (expected.get("referenced_entities") or []) if isinstance(row, dict) and row]
    if not expected_rows:
        return check, notes
    if "referenced_entity_key_ambiguous" in " ".join(expected.get("boundary_notes") or []) or any(
        str(note).startswith("referenced_entity_key_ambiguous") for note in expected.get("boundary_notes") or []
    ):
        check["status"] = "ambiguous"
        check["boundary_notes"].append("referenced_entity_key_ambiguous")
        check["errors"].append(_error(
            "REFERENCED_ENTITY_MISMATCH", status="ambiguous", expected=expected_rows, actual=None,
            field=None, repairable=False, check="referenced_entities",
            message="历史引用实体字段映射存在歧义，无法可靠验证",
            details={"reason": "referenced_entity_key_ambiguous"},
        ))
        return check, notes
    if "referenced_entities_not_mapped_to_dimension_fields" in (expected.get("boundary_notes") or []):
        check["status"] = "not_verified"
        check["boundary_notes"].append("referenced_entities_not_mapped_to_dimension_fields")
        check["errors"].append(_error(
            "REFERENCED_ENTITY_MISMATCH", status="not_verified", expected=expected_rows, actual=None,
            field=None, repairable=False, check="referenced_entities",
            message="历史引用实体无法映射到当前维度字段，未进行验证",
            details={"reason": "referenced_entities_not_mapped_to_dimension_fields"},
        ))
        return check, notes

    # 统一字段集合（仅使用所有行均存在的字段）
    fields = sorted({_norm_field(field) for row in expected_rows for field in row})
    if not fields:
        check["status"] = "not_verified"
        return check, notes
    normalized_expected_rows: list[dict[str, str]] = []
    for row in expected_rows:
        normalized = {_norm_field(field): _norm_value(value) for field, value in row.items()}
        if normalized and normalized not in normalized_expected_rows:
            normalized_expected_rows.append(normalized)
    # 只保留字段完整的行；若行字段集合不同，保守按共同字段比较
    common_fields = sorted(
        set.intersection(*[{_norm_field(field) for field in row} for row in expected_rows])
    )
    if not common_fields:
        check["status"] = "not_verified"
        check["boundary_notes"].append("referenced_entities_fields_inconsistent")
        return check, notes

    expected_combos = {tuple(sorted((field, row[field]) for field in common_fields)) for row in normalized_expected_rows}

    clauses, truncated = _all_dnf_clauses(actual)
    if truncated:
        check["status"] = "not_verified"
        check["boundary_notes"].append("referenced_entity_boolean_too_complex")
        check["errors"].append(_error(
            "REFERENCED_ENTITY_MISMATCH", status="not_verified", expected=expected_rows, actual=None,
            field=None, repairable=False, check="referenced_entities",
            message="SQL 布尔条件组合过于复杂，无法可靠验证引用实体组合",
            details={"reason": "referenced_entity_boolean_too_complex"},
        ))
        return check, notes

    actual_combos: set[tuple[tuple[str, str], ...]] = set()
    uncovered = True
    unparsed_entity_branch = False
    for clause in clauses:
        tuple_atoms = [
            atom for atom in clause
            if atom.get("type") == "tuple_in"
            and {_norm_field(field) for field in atom.get("fields") or []} == set(common_fields)
        ]
        if tuple_atoms:
            atom = tuple_atoms[0]
            if atom.get("unparsed"):
                unparsed_entity_branch = True
                continue
            field_order = [_norm_field(field) for field in atom.get("fields") or []]
            for row in atom.get("rows") or []:
                row_map = {
                    field: _norm_value(row[index])
                    for index, field in enumerate(field_order)
                    if index < len(row)
                }
                if len(row_map) == len(common_fields):
                    actual_combos.add(tuple(sorted(row_map.items())))
            uncovered = False
            continue
        clause_combo = {}
        clause_ok = True
        for field in common_fields:
            values = _clause_field_values(clause, field)
            if values is None:
                clause_ok = False
                break
            if len(values) != 1:
                # IN 多个值或未约束：可能扩大组合
                clause_ok = False
                break
            clause_combo[field] = next(iter(values))
        if clause_ok:
            actual_combos.add(tuple(sorted(clause_combo.items())))
            uncovered = False
        else:
            # 如果分支中完全没有提到这些字段，视为未限定组合（失败方向）
            mentioned_any = any(
                _norm_field(atom.get("field")) in common_fields for atom in clause
            )
            if mentioned_any:
                # 字段被提到但不是一个等值/单值 IN，属于部分/复杂约束
                pass
            # 任意分支无完整组合约束，说明 SQL 结果可能包含非引用实体组合
            uncovered = True

    if unparsed_entity_branch and not actual_combos:
        check["status"] = "not_verified"
        check["boundary_notes"].append("referenced_entity_tuple_predicate_unparsed")
        check["errors"].append(_error(
            "REFERENCED_ENTITY_MISMATCH", status="not_verified", expected=expected_rows, actual=None,
            field=None, repairable=False, check="referenced_entities",
            message="历史引用实体条件包含未可靠解析的元组/复合谓词",
            details={"reason": "referenced_entity_tuple_predicate_unparsed"},
        ))
        return check, notes

    # 每个分支都必须精确限定到某个引用实体组合，且实际精确组合集合应与引用实体一致
    if uncovered or not actual_combos:
        check["status"] = "failed"
        error = _error(
            "REFERENCED_ENTITY_MISMATCH",
            expected=[dict(row) for row in expected_rows],
            actual={"combinations": [dict(combo) for combo in sorted(actual_combos)]},
            field=common_fields[0] if common_fields else None, check="referenced_entities",
            message="SQL 未在所有条件分支中完整限定历史引用实体组合，存在扩大或交叉匹配",
            details={"reason": "referenced_entity_combination_not_strict"},
        )
        check["errors"].append(error)
        return check, notes
    if actual_combos != expected_combos:
        check["status"] = "failed"
        missing = sorted(expected_combos - actual_combos)
        extra = sorted(actual_combos - expected_combos)
        error = _error(
            "REFERENCED_ENTITY_MISMATCH",
            expected=[dict(row) for row in expected_rows],
            actual={"combinations": [dict(combo) for combo in sorted(actual_combos)]},
            field=common_fields[0] if common_fields else None, check="referenced_entities",
            message="SQL 限定的历史引用实体组合与用户继承的结果实体不一致",
            details={
                "reason": "combination_mismatch_or_cross_product",
                "missing": [[list(item) for item in combo] for combo in missing],
                "extra": [[list(item) for item in combo] for combo in extra],
            },
        )
        check["errors"].append(error)
        return check, notes

    check["status"] = "passed"
    check["details"] = {
        "expected": [dict(row) for row in expected_rows],
        "actual_combinations": [dict(combo) for combo in sorted(actual_combos)],
    }
    return check, notes


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------


def compare_query_semantics(
    expected_contract: dict[str, Any] | None,
    actual_contract: dict[str, Any] | None,
    *,
    table_infos: list[dict[str, Any]] | None = None,
    resolved_metrics: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """确定性比较 Expected Contract 与 Actual Contract。"""
    expected = dict(expected_contract or {})
    actual = dict(actual_contract or {})
    # 允许指标固定过滤字段
    if resolved_metrics:
        expected["_metric_contracts"] = [
            item for item in resolved_metrics
            if isinstance(item, dict) and item.get("status") == "resolved"
        ]
    warnings: list[str] = []
    boundary_notes: list[str] = list(dict.fromkeys((expected.get("boundary_notes") or []) + (actual.get("boundary_notes") or [])))
    if not expected or expected.get("status") in {None, "not_applicable"}:
        return {
            "version": "1.0",
            "status": "not_applicable",
            "comparator_status": "not_applicable",
            "checks": {},
            "errors": [],
            "warnings": warnings,
            "boundary_notes": boundary_notes,
            "fixable": False,
            "requires_clarification": False,
        }
    if actual.get("status") != "parsed":
        parse_error = _error(
            "QUERY_CONTRACT_PARSE_FAILED", status="not_verified", expected={"contract_status": expected.get("status")},
            actual={"actual_status": actual.get("status")}, field=None, repairable=False,
            message="SQL 结构解析失败，无法进行查询语义校验",
            details={"boundary_notes": actual.get("boundary_notes") or []},
        )
        return {
            "version": "1.0",
            "status": "not_verified",
            "comparator_status": "not_verified",
            "checks": {},
            "errors": [],
            "not_verified_errors": [parse_error],
            "ambiguous_errors": [],
            "all_errors": [parse_error],
            "warnings": warnings,
            "boundary_notes": list(dict.fromkeys(boundary_notes + (actual.get("boundary_notes") or []))),
            "fixable": False,
            "requires_clarification": False,
            "constraint_coverage": {
                "checked": [], "verified": [], "not_verified": [], "failed": [],
            },
        }

    if expected.get("status") == "ambiguous" or expected.get("ambiguous"):
        # 用户意图存在未消除歧义：不能猜测，安全失败/澄清
        return {
            "version": "1.0",
            "status": "ambiguous",
            "comparator_status": "ambiguous",
            "checks": {},
            "errors": [_error(
                "QUERY_CONTRACT_AMBIGUOUS", status="ambiguous",
                expected={"warnings": expected.get("warnings") or [], "boundary_notes": expected.get("boundary_notes") or []},
                actual=None, field=None, repairable=False,
                message="用户查询契约存在歧义，需要澄清而不能反复纠错猜测",
                details={"warnings": expected.get("warnings") or []},
            )],
            "warnings": warnings,
            "boundary_notes": boundary_notes,
            "fixable": False,
            "requires_clarification": True,
        }

    allowed_extra_fields: set[str] = set()
    for metric in expected.get("_metric_contracts") or []:
        time_column = metric.get("time_column")
        if time_column:
            allowed_extra_fields.add(_norm_field(time_column))
        for filter_item in metric.get("filters") or []:
            if isinstance(filter_item, dict) and filter_item.get("column"):
                allowed_extra_fields.add(_norm_field(filter_item["column"]))

    checks: dict[str, Any] = {}
    time_check, time_notes = _check_time_range(expected, actual, table_infos)
    filter_check, filter_notes = _check_filters(expected, actual, allowed_extra_fields)
    group_check, group_notes = _check_group_by(expected, actual)
    order_check, order_notes = _check_order_by(expected, actual)
    topn_check, topn_notes = _check_top_n(expected, actual)
    entity_check, entity_notes = _check_referenced_entities(expected, actual)

    checks = {
        "time_range": time_check,
        "filters": filter_check,
        "group_by": group_check,
        "order_by": order_check,
        "top_n": topn_check,
        "referenced_entities": entity_check,
    }
    all_check_statuses = [check["status"] for check in checks.values()]
    overall_status = _run_status(all_check_statuses)
    all_errors = [error for check in checks.values() for error in check.get("errors") or []]
    # 仅 failed 错误参与自动纠错；not_verified / ambiguous 明确保留状态但不冒充通过
    failed_errors = [error for error in all_errors if error.get("status") == "failed"]
    not_verified_errors = [error for error in all_errors if error.get("status") == "not_verified"]
    ambiguous_errors = [error for error in all_errors if error.get("status") == "ambiguous"]
    if overall_status == "failed":
        fixable = bool(failed_errors) and all(error.get("repairable") for error in failed_errors)
    else:
        fixable = False
    for check in checks.values():
        boundary = check.get("boundary_notes") or []
        if boundary:
            boundary_notes.extend(boundary)

    checked_constraints = {
        "time_range": bool(expected.get("time_range")),
        "filters": bool([item for item in expected.get("filters") or [] if item.get("required", True)]),
        "group_by": bool([item for item in expected.get("group_by") or [] if item.get("required", True)]),
        "order_by": bool([item for item in expected.get("order_by") or [] if item.get("required", True)]),
        "top_n": bool(expected.get("top_n")),
        "referenced_entities": bool(expected.get("referenced_entities")),
    }
    verified_constraints = {
        key: value and checks[key]["status"] == "passed"
        for key, value in checked_constraints.items()
    }
    return {
        "version": "1.0",
        "status": overall_status,
        "comparator_status": overall_status,
        "checks": checks,
        "errors": failed_errors,
        "not_verified_errors": not_verified_errors,
        "ambiguous_errors": ambiguous_errors,
        "all_errors": all_errors,
        "warnings": list(dict.fromkeys(warnings + (expected.get("warnings") or []))),
        "boundary_notes": list(dict.fromkeys(boundary_notes)),
        "fixable": fixable,
        "requires_clarification": bool(ambiguous_errors) or expected.get("status") == "ambiguous",
        "constraint_coverage": {
            "checked": [key for key, value in checked_constraints.items() if value],
            "verified": [key for key, value in verified_constraints.items() if value],
            "not_verified": [
                key for key, value in checked_constraints.items()
                if value and checks[key]["status"] == "not_verified"
            ],
            "failed": [
                key for key, value in checked_constraints.items()
                if value and checks[key]["status"] == "failed"
            ],
        },
    }
