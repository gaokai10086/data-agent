"""JOIN 关系结构化校验 V2.0。

复用现有 ``parse_sql_structure`` 产出（``ParsedSql`` / ``QueryBlock`` /
``JoinClause`` / ``TableRef``）及 ``SqlSemanticAnalyzer`` 的字段引用解析能力，
从 JOIN ``ON`` 条件中提取真实的物理表字段等值关联，并与 ``State.table_relations``
中已确认的可信关系做结构化比较。

本模块只进行确定性解析与比较，不查询 Meta 数据库、不调用模型、不修改 State。
"""
from __future__ import annotations

from typing import Any

from app.service.sql_error_handling import SQLReferenceError
from app.service.sql_semantic_validator import (
    KEYWORDS,
    JoinClause,
    ParsedSql,
    QueryBlock,
    SqlSemanticAnalyzer,
    SQLParseUnsupported,
    Token,
    parse_sql_structure,
)

JOIN_OPERATORS = frozenset({"=", "!=", "<>", ">", ">=", "<", "<="})
FILTER_KEYWORDS = frozenset({"IN", "BETWEEN", "IS", "LIKE"})
LITERAL_IDENTIFIERS = frozenset({"NULL", "TRUE", "FALSE"})


class SQLJoinRelationError(SQLReferenceError):
    """JOIN 关系结构化校验失败，可交给现有 SQL 纠错链路。"""

    def __init__(self, errors: list[dict[str, Any]], message: str | None = None):
        self.errors = errors or []
        if message is None:
            message = _format_join_error_message(self.errors)
        super().__init__(message)


def _format_relation(relation: dict[str, Any] | None) -> str:
    if not isinstance(relation, dict):
        return ""
    return (
        f"{relation.get('source_table', '')}.{relation.get('source_column', '')}"
        f" = {relation.get('target_table', '')}.{relation.get('target_column', '')}"
    )


def _format_join_error_message(errors: list[dict[str, Any]]) -> str:
    if not errors:
        return "SQL JOIN 关系校验失败"
    first = errors[0]
    reason = str(first.get("reason") or first.get("message") or "JOIN 关系不一致")
    actual = _format_relation(first.get("actual_relation"))
    expected = "；".join(
        _format_relation(item) for item in (first.get("expected_relations") or []) if isinstance(item, dict)
    )
    detail = reason
    if actual:
        detail += f"；实际 {actual}"
    if expected:
        detail += f"；可信候选 {expected}"
    return f"SQL JOIN 关系校验失败：{detail}"


def _norm(value: Any) -> str:
    return str(value or "").strip().casefold()


def _render_tokens(tokens: list[Token]) -> str:
    text = " ".join(str(token.value) for token in tokens)
    return (
        text.replace(" . ", ".")
        .replace("( ", "(")
        .replace(" )", ")")
        .replace(" , ", ", ")
    )


def _canonical_endpoints(
    source_table: Any,
    source_column: Any,
    target_table: Any,
    target_column: Any,
) -> tuple[tuple[str, str], ...]:
    """字段对无序归一化，使 a.x = b.y 与 b.y = a.x 等价。"""
    return tuple(sorted((
        (_norm(source_table), _norm(source_column)),
        (_norm(target_table), _norm(target_column)),
    )))


def _table_pair_key(left_table: Any, right_table: Any) -> tuple[str, str]:
    return tuple(sorted((_norm(left_table), _norm(right_table))))


def _display_expected_relation(relation: dict[str, Any]) -> dict[str, Any]:
    display = {
        "source_table": str(relation.get("source_table") or ""),
        "source_column": str(relation.get("source_column") or ""),
        "target_table": str(relation.get("target_table") or ""),
        "target_column": str(relation.get("target_column") or ""),
        "operator": str(relation.get("operator") or relation.get("join_operator") or "=").strip() or "=",
    }
    if relation.get("cardinality"):
        display["cardinality"] = relation.get("cardinality")
    if relation.get("relation_type"):
        display["relation_type"] = relation.get("relation_type")
    return display


def _build_expected_relations(table_relations: list[dict[str, Any]] | None) -> dict[tuple[str, str], list[dict[str, Any]]]:
    """按物理表对索引 State.table_relations；只做内存归一化，不修改原数据。"""
    expected: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for relation in table_relations or []:
        if not isinstance(relation, dict):
            continue
        source_table = relation.get("source_table")
        source_column = relation.get("source_column")
        target_table = relation.get("target_table")
        target_column = relation.get("target_column")
        if not all((source_table, source_column, target_table, target_column)):
            continue
        operator = str(relation.get("operator") or relation.get("join_operator") or "=").strip() or "="
        pair_key = _table_pair_key(source_table, target_table)
        expected.setdefault(pair_key, []).append({
            "endpoints": _canonical_endpoints(source_table, source_column, target_table, target_column),
            "operator": _norm(operator),
            "display": _display_expected_relation(relation),
        })
    return expected


def _matching_paren(tokens: list[Token], start: int) -> int:
    depth = 0
    for index in range(start, len(tokens)):
        if tokens[index].value == "(":
            depth += 1
        elif tokens[index].value == ")":
            depth -= 1
            if depth == 0:
                return index
    return -1


def _strip_outer_parens(tokens: list[Token]) -> list[Token]:
    result = list(tokens)
    while len(result) >= 2 and result[0].value == "(":
        close = _matching_paren(result, 0)
        if close != len(result) - 1:
            break
        result = result[1:-1]
    return result


def _split_top_level_and(tokens: list[Token]) -> list[list[Token]]:
    """按顶层 AND 拆分 ON 条件；跳过 BETWEEN ... AND ... 中的 AND。"""
    parts: list[list[Token]] = []
    current: list[Token] = []
    depth = 0
    between_pending = False
    for token in tokens:
        if token.value == "(":
            depth += 1
        elif token.value == ")":
            depth = max(0, depth - 1)
        if depth == 0 and token.kind == "ident":
            upper = token.upper
            if upper == "BETWEEN":
                between_pending = True
            elif upper == "AND":
                if between_pending:
                    between_pending = False
                else:
                    if current:
                        parts.append(current)
                    current = []
                    continue
        current.append(token)
    if current:
        parts.append(current)
    return parts


def _contains_keyword(tokens: list[Token], keyword: str) -> bool:
    return any(token.kind == "ident" and token.upper == keyword for token in tokens)


def _parse_column_operand(tokens: list[Token], index: int) -> tuple[dict[str, Any], int] | None:
    if index >= len(tokens):
        return None
    token = tokens[index]
    if token.kind != "ident" or token.upper in KEYWORDS:
        return None
    # 仅支持 table.column 或 column；三段式及更复杂限定名记录为不支持。
    if index + 2 < len(tokens) and tokens[index + 1].value == "." and tokens[index + 2].kind == "ident":
        if index + 3 < len(tokens) and tokens[index + 3].value == ".":
            return None
        return {"kind": "column", "tokens": tokens[index:index + 3]}, index + 3
    return {"kind": "column", "tokens": [token]}, index + 1


def _parse_literal_operand(tokens: list[Token], index: int) -> tuple[dict[str, Any], int] | None:
    if index >= len(tokens):
        return None
    token = tokens[index]
    if token.kind in {"string", "number"}:
        return {"kind": "literal", "tokens": [token]}, index + 1
    if token.kind == "ident" and token.upper in LITERAL_IDENTIFIERS:
        return {"kind": "literal", "tokens": [token]}, index + 1
    if token.value in {"-", "+"} and index + 1 < len(tokens) and tokens[index + 1].kind == "number":
        return {"kind": "literal", "tokens": tokens[index:index + 2]}, index + 2
    return None


def _parse_operand(tokens: list[Token], index: int) -> tuple[dict[str, Any], int] | None:
    literal = _parse_literal_operand(tokens, index)
    if literal is not None:
        return literal
    column = _parse_column_operand(tokens, index)
    if column is not None:
        return column
    return None


def _classify_conjunct(tokens: list[Token]) -> dict[str, Any]:
    """把单个 ON 合取条件分类为字段等值关系、字段过滤或解析边界。"""
    tokens = _strip_outer_parens(tokens)
    if not tokens:
        return {"kind": "unsupported", "reason": "empty_join_condition"}
    if _contains_keyword(tokens, "OR"):
        return {"kind": "unsupported", "reason": "join_on_or_unsupported"}
    if _contains_keyword(tokens, "SELECT"):
        return {"kind": "unsupported", "reason": "join_on_subquery_unsupported"}

    left = _parse_operand(tokens, 0)
    if left is None:
        return {"kind": "unsupported", "reason": "join_on_expression_unsupported"}
    left_operand, index = left
    if index >= len(tokens):
        return {"kind": "unsupported", "reason": "join_on_missing_operator"}

    op_token = tokens[index]
    # 字段 + IN / BETWEEN / IS / LIKE（含 NOT 形式）视为业务过滤条件。
    is_negated_filter = op_token.kind == "ident" and op_token.upper == "NOT" and index + 1 < len(tokens)
    filter_op_token = tokens[index + 1] if is_negated_filter else op_token
    if (
        left_operand["kind"] == "column"
        and filter_op_token.kind == "ident"
        and filter_op_token.upper in FILTER_KEYWORDS
        and index + (2 if is_negated_filter else 1) < len(tokens)
    ):
        return {"kind": "filter", "operator": filter_op_token.upper}

    if op_token.value not in JOIN_OPERATORS:
        return {"kind": "unsupported", "reason": "join_on_operator_unsupported"}
    operator = op_token.value
    right = _parse_operand(tokens, index + 1)
    if right is None:
        return {"kind": "unsupported", "reason": "join_on_expression_unsupported"}
    right_operand, end = right
    if end != len(tokens):
        return {"kind": "unsupported", "reason": "join_on_expression_unsupported"}

    if left_operand["kind"] == "column" and right_operand["kind"] == "column":
        if operator == "=":
            return {
                "kind": "column_equality",
                "operator": operator,
                "left": left_operand,
                "right": right_operand,
            }
        return {"kind": "unsupported", "reason": "non_equality_column_comparison"}
    if left_operand["kind"] == "column" or right_operand["kind"] == "column":
        return {"kind": "filter", "operator": operator}
    return {"kind": "literal_predicate", "operator": operator}


def _resolve_operand_column(
    operand: dict[str, Any],
    block: QueryBlock,
    analyzer: SqlSemanticAnalyzer,
) -> tuple[Any | None, str | None]:
    refs = analyzer.resolve_refs(operand["tokens"], block)
    if len(refs) != 1:
        return None, "unresolved_join_column"
    ref = refs[0]
    if ref.kind == "physical" and ref.table and ref.column:
        return ref, None
    if ref.kind == "derived":
        return None, "derived_join_column"
    return None, "unresolved_join_column"


def _clean_actual_relation(relation: dict[str, Any]) -> dict[str, Any]:
    return {
        "source_table": relation.get("source_table"),
        "source_column": relation.get("source_column"),
        "target_table": relation.get("target_table"),
        "target_column": relation.get("target_column"),
        "operator": relation.get("operator") or "=",
    }


def _empty_result(status: str = "not_applicable", boundary_notes: list[str] | None = None) -> dict[str, Any]:
    return {
        "version": "1.0",
        "status": status,
        "errors": [],
        "warnings": [],
        "boundary_notes": list(boundary_notes or []),
        "actual_relations": [],
        "verified_relations": [],
        "unverified_relations": [],
        "join_count": 0,
    }


def _walk_blocks_with_index(root: QueryBlock) -> list[tuple[int, QueryBlock]]:
    result: list[tuple[int, QueryBlock]] = []

    def visit(block: QueryBlock) -> None:
        result.append((len(result), block))
        for _, child in block.all_child_queries():
            visit(child)

    visit(root)
    return result


def _analyze_join_clause(
    join: JoinClause,
    block_index: int,
    join_index: int,
    block: QueryBlock,
    analyzer: SqlSemanticAnalyzer,
    canonical_tables: dict[str, str],
) -> tuple[list[dict[str, Any]], list[str], list[dict[str, Any]]]:
    """分析单个 JoinClause，返回实际关系、边界说明与未验证关系。"""
    actual: list[dict[str, Any]] = []
    boundaries: list[str] = []
    unverified: list[dict[str, Any]] = []
    join_type_upper = str(join.join_type or "").upper()
    location = f"block_{block_index}.join_{join_index}"

    if "NATURAL" in join_type_upper:
        boundaries.append(f"natural_join_unsupported:{location}")
        return actual, boundaries, unverified
    if join.using_tokens:
        boundaries.append(f"using_join_unsupported:{location}")
        return actual, boundaries, unverified
    if join.table.is_derived:
        boundaries.append(f"derived_table_join_unsupported:{location}")
        return actual, boundaries, unverified
    if not join.on_tokens:
        boundaries.append(f"join_without_on_condition:{location}")
        return actual, boundaries, unverified

    tokens = list(join.on_tokens)
    if _contains_keyword(tokens, "OR"):
        boundaries.append(f"join_on_or_unsupported:{location}")
        return actual, boundaries, unverified

    on_condition = _render_tokens(tokens)
    relation_found = False
    unsupported_found = False
    for conjunct in _split_top_level_and(tokens):
        classification = _classify_conjunct(conjunct)
        kind = classification["kind"]
        if kind == "unsupported":
            unsupported_found = True
            boundaries.append(
                f"join_condition_unsupported:{classification.get('reason')}:{location}"
            )
            continue
        if kind in {"filter", "literal_predicate"}:
            continue
        if kind != "column_equality":
            unsupported_found = True
            boundaries.append(f"join_condition_unsupported:unknown_kind:{location}")
            continue

        left_ref, left_error = _resolve_operand_column(classification["left"], block, analyzer)
        right_ref, right_error = _resolve_operand_column(classification["right"], block, analyzer)
        if left_error or right_error:
            unsupported_found = True
            reason = left_error or right_error
            boundaries.append(f"join_condition_unsupported:{reason}:{location}")
            unverified.append({
                "reason": reason,
                "on_condition": on_condition,
                "block_index": block_index,
                "join_index": join_index,
            })
            continue

        left_table_name = canonical_tables.get(str(left_ref.table).casefold(), str(left_ref.table))
        right_table_name = canonical_tables.get(str(right_ref.table).casefold(), str(right_ref.table))
        left_instance = str(left_ref.qualifier or left_ref.table).casefold()
        right_instance = str(right_ref.qualifier or right_ref.table).casefold()
        if left_table_name.casefold() == right_table_name.casefold() and left_instance == right_instance:
            # 同一表实例内的列比较更接近业务过滤条件，不当作跨表 JOIN 关系。
            continue

        relation_found = True
        actual.append({
            "source_table": left_table_name,
            "source_column": left_ref.column,
            "target_table": right_table_name,
            "target_column": right_ref.column,
            "operator": classification.get("operator") or "=",
            "join_type": join.join_type,
            "block_index": block_index,
            "join_index": join_index,
            "on_condition": on_condition,
        })

    if not relation_found and not unsupported_found:
        boundaries.append(f"join_without_relation_condition:{location}")
    return actual, boundaries, unverified


def validate_join_relations(
    *,
    sql: str = "",
    table_relations: list[dict[str, Any]] | None = None,
    table_infos: list[dict[str, Any]] | None = None,
    parsed: ParsedSql | None = None,
    parse_boundary: list[str] | None = None,
) -> dict[str, Any]:
    """提取实际 JOIN 关系并与 State.table_relations 中可信关系比较。

    返回状态：``passed`` / ``failed`` / ``not_verified`` / ``not_applicable``。
    不抛业务失败异常；由调用方根据 ``status == "failed"`` 决定是否进入纠错。
    """
    if parsed is None:
        if parse_boundary:
            return _empty_result("not_verified", list(parse_boundary))
        if not str(sql or "").strip():
            return _empty_result("not_verified", ["sql_empty"])
        try:
            parsed = parse_sql_structure(sql)
        except SQLParseUnsupported as exc:
            return _empty_result("not_verified", [f"sql_parse_unsupported:{exc}"])
        except Exception as exc:  # noqa: BLE001 - 解析边界显式保留
            return _empty_result("not_verified", [f"sql_parse_error:{type(exc).__name__}:{exc}"])

    table_infos = table_infos or []
    analyzer = SqlSemanticAnalyzer(table_infos)
    canonical_tables = {
        str(name).casefold(): str(name)
        for name in analyzer.table_columns
    }
    blocks = _walk_blocks_with_index(parsed.query)

    actual_relations: list[dict[str, Any]] = []
    boundary_notes: list[str] = []
    unverified_relations: list[dict[str, Any]] = []
    join_count = 0

    for block_index, block in blocks:
        for join_index, join in enumerate(block.joins):
            join_count += 1
            clauses, boundaries, unverified = _analyze_join_clause(
                join=join,
                block_index=block_index,
                join_index=join_index,
                block=block,
                analyzer=analyzer,
                canonical_tables=canonical_tables,
            )
            actual_relations.extend(clauses)
            boundary_notes.extend(boundaries)
            unverified_relations.extend(unverified)

    if join_count == 0:
        return _empty_result("not_applicable")

    expected_map = _build_expected_relations(table_relations)
    errors: list[dict[str, Any]] = []
    warnings: list[str] = []
    verified_relations: list[dict[str, Any]] = []

    for relation in actual_relations:
        pair_key = _table_pair_key(relation["source_table"], relation["target_table"])
        candidates = expected_map.get(pair_key) or []
        clean_actual = _clean_actual_relation(relation)
        if len(candidates) > 1:
            label = f"{_norm(relation['source_table'])}-{_norm(relation['target_table'])}"
            warnings.append(f"multiple_expected_join_relations:{label}")
        if not candidates:
            label = f"{_norm(relation['source_table'])}-{_norm(relation['target_table'])}"
            boundary_notes.append(f"no_confirmed_join_relation:{label}:block_{relation['block_index']}.join_{relation['join_index']}")
            unverified_relations.append({
                "actual_relation": clean_actual,
                "reason": "no_confirmed_join_relation",
                "block_index": relation["block_index"],
                "join_index": relation["join_index"],
                "on_condition": relation.get("on_condition"),
            })
            continue

        actual_endpoints = _canonical_endpoints(
            relation["source_table"],
            relation["source_column"],
            relation["target_table"],
            relation["target_column"],
        )
        actual_operator = _norm(relation.get("operator") or "=")
        matched = next(
            (
                candidate for candidate in candidates
                if candidate["endpoints"] == actual_endpoints and candidate["operator"] == actual_operator
            ),
            None,
        )
        if matched is not None:
            verified_relations.append({
                "actual_relation": clean_actual,
                "expected_relation": matched["display"],
                "block_index": relation["block_index"],
                "join_index": relation["join_index"],
            })
            continue

        errors.append({
            "error_type": "JOIN_RELATION_MISMATCH",
            "status": "failed",
            "repairable": True,
            "reason": "SQL实际使用的JOIN关系与已确认的表关联关系不一致",
            "message": "SQL实际使用的JOIN关系与已确认的表关联关系不一致",
            "actual_relation": clean_actual,
            "expected_relations": [candidate["display"] for candidate in candidates],
            "join_type": relation.get("join_type"),
            "block_index": relation["block_index"],
            "join_index": relation["join_index"],
            "on_condition": relation.get("on_condition"),
        })

    boundary_notes = list(dict.fromkeys(boundary_notes))
    if errors:
        status = "failed"
    elif boundary_notes or unverified_relations:
        status = "not_verified"
    elif actual_relations:
        status = "passed"
    else:
        # 存在 JOIN 但没有任何可确认的关系条件，不能标记为通过。
        status = "not_verified"
        boundary_notes.append("join_relation_unverified:no_actual_relation")

    return {
        "version": "1.0",
        "status": status,
        "errors": errors,
        "warnings": list(dict.fromkeys(warnings)),
        "boundary_notes": boundary_notes,
        "actual_relations": actual_relations,
        "verified_relations": verified_relations,
        "unverified_relations": unverified_relations,
        "join_count": join_count,
    }
