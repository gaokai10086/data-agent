"""Actual Query Contract 提取（复用 SQL Semantic Validator 的解析能力）。

从已经解析的 SQL AST 提取最终结果集的时间范围、业务筛选、分组粒度、排序、
TopN 与固定实体组合。仅分析最终输出可达的查询块，避免把未使用 CTE 或无关子查询
中的条件误当成最终约束。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.service.sql_semantic_validator import (
    KEYWORDS,
    SQLParseUnsupported,
    ParsedSql,
    QueryBlock,
    SqlSemanticAnalyzer,
    Token,
    _matching_paren,
    _split_top_level,
    _upper,
    parse_sql_structure,
)

_RANK_FUNCTIONS = frozenset({"ROW_NUMBER", "RANK", "DENSE_RANK"})
_COMPARISON_OPERATORS = frozenset({"=", "!=", "<>", ">", ">=", "<", "<="})
_REVERSE_OPERATORS = {"=": "=", "!=": "!=", "<>": "<>", ">": "<", ">=": "<=", "<": ">", "<=": ">="}
_TIME_FUNCTIONS = frozenset({"DATE_FORMAT", "YEAR", "MONTH", "DAY", "DATE", "DATE_FORMAT"})


@dataclass
class ResolvedColumn:
    field: str | None
    column: str
    refs: list[str]
    rank_alias: bool = False


def _strip_outer_parens(tokens: list[Token]) -> list[Token]:
    while len(tokens) >= 2 and tokens[0].value == "(":
        try:
            close = _matching_paren(tokens, 0)
        except SQLParseUnsupported:
            break
        if close != len(tokens) - 1:
            break
        tokens = tokens[1:-1]
    return tokens


def _render_tokens(tokens: list[Token]) -> str:
    return " ".join(token.value for token in tokens)


def _split_top_level_keyword(tokens: list[Token], keyword: str, *, skip_between: bool = False) -> list[list[Token]]:
    parts: list[list[Token]] = []
    current: list[Token] = []
    depth = 0
    between_pending = False
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token.value == "(":
            depth += 1
        elif token.value == ")":
            depth -= 1
        if depth == 0 and token.kind == "ident":
            upper = token.upper
            if skip_between and upper == "BETWEEN":
                between_pending = True
            elif skip_between and upper == "AND" and between_pending:
                between_pending = False
                current.append(token)
                index += 1
                continue
            elif upper == keyword:
                parts.append(current)
                current = []
                index += 1
                continue
        current.append(token)
        index += 1
    if current or not parts:
        parts.append(current)
    return parts


def _is_literal(tokens: list[Token]) -> tuple[bool, str | None]:
    tokens = _strip_outer_parens(list(tokens or []))
    if len(tokens) == 1 and tokens[0].kind in {"string", "number"}:
        return True, tokens[0].value
    if len(tokens) == 2 and tokens[0].value in {"-", "+"} and tokens[1].kind == "number":
        return True, f"{tokens[0].value}{tokens[1].value}"
    if len(tokens) == 1 and tokens[0].upper in {"TRUE", "FALSE"}:
        return True, tokens[0].upper
    return False, None


def _select_output_name(item) -> str:
    if item.alias:
        return item.alias
    identifiers = [token for token in item.expression if token.kind == "ident" and token.upper not in KEYWORDS]
    return identifiers[-1].value if identifiers else ""


def _select_expression_map(block: QueryBlock) -> dict[str, tuple[Any, list[Token]]]:
    result: dict[str, tuple[Any, list[Token]]] = {}
    for item in block.select_items:
        name = _select_output_name(item)
        if name:
            result[name.casefold()] = (item, item.expression)
    return result


def _find_aggregate_calls(tokens: list[Token], block: QueryBlock, analyzer: SqlSemanticAnalyzer) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if (
            token.kind == "ident"
            and token.upper in {"SUM", "COUNT", "AVG", "MIN", "MAX"}
            and index + 1 < len(tokens)
            and tokens[index + 1].value == "("
        ):
            try:
                close = _matching_paren(tokens, index + 1)
            except SQLParseUnsupported:
                index += 1
                continue
            arg_tokens = tokens[index + 2:close]
            distinct = bool(arg_tokens and arg_tokens[0].upper == "DISTINCT")
            if distinct:
                arg_tokens = arg_tokens[1:]
            is_window = _upper(tokens, close + 1) == "OVER"
            refs = analyzer.resolve_refs(arg_tokens, block)
            fields: list[str] = []
            for ref in refs:
                if ref.kind == "physical" and ref.table and ref.column:
                    fields.append(f"{ref.table}.{ref.column}")
                elif ref.kind == "derived":
                    fields.extend(f"{table}.{column}" for table, column in ref.physical_refs)
            result.append({
                "function": token.upper,
                "distinct": distinct,
                "is_window": is_window,
                "fields": list(dict.fromkeys(fields)),
                "refs": refs,
            })
            index = close + 1
            continue
        index += 1
    return result


def _derived_scope(block: QueryBlock, analyzer: SqlSemanticAnalyzer) -> dict[str, QueryBlock]:
    _, derived_map, _ = analyzer._scope(block)
    return derived_map


def _resolve_column_tokens(
    tokens: list[Token],
    block: QueryBlock,
    analyzer: SqlSemanticAnalyzer,
    rank_aliases: set[str] | None = None,
) -> ResolvedColumn | None:
    tokens = list(tokens or [])
    rank_aliases = rank_aliases or set()
    if len(tokens) == 3 and tokens[1].value == "." and tokens[0].kind == "ident" and tokens[2].kind == "ident":
        qualifier, column = tokens[0].value, tokens[2].value
        if column.casefold() in rank_aliases:
            return ResolvedColumn(None, column, [], rank_alias=True)
        ref = analyzer._resolve_qualified(qualifier, column, block)
        if ref.kind == "physical" and ref.table:
            return ResolvedColumn(f"{ref.table}.{ref.column}", column, [f"{ref.table}.{ref.column}"])
        if ref.kind == "derived":
            refs = [f"{table}.{column_name}" for table, column_name in ref.physical_refs]
            field = refs[0] if len(refs) == 1 else None
            return ResolvedColumn(field, column, refs)
        return ResolvedColumn(None, column, [])
    if len(tokens) == 1 and tokens[0].kind == "ident":
        column = tokens[0].value
        if column.casefold() in rank_aliases:
            return ResolvedColumn(None, column, [], rank_alias=True)
        ref = analyzer._resolve_unqualified(column, block)
        if ref.kind == "physical" and ref.table:
            return ResolvedColumn(f"{ref.table}.{ref.column}", column, [f"{ref.table}.{ref.column}"])
        if ref.kind == "derived":
            # 如果派生字段的来源很多（例如窗口排名别名），不猜测为单字段。
            refs = [f"{table}.{column_name}" for table, column_name in ref.physical_refs]
            field = refs[0] if len(refs) == 1 else None
            return ResolvedColumn(field, column, refs)
        return ResolvedColumn(None, column, [])
    return None


def _detect_time_bucket(tokens: list[Token], block: QueryBlock, analyzer: SqlSemanticAnalyzer,
                        rank_aliases: set[str]) -> dict[str, Any] | None:
    tokens = _strip_outer_parens(tokens)
    if len(tokens) < 3 or tokens[0].kind != "ident" or tokens[1].value != "(":
        # CONCAT(YEAR(col), '-', MONTH(col)) / DATE_FORMAT 常见月度表达式
        if tokens and any(t.upper in {"YEAR", "MONTH"} for t in tokens if t.kind == "ident") and any(
            t.kind == "string" and "%" in t.value for t in tokens
        ):
            return _detect_time_bucket_from_format(tokens, block, analyzer, rank_aliases)
        return None
    function = tokens[0].upper
    try:
        close = _matching_paren(tokens, 1)
    except SQLParseUnsupported:
        return None
    if close != len(tokens) - 1:
        return None
    args = _split_top_level(tokens[2:close], ",")
    if not args:
        return None
    if function == "DATE_FORMAT" and len(args) >= 2:
        return _describe_date_format(args[0], args[1], block, analyzer, rank_aliases)
    if function == "YEAR":
        col = _resolve_column_tokens(args[0], block, analyzer, rank_aliases)
        if col and col.field:
            return {"kind": "time_bucket", "field": col.field, "grain": "year", "expression": _render_tokens(tokens)}
    if function == "MONTH":
        col = _resolve_column_tokens(args[0], block, analyzer, rank_aliases)
        if col and col.field:
            return {"kind": "time_bucket", "field": col.field, "grain": "month", "expression": _render_tokens(tokens)}
    if function == "DATE":
        col = _resolve_column_tokens(args[0], block, analyzer, rank_aliases)
        if col and col.field:
            return {"kind": "time_bucket", "field": col.field, "grain": "day", "expression": _render_tokens(tokens)}
    return None


def _describe_date_format(arg_tokens: list[Token], format_tokens: list[Token], block: QueryBlock,
                          analyzer: SqlSemanticAnalyzer, rank_aliases: set[str]) -> dict[str, Any] | None:
    col = _resolve_column_tokens(arg_tokens, block, analyzer, rank_aliases)
    format_text = "".join(token.value for token in format_tokens)
    if not col or not col.field:
        return None
    if "%Y" in format_text and "%m" in format_text and "%d" in format_text:
        grain = "day"
    elif "%Y" in format_text and "%m" in format_text:
        grain = "month"
    elif "%Y" in format_text:
        grain = "year"
    elif "%m" in format_text:
        grain = "month"
    elif "%d" in format_text:
        grain = "day"
    else:
        grain = "unknown"
    return {"kind": "time_bucket", "field": col.field, "grain": grain, "expression": f"DATE_FORMAT({col.field}, {format_text})"}


def _detect_time_bucket_from_format(tokens: list[Token], block: QueryBlock, analyzer: SqlSemanticAnalyzer,
                                    rank_aliases: set[str]) -> dict[str, Any] | None:
    # 回退：在表达式里找时间列与 YEAR/MONTH 函数
    refs = analyzer.resolve_refs(tokens, block)
    fields = []
    for ref in refs:
        if ref.kind == "physical" and ref.table and ref.column:
            if ref.column.casefold().endswith(("_time", "_date")):
                fields.append(f"{ref.table}.{ref.column}")
        elif ref.kind == "derived":
            fields.extend(f"{t}.{c}" for t, c in ref.physical_refs if c.casefold().endswith(("_time", "_date")))
    if not fields:
        return None
    uppers = {token.upper for token in tokens if token.kind == "ident"}
    grain = "month" if "MONTH" in uppers else "year" if "YEAR" in uppers else "unknown"
    return {"kind": "time_bucket", "field": fields[0], "grain": grain, "expression": _render_tokens(tokens)}


def _describe_tokens(
    tokens: list[Token],
    block: QueryBlock,
    analyzer: SqlSemanticAnalyzer,
    rank_aliases: set[str],
    depth: int = 0,
    seen: set[tuple[int, str]] | None = None,
) -> dict[str, Any]:
    seen = set(seen or set())
    tokens = _strip_outer_parens(list(tokens or []))
    if not tokens:
        return {"kind": "unknown"}
    if depth > 8:
        return {"kind": "unknown", "boundary": "derived_lineage_too_deep"}

    # 1) 窗口排名函数
    if tokens[0].kind == "ident" and tokens[0].upper in _RANK_FUNCTIONS:
        return {"kind": "rank", "function": tokens[0].upper}

    # 2) 时间分桶表达式
    time_bucket = _detect_time_bucket(tokens, block, analyzer, rank_aliases)
    if time_bucket:
        return time_bucket

    # 3) 聚合函数（非窗口）
    aggregates = _find_aggregate_calls(tokens, block, analyzer)
    non_window = [item for item in aggregates if not item["is_window"]]
    if non_window:
        fields = list(dict.fromkeys(field for item in non_window for field in item["fields"]))
        functions = list(dict.fromkeys(item["function"] for item in non_window))
        distincts = [item["distinct"] for item in non_window]
        return {
            "kind": "measure",
            "fields": fields,
            "function": functions[0] if len(functions) == 1 else functions,
            "functions": functions,
            "distinct": distincts[0] if len(set(distincts)) == 1 else distincts,
        }

    # 4) 派生表输出列：优先沿派生块输出表达式递归（保留派生预聚合/时间分桶语义）
    if len(tokens) == 1 and tokens[0].kind == "ident":
        column_key = tokens[0].value.casefold()
        for _alias, derived_block in _derived_scope(block, analyzer).items():
            output_map = _select_expression_map(derived_block)
            if column_key in output_map and (id(derived_block), column_key) not in seen:
                seen.add((id(derived_block), column_key))
                desc = _describe_tokens(
                    output_map[column_key][1], derived_block, analyzer, rank_aliases, depth + 1, seen
                )
                if desc.get("kind") != "unknown":
                    return desc
    elif (
        len(tokens) == 3
        and tokens[1].value == "."
        and tokens[0].kind == "ident"
        and tokens[2].kind == "ident"
    ):
        qualifier = tokens[0].value.casefold()
        column_key = tokens[2].value.casefold()
        derived = _derived_scope(block, analyzer).get(qualifier)
        if derived is not None:
            output_map = _select_expression_map(derived)
            if column_key in output_map and (id(derived), column_key) not in seen:
                seen.add((id(derived), column_key))
                desc = _describe_tokens(
                    output_map[column_key][1], derived, analyzer, rank_aliases, depth + 1, seen
                )
                if desc.get("kind") != "unknown":
                    return desc

    # 5) 简单列或派生列
    col = _resolve_column_tokens(tokens, block, analyzer, rank_aliases)
    if col is not None:
        if col.field:
            return {"kind": "field", "field": col.field, "fields": [col.field], "column": col.column}
        # 派生列：沿派生表输出表达式递归
        derived_map = _derived_scope(block, analyzer)
        for alias, derived_block in derived_map.items():
            output_map = _select_expression_map(derived_block)
            if col.column.casefold() in output_map and (id(derived_block), col.column.casefold()) not in seen:
                seen.add((id(derived_block), col.column.casefold()))
                desc = _describe_tokens(
                    output_map[col.column.casefold()][1], derived_block, analyzer, rank_aliases, depth + 1, seen
                )
                if desc.get("kind") != "unknown":
                    return desc
        # 未限定且可能来自唯一派生表
        for alias, derived_block in derived_map.items():
            output_map = _select_expression_map(derived_block)
            if col.column.casefold() in output_map and (id(derived_block), col.column.casefold()) not in seen:
                seen.add((id(derived_block), col.column.casefold()))
                desc = _describe_tokens(
                    output_map[col.column.casefold()][1], derived_block, analyzer, rank_aliases, depth + 1, seen
                )
                if desc.get("kind") != "unknown":
                    return desc
        if col.rank_alias:
            return {"kind": "rank_alias", "alias": col.column}
        if col.refs:
            return {"kind": "field_or_expression", "fields": col.refs, "column": col.column}
        return {"kind": "unknown", "column": col.column}

    # 5) 一般表达式：若有物理字段，记录表达式字段；若包含派生字段则尽力递归
    refs = analyzer.resolve_refs(tokens, block)
    fields = []
    for ref in refs:
        if ref.kind == "physical" and ref.table and ref.column:
            fields.append(f"{ref.table}.{ref.column}")
        elif ref.kind == "derived":
            fields.extend(f"{table}.{column}" for table, column in ref.physical_refs)
    fields = list(dict.fromkeys(fields))
    # 派生表达式中的单列引用（如 r.sales_2026 + ...）
    for index in range(len(tokens)):
        if tokens[index].kind == "ident":
            if index + 2 < len(tokens) and tokens[index + 1].value == "." and tokens[index + 2].kind == "ident":
                derived_map = _derived_scope(block, analyzer)
                derived = derived_map.get(tokens[index].value.casefold())
                if derived is not None:
                    output_map = _select_expression_map(derived)
                    column = tokens[index + 2].value.casefold()
                    if column in output_map and (id(derived), column) not in seen:
                        seen.add((id(derived), column))
                        desc = _describe_tokens(output_map[column][1], derived, analyzer, rank_aliases, depth + 1, seen)
                        if desc.get("kind") == "measure":
                            return desc
    return {"kind": "expression", "fields": fields, "expression": _render_tokens(tokens)}


def _parse_window_specs(block: QueryBlock, analyzer: SqlSemanticAnalyzer, rank_aliases: set[str]) -> list[dict[str, Any]]:
    specs: list[dict[str, Any]] = []
    for item in block.select_items:
        tokens = item.expression
        index = 0
        while index < len(tokens):
            token = tokens[index]
            if (
                token.kind == "ident"
                and token.upper in _RANK_FUNCTIONS
                and index + 1 < len(tokens)
                and tokens[index + 1].value == "("
            ):
                try:
                    close_args = _matching_paren(tokens, index + 1)
                except SQLParseUnsupported:
                    break
                if _upper(tokens, close_args + 1) != "OVER":
                    index = close_args + 1
                    continue
                if close_args + 2 >= len(tokens) or tokens[close_args + 2].value != "(":
                    index = close_args + 1
                    continue
                try:
                    close_over = _matching_paren(tokens, close_args + 2)
                except SQLParseUnsupported:
                    break
                over_tokens = tokens[close_args + 3:close_over]
                partition_by: list[dict[str, Any]] = []
                order_by: list[dict[str, Any]] = []
                part_pos = None
                order_pos = None
                depth = 0
                for idx, tok in enumerate(over_tokens):
                    if tok.value == "(":
                        depth += 1
                    elif tok.value == ")":
                        depth -= 1
                    if depth != 0 or tok.kind != "ident":
                        continue
                    if tok.upper == "PARTITION" and _upper(over_tokens, idx + 1) == "BY":
                        part_pos = idx
                    if tok.upper == "ORDER" and _upper(over_tokens, idx + 1) == "BY":
                        order_pos = idx
                if part_pos is not None:
                    start = part_pos + 2
                    end = order_pos if order_pos is not None and order_pos > start else len(over_tokens)
                    for part in _split_top_level(over_tokens[start:end], ","):
                        desc = _describe_tokens(part, block, analyzer, rank_aliases)
                        if desc.get("kind") == "time_bucket":
                            partition_by.append({"kind": "time_bucket", "field": desc.get("field"), "grain": desc.get("grain")})
                        elif desc.get("kind") == "field" and desc.get("field"):
                            partition_by.append({"kind": "field", "field": desc["field"]})
                        elif desc.get("kind") == "measure" and desc.get("fields"):
                            partition_by.append({"kind": "field", "field": desc["fields"][0]})
                        elif desc.get("fields"):
                            partition_by.append({"kind": "field", "field": desc["fields"][0]})
                        else:
                            partition_by.append({"kind": "unresolved", "raw": _render_tokens(part)})
                if order_pos is not None:
                    for part in _split_top_level(over_tokens[order_pos + 2:], ","):
                        direction = "ASC"
                        if part and part[-1].kind == "ident" and part[-1].upper in {"ASC", "DESC"}:
                            direction = part[-1].upper
                            part = part[:-1]
                        desc = _describe_tokens(part, block, analyzer, rank_aliases)
                        order_by.append({
                            "direction": direction,
                            "field": desc.get("field") or (desc.get("fields") or [None])[0],
                            "kind": desc.get("kind"),
                            "raw": _render_tokens(part),
                        })
                specs.append({
                    "function": token.upper,
                    "alias": item.alias or "",
                    "output_name": _select_output_name(item),
                    "partition_by": partition_by,
                    "order_by": order_by,
                    "block_id": id(block),
                })
                index = close_over + 1
                continue
            index += 1
    return specs


def _parse_atom(
    tokens: list[Token],
    block: QueryBlock,
    analyzer: SqlSemanticAnalyzer,
    rank_aliases: set[str],
) -> dict[str, Any]:
    tokens = [token for token in (tokens or []) if token.value != ";"]
    tokens = _strip_outer_parens(tokens)
    raw = _render_tokens(tokens)
    if not tokens:
        return {"type": "complex", "field": None, "column": None, "operator": None, "values": [], "raw": raw, "unparsed": True}
    if tokens[0].upper == "NOT" and len(tokens) > 1 and tokens[1].upper not in {"IN", "BETWEEN", "LIKE", "EXISTS"}:
        inner = _parse_atom(tokens[1:], block, analyzer, rank_aliases)
        inner["negated"] = not inner.get("negated", False)
        inner["raw"] = raw
        return inner
    if tokens[0].upper == "EXISTS":
        return {"type": "exists", "field": None, "column": None, "operator": "EXISTS", "values": [], "raw": raw, "unparsed": False}

    def literal_value(value_tokens: list[Token]):
        is_lit, value = _is_literal(value_tokens)
        return is_lit, value

    # 形如 YEAR(col) = 2025 / MONTH(col) = 12
    if (
        len(tokens) >= 5
        and tokens[0].kind == "ident"
        and tokens[0].upper in {"YEAR", "MONTH"}
        and tokens[1].value == "("
    ):
        try:
            close = _matching_paren(tokens, 1)
        except SQLParseUnsupported:
            close = -1
        if 0 < close < len(tokens) - 2 and tokens[close + 1].value in _COMPARISON_OPERATORS:
            col = _resolve_column_tokens(tokens[2:close], block, analyzer, rank_aliases)
            is_lit, value = literal_value(tokens[close + 2:])
            if col and col.field and is_lit:
                return {
                    "type": "comparison", "field": col.field, "column": col.column,
                    "operator": f"{tokens[0].upper}_{tokens[close + 1].value}",
                    "values": [value], "raw": raw, "negated": False, "unparsed": False,
                }

    # 元组 IN：(col1, col2) IN ((v1, v2), ...)
    if tokens[0].value == "(":
        try:
            close_left = _matching_paren(tokens, 0)
        except SQLParseUnsupported:
            close_left = -1
        if (
            0 < close_left < len(tokens) - 2
            and tokens[close_left + 1].upper == "IN"
            and tokens[close_left + 2].value == "("
        ):
            try:
                close_right = _matching_paren(tokens, close_left + 2)
            except SQLParseUnsupported:
                close_right = -1
            if close_right > 0:
                left_parts = _split_top_level(tokens[1:close_left], ",")
                columns = [
                    _resolve_column_tokens(part, block, analyzer, rank_aliases)
                    for part in left_parts
                ]
                rows: list[list[str]] = []
                valid = all(col is not None and col.field for col in columns)
                for row_tokens in _split_top_level(tokens[close_left + 3:close_right], ","):
                    row_tokens = _strip_outer_parens(row_tokens)
                    values = []
                    for part in _split_top_level(row_tokens, ","):
                        is_lit, value = literal_value(part)
                        if not is_lit:
                            valid = False
                            break
                        values.append(value)
                    if not valid:
                        break
                    rows.append(values)
                if valid and rows:
                    return {
                        "type": "tuple_in",
                        "field": None,
                        "fields": [col.field for col in columns],
                        "columns": [col.column for col in columns],
                        "operator": "IN",
                        "values": rows,
                        "rows": rows,
                        "raw": raw,
                        "negated": False,
                        "unparsed": False,
                    }
                return {
                    "type": "tuple_in", "field": None, "fields": [], "columns": [],
                    "operator": "IN", "values": [], "rows": [], "raw": raw,
                    "negated": False, "unparsed": True,
                }

    # 左侧列引用
    left_col: ResolvedColumn | None = None
    consumed = 0
    if tokens[0].kind == "ident":
        if len(tokens) >= 3 and tokens[1].value == "." and tokens[2].kind == "ident":
            left_col = _resolve_column_tokens(tokens[:3], block, analyzer, rank_aliases)
            consumed = 3
        else:
            left_col = _resolve_column_tokens(tokens[:1], block, analyzer, rank_aliases)
            consumed = 1

    # 常量表达式（如 1 = 1）
    if tokens[0].kind in {"string", "number"}:
        if len(tokens) >= 3 and tokens[1].value in _COMPARISON_OPERATORS:
            left_is_lit, left_value = literal_value(tokens[:1])
            right_is_lit, right_value = literal_value(tokens[2:])
            if left_is_lit and right_is_lit:
                constant = _eval_constant(left_value, tokens[1].value, right_value)
                return {"type": "constant", "field": None, "column": None, "operator": tokens[1].value,
                        "values": [left_value, right_value], "constant": constant, "raw": raw, "unparsed": False}
        # 右侧是列的反向比较：'华北' = region
        if left_col is None and len(tokens) >= 3 and tokens[1].value in _COMPARISON_OPERATORS:
            right_col = None
            if len(tokens) >= 5 and tokens[2].kind == "ident" and tokens[3].value == "." and tokens[4].kind == "ident":
                right_col = _resolve_column_tokens(tokens[2:5], block, analyzer, rank_aliases)
            elif tokens[2].kind == "ident":
                right_col = _resolve_column_tokens(tokens[2:3], block, analyzer, rank_aliases)
            if right_col:
                return {
                    "type": "comparison", "field": right_col.field, "column": right_col.column,
                    "operator": _REVERSE_OPERATORS[tokens[1].value], "values": [tokens[0].value],
                    "raw": raw, "negated": False, "unparsed": right_col.field is None,
                }

    if left_col is None:
        return {"type": "complex", "field": None, "column": None, "operator": None, "values": [], "raw": raw, "unparsed": True}

    rest = tokens[consumed:]
    if not rest:
        return {"type": "complex", "field": left_col.field, "column": left_col.column, "operator": None, "values": [], "raw": raw, "unparsed": True}
    if left_col.rank_alias:
        if len(rest) >= 2 and rest[0].value in _COMPARISON_OPERATORS:
            is_lit, value = literal_value(rest[1:])
            if is_lit:
                return {"type": "rank_comparison", "field": None, "column": left_col.column,
                        "operator": rest[0].value, "values": [value], "raw": raw,
                        "negated": False, "unparsed": False}
        return {"type": "complex", "field": None, "column": left_col.column,
                "operator": None, "values": [], "raw": raw, "unparsed": True}

    # IS [NOT] NULL
    if rest[0].upper == "IS":
        negated = len(rest) > 1 and rest[1].upper == "NOT"
        if (len(rest) == 2 and rest[1].upper == "NULL") or (negated and len(rest) == 3 and rest[2].upper == "NULL"):
            return {"type": "comparison", "field": left_col.field, "column": left_col.column,
                    "operator": "IS_NOT_NULL" if negated else "IS_NULL", "values": [], "raw": raw, "negated": negated, "unparsed": False}
        return {"type": "complex", "field": left_col.field, "column": left_col.column, "operator": "IS", "values": [], "raw": raw, "unparsed": True}

    negated = False
    if rest[0].upper == "NOT" and len(rest) > 1 and rest[1].upper in {"IN", "BETWEEN", "LIKE"}:
        negated = True
        rest = rest[1:]

    if rest[0].upper == "IN" and len(rest) >= 3 and rest[1].value == "(":
        try:
            close = _matching_paren(rest, 1)
        except SQLParseUnsupported:
            return {"type": "complex", "field": left_col.field, "column": left_col.column, "operator": "IN", "values": [], "raw": raw, "unparsed": True}
        inner = rest[2:close]
        if any(token.upper in {"SELECT", "WITH"} for token in inner):
            return {"type": "complex", "field": left_col.field, "column": left_col.column,
                    "operator": "NOT_IN_SUBQUERY" if negated else "IN_SUBQUERY", "values": [], "raw": raw, "unparsed": False}
        values = []
        ok = True
        for part in _split_top_level(inner, ","):
            is_lit, value = literal_value(part)
            if not is_lit:
                ok = False
                break
            values.append(value)
        return {
            "type": "comparison", "field": left_col.field, "column": left_col.column,
            "operator": "NOT IN" if negated else "IN", "values": values, "raw": raw,
            "negated": negated, "unparsed": not ok or left_col.field is None,
        }

    if rest[0].upper == "BETWEEN":
        # 找到顶层 AND
        and_index = None
        depth = 0
        for idx, tok in enumerate(rest[1:], start=1):
            if tok.value == "(":
                depth += 1
            elif tok.value == ")":
                depth -= 1
            elif depth == 0 and tok.upper == "AND":
                and_index = idx
                break
        if and_index is not None:
            left_lit, left_value = literal_value(rest[1:and_index])
            right_lit, right_value = literal_value(rest[and_index + 1:])
            if left_lit and right_lit:
                return {
                    "type": "comparison", "field": left_col.field, "column": left_col.column,
                    "operator": "NOT BETWEEN" if negated else "BETWEEN",
                    "values": [left_value, right_value], "raw": raw, "negated": negated,
                    "unparsed": left_col.field is None,
                }
        return {"type": "complex", "field": left_col.field, "column": left_col.column, "operator": "BETWEEN", "values": [], "raw": raw, "unparsed": True}

    if rest[0].upper in {"LIKE", "NOT"} and (rest[0].upper == "LIKE" or (len(rest) > 1 and rest[1].upper == "LIKE")):
        neg = rest[0].upper == "NOT"
        value_tokens = rest[2:] if neg else rest[1:]
        is_lit, value = literal_value(value_tokens)
        return {"type": "comparison", "field": left_col.field, "column": left_col.column,
                "operator": "NOT LIKE" if neg else "LIKE", "values": [value] if is_lit else [], "raw": raw,
                "negated": neg, "unparsed": not is_lit or left_col.field is None}

    if rest[0].value in _COMPARISON_OPERATORS:
        is_lit, value = literal_value(rest[1:])
        if is_lit:
            return {
                "type": "comparison", "field": left_col.field, "column": left_col.column,
                "operator": rest[0].value, "values": [value], "raw": raw,
                "negated": False, "unparsed": left_col.field is None,
            }
        return {"type": "complex", "field": left_col.field, "column": left_col.column,
                "operator": rest[0].value, "values": [], "raw": raw, "unparsed": True}

    return {"type": "complex", "field": left_col.field, "column": left_col.column, "operator": None, "values": [], "raw": raw, "unparsed": True}


def _eval_constant(left: str, operator: str, right: str) -> bool | None:
    def to_number(value: str):
        try:
            return float(value)
        except (TypeError, ValueError):
            return None
    left_num, right_num = to_number(left), to_number(right)
    if left_num is not None and right_num is not None:
        values = (left_num, right_num)
    else:
        values = (left, right)
    try:
        if operator == "=":
            return values[0] == values[1]
        if operator in {"!=", "<>"}:
            return values[0] != values[1]
        if operator == ">":
            return values[0] > values[1]
        if operator == ">=":
            return values[0] >= values[1]
        if operator == "<":
            return values[0] < values[1]
        if operator == "<=":
            return values[0] <= values[1]
    except TypeError:
        return None
    return None


def _parse_boolean_expression(
    tokens: list[Token],
    block: QueryBlock,
    analyzer: SqlSemanticAnalyzer,
    rank_aliases: set[str],
) -> dict[str, Any]:
    """将 WHERE/HAVING 解析为 DNF；每个 clause 是 AND 原子列表。"""
    tokens = [token for token in (tokens or []) if token.value != ";"]
    if not tokens:
        return {"dnf": [], "unparsed": False}
    tokens = _strip_outer_parens(tokens)
    if not tokens:
        return {"dnf": [], "unparsed": False}

    or_parts = _split_top_level_keyword(tokens, "OR", skip_between=False)
    if len(or_parts) > 1:
        clauses: list[list[dict[str, Any]]] = []
        unparsed = False
        for part in or_parts:
            parsed = _parse_boolean_expression(part, block, analyzer, rank_aliases)
            clauses.extend(parsed["dnf"])
            unparsed = unparsed or parsed["unparsed"]
        return {"dnf": clauses, "unparsed": unparsed}

    and_parts = _split_top_level_keyword(tokens, "AND", skip_between=True)
    if len(and_parts) > 1:
        clauses = [[]]
        unparsed = False
        for part in and_parts:
            parsed = _parse_boolean_expression(part, block, analyzer, rank_aliases)
            if not parsed["dnf"]:
                if parsed["unparsed"]:
                    unparsed = True
                continue
            new_clauses = []
            for left in clauses:
                for right in parsed["dnf"]:
                    new_clauses.append(left + right)
            clauses = new_clauses
            unparsed = unparsed or parsed["unparsed"]
        return {"dnf": clauses, "unparsed": unparsed}

    atom = _parse_atom(tokens, block, analyzer, rank_aliases)
    return {"dnf": [[atom]], "unparsed": bool(atom.get("unparsed"))}


def _reachable_blocks(root: QueryBlock) -> list[QueryBlock]:
    result: list[QueryBlock] = []
    seen: set[int] = set()

    def visit(block: QueryBlock) -> None:
        if id(block) in seen:
            return
        seen.add(id(block))
        result.append(block)
        for table in block.from_tables + [join.table for join in block.joins]:
            if table.is_derived and table.query is not None:
                visit(table.query)
    visit(root)
    return result


def _parse_limit(block: QueryBlock) -> tuple[int | None, list[str]]:
    tokens = [token for token in block.limit_tokens if token.value not in {";"}]
    if not tokens:
        return None, []
    numbers = [int(token.value) for token in tokens if token.kind == "number" and token.value.isdigit()]
    if not numbers:
        return None, ["limit_not_integer_literal"]
    # MySQL LIMIT offset, count
    comma_positions = [index for index, token in enumerate(tokens) if token.value == ","]
    if comma_positions and len(numbers) >= 2:
        return numbers[1], []
    return numbers[0], []


def _parse_order_by(
    block: QueryBlock,
    analyzer: SqlSemanticAnalyzer,
    rank_aliases: set[str],
) -> list[dict[str, Any]]:
    tokens = [token for token in block.order_by_tokens if token.value != ";"]
    if not tokens:
        return []
    select_map = _select_expression_map(block)
    result: list[dict[str, Any]] = []
    for part in _split_top_level(tokens, ","):
        part = list(part)
        if not part:
            continue
        direction = "ASC"
        if part and part[-1].kind == "ident" and part[-1].upper in {"ASC", "DESC"}:
            direction = part[-1].upper
            part = part[:-1]
        if not part:
            continue
        raw = _render_tokens(part)
        desc: dict[str, Any] | None = None
        # 序号排序: ORDER BY 1
        if len(part) == 1 and part[0].kind == "number" and part[0].value.isdigit():
            position = int(part[0].value)
            if 1 <= position <= len(block.select_items):
                item = block.select_items[position - 1]
                desc = dict(_describe_tokens(item.expression, block, analyzer, rank_aliases))
                desc["alias"] = _select_output_name(item)
            else:
                desc = {"kind": "unknown", "raw": raw}
        else:
            output_name = None
            if len(part) == 1 and part[0].kind == "ident":
                output_name = part[0].value.casefold()
                if output_name in select_map:
                    desc = dict(_describe_tokens(select_map[output_name][1], block, analyzer, rank_aliases))
                    desc["alias"] = _select_output_name(select_map[output_name][0])
            elif len(part) == 3 and part[1].value == "." and part[0].kind == "ident" and part[2].kind == "ident":
                # 可能是派生表输出别名，也可能直接是物理列
                derived_map = _derived_scope(block, analyzer)
                if part[0].value.casefold() in derived_map:
                    derived = derived_map[part[0].value.casefold()]
                    output_map = _select_expression_map(derived)
                    column = part[2].value.casefold()
                    if column in output_map:
                        desc = dict(_describe_tokens(output_map[column][1], derived, analyzer, rank_aliases))
                    else:
                        desc = dict(_describe_tokens(part, block, analyzer, rank_aliases))
                else:
                    desc = dict(_describe_tokens(part, block, analyzer, rank_aliases))
            if desc is None:
                desc = dict(_describe_tokens(part, block, analyzer, rank_aliases))
        # 如果是物理列或时间表达式，直接记录
        entry = {
            **desc,
            "direction": direction,
            "raw": raw,
        }
        if entry.get("kind") == "field":
            entry["field"] = entry.get("field")
        elif entry.get("kind") == "measure":
            fields = entry.get("fields") or []
            entry["field"] = fields[0] if len(fields) == 1 else None
            entry["measure_fields"] = fields
        result.append(entry)
    return result


def _time_to_iso(value: str) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%Y/%m/%d %H:%M:%S", "%Y/%m/%d", "%Y-%m-%dT%H:%M:%S"):
        try:
            parsed = datetime.strptime(text, fmt)
            return parsed.isoformat(sep=" ")
        except ValueError:
            continue
    return None


def _collect_time_bounds(predicate_groups: list[dict[str, Any]], time_field: str) -> dict[str, Any]:
    """为指定时间字段汇总规范区间（仅用于 actual contract 概览，详细判定在 comparator）。"""
    intervals = []
    for group in predicate_groups:
        for clause in group.get("dnf") or []:
            lower = None
            upper = None
            lower_inclusive = True
            upper_inclusive = False
            for atom in clause:
                if atom.get("field") != time_field:
                    continue
                op = atom.get("operator")
                values = atom.get("values") or []
                if not values:
                    continue
                value = _time_to_iso(values[0])
                if not value:
                    continue
                if op in {">=", ">"}:
                    candidate = (value, op == ">=")
                    if lower is None or value > lower[0] or (value == lower[0] and not candidate[1]):
                        lower, lower_inclusive = candidate
                elif op in {"<=", "<"}:
                    candidate = (value, op == "<=")
                    if upper is None or value < upper[0] or (value == upper[0] and not candidate[1]):
                        upper, upper_inclusive = candidate
                elif op == "=":
                    lower, lower_inclusive = value, True
                    upper, upper_inclusive = value, True
                elif op == "BETWEEN" and len(values) >= 2:
                    start, end = _time_to_iso(values[0]), _time_to_iso(values[1])
                    if start and end:
                        lower, lower_inclusive = start, True
                        upper, upper_inclusive = end, True
            if lower or upper:
                intervals.append({
                    "start": lower, "start_inclusive": lower_inclusive if lower else None,
                    "end": upper, "end_inclusive": upper_inclusive if upper else None,
                })
    if not intervals:
        return {"field": time_field, "interval": None, "intervals": []}
    unique = []
    for item in intervals:
        if item not in unique:
            unique.append(item)
    return {"field": time_field, "interval": unique[0] if len(unique) == 1 else None, "intervals": unique}


def build_actual_query_contract(
    *,
    sql: str = "",
    parsed: ParsedSql | None = None,
    table_infos: list[dict[str, Any]] | None = None,
    table_relations: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """从 SQL 解析结果提取 Actual Contract；不调用 LLM/DB。"""
    try:
        structure = parsed or parse_sql_structure(sql)
    except SQLParseUnsupported as exc:
        return {
            "status": "not_verified",
            "warnings": [],
            "boundary_notes": [f"sql_parse_unsupported:{exc}"],
            "tables": [],
            "table_aliases": {},
            "group_by": [],
            "predicate_groups": [],
            "order_by": [],
            "limit": None,
            "rank_specs": [],
            "topn": [],
            "time_bounds": {},
            "entities": {},
        }
    except Exception as exc:
        return {
            "status": "not_verified",
            "warnings": [],
            "boundary_notes": [f"sql_parse_error:{type(exc).__name__}:{exc}"],
            "tables": [],
            "table_aliases": {},
            "group_by": [],
            "predicate_groups": [],
            "order_by": [],
            "limit": None,
            "rank_specs": [],
            "topn": [],
            "time_bounds": {},
            "entities": {},
        }

    root = structure.query
    analyzer = SqlSemanticAnalyzer(table_infos)
    blocks = _reachable_blocks(root)
    warnings: list[str] = []
    boundaries: list[str] = []

    # 1) 物理表别名
    table_aliases: dict[str, str] = {}
    tables: list[str] = []
    for block in blocks:
        for ref in block.physical_table_refs():
            table_aliases[ref.alias or ref.name] = ref.name
            if ref.name not in tables:
                tables.append(ref.name)

    # 2) 窗口排名规格（先提取，用于识别 rank alias 和 TopN）
    rank_specs: list[dict[str, Any]] = []
    for block in blocks:
        rank_specs.extend(_parse_window_specs(block, analyzer, set()))
    rank_aliases = {
        str(spec.get("alias") or "").casefold()
        for spec in rank_specs
        if spec.get("alias")
    } | {
        str(spec.get("output_name") or "").casefold()
        for spec in rank_specs
        if spec.get("output_name")
    }
    rank_aliases.discard("")

    # 3) 最终输出表达式
    outputs: list[dict[str, Any]] = []
    select_map = _select_expression_map(root)
    for item in root.select_items:
        name = _select_output_name(item)
        desc = _describe_tokens(item.expression, root, analyzer, rank_aliases)
        outputs.append({
            "alias": name,
            **{key: value for key, value in desc.items() if key not in {"fields"}},
            "fields": desc.get("fields") or [],
        })

    # 4) 分组维度：最终查询块 GROUP BY 优先；无外层 GROUP BY 时使用可达聚合/CTE 的最终输出维度
    group_by: list[dict[str, Any]] = []
    has_group_or_aggregate = bool(root.group_by_tokens) or any(
        bool(block.group_by_tokens) for block in blocks
    ) or any(analyzer.extract_aggregates(block) for block in blocks)
    if root.group_by_tokens:
        for part in _split_top_level(root.group_by_tokens, ","):
            desc = _describe_tokens(part, root, analyzer, rank_aliases)
            if desc.get("kind") == "time_bucket":
                group_by.append({"kind": "time_bucket", "field": desc.get("field"), "grain": desc.get("grain")})
            elif desc.get("kind") == "field" and desc.get("field"):
                group_by.append({"kind": "field", "field": desc.get("field")})
            elif desc.get("kind") == "measure" and desc.get("fields"):
                group_by.append({"kind": "field", "field": desc["fields"][0]})
            elif desc.get("fields"):
                group_by.append({"kind": "field", "field": desc["fields"][0]})
            else:
                group_by.append({"kind": "unresolved", "raw": _render_tokens(part)})
    elif has_group_or_aggregate:
        # 用最终 SELECT 的非度量维度推断最终结果粒度（支持 CTE 预聚合 + 外层窗口/过滤）
        seen = set()
        for item in root.select_items:
            desc = _describe_tokens(item.expression, root, analyzer, rank_aliases)
            if desc.get("kind") == "time_bucket":
                key = ("time_bucket", desc.get("field"), desc.get("grain"))
                if key not in seen:
                    seen.add(key)
                    group_by.append({"kind": "time_bucket", "field": desc.get("field"), "grain": desc.get("grain")})
            elif desc.get("kind") == "field" and desc.get("field"):
                key = ("field", desc["field"])
                if key not in seen:
                    seen.add(key)
                    group_by.append({"kind": "field", "field": desc["field"]})
            elif desc.get("kind") == "field_or_expression" and len(desc.get("fields") or []) == 1:
                field = desc["fields"][0]
                column = field.split(".", 1)[-1].casefold()
                if not column.endswith("_time") and field not in {g.get("field") for g in group_by}:
                    # 单字段表达式按维度处理仅当它不是已知度量（由调用方表元数据约束）
                    key = ("field", field)
                    if key not in seen:
                        seen.add(key)
                        group_by.append({"kind": "field", "field": field})
        # 排除已知度量字段
        measure_fields = set()
        for table in table_infos or []:
            table_name = str(table.get("name") or "")
            for column in table.get("columns") or []:
                if column.get("role") == "measure":
                    measure_fields.add(f"{table_name}.{column.get('name')}")
        group_by = [
            item for item in group_by
            if not (item.get("kind") == "field" and item.get("field") in measure_fields)
        ]
        # 时间桶字段在 root group 里已按 #3 保留；如果输出有 time bucket 且没有 group_by token，也保留。
    elif root.group_by_tokens == [] and any(block.group_by_tokens for block in blocks):
        pass

    # 5) 否定/筛选 DNF
    predicate_groups: list[dict[str, Any]] = []
    for block in blocks:
        for clause_name, tokens in (("where", block.where_tokens), ("having", block.having_tokens)):
            if not tokens:
                continue
            parsed_expr = _parse_boolean_expression(tokens, block, analyzer, rank_aliases)
            predicate_groups.append({
                "block_id": id(block),
                "is_root": block is root,
                "clause": clause_name,
                "dnf": parsed_expr["dnf"],
                "unparsed": parsed_expr["unparsed"],
                "raw": _render_tokens(tokens),
            })

    # 6) ORDER BY / LIMIT / TopN
    order_by = _parse_order_by(root, analyzer, rank_aliases)
    limit, limit_notes = _parse_limit(root)
    boundaries.extend(limit_notes)
    rank_spec_by_alias: dict[str, dict[str, Any]] = {}
    # 也支持外层 SELECT alias -> rank alias 映射（例如 rn AS 排名）
    for output in outputs:
        if output.get("kind") == "rank":
            rank_spec_by_alias[str(output.get("alias") or "").casefold()] = {
                "function": output.get("function"), "partition_by": [], "alias": output.get("alias"),
            }
    for spec in rank_specs:
        for alias_key in (spec.get("alias"), spec.get("output_name")):
            if alias_key:
                rank_spec_by_alias[str(alias_key).casefold()] = spec

    topn: list[dict[str, Any]] = []
    for group in predicate_groups:
        # 排名过滤可能位于外层 WHERE，也可能位于可达 CTE/子查询中；未使用 CTE 不会进入 predicate_groups。
        for clause in group.get("dnf") or []:
            if len(clause) != 1:
                continue
            atom = clause[0]
            if atom.get("type") == "constant" or atom.get("operator") not in {"<=", "<", "="}:
                continue
            column = str(atom.get("column") or "").casefold()
            spec = rank_spec_by_alias.get(column)
            if spec is None:
                continue
            try:
                bound = int(float(atom["values"][0]))
            except (TypeError, ValueError, IndexError):
                continue
            if atom["operator"] == "<=":
                count = bound
            elif atom["operator"] == "<":
                count = bound - 1
            else:
                count = bound
            if count <= 0:
                continue
            partition_by = list(spec.get("partition_by") or [])
            topn.append({
                "source": "rank_filter",
                "scope": "group" if partition_by else "global",
                "count": count,
                "function": spec.get("function"),
                "partition_by": partition_by,
                "alias": spec.get("alias") or spec.get("output_name"),
            })
    if not topn and limit is not None:
        topn.append({
            "source": "limit",
            "scope": "global",
            "count": limit,
            "function": "LIMIT",
            "partition_by": [],
            "alias": None,
        })

    # 7) 时间区间概览（对所有出现在谓词中的时间字段）
    time_fields: list[str] = []
    for group in predicate_groups:
        for clause in group.get("dnf") or []:
            for atom in clause:
                field = atom.get("field")
                if field and field.split(".", 1)[-1].casefold().endswith(("_time", "_date")) and field not in time_fields:
                    time_fields.append(field)
    time_bounds = {field: _collect_time_bounds(predicate_groups, field) for field in time_fields}
    if root.ctes or any(block.derived_table_refs() for block in blocks):
        boundaries.append("cte_or_subquery_parsed_by_ast")
    if any(ref.kind == "unresolved" for ref in analyzer.resolve_refs([token for item in root.select_items for token in item.expression], root)):
        boundaries.append("unresolved_final_output_lineage")
    if any(item.get("kind") == "unresolved" for item in group_by):
        boundaries.append("unresolved_group_by_lineage")
    if any(item.get("kind") == "unresolved" for spec in rank_specs for item in spec.get("partition_by") or []):
        boundaries.append("unresolved_rank_partition_lineage")
    if "select_star_in_derived_table" in analyzer.boundary_notes:
        boundaries.append("select_star_in_derived_table")

    # 8) 维度字段集合（按角色，用于附加限制识别）
    dimension_fields = []
    measure_fields_all = []
    time_column_fields = []
    for table in table_infos or []:
        table_name = str(table.get("name") or "")
        for column in table.get("columns") or []:
            field = f"{table_name}.{column.get('name')}"
            role = str(column.get("role") or "")
            column_name = str(column.get("name") or "").casefold()
            if role == "measure":
                measure_fields_all.append(field)
            elif role in {"dimension", "foreign_key", "primary_key"}:
                if column_name.endswith(("_time", "_date")):
                    time_column_fields.append(field)
                else:
                    dimension_fields.append(field)

    flat_atoms = [
        atom for group in predicate_groups for clause in (group.get("dnf") or []) for atom in clause
    ]
    return {
        "status": "parsed",
        "warnings": list(dict.fromkeys(warnings)),
        "boundary_notes": list(dict.fromkeys(boundaries)),
        "tables": tables,
        "table_aliases": table_aliases,
        "outputs": outputs,
        "group_by": group_by,
        "predicate_groups": predicate_groups,
        "filters": flat_atoms,
        "order_by": order_by,
        "limit": limit,
        "offset": len(root.offset_tokens) and root.offset_tokens[0].value or None,
        "rank_specs": rank_specs,
        "topn": topn,
        "time_bounds": time_bounds,
        "dimension_fields": sorted(set(dimension_fields)),
        "measure_fields": sorted(set(measure_fields_all)),
        "time_fields": sorted(set(time_column_fields)),
        "parsed": {
            "table_aliases": table_aliases,
            "cte_names": sorted(root.ctes),
            "predicate_group_count": len(predicate_groups),
            "rank_count": len(rank_specs),
        },
    }
