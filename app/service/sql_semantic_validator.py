"""SQL 业务语义校验（指标语义层 V2.0 第一版）。

不依赖外部 SQL 解析库，使用确定性的词法/结构化解析提取表别名、JOIN、列引用、
聚合函数与过滤谓词，并按 Metric Resolver 输出的指标契约检查：
- 度量字段与聚合口径一致；
- 一对多 JOIN 后订单金额重复累计风险；
- 指标固定过滤条件与时间字段；
- 非规范金额分摊与禁止的 SUM(DISTINCT) 去重；
- 复杂/无法可靠解析结构显式标记为 not_verified，不伪装为语义正确。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from app.core.meta.table_relation_cardinality import (
    MANY_TO_MANY,
    ONE_TO_MANY,
    UNKNOWN,
    inverse_cardinality,
    normalize_cardinality,
)
from app.service.sql_error_handling import SQLReferenceError

AGGREGATE_FUNCTIONS = frozenset({"SUM", "COUNT", "AVG", "MIN", "MAX"})
JOIN_STARTERS = frozenset({"JOIN", "INNER", "LEFT", "RIGHT", "FULL", "CROSS", "NATURAL", "STRAIGHT_JOIN", "OUTER"})
CLAUSE_STARTERS = frozenset({"FROM", "WHERE", "GROUP", "HAVING", "ORDER", "LIMIT", "UNION", "INTERSECT", "EXCEPT"})
KEYWORDS = frozenset({
    "SELECT", "DISTINCT", "ALL", "AS", "FROM", "WHERE", "GROUP", "BY", "HAVING", "ORDER", "LIMIT",
    "OFFSET", "JOIN", "INNER", "LEFT", "RIGHT", "FULL", "OUTER", "CROSS", "NATURAL", "ON", "USING",
    "AND", "OR", "NOT", "NULL", "IS", "IN", "LIKE", "BETWEEN", "CASE", "WHEN", "THEN", "ELSE", "END",
    "ASC", "DESC", "OVER", "PARTITION", "ROWS", "RANGE", "UNBOUNDED", "PRECEDING", "FOLLOWING",
    "CURRENT", "ROW", "UNION", "INTERSECT", "EXCEPT", "WITH", "RECURSIVE", "TRUE", "FALSE", "NULLS",
    "FIRST", "LAST", "INTERVAL", "EXISTS", "ANY", "SOME", "CAST", "CONVERT", "DUAL", "STRAIGHT_JOIN",
})
SQL_TYPE_WORDS = frozenset({"DATE", "DATETIME", "DECIMAL", "CHAR", "SIGNED", "UNSIGNED", "INTEGER", "INT"})


@dataclass
class Token:
    kind: str
    value: str
    position: int

    @property
    def upper(self) -> str:
        return self.value.upper() if self.kind == "ident" else ""


@dataclass
class TableRef:
    name: str
    alias: str
    is_derived: bool = False
    query: "QueryBlock | None" = None


@dataclass
class JoinClause:
    join_type: str
    table: TableRef
    on_tokens: list[Token] = field(default_factory=list)
    # USING (...) 的原始 Token；单独保存，避免与 ON 条件混淆。
    using_tokens: list[Token] = field(default_factory=list)


@dataclass
class SelectItem:
    expression: list[Token]
    alias: str | None = None


@dataclass
class QueryBlock:
    ctes: dict[str, "QueryBlock"]
    select_items: list[SelectItem]
    from_tables: list[TableRef]
    joins: list[JoinClause]
    where_tokens: list[Token] = field(default_factory=list)
    group_by_tokens: list[Token] = field(default_factory=list)
    having_tokens: list[Token] = field(default_factory=list)
    order_by_tokens: list[Token] = field(default_factory=list)
    limit_tokens: list[Token] = field(default_factory=list)
    offset_tokens: list[Token] = field(default_factory=list)
    distinct: bool = False
    subqueries: list["QueryBlock"] = field(default_factory=list)
    raw_tokens: list[Token] = field(default_factory=list)

    def physical_table_refs(self) -> list[TableRef]:
        refs = list(self.from_tables) + [join.table for join in self.joins]
        return [ref for ref in refs if not ref.is_derived]

    def derived_table_refs(self) -> list[TableRef]:
        refs = list(self.from_tables) + [join.table for join in self.joins]
        return [ref for ref in refs if ref.is_derived]

    def all_child_queries(self) -> list[tuple[str, "QueryBlock"]]:
        children: list[tuple[str, QueryBlock]] = []
        for table in self.from_tables + [join.table for join in self.joins]:
            if table.is_derived and table.query is not None:
                children.append((table.alias or table.name, table.query))
        for index, subquery in enumerate(self.subqueries):
            children.append((f"__subquery_{index}", subquery))
        return children


class SQLParseUnsupported(ValueError):
    """SQL 含有第一版未可靠支持的复杂结构。"""


@dataclass
class ParsedSql:
    """一次词法/结构解析结果，供指标语义与用户查询语义校验共享。"""

    tokens: list[Token]
    query: QueryBlock
    sql: str = ""


class SQLSemanticValidationError(SQLReferenceError):
    """SQL 业务语义校验失败，可交给纠正链路（不可绕过纠正猜测）。"""

    def __init__(self, errors: list[dict[str, Any]], message: str = ""):
        self.semantic_errors = errors
        super().__init__(message or _format_semantic_errors(errors))


def _format_semantic_errors(errors: list[dict[str, Any]]) -> str:
    parts = []
    for error in errors:
        parts.append(str(error.get("reason") or error.get("error_type") or "指标语义校验失败"))
    return "SQL 业务语义校验失败：" + "；".join(parts)


# ============================== SQL 词法/结构解析 ==============================


def tokenize_sql(sql: str) -> list[Token]:
    tokens: list[Token] = []
    text = str(sql or "")
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if char.isspace():
            index += 1
            continue
        if char == "-" and index + 1 < length and text[index + 1] == "-":
            end = text.find("\n", index + 2)
            index = length if end < 0 else end + 1
            continue
        if char == "#":
            end = text.find("\n", index + 1)
            index = length if end < 0 else end + 1
            continue
        if char == "/" and index + 1 < length and text[index + 1] == "*":
            end = text.find("*/", index + 2)
            if end < 0:
                raise SQLParseUnsupported("unterminated_block_comment")
            index = end + 2
            continue
        if char in ("'", '"'):
            quote = char
            index += 1
            chars: list[str] = []
            while index < length:
                current = text[index]
                if current == "\\" and index + 1 < length:
                    chars.append(text[index + 1])
                    index += 2
                    continue
                if current == quote:
                    if index + 1 < length and text[index + 1] == quote:
                        chars.append(quote)
                        index += 2
                        continue
                    index += 1
                    break
                chars.append(current)
                index += 1
            else:
                raise SQLParseUnsupported("unterminated_string_literal")
            tokens.append(Token("string", "".join(chars), index))
            continue
        if char == "`":
            index += 1
            chars = []
            while index < length and text[index] != "`":
                chars.append(text[index])
                index += 1
            if index >= length:
                raise SQLParseUnsupported("unterminated_quoted_identifier")
            index += 1
            tokens.append(Token("ident", "".join(chars), index))
            continue
        if char.isdigit():
            start = index
            index += 1
            while index < length and text[index].isdigit():
                index += 1
            if index < length and text[index] == "." and index + 1 < length and text[index + 1].isdigit():
                index += 1
                while index < length and text[index].isdigit():
                    index += 1
            tokens.append(Token("number", text[start:index], index))
            continue
        if char.isalpha() or char == "_" or (ord(char) > 127 and char.isalpha()):
            start = index
            index += 1
            while index < length and (
                text[index].isalnum()
                or text[index] in "_$"
                or (ord(text[index]) > 127 and text[index].isalpha())
            ):
                index += 1
            tokens.append(Token("ident", text[start:index], index))
            continue
        two = text[index:index + 2]
        if two in {"<=", ">=", "<>", "!=", ":=", "||", "&&"}:
            tokens.append(Token("op", two, index))
            index += 2
            continue
        if char in "=<>+-*/%!":
            tokens.append(Token("op", char, index))
            index += 1
            continue
        if char in "(),.;":
            tokens.append(Token("punct", char, index))
            index += 1
            continue
        raise SQLParseUnsupported(f"unsupported_character:{char}")
    return tokens


def _upper(tokens: list[Token], index: int) -> str:
    return tokens[index].upper if 0 <= index < len(tokens) else ""


def _matching_paren(tokens: list[Token], open_index: int) -> int:
    if open_index >= len(tokens) or tokens[open_index].value != "(":
        raise SQLParseUnsupported("expected_open_paren")
    depth = 0
    for index in range(open_index, len(tokens)):
        if tokens[index].value == "(":
            depth += 1
        elif tokens[index].value == ")":
            depth -= 1
            if depth == 0:
                return index
    raise SQLParseUnsupported("unbalanced_parentheses")


def _split_top_level(tokens: list[Token], separator: str = ",") -> list[list[Token]]:
    parts: list[list[Token]] = []
    current: list[Token] = []
    depth = 0
    for token in tokens:
        if token.value == "(":
            depth += 1
        elif token.value == ")":
            depth -= 1
        if token.value == separator and depth == 0:
            if current:
                parts.append(current)
            current = []
        else:
            current.append(token)
    if current:
        parts.append(current)
    return parts


def _is_join_start(tokens: list[Token], index: int) -> bool:
    token = _upper(tokens, index)
    if token == "JOIN" or token == "STRAIGHT_JOIN":
        return True
    if token in {"INNER", "LEFT", "RIGHT", "FULL", "CROSS", "NATURAL"}:
        look = index + 1
        if token in {"LEFT", "RIGHT", "FULL"} and _upper(tokens, look) == "OUTER":
            look += 1
        return _upper(tokens, look) == "JOIN"
    return False


def _consume_keyword(tokens: list[Token], index: int, expected: str) -> int:
    if _upper(tokens, index) != expected:
        raise SQLParseUnsupported(f"expected_{expected.lower()}")
    return index + 1


def _find_top_level_clauses(tokens: list[Token]) -> dict[str, int]:
    clauses: dict[str, int] = {}
    depth = 0
    for index, token in enumerate(tokens):
        if token.value == "(":
            depth += 1
            continue
        if token.value == ")":
            depth -= 1
            continue
        if depth != 0 or token.kind != "ident":
            continue
        upper = token.upper
        if upper == "SELECT" and "SELECT" not in clauses and index == 0:
            clauses["SELECT"] = index
        elif upper == "FROM" and "FROM" not in clauses:
            clauses["FROM"] = index
        elif upper == "WHERE" and "WHERE" not in clauses:
            clauses["WHERE"] = index
        elif upper == "GROUP" and _upper(tokens, index + 1) == "BY":
            clauses.setdefault("GROUP BY", index)
        elif upper == "HAVING" and "HAVING" not in clauses:
            clauses["HAVING"] = index
        elif upper == "ORDER" and _upper(tokens, index + 1) == "BY":
            clauses.setdefault("ORDER BY", index)
        elif upper == "LIMIT" and "LIMIT" not in clauses:
            clauses["LIMIT"] = index
        elif upper == "OFFSET" and "OFFSET" not in clauses:
            clauses["OFFSET"] = index
        elif upper in {"UNION", "INTERSECT", "EXCEPT"}:
            raise SQLParseUnsupported(f"set_operation:{upper}")
    return clauses


def _slice_until_clause(tokens: list[Token], start: int, clauses: dict[str, int]) -> list[Token]:
    ends = [position for position in clauses.values() if position > start]
    end = min(ends) if ends else len(tokens)
    return tokens[start:end]


def _parse_table_factor(tokens: list[Token], index: int, ctes: dict[str, QueryBlock]) -> tuple[TableRef, int]:
    if index >= len(tokens):
        raise SQLParseUnsupported("missing_table_factor")
    token = tokens[index]
    if token.value == "(":
        close = _matching_paren(tokens, index)
        inner = tokens[index + 1:close]
        if not inner or _upper(inner, 0) not in {"SELECT", "WITH"}:
            raise SQLParseUnsupported("parenthesized_table_group")
        query = _parse_query(inner, ctes)
        index = close + 1
        alias = ""
        if _upper(tokens, index) == "AS":
            index += 1
            if index >= len(tokens) or tokens[index].kind != "ident":
                raise SQLParseUnsupported("derived_table_missing_alias")
            alias = tokens[index].value
            index += 1
        elif index < len(tokens) and tokens[index].kind == "ident" and _upper(tokens, index) not in KEYWORDS:
            alias = tokens[index].value
            index += 1
        if not alias:
            raise SQLParseUnsupported("derived_table_missing_alias")
        return TableRef(name=alias, alias=alias, is_derived=True, query=query), index
    if token.kind != "ident":
        raise SQLParseUnsupported("table_factor_not_identifier")
    table_parts = [token.value]
    index += 1
    while index + 1 < len(tokens) and tokens[index].value == "." and tokens[index + 1].kind == "ident":
        table_parts.append(tokens[index + 1].value)
        index += 2
    table_name = table_parts[-1]
    alias = table_name
    if _upper(tokens, index) == "AS":
        index += 1
        if index >= len(tokens) or tokens[index].kind != "ident":
            raise SQLParseUnsupported("table_alias_missing")
        alias = tokens[index].value
        index += 1
    elif (
        index < len(tokens)
        and tokens[index].kind == "ident"
        and _upper(tokens, index) not in KEYWORDS
        and not _is_join_start(tokens, index)
    ):
        alias = tokens[index].value
        index += 1
    lowered = table_name.casefold()
    if lowered in ctes:
        return TableRef(name=table_name, alias=alias, is_derived=True, query=ctes[lowered]), index
    return TableRef(name=table_name, alias=alias), index


def _parse_from(tokens: list[Token], ctes: dict[str, QueryBlock]) -> tuple[list[TableRef], list[JoinClause]]:
    from_tables: list[TableRef] = []
    joins: list[JoinClause] = []
    if not tokens:
        return from_tables, joins
    index = 0
    first, index = _parse_table_factor(tokens, index, ctes)
    from_tables.append(first)
    while index < len(tokens):
        if tokens[index].value == ",":
            ref, index = _parse_table_factor(tokens, index + 1, ctes)
            joins.append(JoinClause(join_type="CROSS", table=ref, on_tokens=[]))
            continue
        if not _is_join_start(tokens, index):
            raise SQLParseUnsupported(f"unexpected_from_token:{tokens[index].value}")
        join_parts: list[str] = []
        while index < len(tokens) and not _upper(tokens, index) == "JOIN" and _upper(tokens, index) != "STRAIGHT_JOIN":
            join_parts.append(tokens[index].upper)
            index += 1
        if index >= len(tokens):
            raise SQLParseUnsupported("join_missing_keyword")
        join_type = " ".join(join_parts + [tokens[index].upper])
        index += 1
        ref, index = _parse_table_factor(tokens, index, ctes)
        on_tokens: list[Token] = []
        using_tokens: list[Token] = []
        if _upper(tokens, index) == "ON":
            index += 1
            start = index
            depth = 0
            while index < len(tokens):
                if tokens[index].value == "(":
                    depth += 1
                elif tokens[index].value == ")":
                    depth -= 1
                if depth == 0 and (
                    tokens[index].value == "," or _is_join_start(tokens, index)
                ):
                    break
                index += 1
            on_tokens = tokens[start:index]
        elif _upper(tokens, index) == "USING":
            index += 1
            if index >= len(tokens) or tokens[index].value != "(":
                raise SQLParseUnsupported("using_missing_paren")
            close = _matching_paren(tokens, index)
            using_tokens = tokens[index:close + 1]
            index = close + 1
        joins.append(JoinClause(
            join_type=join_type,
            table=ref,
            on_tokens=on_tokens,
            using_tokens=using_tokens,
        ))
    return from_tables, joins


def _select_expression_alias(tokens: list[Token]) -> SelectItem:
    depth = 0
    as_index = None
    for index, token in enumerate(tokens):
        if token.value == "(":
            depth += 1
        elif token.value == ")":
            depth -= 1
        elif depth == 0 and token.upper == "AS":
            as_index = index
    if as_index is not None:
        expression = tokens[:as_index]
        alias = tokens[as_index + 1].value if as_index + 1 < len(tokens) else None
        return SelectItem(expression=expression, alias=alias)
    if len(tokens) >= 2 and tokens[-1].kind == "ident" and tokens[-1].upper not in KEYWORDS:
        previous = tokens[-2]
        if previous.kind in {"ident", "number", "string"} or previous.value == ")" or previous.upper == "END":
            return SelectItem(expression=tokens[:-1], alias=tokens[-1].value)
    return SelectItem(expression=tokens, alias=None)


def _collect_subqueries(tokens: list[Token], ctes: dict[str, QueryBlock]) -> list[QueryBlock]:
    subqueries: list[QueryBlock] = []
    index = 0
    while index < len(tokens):
        if tokens[index].value == "(":
            close = _matching_paren(tokens, index)
            inner = tokens[index + 1:close]
            if inner and _upper(inner, 0) in {"SELECT", "WITH"}:
                subqueries.append(_parse_query(inner, ctes))
                index = close + 1
                continue
        index += 1
    return subqueries


def _parse_query(tokens: list[Token], inherited_ctes: dict[str, QueryBlock] | None = None) -> QueryBlock:
    tokens = [token for token in tokens if token.value != ";"]
    if not tokens:
        raise SQLParseUnsupported("empty_query")
    if tokens[0].value == "(" and _matching_paren(tokens, 0) == len(tokens) - 1:
        return _parse_query(tokens[1:-1], inherited_ctes)
    ctes: dict[str, QueryBlock] = dict(inherited_ctes or {})
    index = 0
    if _upper(tokens, 0) == "WITH":
        index = 1
        if _upper(tokens, index) == "RECURSIVE":
            raise SQLParseUnsupported("recursive_cte")
        while index < len(tokens):
            if tokens[index].kind != "ident":
                raise SQLParseUnsupported("cte_missing_name")
            cte_name = tokens[index].value.casefold()
            index += 1
            if index < len(tokens) and tokens[index].value == "(":
                close = _matching_paren(tokens, index)
                index = close + 1
            index = _consume_keyword(tokens, index, "AS")
            if index >= len(tokens) or tokens[index].value != "(":
                raise SQLParseUnsupported("cte_missing_body")
            close = _matching_paren(tokens, index)
            cte_body = tokens[index + 1:close]
            ctes[cte_name] = _parse_query(cte_body, ctes)
            index = close + 1
            if index < len(tokens) and tokens[index].value == ",":
                index += 1
                continue
            break
    select_tokens = tokens[index:]
    if not select_tokens or _upper(select_tokens, 0) != "SELECT":
        raise SQLParseUnsupported("statement_not_select")
    clauses = _find_top_level_clauses(select_tokens)
    select_start = clauses["SELECT"] + 1
    from_index = clauses.get("FROM")
    select_end = from_index if from_index is not None else len(select_tokens)
    # SELECT 列表到下一个顶层子句（没有 FROM 时到 WHERE 等）。
    other_clause_positions = [
        position for name, position in clauses.items() if name not in {"SELECT"} and position > select_start
    ]
    if other_clause_positions:
        select_end = min(select_end, min(other_clause_positions))
    raw_select = select_tokens[select_start:select_end]
    distinct = bool(raw_select and _upper(raw_select, 0) in {"DISTINCT", "ALL"})
    if distinct and _upper(raw_select, 0) == "DISTINCT":
        raw_select = raw_select[1:]
    elif distinct:
        raw_select = raw_select[1:]
    select_items = [
        _select_expression_alias(part)
        for part in _split_top_level(raw_select, ",")
        if part
    ]
    if not select_items:
        raise SQLParseUnsupported("empty_select_list")

    from_tables: list[TableRef] = []
    joins: list[JoinClause] = []
    if from_index is not None:
        from_tokens = _slice_until_clause(select_tokens, from_index + 1, clauses)
        from_tables, joins = _parse_from(from_tokens, ctes)

    def clause_tokens(name: str) -> list[Token]:
        position = clauses.get(name)
        if position is None:
            return []
        start = position + (2 if name in {"GROUP BY", "ORDER BY"} else 1)
        return _slice_until_clause(select_tokens, start, clauses)

    where_tokens = clause_tokens("WHERE")
    group_by_tokens = clause_tokens("GROUP BY")
    having_tokens = clause_tokens("HAVING")
    order_by_tokens = clause_tokens("ORDER BY")
    limit_tokens = clause_tokens("LIMIT")
    offset_tokens = clause_tokens("OFFSET")

    block = QueryBlock(
        ctes=ctes,
        select_items=select_items,
        from_tables=from_tables,
        joins=joins,
        where_tokens=where_tokens,
        group_by_tokens=group_by_tokens,
        having_tokens=having_tokens,
        order_by_tokens=order_by_tokens,
        limit_tokens=limit_tokens,
        offset_tokens=offset_tokens,
        distinct=distinct,
        raw_tokens=tokens,
    )
    subquery_sources: list[Token] = []
    for item in select_items:
        subquery_sources.extend(item.expression)
    for join in joins:
        subquery_sources.extend(join.on_tokens)
    subquery_sources.extend(where_tokens)
    subquery_sources.extend(having_tokens)
    block.subqueries = _collect_subqueries(subquery_sources, ctes)
    return block


def parse_sql_structure(sql: str) -> ParsedSql:
    """对 SQL 做一次词法/结构解析，返回可在多个语义校验器间复用的 AST。

    解析不支持的结构显式抛出 ``SQLParseUnsupported``，不得当作语义正确。
    """
    tokens = tokenize_sql(sql)
    query = _parse_query(tokens)
    return ParsedSql(tokens=tokens, query=query, sql=str(sql or ""))


# ============================== 引用解析与口径校验 ==============================


@dataclass
class ResolvedRef:
    kind: str  # physical / derived / unresolved
    table: str | None
    column: str
    qualifier: str | None = None
    derived_alias: str | None = None
    derived_column: str | None = None
    physical_refs: list[tuple[str, str]] = field(default_factory=list)

    @property
    def qualified(self) -> str:
        if self.table and self.column:
            return f"{self.table}.{self.column}"
        return ""


@dataclass
class AggregateCall:
    block: QueryBlock
    function: str
    distinct: bool
    arg_tokens: list[Token]
    refs: list[ResolvedRef]
    is_window: bool = False

    @property
    def physical_refs(self) -> list[tuple[str, str]]:
        result: list[tuple[str, str]] = []
        for ref in self.refs:
            if ref.kind == "physical" and ref.table and ref.column:
                result.append((ref.table, ref.column))
            elif ref.kind == "derived":
                result.extend(ref.physical_refs)
        return list(dict.fromkeys(result))


class SqlSemanticAnalyzer:
    def __init__(self, table_infos: list[dict[str, Any]] | None = None):
        self.table_columns: dict[str, set[str]] = {}
        self.column_to_tables: dict[str, list[str]] = {}
        for table in table_infos or []:
            table_name = str(table.get("name") or "").strip()
            if not table_name:
                continue
            columns = {
                str(column.get("name") or "").strip()
                for column in table.get("columns") or []
                if column.get("name")
            }
            self.table_columns[table_name] = columns
            for column in columns:
                self.column_to_tables.setdefault(column.casefold(), []).append(table_name)
        self._output_cache: dict[int, dict[str, list[ResolvedRef]]] = {}
        self.boundary_notes: list[str] = []
        self.unresolved_lineage = False

    def _scope(self, block: QueryBlock) -> tuple[dict[str, TableRef], dict[str, QueryBlock], list[str]]:
        alias_map: dict[str, TableRef] = {}
        derived_map: dict[str, QueryBlock] = {}
        physical_tables: list[str] = []
        for table in block.from_tables + [join.table for join in block.joins]:
            lowered = (table.alias or table.name).casefold()
            alias_map[lowered] = table
            if table.is_derived and table.query is not None:
                derived_map[lowered] = table.query
            else:
                physical_tables.append(table.name)
                alias_map.setdefault(table.name.casefold(), table)
        return alias_map, derived_map, list(dict.fromkeys(physical_tables))

    def _output_lineage(self, block: QueryBlock, stack: set[int] | None = None) -> dict[str, list[ResolvedRef]]:
        block_id = id(block)
        if block_id in self._output_cache:
            return self._output_cache[block_id]
        stack = set(stack or set())
        if block_id in stack:
            return {}
        stack.add(block_id)
        lineage: dict[str, list[ResolvedRef]] = {}
        for item in block.select_items:
            name = item.alias
            if not name:
                identifiers = [token for token in item.expression if token.kind == "ident" and token.upper not in KEYWORDS]
                if identifiers:
                    name = identifiers[-1].value
            if not name:
                continue
            refs = self.resolve_refs(item.expression, block, stack=stack)
            lineage[name.casefold()] = refs
        # * 展开无法静态确定，保持显式边界。
        for item in block.select_items:
            if any(token.value == "*" for token in item.expression):
                self.boundary_notes.append("select_star_in_derived_table")
        self._output_cache[block_id] = lineage
        return lineage

    def _resolve_qualified(
        self,
        qualifier: str,
        column: str,
        block: QueryBlock,
        *,
        stack: set[int] | None = None,
    ) -> ResolvedRef:
        alias_map, derived_map, physical_tables = self._scope(block)
        lowered = qualifier.casefold()
        if lowered in derived_map:
            derived_refs = self._output_lineage(derived_map[lowered], stack)
            underlying = derived_refs.get(column.casefold())
            if underlying:
                physical_refs: list[tuple[str, str]] = []
                for ref in underlying:
                    if ref.kind == "physical" and ref.table and ref.column:
                        physical_refs.append((ref.table, ref.column))
                    elif ref.kind == "derived":
                        physical_refs.extend(ref.physical_refs)
                if physical_refs:
                    return ResolvedRef(
                        kind="derived",
                        table=None,
                        column=column,
                        qualifier=qualifier,
                        derived_alias=qualifier,
                        derived_column=column,
                        physical_refs=list(dict.fromkeys(physical_refs)),
                    )
            return ResolvedRef("unresolved", None, column, qualifier=qualifier, derived_alias=qualifier, derived_column=column)
        table_ref = alias_map.get(lowered)
        if table_ref is not None and not table_ref.is_derived:
            return ResolvedRef("physical", table_ref.name, column, qualifier=qualifier)
        if lowered in self.table_columns:
            return ResolvedRef("physical", qualifier, column, qualifier=qualifier)
        if qualifier in physical_tables:
            return ResolvedRef("physical", qualifier, column, qualifier=qualifier)
        return ResolvedRef("unresolved", None, column, qualifier=qualifier)

    def _resolve_unqualified(self, column: str, block: QueryBlock, *, stack: set[int] | None = None) -> ResolvedRef:
        alias_map, derived_map, physical_tables = self._scope(block)
        matches = [
            table_name for table_name in physical_tables
            if column.casefold() in {item.casefold() for item in self.table_columns.get(table_name, set())}
        ]
        if len(matches) == 1:
            return ResolvedRef("physical", matches[0], column)
        if len(matches) > 1:
            return ResolvedRef("unresolved", None, column)
        derived_matches: list[ResolvedRef] = []
        for alias, query in derived_map.items():
            output = self._output_lineage(query, stack)
            if column.casefold() in output:
                for ref in output[column.casefold()]:
                    derived_matches.append(ref)
        if derived_matches:
            if len(derived_matches) == 1:
                ref = derived_matches[0]
                if ref.kind == "physical":
                    return ResolvedRef(
                        "derived", None, column, derived_alias=None, derived_column=column,
                        physical_refs=[(ref.table, ref.column)] if ref.table and ref.column else [],
                    )
                return ref
            physical_refs = list(dict.fromkeys(
                (ref.table, ref.column)
                for ref in derived_matches
                if ref.kind == "physical" and ref.table and ref.column
            ))
            if physical_refs:
                return ResolvedRef("derived", None, column, physical_refs=physical_refs)
        return ResolvedRef("unresolved", None, column)

    def resolve_refs(
        self,
        tokens: list[Token],
        block: QueryBlock,
        *,
        stack: set[int] | None = None,
    ) -> list[ResolvedRef]:
        refs: list[ResolvedRef] = []
        index = 0
        while index < len(tokens):
            token = tokens[index]
            if token.kind != "ident" or token.value in {"*",}:
                index += 1
                continue
            if index + 2 < len(tokens) and tokens[index + 1].value == "." and tokens[index + 2].kind == "ident":
                refs.append(self._resolve_qualified(token.value, tokens[index + 2].value, block, stack=stack))
                index += 3
                continue
            if index + 1 < len(tokens) and tokens[index + 1].value == "(":
                # 函数名不是字段；跳过函数名本身，继续解析参数。
                index += 1
                continue
            if token.upper in KEYWORDS or token.upper in SQL_TYPE_WORDS:
                index += 1
                continue
            if index > 0 and tokens[index - 1].value == ".":
                index += 1
                continue
            ref = self._resolve_unqualified(token.value, block, stack=stack)
            if ref.kind != "unresolved":
                refs.append(ref)
            index += 1
        # 去重但保持顺序
        unique: list[ResolvedRef] = []
        seen: set[tuple] = set()
        for ref in refs:
            key = (ref.kind, ref.table, ref.column, ref.qualifier, ref.derived_alias, ref.derived_column, tuple(ref.physical_refs))
            if key in seen:
                continue
            seen.add(key)
            unique.append(ref)
        return unique

    def extract_aggregates(self, block: QueryBlock) -> list[AggregateCall]:
        token_sources = [item.expression for item in block.select_items]
        token_sources.append(block.having_tokens)
        aggregates: list[AggregateCall] = []
        for tokens in token_sources:
            index = 0
            while index < len(tokens):
                token = tokens[index]
                if (
                    token.kind == "ident"
                    and token.upper in AGGREGATE_FUNCTIONS
                    and index + 1 < len(tokens)
                    and tokens[index + 1].value == "("
                ):
                    close = _matching_paren(tokens, index + 1)
                    arg_tokens = tokens[index + 2:close]
                    distinct = bool(arg_tokens and arg_tokens[0].upper == "DISTINCT")
                    if distinct:
                        arg_tokens = arg_tokens[1:]
                    is_window = _upper(tokens, close + 1) == "OVER"
                    aggregates.append(AggregateCall(
                        block=block,
                        function=token.upper,
                        distinct=distinct,
                        arg_tokens=arg_tokens,
                        refs=self.resolve_refs(arg_tokens, block),
                        is_window=is_window,
                    ))
                    index = close + 1
                    continue
                index += 1
        return aggregates

    def walk_blocks(self, block: QueryBlock) -> list[QueryBlock]:
        result = [block]
        for _, child in block.all_child_queries():
            result.extend(self.walk_blocks(child))
        return result

    def find_predicates(self, block: QueryBlock, tokens: list[Token]) -> list[dict[str, Any]]:
        predicates: list[dict[str, Any]] = []
        index = 0
        while index < len(tokens):
            # 尝试读取左侧列引用
            left_ref = None
            left_span = 0
            if tokens[index].kind == "ident":
                if index + 2 < len(tokens) and tokens[index + 1].value == "." and tokens[index + 2].kind == "ident":
                    left_ref = self._resolve_qualified(tokens[index].value, tokens[index + 2].value, block)
                    left_span = 3
                elif tokens[index].upper not in KEYWORDS:
                    left_ref = self._resolve_unqualified(tokens[index].value, block)
                    left_span = 1
            if left_ref is not None:
                op_index = index + left_span
                operator = ""
                if op_index < len(tokens):
                    token = tokens[op_index]
                    if token.value in {"=", "!=", "<>", ">", ">=", "<", "<="}:
                        operator = token.value
                        value_tokens = tokens[op_index + 1:op_index + 2]
                        if value_tokens:
                            value = value_tokens[0].value
                            # 排除右侧仍是列引用/表达式
                            if not (
                                value_tokens[0].kind == "ident"
                                and value_tokens[0].upper not in {"NULL", "TRUE", "FALSE"}
                            ):
                                predicates.append({
                                    "column_ref": left_ref,
                                    "operator": operator,
                                    "values": [value],
                                    "tokens": tokens[op_index:op_index + 2],
                                })
                    elif token.upper == "IN" and op_index + 1 < len(tokens) and tokens[op_index + 1].value == "(":
                        close = _matching_paren(tokens, op_index + 1)
                        value_tokens = tokens[op_index + 2:close]
                        values = [
                            item[0].value for item in _split_top_level(value_tokens, ",") if item
                        ]
                        predicates.append({
                            "column_ref": left_ref,
                            "operator": "IN",
                            "values": values,
                            "tokens": tokens[op_index:close + 1],
                        })
                    elif token.upper == "BETWEEN":
                        values = []
                        if op_index + 1 < len(tokens):
                            values.append(tokens[op_index + 1].value)
                        if op_index + 3 < len(tokens) and _upper(tokens, op_index + 2) == "AND":
                            values.append(tokens[op_index + 3].value)
                        predicates.append({
                            "column_ref": left_ref,
                            "operator": "BETWEEN",
                            "values": values,
                            "tokens": tokens[op_index:op_index + 4],
                        })
                # 右侧字面量在左侧的比较
            if (
                tokens[index].kind in {"string", "number"}
                and index + 2 < len(tokens)
                and tokens[index + 1].value in {"=", "!=", "<>", ">", ">=", "<", "<="}
            ):
                right_index = index + 2
                right_ref = None
                if (
                    right_index + 2 < len(tokens)
                    and tokens[right_index].kind == "ident"
                    and tokens[right_index + 1].value == "."
                    and tokens[right_index + 2].kind == "ident"
                ):
                    right_ref = self._resolve_qualified(
                        tokens[right_index].value, tokens[right_index + 2].value, block
                    )
                elif tokens[right_index].kind == "ident" and tokens[right_index].upper not in KEYWORDS:
                    right_ref = self._resolve_unqualified(tokens[right_index].value, block)
                if right_ref is not None:
                    predicates.append({
                        "column_ref": right_ref,
                        "operator": tokens[index + 1].value,
                        "values": [tokens[index].value],
                        "tokens": tokens[index:right_index + 3],
                    })
            index += 1
        return predicates


def _error(error_type: str, reason: str, **detail: Any) -> dict[str, Any]:
    return {"error_type": error_type, "reason": reason, **detail}


class SqlSemanticValidator:
    """基于指标契约的 SQL 业务语义校验器。"""

    def validate(
        self,
        sql: str,
        resolved_metrics: list[dict[str, Any]] | None,
        table_relations: list[dict[str, Any]] | None = None,
        table_infos: list[dict[str, Any]] | None = None,
        parsed: ParsedSql | None = None,
    ) -> dict[str, Any]:
        contracts = [
            contract for contract in (resolved_metrics or [])
            if isinstance(contract, dict) and contract.get("status") == "resolved"
        ]
        if not contracts:
            return {
                "status": "not_applicable",
                "errors": [],
                "warnings": [],
                "boundary_notes": ["no_resolved_metric_contract"],
                "verified_metrics": [],
                "parsed": {},
            }
        try:
            structure = parsed or parse_sql_structure(sql)
            query = structure.query
        except SQLParseUnsupported as exc:
            return {
                "status": "not_verified",
                "errors": [],
                "warnings": [],
                "boundary_notes": [f"sql_parse_unsupported:{exc}"],
                "verified_metrics": [],
                "parsed": {},
            }
        except Exception as exc:  # 保守边界：解析异常不伪装为语义正确
            return {
                "status": "not_verified",
                "errors": [],
                "warnings": [],
                "boundary_notes": [f"sql_parse_error:{type(exc).__name__}:{exc}"],
                "verified_metrics": [],
                "parsed": {},
            }

        analyzer = SqlSemanticAnalyzer(table_infos)
        blocks = analyzer.walk_blocks(query)
        all_aggregates = [
            aggregate
            for block in blocks
            for aggregate in analyzer.extract_aggregates(block)
        ]
        errors: list[dict[str, Any]] = []
        warnings: list[str] = []
        verified_metrics: list[dict[str, Any]] = []
        relation_lookup = _build_relation_lookup(table_relations or [])
        has_derived_or_cte = bool(query.ctes) or any(
            block.derived_table_refs() or block.subqueries for block in blocks
        )
        if has_derived_or_cte:
            analyzer.boundary_notes.append("cte_or_subquery_parsed_by_ast")

        for contract in contracts:
            metric_errors, metric_warnings, metric_boundary, verified = self._validate_contract(
                contract=contract,
                query=query,
                blocks=blocks,
                aggregates=all_aggregates,
                analyzer=analyzer,
                relation_lookup=relation_lookup,
            )
            errors.extend(metric_errors)
            warnings.extend(metric_warnings)
            analyzer.boundary_notes.extend(metric_boundary)
            if verified:
                verified_metrics.append(verified)

        errors = _dedupe_errors(errors)
        boundary_notes = list(dict.fromkeys(analyzer.boundary_notes))
        if errors:
            status = "failed"
        elif analyzer.unresolved_lineage or any(
            note.startswith("unresolved") or note == "select_star_in_derived_table"
            for note in boundary_notes
        ):
            status = "not_verified"
        else:
            status = "passed"
        return {
            "status": status,
            "errors": errors,
            "warnings": list(dict.fromkeys(warnings)),
            "boundary_notes": boundary_notes,
            "verified_metrics": verified_metrics,
            "parsed": {
                "table_aliases": {
                    (ref.alias or ref.name): ref.name
                    for block in blocks
                    for ref in block.physical_table_refs()
                },
                "aggregates": [
                    {
                        "function": item.function,
                        "distinct": item.distinct,
                        "is_window": item.is_window,
                        "refs": sorted({f"{table}.{column}" for table, column in item.physical_refs}),
                    }
                    for item in all_aggregates
                ],
                "cte_names": sorted(query.ctes),
            },
        }

    def _validate_contract(
        self,
        *,
        contract: dict[str, Any],
        query: QueryBlock,
        blocks: list[QueryBlock],
        aggregates: list[AggregateCall],
        analyzer: SqlSemanticAnalyzer,
        relation_lookup: dict[tuple[str, str, str, str], str],
    ) -> tuple[list[dict[str, Any]], list[str], list[str], dict[str, Any] | None]:
        errors: list[dict[str, Any]] = []
        warnings: list[str] = []
        boundary: list[str] = []
        metric_key = contract.get("metric_key") or ""
        implementation_key = contract.get("implementation_key")
        expected_ref = str(contract.get("measure_ref") or "")
        if not expected_ref:
            fact_table = str(contract.get("fact_table") or "")
            measure_column = str(contract.get("measure_column") or "")
            expected_ref = f"{fact_table}.{measure_column}" if fact_table and measure_column else ""
        expected_fact_table, _, expected_measure = expected_ref.partition(".")
        expected_function = str(contract.get("aggregation") or "").upper()
        expected_distinct = expected_function == "COUNT_DISTINCT"
        expected_function = "COUNT" if expected_distinct else expected_function
        expected_ref_folded = expected_ref.casefold()

        non_window_aggregates = [item for item in aggregates if not item.is_window]

        # 1. 非规范金额分摊：聚合/表达式内出现金额字段 * ... / ... 的写法
        for block in blocks:
            for item in block.select_items:
                expression_tokens = item.expression
                has_mult = any(token.kind == "op" and token.value == "*" for token in expression_tokens)
                has_div = any(token.kind == "op" and token.value == "/" for token in expression_tokens)
                if not (has_mult and has_div):
                    continue
                direct_refs = analyzer.resolve_refs(expression_tokens, block)
                conflict_refs = {item.casefold() for item in _conflicting_measure_refs(contract)}
                amount_refs = []
                for ref in direct_refs:
                    if ref.kind == "physical" and ref.table and ref.column:
                        qualified = ref.qualified.casefold()
                        if qualified in conflict_refs or ref.column.casefold().endswith("_amount"):
                            amount_refs.append(ref.qualified)
                    elif ref.kind == "derived":
                        for table_name, column_name in ref.physical_refs:
                            qualified = f"{table_name}.{column_name}".casefold()
                            if qualified in conflict_refs:
                                amount_refs.append(f"{table_name}.{column_name}")
                if amount_refs:
                    errors.append(_error(
                        "NON_STANDARD_AMOUNT_ALLOCATION",
                        "指标金额不得使用乘法/除法分摊替代已发布计算公式",
                        metric_key=metric_key,
                        implementation_key=implementation_key,
                        expected_measure=expected_ref,
                        actual_measure=",".join(sorted(set(amount_refs))),
                    ))

        # 2. 禁止用 SUM(DISTINCT pay_amount) 作为通用订单金额去重
        for aggregate in non_window_aggregates:
            if aggregate.function == "SUM" and aggregate.distinct:
                for table_name, column_name in aggregate.physical_refs:
                    qualified = f"{table_name}.{column_name}".casefold()
                    if qualified in {expected_ref_folded, "fact_order.pay_amount"}:
                        errors.append(_error(
                            "FORBIDDEN_DISTINCT_AMOUNT_DEDUP",
                            "禁止使用 SUM(DISTINCT pay_amount) 作为订单金额去重方案，不同订单金额可能相同",
                            metric_key=metric_key,
                            implementation_key=implementation_key,
                            expected_measure=expected_ref,
                            actual_measure=f"{table_name}.{column_name}",
                        ))

        # 3. 度量字段与聚合方式一致性
        expected_aggregates: list[AggregateCall] = []
        conflicting_aggregates: list[tuple[AggregateCall, tuple[str, str]]] = []
        conflict_refs = _conflicting_measure_refs(contract)
        for aggregate in non_window_aggregates:
            if aggregate.function not in {"SUM", "COUNT", "AVG", "MIN", "MAX"}:
                continue
            aggregate_refs = {f"{table}.{column}".casefold() for table, column in aggregate.physical_refs}
            if expected_ref_folded in aggregate_refs:
                expected_aggregates.append(aggregate)
            for conflict_ref in conflict_refs:
                if conflict_ref.casefold() in aggregate_refs:
                    conflicting_aggregates.append((aggregate, tuple(conflict_ref.split(".", 1))))

        unresolved_aggregate_refs = False
        for aggregate in non_window_aggregates:
            if any(ref.kind == "unresolved" for ref in aggregate.refs):
                unresolved_aggregate_refs = True

        if conflicting_aggregates:
            for aggregate, (actual_table, actual_column) in conflicting_aggregates:
                if aggregate.function in {"SUM", "AVG", "MIN", "MAX"}:
                    errors.append(_error(
                        "METRIC_GRAIN_MISMATCH",
                        "指标粒度不匹配，存在错误事实表度量或订单金额重复聚合风险",
                        metric_key=metric_key,
                        implementation_key=implementation_key,
                        expected_measure=expected_ref,
                        actual_measure=f"{actual_table}.{actual_column}",
                    ))
            if unresolved_aggregate_refs:
                boundary.append("unresolved_aggregate_lineage")

        valid_expected_aggregates = []
        for aggregate in expected_aggregates:
            is_sum_distinct = aggregate.function == "SUM" and aggregate.distinct
            if is_sum_distinct:
                continue
            if (
                aggregate.function == expected_function
                and aggregate.distinct == expected_distinct
            ):
                valid_expected_aggregates.append(aggregate)
            else:
                # 中间预聚合 MAX/MIN 在按订单去重的子查询中允许作为安全预聚合。
                if (
                    aggregate.block is not query
                    and aggregate.function in {"MAX", "MIN", "ANY_VALUE"}
                    and _block_grouped_by_order(aggregate.block, analyzer)
                ):
                    continue
                errors.append(_error(
                    "METRIC_AGGREGATION_MISMATCH",
                    "指标聚合函数/去重方式与已解析口径不一致",
                    metric_key=metric_key,
                    implementation_key=implementation_key,
                    expected_measure=expected_ref,
                    actual_measure=f"{aggregate.function}{'(DISTINCT)' if aggregate.distinct else ''}({expected_measure})",
                ))

        if expected_aggregates and not valid_expected_aggregates and not conflicting_aggregates:
            # 已经给出聚合不匹配错误，不重复添加缺失。
            pass
        elif not expected_aggregates and not conflicting_aggregates:
            if unresolved_aggregate_refs or has_unresolved_derived_input(query, analyzer):
                boundary.append("unresolved_metric_aggregate_lineage")
                analyzer.unresolved_lineage = True
            else:
                errors.append(_error(
                    "METRIC_MEASURE_MISSING",
                    "SQL 未按已解析指标口径聚合期望度量字段",
                    metric_key=metric_key,
                    implementation_key=implementation_key,
                    expected_measure=expected_ref,
                    actual_measure=None,
                ))

        # 4. 一对多 JOIN 后订单金额重复聚合风险
        for block in blocks:
            block_physical = {ref.name for ref in block.physical_table_refs()}
            if expected_fact_table and expected_fact_table not in block_physical:
                continue
            block_has_order_sum = any(
                aggregate.block is block
                and aggregate.function == expected_function
                and not aggregate.distinct
                and expected_ref_folded in {f"{table}.{column}".casefold() for table, column in aggregate.physical_refs}
                for aggregate in non_window_aggregates
            )
            if not block_has_order_sum:
                continue
            for other_table in sorted(block_physical):
                if not expected_fact_table or other_table == expected_fact_table:
                    continue
                cardinality = _cardinality_between(
                    expected_fact_table, other_table, relation_lookup
                )
                if cardinality is None:
                    # 两张表通过中间表相连而非直接 JOIN，不在此处猜测基数。
                    continue
                if cardinality in {ONE_TO_MANY, MANY_TO_MANY}:
                    errors.append(_error(
                        "METRIC_ORDER_DUPLICATION_RISK",
                        f"指标事实表 {expected_fact_table} 经 {cardinality} 关系 JOIN {other_table} 后直接聚合，存在金额重复累计风险",
                        metric_key=metric_key,
                        implementation_key=implementation_key,
                        expected_measure=expected_ref,
                        actual_measure=expected_ref,
                        join_table=other_table,
                        cardinality=cardinality,
                    ))
                elif cardinality == UNKNOWN:
                    warnings.append(
                        f"join_cardinality_unknown:{expected_fact_table}-{other_table}"
                    )
                    boundary.append(f"join_cardinality_unknown:{expected_fact_table}-{other_table}")
                    analyzer.unresolved_lineage = True

        # 5. 固定过滤条件
        for filter_item in contract.get("filters") or []:
            if not isinstance(filter_item, dict) or not filter_item.get("column"):
                continue
            expected_column = str(filter_item["column"])
            operator = str(filter_item.get("operator") or "=").strip().upper()
            expected_value = filter_item.get("value")
            found_exact = False
            found_conflict = None
            seen_column = False
            for block in blocks:
                for tokens in (block.where_tokens, block.having_tokens):
                    for predicate in analyzer.find_predicates(block, tokens):
                        ref = predicate["column_ref"]
                        if ref.kind != "physical" or not ref.qualified:
                            continue
                        if ref.qualified.casefold() != expected_column.casefold():
                            continue
                        seen_column = True
                        pred_operator = predicate["operator"].upper()
                        values = [str(value) for value in predicate.get("values") or []]
                        if pred_operator == operator and len(values) == 1 and values[0] == str(expected_value):
                            found_exact = True
                        elif pred_operator == "IN" and values and all(value == str(expected_value) for value in values):
                            found_exact = True
                        else:
                            found_conflict = f"{pred_operator} {values}"
            if not found_exact:
                if found_conflict or seen_column:
                    errors.append(_error(
                        "METRIC_FILTER_VIOLATION",
                        f"指标固定过滤条件不符合已发布口径：{expected_column} {operator} {expected_value!r}",
                        metric_key=metric_key,
                        implementation_key=implementation_key,
                        expected_filter=filter_item,
                        actual_filter=found_conflict,
                    ))
                else:
                    errors.append(_error(
                        "METRIC_FILTER_MISSING",
                        f"SQL 缺少指标固定过滤条件：{expected_column} {operator} {expected_value!r}",
                        metric_key=metric_key,
                        implementation_key=implementation_key,
                        expected_filter=filter_item,
                    ))

        # 6. 时间字段约束
        expected_time_ref = str(contract.get("time_column") or "")
        if expected_time_ref:
            expected_time_column = expected_time_ref.split(".")[-1]
            filter_columns = {
                str(item.get("column") or "").split(".")[-1]
                for item in contract.get("filters") or []
                if isinstance(item, dict)
            }
            for block in blocks:
                for tokens in (block.where_tokens, block.having_tokens, block.order_by_tokens):
                    for ref in analyzer.resolve_refs(tokens, block):
                        if ref.kind != "physical" or not ref.table or not ref.column:
                            continue
                        column_lower = ref.column.casefold()
                        if not (column_lower.endswith("_time") or column_lower.endswith("_date")):
                            continue
                        if column_lower == expected_time_column.casefold() or column_lower in filter_columns:
                            continue
                        if _ref_near_time_operator(tokens, analyzer, block, ref):
                            errors.append(_error(
                                "METRIC_TIME_COLUMN_MISMATCH",
                                f"指标时间过滤必须使用已发布时间字段 {expected_time_ref}",
                                metric_key=metric_key,
                                implementation_key=implementation_key,
                                expected_time_column=expected_time_ref,
                                actual_time_column=ref.qualified,
                            ))

        verified = {
            "metric_key": metric_key,
            "implementation_key": implementation_key,
            "expected_measure": expected_ref,
            "expected_aggregation": contract.get("aggregation"),
            "expected_filters": list(contract.get("filters") or []),
            "expected_time_column": expected_time_ref,
            "matched_measures": sorted({
                f"{table}.{column}" for aggregate in valid_expected_aggregates
                for table, column in aggregate.physical_refs
            }),
        }
        return errors, warnings, boundary, verified


def _build_relation_lookup(
    relations: list[dict[str, Any]],
) -> dict[tuple[str, str, str, str], str]:
    lookup: dict[tuple[str, str, str, str], str] = {}
    for relation in relations:
        if not isinstance(relation, dict):
            continue
        source_table = str(relation.get("source_table") or "").casefold()
        source_column = str(relation.get("source_column") or "").casefold()
        target_table = str(relation.get("target_table") or "").casefold()
        target_column = str(relation.get("target_column") or "").casefold()
        if not (source_table and source_column and target_table and target_column):
            continue
        cardinality = normalize_cardinality(relation.get("cardinality"))
        lookup[(source_table, source_column, target_table, target_column)] = cardinality
        lookup[(target_table, target_column, source_table, source_column)] = inverse_cardinality(cardinality)
    return lookup


def _cardinality_between(
    left_table: str,
    right_table: str,
    relation_lookup: dict[tuple[str, str, str, str], str],
) -> str | None:
    left = left_table.casefold()
    right = right_table.casefold()
    cards = [
        cardinality for (source_table, _, target_table, _), cardinality in relation_lookup.items()
        if source_table == left and target_table == right
    ]
    if not cards:
        return None
    for card in cards:
        if card in {ONE_TO_MANY, MANY_TO_MANY}:
            return card
    return cards[0]


def _conflicting_measure_refs(contract: dict[str, Any]) -> set[str]:
    expected = str(contract.get("measure_ref") or "")
    conflicts: set[str] = set()
    for candidate in contract.get("candidates") or []:
        if not isinstance(candidate, dict):
            continue
        measure_ref = str(candidate.get("measure_ref") or "")
        fact_table = str(candidate.get("fact_table") or "")
        if measure_ref and measure_ref != expected and measure_ref.split(".", 1)[0] != expected.split(".", 1)[0]:
            conflicts.add(measure_ref)
    if not conflicts:
        fallback = {
            "fact_order_detail.total_sales_amount": {"fact_order.pay_amount"},
            "fact_order.pay_amount": {"fact_order_detail.total_sales_amount"},
        }
        conflicts |= fallback.get(expected, set())
    conflicts.discard(expected)
    return conflicts


def _block_grouped_by_order(block: QueryBlock, analyzer: SqlSemanticAnalyzer) -> bool:
    if not block.group_by_tokens:
        return False
    refs = analyzer.resolve_refs(block.group_by_tokens, block)
    return any(ref.kind == "physical" and ref.column.casefold() == "order_sn" for ref in refs)


def has_unresolved_derived_input(query: QueryBlock, analyzer: SqlSemanticAnalyzer) -> bool:
    return False


def _ref_near_time_operator(
    tokens: list[Token],
    analyzer: SqlSemanticAnalyzer,
    block: QueryBlock,
    target_ref: ResolvedRef,
) -> bool:
    """仅当时间字段处于比较/范围谓词附近时视为时间过滤。"""
    for index, token in enumerate(tokens):
        if token.kind != "ident":
            continue
        if (
            index + 2 < len(tokens)
            and tokens[index + 1].value == "."
            and tokens[index + 2].kind == "ident"
        ):
            ref = analyzer._resolve_qualified(tokens[index].value, tokens[index + 2].value, block)
            span = 3
        elif token.upper not in KEYWORDS:
            ref = analyzer._resolve_unqualified(token.value, block)
            span = 1
        else:
            continue
        if ref.kind != "physical" or ref.qualified.casefold() != target_ref.qualified.casefold():
            continue
        window = tokens[max(0, index - 3): min(len(tokens), index + span + 3)]
        if any(
            item.value in {">", ">=", "<", "<=", "=", "BETWEEN", "DATE_FORMAT", "DATE", "DATE_SUB", "DATE_ADD"}
            or item.upper in {"BETWEEN", "DATE_FORMAT", "DATE_SUB", "DATE_ADD"}
            for item in window
        ):
            return True
    return False


def _dedupe_errors(errors: list[dict[str, Any]]) -> list[dict[str, Any]]:
    unique: list[dict[str, Any]] = []
    seen: set[tuple] = set()
    for error in errors:
        key = (
            error.get("error_type"), error.get("metric_key"), error.get("expected_measure"),
            error.get("actual_measure"), error.get("actual_filter"), error.get("actual_time_column"),
            error.get("join_table"),
        )
        if key in seen:
            continue
        seen.add(key)
        unique.append(error)
    return unique
