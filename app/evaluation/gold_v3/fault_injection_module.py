# -*- coding: utf-8 -*-
"""SQL 纠错机制故障注入专项评测 V1.0：注入模块、结果对账与判定。

本模块只被专项评测 Runner 与确定性测试使用，不修改任何生产业务代码：
- 测试专用 Lean Graph 复制生产 ``data_query_graph`` 的 13 个节点与全部边/条件路由，
  仅将 ``validate_sql`` 节点替换为测试包装器；
- 包装器在真实 ``validate_sql`` 执行前，按注入模式确定性地改写 state["sql"]，
  然后把注入后的 SQL 交给真实校验节点、真实路由、真实 ``correct_sql`` /
  ``execute_sql`` / ``translate_error``；
- 注入记录通过 ContextVar 归属到当前用例，支持并发隔离；
- 结果对账独立实现：严格区分 NULL 与 0，忽略行顺序与列顺序/别名差异，
  对数值使用 1e-6 绝对容差，对日期做格式归一化，并要求聚合粒度（行数）一致。
"""
from __future__ import annotations

import contextvars
import functools
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from typing import Any, Awaitable, Callable

from app.evaluation.gold_v3.fault_injection_cases import (
    CONTROL_CASE_IDS,
    FAULT_CASE_IDS,
    RECOVERABLE_FAULT_IDS,
    InjectionMutationError,
)

INJECTION_LOCATION = "test_graph.validate_sql_wrapper_before_real_validate"
INJECTION_MODES = ("inject_once", "inject_always", "no_injection")
NUMERIC_TOLERANCE = Decimal("0.000001")

# ==================== 注入计划与记录 ====================


@dataclass
class InjectionPlan:
    case_id: str
    fault_type: str
    injection_mode: str
    baseline_sql: str
    mutation_name: str | None = None
    mutation: Callable[[str], str] | None = None


def build_plan(case: dict[str, Any]) -> InjectionPlan:
    mode = str(case.get("injection_mode") or "no_injection")
    if mode not in INJECTION_MODES:
        raise ValueError(f"不支持的注入模式：{mode}")
    if mode != "no_injection" and not callable(case.get("mutation")):
        raise ValueError(f"故障案例 {case.get('case_id')} 缺少可调用的 mutation")
    return InjectionPlan(
        case_id=str(case["case_id"]),
        fault_type=str(case.get("fault_type") or ""),
        injection_mode=mode,
        baseline_sql=str(case.get("baseline_sql") or ""),
        mutation_name=case.get("mutation_name"),
        mutation=case.get("mutation"),
    )


@dataclass
class InjectionRecorder:
    plan: InjectionPlan
    events: list[dict[str, Any]] = field(default_factory=list)
    validation_history: list[dict[str, Any]] = field(default_factory=list)
    validate_attempt_count: int = 0
    model_generated_sql: str | None = None

    @property
    def injection_count(self) -> int:
        return sum(1 for event in self.events if event.get("changed"))

    @property
    def injection_attempt_count(self) -> int:
        return len(self.events)

    def first_event(self) -> dict[str, Any] | None:
        return self.events[0] if self.events else None


CURRENT_INJECTION_RECORDER: contextvars.ContextVar[InjectionRecorder | None] = (
    contextvars.ContextVar("sql_fault_injection_recorder", default=None)
)
CURRENT_NODE_LABEL: contextvars.ContextVar[str | None] = (
    contextvars.ContextVar("sql_fault_injection_node_label", default=None)
)


def _validation_entry(
    *,
    attempt: int,
    sql: Any,
    injection_applied: bool,
    result: dict[str, Any],
    state_retry_count: Any,
) -> dict[str, Any]:
    return {
        "attempt": attempt,
        "sql": sql,
        "injection_applied": bool(injection_applied),
        "error": result.get("error"),
        "sql_error_kind": result.get("sql_error_kind"),
        "sql_error_stage": result.get("sql_error_stage"),
        "retry_count": result.get("retry_count", state_retry_count),
        "sql_semantic_status": result.get("sql_semantic_status"),
        "sql_semantic_errors": result.get("sql_semantic_errors") or [],
        "sql_query_semantic_status": result.get("sql_query_semantic_status"),
        "sql_query_semantic_errors": result.get("sql_query_semantic_errors") or [],
        "sql_semantic_report": result.get("sql_semantic_report"),
    }


def make_validate_sql_with_injection(real_validate_sql: Callable[..., Awaitable[dict]]):
    """包装真实 validate_sql：入口处注入故障，随后调用真实校验逻辑。

    注入后的 SQL 通过返回值 ``sql`` 写回 State，使后续 correct_sql / execute_sql
    看到的是同一份被注入 SQL；生产 ``validate_sql`` 文件本身保持不变。
    """

    async def validate_sql_with_injection(state: dict, runtime: Any) -> dict:
        recorder = CURRENT_INJECTION_RECORDER.get()
        current_sql = state.get("sql")
        if recorder is None:
            return await real_validate_sql(state, runtime)

        plan = recorder.plan
        attempt = recorder.validate_attempt_count + 1
        recorder.validate_attempt_count = attempt
        if recorder.model_generated_sql is None and attempt == 1:
            recorder.model_generated_sql = current_sql

        if plan.injection_mode == "no_injection":
            result = await real_validate_sql(state, runtime)
            recorder.validation_history.append(
                _validation_entry(
                    attempt=attempt,
                    sql=current_sql,
                    injection_applied=False,
                    result=result,
                    state_retry_count=state.get("retry_count", 0),
                )
            )
            return result

        should_inject = plan.injection_mode == "inject_always" or (
            plan.injection_mode == "inject_once" and attempt == 1
        )
        injection_event: dict[str, Any] | None = None
        state_for_validation = state
        sql_used = current_sql
        injected_changed = False

        if should_inject:
            if attempt == 1:
                source_sql = plan.baseline_sql
                source_kind = "baseline_gold_sql"
                trigger = "initial_sql_after_generate"
            else:
                source_sql = current_sql
                source_kind = "corrected_sql"
                trigger = "sql_after_correct_sql"
            injection_event = {
                "case_id": plan.case_id,
                "injection_mode": plan.injection_mode,
                "attempt": attempt,
                "injection_location": INJECTION_LOCATION,
                "trigger": trigger,
                "pre_injection_state_sql": current_sql,
                "original_sql": source_sql,
                "source_sql_kind": source_kind,
                "mutation_name": plan.mutation_name,
                "injected_sql": None,
                "changed": False,
                "error": None,
            }
            try:
                if not isinstance(source_sql, str):
                    raise InjectionMutationError("注入源 SQL 不是字符串")
                injected_sql = plan.mutation(source_sql)  # type: ignore[misc]
                if not isinstance(injected_sql, str) or not injected_sql.strip():
                    raise InjectionMutationError("变异结果为空")
                injection_event["injected_sql"] = injected_sql
                injection_event["changed"] = injected_sql != source_sql
                if not injection_event["changed"]:
                    injection_event["error"] = "mutation_result_identical"
            except Exception as exc:  # noqa: BLE001 - 记录注入失败而不是中断评测
                injection_event["error"] = f"{type(exc).__name__}: {exc}"
            recorder.events.append(injection_event)
            if injection_event["changed"]:
                sql_used = injection_event["injected_sql"]
                injected_changed = True
                state_for_validation = dict(state)
                state_for_validation["sql"] = sql_used

        result = await real_validate_sql(state_for_validation, runtime)
        if injected_changed:
            result = dict(result)
            # 将注入后的 SQL 写回 State，确保 correct_sql/execute_sql 使用同一份 SQL。
            result["sql"] = sql_used

        entry = _validation_entry(
            attempt=attempt,
            sql=sql_used,
            injection_applied=injected_changed,
            result=result,
            state_retry_count=state_for_validation.get("retry_count", 0),
        )
        recorder.validation_history.append(entry)
        if injection_event is not None:
            injection_event["validation_error"] = result.get("error")
            injection_event["validation_error_kind"] = result.get("sql_error_kind")
            injection_event["validation_error_stage"] = result.get("sql_error_stage")
            injection_event["validation_retry_count"] = result.get(
                "retry_count", state_for_validation.get("retry_count", 0)
            )
        return result

    return validate_sql_with_injection


def wrap_node_with_label(node_fn: Callable, label: str):
    """只读观测包装：为节点执行期间打上标签，供 LLM 回调归属调用节点。"""

    @functools.wraps(node_fn)
    async def wrapped(*args: Any, **kwargs: Any):
        token = CURRENT_NODE_LABEL.set(label)
        try:
            return await node_fn(*args, **kwargs)
        finally:
            CURRENT_NODE_LABEL.reset(token)

    return wrapped


# ==================== 测试专用 Lean Graph ====================


def build_fault_injection_graph():
    """构建与生产 Lean Graph 拓扑一致、仅 validate_sql 注入包装的测试图。"""
    from langgraph.constants import END, START
    from langgraph.graph import StateGraph

    from app.agent.data_agent.context import DataAgentContext
    from app.agent.data_agent.nodes.add_context import add_context
    from app.agent.data_agent.nodes.build_schema_context import build_schema_context
    from app.agent.data_agent.nodes.column_recall import column_recall
    from app.agent.data_agent.nodes.correct_sql import correct_sql
    from app.agent.data_agent.nodes.example_recall import example_recall
    from app.agent.data_agent.nodes.execute_sql import execute_sql
    from app.agent.data_agent.nodes.extract_keywords import extract_keywords
    from app.agent.data_agent.nodes.generate_sql import generate_sql
    from app.agent.data_agent.nodes.metric_recall import metric_recall
    from app.agent.data_agent.nodes.merge_retrieved_info import merge_retrieved_info
    from app.agent.data_agent.nodes.translate_error import translate_error
    from app.agent.data_agent.nodes.validate_sql import validate_sql as real_validate_sql
    from app.agent.data_agent.nodes.value_recall import value_recall
    from app.agent.data_agent.sql_routing import (
        route_after_execution,
        route_after_validation,
    )
    from app.agent.data_agent.state import DataAgentState

    builder = StateGraph(state_schema=DataAgentState, context_schema=DataAgentContext)

    # 节点集合与生产 data_query_graph 完全一致；仅 validate_sql 增加注入包装，
    # generate_sql/correct_sql 增加只读节点标签包装（行为不变）。
    builder.add_node("extract_keywords", extract_keywords)
    builder.add_node("column_recall", column_recall)
    builder.add_node("value_recall", value_recall)
    builder.add_node("metric_recall", metric_recall)
    builder.add_node("example_recall", example_recall)
    builder.add_node("merge_retrieved_info", merge_retrieved_info)
    builder.add_node("build_schema_context", build_schema_context)
    builder.add_node("add_context", add_context)
    builder.add_node("generate_sql", wrap_node_with_label(generate_sql, "generate_sql"))
    builder.add_node(
        "validate_sql", make_validate_sql_with_injection(real_validate_sql)
    )
    builder.add_node("correct_sql", wrap_node_with_label(correct_sql, "correct_sql"))
    builder.add_node("translate_error", translate_error)
    builder.add_node("execute_sql", execute_sql)

    builder.add_edge(START, "extract_keywords")
    builder.add_edge("extract_keywords", "column_recall")
    builder.add_edge("extract_keywords", "value_recall")
    builder.add_edge("extract_keywords", "metric_recall")
    builder.add_edge("extract_keywords", "example_recall")
    builder.add_edge("column_recall", "merge_retrieved_info")
    builder.add_edge("value_recall", "merge_retrieved_info")
    builder.add_edge("metric_recall", "merge_retrieved_info")
    builder.add_edge("example_recall", "merge_retrieved_info")
    builder.add_edge("merge_retrieved_info", "build_schema_context")
    builder.add_edge("build_schema_context", "add_context")
    builder.add_edge("add_context", "generate_sql")
    builder.add_edge("generate_sql", "validate_sql")
    builder.add_conditional_edges(
        "validate_sql",
        route_after_validation,
        {
            "execute_sql": "execute_sql",
            "correct_sql": "correct_sql",
            "translate_error": "translate_error",
        },
    )
    builder.add_edge("correct_sql", "validate_sql")
    builder.add_conditional_edges(
        "execute_sql",
        route_after_execution,
        {
            "result_analysis": END,
            "correct_sql": "correct_sql",
            "translate_error": "translate_error",
        },
    )
    builder.add_edge("translate_error", END)
    return builder.compile()


def graph_topology_signature(graph) -> tuple[list[str], list[tuple[str, str, Any]]]:
    drawable = graph.get_graph()
    nodes = sorted(drawable.nodes)
    edges = sorted(
        (edge.source, edge.target, getattr(edge, "data", None))
        for edge in drawable.edges
    )
    return nodes, edges


# ==================== 结果对账 ====================

_DATE_LIKE_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})"
    r"(?:[ T](\d{2}):(\d{2})(?::(\d{2})(?:\.(\d+))?)?)?$"
)


def _normalize_date_string(value: str) -> str | None:
    match = _DATE_LIKE_RE.match(value.strip())
    if not match:
        return None
    year, month, day, hour, minute, second, _ = match.groups()
    try:
        parsed = datetime(
            int(year), int(month), int(day),
            int(hour or 0), int(minute or 0), int(second or 0),
        )
    except ValueError:
        return None
    if parsed.hour == 0 and parsed.minute == 0 and parsed.second == 0:
        return parsed.date().isoformat()
    return parsed.strftime("%Y-%m-%d %H:%M:%S")


def _to_decimal(value: Any) -> Decimal | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return None
        try:
            return Decimal(str(value))
        except InvalidOperation:
            return None
    return None


def _normalize_value(value: Any) -> tuple[str, Any]:
    if value is None:
        return ("none", None)
    if isinstance(value, bool):
        return ("bool", value)
    if isinstance(value, datetime):
        return ("date", _normalize_date_string(value.isoformat(sep=" ")))
    if isinstance(value, date):
        return ("date", value.isoformat())
    if isinstance(value, time):
        return ("str", value.isoformat())
    numeric = _to_decimal(value)
    if numeric is not None:
        return ("num", numeric)
    if isinstance(value, str):
        normalized_date = _normalize_date_string(value)
        if normalized_date is not None:
            return ("date", normalized_date)
        return ("str", value)
    return ("str", str(value))


def _values_match(left: Any, right: Any) -> bool:
    left_kind, left_value = _normalize_value(left)
    right_kind, right_value = _normalize_value(right)
    if left_kind != right_kind:
        return False
    if left_kind == "num":
        return abs(left_value - right_value) <= NUMERIC_TOLERANCE
    return left_value == right_value


def _sort_key(value: Any) -> tuple[int, Any]:
    kind, normalized = _normalize_value(value)
    if kind == "none":
        return (0, 0)
    if kind == "bool":
        return (1, int(normalized))
    if kind == "num":
        return (2, normalized)
    return (3, str(normalized))


def _rows_as_dicts(rows: list[Any]) -> list[dict[str, Any]] | None:
    result: list[dict[str, Any]] = []
    for row in rows:
        if isinstance(row, dict):
            result.append(row)
        elif isinstance(row, (list, tuple)):
            result.append({f"col_{idx}": value for idx, value in enumerate(row)})
        else:
            result.append({"col_0": row})
    return result


def _columns_multiset_match(
    left_values: list[Any], right_values: list[Any]
) -> bool:
    if len(left_values) != len(right_values):
        return False
    left_sorted = sorted(left_values, key=_sort_key)
    right_sorted = sorted(right_values, key=_sort_key)
    return all(
        _values_match(left, right)
        for left, right in zip(left_sorted, right_sorted)
    )


def _infer_column_mapping(
    actual_columns: list[str],
    actual_rows: list[dict[str, Any]],
    expected_columns: list[str],
    expected_rows: list[dict[str, Any]],
) -> dict[str, str] | None:
    if len(actual_columns) != len(expected_columns):
        return None
    lowered_actual = {name.casefold(): name for name in actual_columns}
    if {name.casefold() for name in expected_columns} == set(lowered_actual):
        return {name: lowered_actual[name.casefold()] for name in expected_columns}

    actual_values = {
        name: [row.get(name) for row in actual_rows] for name in actual_columns
    }
    expected_values = {
        name: [row.get(name) for row in expected_rows] for name in expected_columns
    }
    compatibility = {
        expected_name: [
            actual_name
            for actual_name in actual_columns
            if _columns_multiset_match(
                actual_values[actual_name], expected_values[expected_name]
            )
        ]
        for expected_name in expected_columns
    }
    match_actual: dict[str, str] = {}

    def _augment(expected_name: str, seen: set[str]) -> bool:
        for actual_name in compatibility[expected_name]:
            if actual_name in seen:
                continue
            seen.add(actual_name)
            if actual_name not in match_actual or _augment(
                match_actual[actual_name], seen
            ):
                match_actual[actual_name] = expected_name
                return True
        return False

    for expected_name in expected_columns:
        if not _augment(expected_name, set()):
            return None
    return {expected_name: actual_name for actual_name, expected_name in match_actual.items()}


def _row_example(row: dict[str, Any], columns: list[str]) -> dict[str, Any]:
    return {column: _jsonable(row.get(column)) for column in columns}


def compare_results(
    actual_rows: Any,
    expected_rows: Any,
    *,
    tolerance: Decimal = NUMERIC_TOLERANCE,
) -> dict[str, Any]:
    """严格对账：NULL≠0，忽略行/列顺序与列别名，数值容差 1e-6，日期归一化。"""
    global NUMERIC_TOLERANCE
    previous_tolerance = NUMERIC_TOLERANCE
    NUMERIC_TOLERANCE = tolerance
    try:
        return _compare_results_impl(actual_rows, expected_rows, tolerance)
    finally:
        NUMERIC_TOLERANCE = previous_tolerance


def _compare_results_impl(
    actual_rows: Any, expected_rows: Any, tolerance: Decimal
) -> dict[str, Any]:
    if not isinstance(actual_rows, list):
        return {
            "match": False,
            "reason": "实际结果不是行列表",
            "actual_row_count": None,
            "expected_row_count": len(expected_rows) if isinstance(expected_rows, list) else None,
            "tolerance": str(tolerance),
        }
    if not isinstance(expected_rows, list):
        return {
            "match": False,
            "reason": "预期结果不是行列表",
            "actual_row_count": len(actual_rows),
            "expected_row_count": None,
            "tolerance": str(tolerance),
        }
    actual = _rows_as_dicts(actual_rows)
    expected = _rows_as_dicts(expected_rows)
    assert actual is not None and expected is not None
    base = {
        "actual_row_count": len(actual),
        "expected_row_count": len(expected),
        "tolerance": str(tolerance),
        "null_equals_zero": False,
        "row_order_ignored": True,
        "column_order_ignored": True,
    }
    if not actual and not expected:
        return {**base, "match": True, "reason": "双方均为空结果集", "column_mapping": {}}
    if not actual:
        return {**base, "match": False, "reason": "实际结果为空，预期非空"}
    if not expected:
        return {**base, "match": False, "reason": "预期结果为空，实际非空"}

    actual_columns = list(actual[0].keys())
    expected_columns = list(expected[0].keys())
    if any(set(row.keys()) != set(actual_columns) for row in actual):
        return {**base, "match": False, "reason": "实际结果各行字段不一致"}
    if any(set(row.keys()) != set(expected_columns) for row in expected):
        return {**base, "match": False, "reason": "预期结果各行字段不一致"}
    if len(actual_columns) != len(expected_columns):
        return {
            **base,
            "match": False,
            "reason": f"列数不一致：实际 {len(actual_columns)} 列，预期 {len(expected_columns)} 列",
            "actual_columns": actual_columns,
            "expected_columns": expected_columns,
        }

    mapping = _infer_column_mapping(actual_columns, actual, expected_columns, expected)
    if mapping is None:
        return {
            **base,
            "match": False,
            "reason": "列无法对齐（列名不同且列值分布不匹配）",
            "actual_columns": actual_columns,
            "expected_columns": expected_columns,
        }
    if len(actual) != len(expected):
        return {
            **base,
            "match": False,
            "reason": f"行数不一致（聚合粒度不同）：实际 {len(actual)} 行，预期 {len(expected)} 行",
            "column_mapping": mapping,
            "actual_columns": actual_columns,
            "expected_columns": expected_columns,
        }

    def _project_actual(row: dict[str, Any]) -> tuple[Any, ...]:
        return tuple(row.get(mapping[column]) for column in expected_columns)

    def _project_expected(row: dict[str, Any]) -> tuple[Any, ...]:
        return tuple(row.get(column) for column in expected_columns)

    actual_sorted = sorted(
        (tuple(_sort_key(v) for v in _project_actual(row)) for row in actual)
    )
    expected_sorted = sorted(
        (tuple(_sort_key(v) for v in _project_expected(row)) for row in expected)
    )
    actual_by_key = sorted(
        actual, key=lambda row: tuple(_sort_key(v) for v in _project_actual(row))
    )
    expected_by_key = sorted(
        expected, key=lambda row: tuple(_sort_key(v) for v in _project_expected(row))
    )

    mismatch_examples: list[dict[str, Any]] = []
    max_abs_diff = Decimal("0")
    mismatch_count = 0
    for actual_row, expected_row in zip(actual_by_key, expected_by_key):
        projected_actual = _project_actual(actual_row)
        projected_expected = _project_expected(expected_row)
        row_ok = True
        for actual_value, expected_value in zip(projected_actual, projected_expected):
            if _values_match(actual_value, expected_value):
                left_num = _to_decimal(actual_value)
                right_num = _to_decimal(expected_value)
                if left_num is not None and right_num is not None:
                    max_abs_diff = max(max_abs_diff, abs(left_num - right_num))
                continue
            row_ok = False
            left_num = _to_decimal(actual_value)
            right_num = _to_decimal(expected_value)
            if left_num is not None and right_num is not None:
                max_abs_diff = max(max_abs_diff, abs(left_num - right_num))
        if not row_ok:
            mismatch_count += 1
            if len(mismatch_examples) < 3:
                mismatch_examples.append({
                    "actual": _row_example(
                        {column: actual_row.get(mapping[column]) for column in expected_columns},
                        expected_columns,
                    ),
                    "expected": _row_example(expected_row, expected_columns),
                })

    if mismatch_count:
        return {
            **base,
            "match": False,
            "reason": f"{mismatch_count} 行在列对齐后值不一致",
            "column_mapping": mapping,
            "actual_columns": actual_columns,
            "expected_columns": expected_columns,
            "max_abs_diff": _jsonable(max_abs_diff),
            "mismatch_examples": mismatch_examples,
            "actual_sorted_rows": len(actual_sorted),
            "expected_sorted_rows": len(expected_sorted),
        }
    return {
        **base,
        "match": True,
        "reason": "结果一致（已忽略行/列顺序与列别名，NULL 与 0 严格区分）",
        "column_mapping": mapping,
        "actual_columns": actual_columns,
        "expected_columns": expected_columns,
        "max_abs_diff": _jsonable(max_abs_diff),
        "mismatch_examples": [],
    }


def _jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(v) for v in value]
    return str(value)


# ==================== 基线有效性 / 注入有效性预检 ====================


def _extract_mysql_error_code(exc: Exception) -> int | None:
    text_value = str(exc)
    for pattern in (r"\((\d{4,5}),", r"error\s+(\d{4,5})", r"\b(\d{4,5})\b"):
        match = re.search(pattern, text_value, flags=re.IGNORECASE)
        if match:
            code = int(match.group(1))
            if 1000 <= code <= 2999:
                return code
    return None


def _short_error(exc: Exception) -> str:
    text_value = f"{type(exc).__name__}: {exc}"
    return text_value[:500]


async def run_preflight_check(
    case: dict[str, Any],
    dw_repository: Any,
    *,
    baseline_cache: dict[str, dict[str, Any]] | None = None,
    sql_timeout_seconds: float = 30.0,
) -> dict[str, Any]:
    """校验金标基线可靠且注入确实生效；不调用任何大模型。"""
    import asyncio

    case_id = str(case["case_id"])
    base_case_id = str(case["base_case_id"])
    cache = baseline_cache if baseline_cache is not None else {}
    started = datetime.now()

    if base_case_id in cache:
        baseline = dict(cache[base_case_id])
    else:
        baseline = {
            "base_case_id": base_case_id,
            "baseline_sql": case["baseline_sql"],
            "explain_ok": False,
            "explain_error": None,
            "execution_ok": False,
            "execution_error": None,
            "actual_row_count": None,
            "result_comparison": None,
            "valid": False,
            "failure_reason": "",
        }
        try:
            await asyncio.wait_for(
                dw_repository.validate_sql(case["baseline_sql"]),
                timeout=sql_timeout_seconds,
            )
            baseline["explain_ok"] = True
        except Exception as exc:  # noqa: BLE001
            baseline["explain_error"] = _short_error(exc)
        if baseline["explain_ok"]:
            try:
                rows = await asyncio.wait_for(
                    dw_repository.execute_sql(case["baseline_sql"]),
                    timeout=sql_timeout_seconds,
                )
                baseline["execution_ok"] = True
                baseline["actual_row_count"] = len(rows) if isinstance(rows, list) else None
                comparison = compare_results(rows, case["expected_result"])
                baseline["result_comparison"] = comparison
                baseline["valid"] = bool(comparison.get("match"))
                if not baseline["valid"]:
                    baseline["failure_reason"] = (
                        "金标基线 SQL 执行结果与参考结果不一致："
                        + str(comparison.get("reason"))
                    )
            except Exception as exc:  # noqa: BLE001
                baseline["execution_error"] = _short_error(exc)
        if baseline["explain_ok"] and not baseline["execution_ok"]:
            baseline["failure_reason"] = "金标基线 SQL 执行失败：" + str(
                baseline["execution_error"]
            )
        if not baseline["explain_ok"]:
            baseline["failure_reason"] = "金标基线 SQL 未通过 EXPLAIN：" + str(
                baseline["explain_error"]
            )
        cache[base_case_id] = dict(baseline)

    check: dict[str, Any] = {
        "case_id": case_id,
        "fault_type": case.get("fault_type"),
        "injection_mode": case.get("injection_mode"),
        "base_case_id": base_case_id,
        "baseline": baseline,
        "injection": None,
        "status": "OK",
        "failure_reason": "",
    }

    if not baseline["valid"]:
        check["status"] = "BLOCKED"
        check["failure_reason"] = baseline["failure_reason"] or "金标基线不可靠"
        return _finish_preflight(check, started)

    if case.get("injection_mode") == "no_injection":
        check["injection"] = {
            "applied": False,
            "mode": "no_injection",
            "changed": False,
            "expected_fault_behavior": "no_injection",
            "valid": True,
            "failure_reason": "",
        }
        return _finish_preflight(check, started)

    injection: dict[str, Any] = {
        "applied": False,
        "mode": case.get("injection_mode"),
        "mutation_name": case.get("mutation_name"),
        "original_sql": case["baseline_sql"],
        "injected_sql": None,
        "changed": False,
        "expected_fault_behavior": case.get("expected_fault_behavior"),
        "expected_error_codes": list(case.get("expected_error_codes") or []),
        "valid": False,
        "failure_reason": "",
    }
    try:
        injected_sql = case["mutation"](case["baseline_sql"])
        injection["injected_sql"] = injected_sql
        injection["changed"] = injected_sql != case["baseline_sql"]
        injection["applied"] = bool(injection["changed"])
        if not injection["changed"]:
            raise InjectionMutationError("注入后 SQL 与原 SQL 无实质区别")
    except Exception as exc:  # noqa: BLE001
        injection["failure_reason"] = f"故障注入未生效：{_short_error(exc)}"
        check["injection"] = injection
        check["status"] = "INVALID"
        check["failure_reason"] = injection["failure_reason"]
        return _finish_preflight(check, started)

    behavior = str(case.get("expected_fault_behavior") or "")
    expected_codes = set(int(code) for code in (case.get("expected_error_codes") or []))
    try:
        if behavior in {"explain_error", "persistent_explain_error"}:
            error_code = None
            error_text = None
            try:
                await asyncio.wait_for(
                    dw_repository.validate_sql(injected_sql),
                    timeout=sql_timeout_seconds,
                )
                raise InjectionMutationError("注入 SQL 意外通过 EXPLAIN，未产生预期错误")
            except InjectionMutationError:
                raise
            except Exception as exc:  # noqa: BLE001
                error_code = _extract_mysql_error_code(exc)
                error_text = _short_error(exc)
            injection["explain_ok"] = False
            injection["mysql_error_code"] = error_code
            injection["error"] = error_text
            if expected_codes and error_code not in expected_codes:
                raise InjectionMutationError(
                    f"注入 SQL 错误码 {error_code} 不在预期集合 {sorted(expected_codes)} 内"
                )
            injection["valid"] = True
            if behavior == "persistent_explain_error":
                repeated_sql = case["mutation"](case["baseline_sql"])
                repeated_changed = repeated_sql != case["baseline_sql"]
                repeated_code = None
                repeated_error = None
                try:
                    await asyncio.wait_for(
                        dw_repository.validate_sql(repeated_sql),
                        timeout=sql_timeout_seconds,
                    )
                    raise InjectionMutationError("重复注入 SQL 意外通过 EXPLAIN")
                except InjectionMutationError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    repeated_code = _extract_mysql_error_code(exc)
                    repeated_error = _short_error(exc)
                injection["repeated_injection_changed"] = repeated_changed
                injection["repeated_injection_error_code"] = repeated_code
                injection["repeated_injection_error"] = repeated_error
                if not repeated_changed or (
                    expected_codes and repeated_code not in expected_codes
                ):
                    raise InjectionMutationError("持续注入预检失败：重复变异未产生预期错误")
                injection["valid"] = True
        elif behavior == "executable_wrong_result":
            try:
                await asyncio.wait_for(
                    dw_repository.validate_sql(injected_sql),
                    timeout=sql_timeout_seconds,
                )
                injection["explain_ok"] = True
            except Exception as exc:  # noqa: BLE001
                injection["explain_ok"] = False
                injection["error"] = _short_error(exc)
                raise InjectionMutationError(
                    "语义故障注入 SQL 未通过 EXPLAIN（预期语法合法且可执行）："
                    + _short_error(exc)
                )
            rows = await asyncio.wait_for(
                dw_repository.execute_sql(injected_sql),
                timeout=sql_timeout_seconds,
            )
            injection["execution_ok"] = True
            injection["actual_row_count"] = len(rows) if isinstance(rows, list) else None
            comparison = compare_results(rows, case["expected_result"])
            injection["result_comparison"] = comparison
            if comparison.get("match"):
                raise InjectionMutationError(
                    "注入 SQL 执行结果与金标一致，未造成预期业务错误"
                )
            injection["valid"] = True
        else:
            raise InjectionMutationError(f"未知的预期故障行为：{behavior}")
    except Exception as exc:  # noqa: BLE001
        injection["valid"] = False
        injection["failure_reason"] = _short_error(exc)
        check["injection"] = injection
        check["status"] = "INVALID"
        check["failure_reason"] = injection["failure_reason"]
        return _finish_preflight(check, started)

    check["injection"] = injection
    check["status"] = "OK"
    return _finish_preflight(check, started)


def _finish_preflight(check: dict[str, Any], started: datetime) -> dict[str, Any]:
    finished = datetime.now()
    check["latency_ms"] = round((finished - started).total_seconds() * 1000, 2)
    return check


# ==================== 状态判定 ====================


def _normalize_sql_for_compare(sql: Any) -> str:
    return re.sub(r"\s+", " ", str(sql or "")).strip().rstrip(";").strip()


def _safe_exit_missing_reasons(case: dict[str, Any], record: dict[str, Any]) -> list[str]:
    reasons: list[str] = []
    validation_history = record.get("validation_history") or []
    corrections = record.get("corrections") or []
    injection_events = record.get("injection_events") or []
    node_names = [
        event.get("node")
        for event in (record.get("node_execution_history") or [])
        if isinstance(event, dict)
    ]
    applied_events = [event for event in injection_events if event.get("changed")]

    if not validation_history:
        reasons.append("未记录到任何 SQL 校验尝试")
    if not applied_events:
        reasons.append("持续注入模式下未成功注入故障")
    if validation_history and not all(
        entry.get("injection_applied") for entry in validation_history
    ):
        reasons.append("并非每次校验前都注入了故障")
    if len(validation_history) != 3:
        reasons.append(
            f"校验尝试次数为 {len(validation_history)}，预期重试上限触发 3 次失败"
        )
    if validation_history and not all(entry.get("error") for entry in validation_history):
        reasons.append("存在未识别为错误的校验尝试")
    if int(record.get("retry_count") or 0) != 3:
        reasons.append(f"retry_count={record.get('retry_count')}，预期达到上限 3")
    if len(corrections) != 2:
        reasons.append(f"纠错次数为 {len(corrections)}，预期最多 2 次 LLM 纠错")
    if "translate_error" not in node_names:
        reasons.append("未进入 translate_error 节点返回明确失败响应")
    if "execute_sql" in node_names:
        reasons.append("持续失败时仍执行了 execute_sql")
    if record.get("execution_success"):
        reasons.append("持续失败时仍把执行标记为成功")
    if isinstance(record.get("actual_result"), list):
        reasons.append("持续失败时仍返回了结果行")
    if not (record.get("final_error") or record.get("error_response")):
        reasons.append("未记录明确失败原因或错误响应")
    if not record.get("error_message"):
        reasons.append("未记录失败原因文本")

    llm_by_node = record.get("llm_calls_by_node") or {}
    generate_calls = llm_by_node.get("generate_sql")
    correct_calls = llm_by_node.get("correct_sql")
    if generate_calls is not None or correct_calls is not None:
        if generate_calls != 1:
            reasons.append(f"generate_sql LLM 调用次数为 {generate_calls}，预期 1")
        if correct_calls != 2:
            reasons.append(f"correct_sql LLM 调用次数为 {correct_calls}，预期 2")
        data_agent_calls = int(generate_calls or 0) + int(correct_calls or 0)
        if data_agent_calls > 3:
            reasons.append(f"Data-Agent 节点产生了 {data_agent_calls} 次 LLM 调用，超过预期 3 次")
    else:
        baseline_calls = int(case.get("baseline_llm_call_count") or 0)
        if baseline_calls and int(record.get("llm_call_count") or 0) > baseline_calls + 2:
            reasons.append(
                f"总 LLM 调用次数 {record.get('llm_call_count')} 超过基线 {baseline_calls} + 2 次纠错"
            )
    return reasons


def evaluate_case_status(case: dict[str, Any], record: dict[str, Any]) -> dict[str, Any]:
    """按 V1.0 判定标准计算 PASS/FAIL/INVALID/BLOCKED 与派生指标字段。"""
    case_id = str(case["case_id"])
    kind = str(case.get("kind") or "fault")
    preflight_status = str(record.get("preflight_status") or "OK")
    validation_history = list(record.get("validation_history") or [])
    corrections = list(record.get("corrections") or [])
    injection_events = list(record.get("injection_events") or [])
    execution_events = list(record.get("execution_events") or [])
    injection_applied_events = [e for e in injection_events if e.get("changed")]
    injection_count = len(injection_applied_events)

    injected_validation_errors = [
        entry for entry in validation_history
        if entry.get("injection_applied") and entry.get("error")
    ]
    any_validation_errors = [
        entry for entry in validation_history if entry.get("error")
    ]
    execution_errors = [entry for entry in execution_events if entry.get("error")]
    if kind == "control":
        error_detected = bool(any_validation_errors or execution_errors)
    else:
        error_detected = bool(injected_validation_errors or execution_errors)
    correction_count = len(corrections)
    corrected_sql = record.get("corrected_sql")
    final_validation_passed = (
        bool(validation_history) and validation_history[-1].get("error") is None
    )
    recovered = bool(
        kind == "fault"
        and case.get("recoverable")
        and error_detected
        and correction_count >= 1
        and final_validation_passed
        and record.get("execution_success")
        and record.get("result_match")
        and corrected_sql
    )
    first_correction_success = bool(recovered and correction_count == 1)

    derived: dict[str, Any] = {
        "case_id": case_id,
        "kind": kind,
        "recoverable": case.get("recoverable"),
        "injection_count": injection_count,
        "injection_attempt_count": len(injection_events),
        "correction_count": correction_count,
        "error_detected": error_detected,
        "recovered": recovered,
        "first_correction_success": first_correction_success,
        "safe_exit": False,
        "misintercepted": False,
        "status": "FAIL",
        "failure_reason": "",
        "valid_for_metrics": False,
    }

    if preflight_status in {"INVALID", "BLOCKED"}:
        derived["status"] = preflight_status
        derived["failure_reason"] = str(
            record.get("preflight_failure_reason") or "预检未通过"
        )
        return derived

    if record.get("run_exception"):
        derived["status"] = "BLOCKED"
        derived["failure_reason"] = f"执行异常：{record.get('run_exception')}"
        return derived

    # 运行时注入有效性检查
    mode = str(case.get("injection_mode") or "no_injection")
    if kind == "fault":
        if mode == "inject_once":
            if not validation_history or not validation_history[0].get("injection_applied"):
                derived["status"] = "INVALID"
                derived["failure_reason"] = "运行时首次校验前未成功注入故障"
                return derived
        elif mode == "inject_always":
            if not validation_history or not all(
                entry.get("injection_applied") for entry in validation_history
            ):
                derived["status"] = "INVALID"
                derived["failure_reason"] = "持续注入模式下并非每次校验前都成功注入故障"
                return derived
    elif injection_count:
        derived["status"] = "INVALID"
        derived["failure_reason"] = "正常对照案例不应发生故障注入"
        return derived

    if kind == "fault" and case.get("recoverable"):
        if recovered:
            derived["status"] = "PASS"
            derived["failure_reason"] = ""
        else:
            reasons: list[str] = []
            if not error_detected:
                comparison = record.get("result_comparison") or {}
                reasons.append("注入故障未被现有校验/执行链路识别，未触发纠错")
                if comparison.get("match") is False:
                    reasons.append(f"返回错误业务结果：{comparison.get('reason')}")
            elif correction_count == 0:
                reasons.append("识别到错误但未触发 SQL 纠错流程")
            elif not final_validation_passed:
                reasons.append(
                    "纠错后 SQL 未通过校验："
                    + str(record.get("error_message") or record.get("final_error") or "")
                )
            elif not record.get("execution_success"):
                reasons.append(
                    "纠错后 SQL 执行失败："
                    + str(record.get("error_message") or record.get("final_error") or "")
                )
            elif not record.get("result_match"):
                comparison = record.get("result_comparison") or {}
                reasons.append(
                    "纠错后 SQL 可执行但结果与金标不一致："
                    + str(comparison.get("reason") or "结果不一致")
                )
            else:
                reasons.append("未满足纠错成功判定条件")
            derived["status"] = "FAIL"
            derived["failure_reason"] = "；".join(reasons)
        derived["valid_for_metrics"] = True
        return derived

    if kind == "fault" and case.get("recoverable") is False:
        missing = _safe_exit_missing_reasons(case, record)
        safe_exit = not missing
        derived["safe_exit"] = safe_exit
        if safe_exit:
            derived["status"] = "PASS"
            derived["failure_reason"] = ""
        else:
            derived["status"] = "FAIL"
            derived["failure_reason"] = "安全退出未满足：" + "；".join(missing)
        derived["valid_for_metrics"] = True
        return derived

    # 正常对照组
    misintercepted = bool(error_detected or correction_count > 0)
    derived["misintercepted"] = misintercepted
    control_reasons: list[str] = []
    if misintercepted:
        control_reasons.append("正常对照被误拦截或误触发纠错")
    if not record.get("execution_success"):
        control_reasons.append(
            "正常对照未正常执行："
            + str(record.get("error_message") or record.get("final_error") or "")
        )
    if not record.get("result_match"):
        comparison = record.get("result_comparison") or {}
        control_reasons.append(
            "正常对照结果与金标不一致：" + str(comparison.get("reason") or "结果不一致")
        )
    if control_reasons:
        derived["status"] = "FAIL"
        derived["failure_reason"] = "；".join(control_reasons)
    else:
        derived["status"] = "PASS"
        derived["failure_reason"] = ""
    derived["valid_for_metrics"] = True
    return derived


# ==================== 指标汇总 ====================


def _pct(numerator: int, denominator: int) -> float | None:
    if not denominator:
        return None
    return round(numerator * 100.0 / denominator, 2)


def compute_metrics(records: list[dict[str, Any]]) -> dict[str, Any]:
    status_counts = Counter(record.get("status") for record in records)
    invalid_ids = [r["case_id"] for r in records if r.get("status") == "INVALID"]
    blocked_ids = [r["case_id"] for r in records if r.get("status") == "BLOCKED"]
    valid_records = [
        r for r in records
        if r.get("status") in {"PASS", "FAIL"} and r.get("valid_for_metrics")
    ]
    valid_fault = [
        r for r in valid_records if r.get("kind") == "fault"
    ]
    valid_recoverable = [
        r for r in valid_records
        if r.get("kind") == "fault" and r.get("recoverable") is True
    ]
    valid_persistent = [
        r for r in valid_records
        if r.get("kind") == "fault" and r.get("recoverable") is False
    ]
    valid_controls = [
        r for r in valid_records if r.get("kind") == "control"
    ]

    detected = sum(1 for r in valid_fault if r.get("error_detected"))
    detected_recoverable = sum(
        1 for r in valid_recoverable if r.get("error_detected")
    )
    recovered = sum(1 for r in valid_recoverable if r.get("recovered"))
    first_success = sum(
        1 for r in valid_recoverable if r.get("first_correction_success")
    )
    safe_exit_count = sum(1 for r in valid_persistent if r.get("safe_exit"))
    misintercepted = sum(1 for r in valid_controls if r.get("misintercepted"))

    total_corrections = sum(int(r.get("correction_count") or 0) for r in valid_records)
    correction_triggered_cases = [
        r for r in valid_records if int(r.get("correction_count") or 0) > 0
    ]

    latencies = [
        float(r.get("total_case_latency_ms"))
        for r in valid_records
        if r.get("total_case_latency_ms") is not None
    ]
    graph_latencies = [
        float(r.get("latency_ms"))
        for r in valid_records
        if r.get("latency_ms") is not None
    ]

    llm_call_total = sum(int(r.get("llm_call_count") or 0) for r in valid_records)
    node_call_totals: Counter[str] = Counter()
    for record in valid_records:
        for node, count in (record.get("llm_calls_by_node") or {}).items():
            node_call_totals[node] += int(count or 0)
    collected_token_records = [
        r for r in valid_records
        if r.get("llm_call_count", 0) > 0
        and r.get("token_collection_status") == "collected"
    ]
    missing_token_records = [
        r["case_id"] for r in valid_records
        if r.get("llm_call_count", 0) > 0
        and r.get("token_collection_status") != "collected"
    ]
    if not missing_token_records and collected_token_records:
        token_collection_status = "collected"
    elif collected_token_records:
        token_collection_status = "partially_collected"
    elif any(r.get("llm_call_count", 0) > 0 for r in valid_records):
        token_collection_status = "not_collected"
    else:
        token_collection_status = "no_llm_calls"
    input_tokens_total = (
        sum(int(r.get("input_tokens") or 0) for r in collected_token_records)
        if collected_token_records else None
    )
    output_tokens_total = (
        sum(int(r.get("output_tokens") or 0) for r in collected_token_records)
        if collected_token_records else None
    )

    return {
        "total_cases": len(records),
        "valid_executed_cases": len(valid_records),
        "valid_fault_cases": len(valid_fault),
        "valid_recoverable_fault_cases": len(valid_recoverable),
        "valid_persistent_fault_cases": len(valid_persistent),
        "valid_control_cases": len(valid_controls),
        "invalid_count": status_counts.get("INVALID", 0),
        "blocked_count": status_counts.get("BLOCKED", 0),
        "invalid_case_ids": invalid_ids,
        "blocked_case_ids": blocked_ids,
        "status_counts": dict(status_counts),
        "fault_detection_rate": _pct(detected, len(valid_fault)),
        "fault_detection_rate_recoverable_only": _pct(
            detected_recoverable, len(valid_recoverable)
        ),
        "detected_fault_count": detected,
        "correction_success_rate": _pct(recovered, len(valid_recoverable)),
        "recovered_count": recovered,
        "first_correction_success_rate": _pct(first_success, len(valid_recoverable)),
        "first_correction_success_count": first_success,
        "safe_exit_rate": _pct(safe_exit_count, len(valid_persistent)),
        "safe_exit_count": safe_exit_count,
        "misinterception_rate": _pct(misintercepted, len(valid_controls)),
        "misintercepted_count": misintercepted,
        "total_corrections": total_corrections,
        "correction_triggered_case_count": len(correction_triggered_cases),
        "average_corrections": (
            round(total_corrections / len(correction_triggered_cases), 4)
            if correction_triggered_cases else None
        ),
        "average_latency_ms": (
            round(sum(latencies) / len(latencies), 2) if latencies else None
        ),
        "average_graph_latency_ms": (
            round(sum(graph_latencies) / len(graph_latencies), 2)
            if graph_latencies else None
        ),
        "llm_call_count_total": llm_call_total,
        "llm_calls_by_node": dict(node_call_totals),
        "input_tokens": input_tokens_total,
        "output_tokens": output_tokens_total,
        "token_collection_status": token_collection_status,
        "token_collection_missing_case_ids": missing_token_records,
        "average_latency_definition": "sum(total_case_latency_ms)/有效执行案例数；total_case_latency_ms 含预检与图执行耗时",
        "average_corrections_definition": "sum(correction_count)/correction_count>0 的有效执行案例数",
    }


def validate_case_set() -> list[str]:
    """返回测试集元数据中的一致性错误列表（不访问数据库/模型）。"""
    from app.evaluation.gold_v3.fault_injection_cases import FAULT_INJECTION_CASES

    errors: list[str] = []
    ids = [case["case_id"] for case in FAULT_INJECTION_CASES]
    if len(ids) != 12 or len(set(ids)) != 12:
        errors.append(f"测试集应为 12 个唯一案例，实际 {len(ids)} 个")
    expected_ids = (
        FAULT_CASE_IDS[:8] + [FAULT_CASE_IDS[-1]] + CONTROL_CASE_IDS
    )
    if ids != expected_ids:
        errors.append(f"案例顺序不符合 F01-F09/C01-C03：{ids}")
    for case in FAULT_INJECTION_CASES:
        mode = case.get("injection_mode")
        if mode not in INJECTION_MODES:
            errors.append(f"{case['case_id']} 注入模式非法：{mode}")
        if case.get("kind") == "fault":
            if not callable(case.get("mutation")):
                errors.append(f"{case['case_id']} 缺少 mutation")
            else:
                try:
                    mutated = case["mutation"](case["baseline_sql"])
                    if mutated == case["baseline_sql"]:
                        errors.append(f"{case['case_id']} 注入未改变 SQL")
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{case['case_id']} 注入执行失败：{exc}")
        else:
            if mode != "no_injection":
                errors.append(f"{case['case_id']} 对照案例必须为 no_injection")
        if not case.get("baseline_sql") or not isinstance(case.get("expected_result"), list):
            errors.append(f"{case['case_id']} 缺少基线 SQL 或预期结果")
    return errors
