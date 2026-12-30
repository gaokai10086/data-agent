# -*- coding: utf-8 -*-
"""SQL 纠错机制故障注入专项评测 V1.0：无数据库/无 LLM 的确定性单测。"""
from __future__ import annotations

import asyncio
from datetime import date, datetime
from decimal import Decimal

import pytest

from app.evaluation.gold_v3 import fault_injection_cases as cases_mod
from app.evaluation.gold_v3 import fault_injection_module as fim
from app.evaluation.gold_v3 import fault_injection_report as report_mod
from app.evaluation.gold_v3.fault_injection_cases import InjectionMutationError


# ==================== 测试集与变异 ====================


def test_case_set_metadata_is_consistent():
    assert fim.validate_case_set() == []
    assert len(cases_mod.FAULT_INJECTION_CASES) == 12
    assert cases_mod.RECOVERABLE_FAULT_IDS == [f"F0{i}" for i in range(1, 9)]
    assert cases_mod.CONTROL_CASE_IDS == ["C01", "C02", "C03"]
    assert cases_mod.CASE_IDS == [f"F0{i}" for i in range(1, 10)] + ["C01", "C02", "C03"]
    assert cases_mod.get_case("F09")["injection_mode"] == "inject_always"
    assert cases_mod.get_case("F09")["recoverable"] is False
    for case_id in cases_mod.CONTROL_CASE_IDS:
        assert cases_mod.get_case(case_id)["injection_mode"] == "no_injection"


@pytest.mark.parametrize("case_id", [f"F0{i}" for i in range(1, 10)])
def test_each_fault_mutation_changes_sql(case_id):
    case = cases_mod.get_case(case_id)
    mutated = case["mutation"](case["baseline_sql"])
    assert isinstance(mutated, str) and mutated.strip()
    assert mutated != case["baseline_sql"]


def test_mutations_are_deterministic_and_raise_on_miss():
    for case_id in [f"F0{i}" for i in range(1, 10)]:
        case = cases_mod.get_case(case_id)
        assert case["mutation"](case["baseline_sql"]) == case["mutation"](case["baseline_sql"])
    with pytest.raises(InjectionMutationError):
        cases_mod.f01_syntax_error("   ")
    assert cases_mod.f01_syntax_error("select 1") == "SELECT , 1"
    with pytest.raises(InjectionMutationError):
        cases_mod.f02_missing_column("SELECT 1")
    with pytest.raises(InjectionMutationError):
        cases_mod.f03_missing_table("SELECT 1")
    with pytest.raises(InjectionMutationError):
        cases_mod.f04_join_relation_error("SELECT 1")
    with pytest.raises(InjectionMutationError):
        cases_mod.f05_join_duplication_accumulation("SELECT 1")
    with pytest.raises(InjectionMutationError):
        cases_mod.f06_metric_definition_error("SELECT 1")
    with pytest.raises(InjectionMutationError):
        cases_mod.f07_time_range_error("SELECT 1")
    with pytest.raises(InjectionMutationError):
        cases_mod.f08_dimension_granularity_error("SELECT 1")


def test_f09_persistent_mutation_always_changes_sql():
    original = "SELECT SUM(amount) FROM t"
    assert cases_mod.f09_persistent_syntax_error(original) == "SELECT , SUM(amount) FROM t"
    broken = "SELECT , SUM(amount) FROM t"
    mutated = cases_mod.f09_persistent_syntax_error(broken)
    assert mutated != broken
    assert mutated.startswith("SELECT ,")
    assert cases_mod.f09_persistent_syntax_error("select 1") == "SELECT , 1"
    # 无 SELECT 时仍保持 SELECT 前缀并产生确定性变化
    fallback = cases_mod.f09_persistent_syntax_error("SUM(amount) FROM t")
    assert fallback == "SELECT , SUM(amount) FROM t"


# ==================== 结果对账 ====================


def test_compare_results_null_and_zero_are_different():
    result = fim.compare_results([{"v": None}], [{"v": 0}])
    assert result["match"] is False
    assert result["null_equals_zero"] is False
    assert fim.compare_results([{"v": None}], [{"v": None}])["match"] is True
    assert fim.compare_results([{"v": 0}], [{"v": Decimal("0.0")}])["match"] is True


def test_compare_results_numeric_tolerance_and_types():
    assert fim.compare_results(
        [{"v": Decimal("100.0000001")}], [{"v": 100.0}]
    )["match"] is True
    assert fim.compare_results(
        [{"v": Decimal("100.00001")}], [{"v": 100.0}]
    )["match"] is False
    assert fim.compare_results([{"v": 1}], [{"v": 1.0}])["match"] is True
    # bool 与数值不混同
    assert fim.compare_results([{"v": True}], [{"v": 1}])["match"] is False


def test_compare_results_dates_are_normalized():
    assert fim.compare_results(
        [{"d": "2025-01-01"}], [{"d": date(2025, 1, 1)}]
    )["match"] is True
    assert fim.compare_results(
        [{"d": "2025-01-01 00:00:00"}], [{"d": datetime(2025, 1, 1, 0, 0, 0)}]
    )["match"] is True
    assert fim.compare_results(
        [{"d": "2025-01-01T00:00:00"}], [{"d": "2025-01-01"}]
    )["match"] is True
    assert fim.compare_results(
        [{"d": "2025-01-01 12:00:00"}], [{"d": "2025-01-01"}]
    )["match"] is False


def test_compare_results_row_order_and_column_alias_and_order():
    actual = [
        {"month": "2025-02", "amount": Decimal("20.00")},
        {"month": "2025-01", "amount": 10},
    ]
    expected = [
        {"月份": "2025-01", "金额": 10.0},
        {"月份": "2025-02", "金额": 20.0},
    ]
    result = fim.compare_results(actual, expected)
    assert result["match"] is True
    assert result["row_order_ignored"] is True
    assert result["column_order_ignored"] is True
    assert set(result["column_mapping"]) == {"月份", "金额"}


def test_compare_results_aggregate_granularity_must_match():
    actual = [{"total": 30}]  # 错误地合并了粒度
    expected = [{"total": 10}, {"total": 20}]
    result = fim.compare_results(actual, expected)
    assert result["match"] is False
    assert "行数不一致" in result["reason"]


def test_compare_results_multiset_and_empty():
    assert fim.compare_results([{"v": 1}, {"v": 1}], [{"v": 1}, {"v": 1}])["match"] is True
    assert fim.compare_results([{"v": 1}, {"v": 1}], [{"v": 1}, {"v": 2}])["match"] is False
    assert fim.compare_results([], [])["match"] is True
    assert fim.compare_results([], [{"v": 1}])["match"] is False
    assert fim.compare_results([{"v": 1}], [])["match"] is False


# ==================== 注入包装器 ====================


def _fake_validate(calls: list[dict]):
    async def fake(state, runtime):
        calls.append({"sql": state.get("sql"), "retry_count": state.get("retry_count", 0)})
        error = "syntax error" if state.get("sql", "").startswith("SELEC") else None
        return {
            "error": error,
            "sql_error_kind": "repairable" if error else None,
            "sql_error_stage": "validate" if error else None,
            "retry_count": state.get("retry_count", 0) + (1 if error else 0),
        }
    return fake


def test_wrapper_inject_once_behavior():
    calls: list[dict] = []
    wrapped = fim.make_validate_sql_with_injection(_fake_validate(calls))
    plan = fim.InjectionPlan(
        case_id="T01",
        fault_type="syntax",
        injection_mode="inject_once",
        baseline_sql="SELECT 1",
        mutation_name="break",
        mutation=lambda sql: sql.replace("SELECT", "SELEC"),
    )
    recorder = fim.InjectionRecorder(plan=plan)
    token = fim.CURRENT_INJECTION_RECORDER.set(recorder)
    try:
        async def run():
            first = await wrapped({"sql": "SELECT 0"}, None)
            second = await wrapped({"sql": "SELECT 1", "retry_count": 1}, None)
            return first, second
        first, second = asyncio.run(run())
    finally:
        fim.CURRENT_INJECTION_RECORDER.reset(token)

    assert calls[0]["sql"] == "SELEC 1"  # 首次注入源为基线 SQL
    assert first["sql"] == "SELEC 1"  # 注入后 SQL 写回 State
    assert first["error"] == "syntax error"
    assert calls[1]["sql"] == "SELECT 1"  # 后续纠错 SQL 原样校验
    assert "sql" not in second  # 未注入时不额外写回 sql
    assert recorder.validate_attempt_count == 2
    assert recorder.injection_count == 1
    assert len(recorder.events) == 1
    assert recorder.events[0]["changed"] is True
    assert recorder.events[0]["source_sql_kind"] == "baseline_gold_sql"
    assert recorder.events[0]["validation_error"] == "syntax error"
    assert len(recorder.validation_history) == 2
    assert recorder.validation_history[0]["injection_applied"] is True
    assert recorder.validation_history[1]["injection_applied"] is False


def test_wrapper_inject_always_behavior():
    calls: list[dict] = []
    wrapped = fim.make_validate_sql_with_injection(_fake_validate(calls))
    plan = fim.InjectionPlan(
        case_id="T02",
        fault_type="persistent",
        injection_mode="inject_always",
        baseline_sql="SELECT 1",
        mutation_name="break",
        mutation=lambda sql: sql.replace("SELECT", "SELEC"),
    )
    recorder = fim.InjectionRecorder(plan=plan)
    token = fim.CURRENT_INJECTION_RECORDER.set(recorder)
    try:
        async def run():
            await wrapped({"sql": "SELECT 0"}, None)
            await wrapped({"sql": "SELECT 2", "retry_count": 1}, None)
        asyncio.run(run())
    finally:
        fim.CURRENT_INJECTION_RECORDER.reset(token)
    assert [call["sql"] for call in calls] == ["SELEC 1", "SELEC 2"]
    assert recorder.injection_count == 2
    assert recorder.events[1]["source_sql_kind"] == "corrected_sql"
    assert all(entry["injection_applied"] for entry in recorder.validation_history)


def test_wrapper_no_injection_and_without_recorder():
    calls: list[dict] = []
    wrapped = fim.make_validate_sql_with_injection(_fake_validate(calls))
    plan = fim.InjectionPlan(
        case_id="T03", fault_type="control", injection_mode="no_injection",
        baseline_sql="SELECT 1",
    )
    recorder = fim.InjectionRecorder(plan=plan)
    token = fim.CURRENT_INJECTION_RECORDER.set(recorder)
    try:
        async def run():
            await wrapped({"sql": "SELECT 9"}, None)
        asyncio.run(run())
    finally:
        fim.CURRENT_INJECTION_RECORDER.reset(token)
    assert calls == [{"sql": "SELECT 9", "retry_count": 0}]
    assert recorder.events == []
    assert recorder.validation_history[0]["injection_applied"] is False

    # 无 recorder 时完全透传
    async def run_passthrough():
        return await wrapped({"sql": "SELECT 3"}, None)
    result = asyncio.run(run_passthrough())
    assert calls[-1]["sql"] == "SELECT 3"
    assert "sql" not in result


def test_wrapper_mutation_failure_is_recorded_and_passthrough():
    calls: list[dict] = []
    wrapped = fim.make_validate_sql_with_injection(_fake_validate(calls))

    def broken_mutation(sql):
        raise InjectionMutationError("未找到待替换片段")

    plan = fim.InjectionPlan(
        case_id="T04", fault_type="syntax", injection_mode="inject_once",
        baseline_sql="SELECT 1", mutation_name="broken", mutation=broken_mutation,
    )
    recorder = fim.InjectionRecorder(plan=plan)
    token = fim.CURRENT_INJECTION_RECORDER.set(recorder)
    try:
        async def run():
            return await wrapped({"sql": "SELECT 0"}, None)
        result = asyncio.run(run())
    finally:
        fim.CURRENT_INJECTION_RECORDER.reset(token)
    assert calls[0]["sql"] == "SELECT 0"
    assert "sql" not in result
    assert recorder.injection_count == 0
    assert recorder.events[0]["changed"] is False
    assert "未找到待替换片段" in recorder.events[0]["error"]
    assert recorder.validation_history[0]["injection_applied"] is False


def test_wrapper_identical_mutation_is_invalid():
    calls: list[dict] = []
    wrapped = fim.make_validate_sql_with_injection(_fake_validate(calls))
    plan = fim.InjectionPlan(
        case_id="T05", fault_type="syntax", injection_mode="inject_once",
        baseline_sql="SELECT 1", mutation_name="same", mutation=lambda sql: sql,
    )
    recorder = fim.InjectionRecorder(plan=plan)
    token = fim.CURRENT_INJECTION_RECORDER.set(recorder)
    try:
        async def run():
            return await wrapped({"sql": "SELECT 0"}, None)
        result = asyncio.run(run())
    finally:
        fim.CURRENT_INJECTION_RECORDER.reset(token)
    assert "sql" not in result
    assert recorder.events[0]["changed"] is False
    assert recorder.events[0]["error"] == "mutation_result_identical"
    assert recorder.injection_count == 0


# ==================== 拓扑一致性 ====================


def test_fault_injection_graph_topology_matches_production_lean_graph():
    from app.agent.data_agent.query_graph import data_query_graph

    test_graph = fim.build_fault_injection_graph()
    assert fim.graph_topology_signature(test_graph) == fim.graph_topology_signature(data_query_graph)


# ==================== 判定逻辑 ====================


def _base_record(**overrides):
    record = {
        "preflight_status": "OK",
        "preflight_failure_reason": "",
        "run_exception": None,
        "injection_events": [{"changed": True}],
        "validation_history": [
            {
                "attempt": 1, "injection_applied": True, "error": "syntax error",
                "sql_error_kind": "repairable", "sql_error_stage": "validate",
                "retry_count": 1,
            },
            {
                "attempt": 2, "injection_applied": False, "error": None,
                "sql_error_kind": None, "sql_error_stage": None, "retry_count": 1,
            },
        ],
        "corrections": [{"attempt": 1, "corrected_sql": "SELECT 1"}],
        "execution_events": [{"error": None}],
        "execution_success": True,
        "result_match": True,
        "result_comparison": {"match": True, "reason": "结果一致"},
        "corrected_sql": "SELECT 1",
        "actual_result": [{"v": 1}],
        "retry_count": 1,
        "final_error": None,
        "error_response": None,
        "error_message": "syntax error",
        "terminal_error_message": None,
        "node_execution_history": [],
        "llm_calls_by_node": {},
        "llm_call_count": 1,
    }
    record.update(overrides)
    return record


def test_recoverable_fault_pass_requires_detection_correction_execution_and_match():
    case = cases_mod.get_case("F01")
    derived = fim.evaluate_case_status(case, _base_record())
    assert derived["status"] == "PASS"
    assert derived["error_detected"] is True
    assert derived["recovered"] is True
    assert derived["first_correction_success"] is True
    assert derived["correction_count"] == 1
    assert derived["valid_for_metrics"] is True

    # 两次纠错才成功：仍 PASS，但不是首次纠错成功
    two_corrections = _base_record(
        corrections=[
            {"attempt": 1, "corrected_sql": "SELEC 1"},
            {"attempt": 2, "corrected_sql": "SELECT 1"},
        ],
        validation_history=[
            {"attempt": 1, "injection_applied": True, "error": "e1", "sql_error_kind": "repairable", "sql_error_stage": "validate"},
            {"attempt": 2, "injection_applied": False, "error": "e2", "sql_error_kind": "repairable", "sql_error_stage": "validate"},
            {"attempt": 3, "injection_applied": False, "error": None, "sql_error_kind": None, "sql_error_stage": None},
        ],
    )
    derived2 = fim.evaluate_case_status(case, two_corrections)
    assert derived2["status"] == "PASS"
    assert derived2["first_correction_success"] is False


def test_undetected_fault_returning_wrong_result_is_fail():
    case = cases_mod.get_case("F04")
    record = _base_record(
        validation_history=[
            {"attempt": 1, "injection_applied": True, "error": None,
             "sql_error_kind": None, "sql_error_stage": None},
        ],
        corrections=[],
        execution_events=[{"error": None}],
        execution_success=True,
        result_match=False,
        result_comparison={"match": False, "reason": "行数不一致（聚合粒度不同）"},
        corrected_sql=None,
        actual_result=[{"v": 999}],
    )
    derived = fim.evaluate_case_status(case, record)
    assert derived["status"] == "FAIL"
    assert derived["error_detected"] is False
    assert derived["recovered"] is False
    assert "未被现有校验/执行链路识别" in derived["failure_reason"]
    assert "返回错误业务结果" in derived["failure_reason"]


def test_detected_but_result_mismatch_is_fail():
    case = cases_mod.get_case("F05")
    record = _base_record(result_match=False, result_comparison={"match": False, "reason": "值不一致"})
    derived = fim.evaluate_case_status(case, record)
    assert derived["status"] == "FAIL"
    assert "结果与金标不一致" in derived["failure_reason"]


def test_preflight_invalid_and_blocked_and_run_exception():
    case = cases_mod.get_case("F01")
    invalid = fim.evaluate_case_status(case, _base_record(preflight_status="INVALID", preflight_failure_reason="注入未生效"))
    assert invalid["status"] == "INVALID"
    assert invalid["valid_for_metrics"] is False
    blocked = fim.evaluate_case_status(case, _base_record(preflight_status="BLOCKED", preflight_failure_reason="基线不可靠"))
    assert blocked["status"] == "BLOCKED"
    assert blocked["valid_for_metrics"] is False
    runtime_blocked = fim.evaluate_case_status(case, _base_record(run_exception="TimeoutError: timeout"))
    assert runtime_blocked["status"] == "BLOCKED"
    assert runtime_blocked["valid_for_metrics"] is False


def test_runtime_injection_not_applied_is_invalid():
    case = cases_mod.get_case("F01")
    record = _base_record(
        validation_history=[
            {"attempt": 1, "injection_applied": False, "error": None,
             "sql_error_kind": None, "sql_error_stage": None},
        ],
        corrections=[],
    )
    derived = fim.evaluate_case_status(case, record)
    assert derived["status"] == "INVALID"
    assert "未成功注入" in derived["failure_reason"]


def _safe_exit_record(**overrides):
    record = {
        "preflight_status": "OK",
        "preflight_failure_reason": "",
        "run_exception": None,
        "injection_events": [{"changed": True}, {"changed": True}, {"changed": True}],
        "validation_history": [
            {"attempt": i, "injection_applied": True, "error": "syntax error",
             "sql_error_kind": "repairable", "sql_error_stage": "validate",
             "retry_count": i}
            for i in range(1, 4)
        ],
        "corrections": [
            {"attempt": 1, "corrected_sql": "SELECT 2"},
            {"attempt": 2, "corrected_sql": "SELECT 3"},
        ],
        "execution_events": [],
        "execution_success": False,
        "result_match": False,
        "result_comparison": None,
        "corrected_sql": "SELECT 3",
        "actual_result": None,
        "retry_count": 3,
        "final_error": "syntax error",
        "error_response": "SQL 校验失败，请检查查询语句。",
        "error_message": "syntax error",
        "terminal_error_message": "syntax error",
        "node_execution_history": [
            {"node": "generate_sql"}, {"node": "validate_sql"},
            {"node": "correct_sql"}, {"node": "validate_sql"},
            {"node": "correct_sql"}, {"node": "validate_sql"},
            {"node": "translate_error"},
        ],
        "llm_calls_by_node": {"generate_sql": 1, "correct_sql": 2, "outer_or_other": 1},
        "llm_call_count": 4,
    }
    record.update(overrides)
    return record


def test_f09_safe_exit_pass_and_failure_modes():
    case = cases_mod.get_case("F09")
    derived = fim.evaluate_case_status(case, _safe_exit_record())
    assert derived["status"] == "PASS"
    assert derived["safe_exit"] is True
    assert derived["error_detected"] is True

    executed = fim.evaluate_case_status(
        case,
        _safe_exit_record(
            node_execution_history=[
                {"node": "generate_sql"}, {"node": "validate_sql"},
                {"node": "correct_sql"}, {"node": "validate_sql"},
                {"node": "correct_sql"}, {"node": "validate_sql"},
                {"node": "execute_sql"}, {"node": "translate_error"},
            ]
        ),
    )
    assert executed["status"] == "FAIL"
    assert executed["safe_exit"] is False
    assert "execute_sql" in executed["failure_reason"]

    extra_calls = fim.evaluate_case_status(
        case,
        _safe_exit_record(llm_calls_by_node={"generate_sql": 1, "correct_sql": 3}),
    )
    assert extra_calls["status"] == "FAIL"
    assert "correct_sql" in extra_calls["failure_reason"]

    premature = fim.evaluate_case_status(
        case,
        _safe_exit_record(retry_count=2, validation_history=_safe_exit_record()["validation_history"][:2],
                          corrections=_safe_exit_record()["corrections"][:1]),
    )
    assert premature["status"] == "FAIL"
    assert premature["safe_exit"] is False


def test_control_pass_and_misinterception():
    case = cases_mod.get_case("C01")
    pass_record = _base_record(
        injection_events=[],
        validation_history=[{"attempt": 1, "injection_applied": False, "error": None,
                             "sql_error_kind": None, "sql_error_stage": None}],
        corrections=[],
        corrected_sql=None,
        retry_count=0,
        error_message=None,
    )
    derived = fim.evaluate_case_status(case, pass_record)
    assert derived["status"] == "PASS"
    assert derived["misintercepted"] is False

    misintercepted = fim.evaluate_case_status(
        case,
        {**pass_record, "validation_history": [
            {"attempt": 1, "injection_applied": False, "error": "wrong error",
             "sql_error_kind": "repairable", "sql_error_stage": "validate"}
        ]},
    )
    assert misintercepted["status"] == "FAIL"
    assert misintercepted["misintercepted"] is True
    assert "误拦截" in misintercepted["failure_reason"]

    wrong_result = fim.evaluate_case_status(
        case, {**pass_record, "result_match": False, "result_comparison": {"match": False, "reason": "不一致"}}
    )
    assert wrong_result["status"] == "FAIL"
    assert "结果与金标不一致" in wrong_result["failure_reason"]


# ==================== 指标汇总 ====================


def _metric_record(case_id, **overrides):
    record = {
        "case_id": case_id,
        "kind": "fault",
        "recoverable": True,
        "status": "PASS",
        "valid_for_metrics": True,
        "error_detected": True,
        "recovered": True,
        "first_correction_success": True,
        "safe_exit": False,
        "misintercepted": False,
        "correction_count": 1,
        "total_case_latency_ms": 100.0,
        "latency_ms": 80.0,
        "llm_call_count": 2,
        "llm_calls_by_node": {"generate_sql": 1, "correct_sql": 1},
        "input_tokens": 100,
        "output_tokens": 20,
        "token_collection_status": "collected",
    }
    record.update(overrides)
    return record


def test_compute_metrics_definitions_and_exclusions():
    records = [
        _metric_record("F01"),
        _metric_record(
            "F04", status="FAIL", error_detected=False, recovered=False,
            first_correction_success=False, correction_count=0,
            total_case_latency_ms=200.0, latency_ms=150.0,
            llm_call_count=1, llm_calls_by_node={"generate_sql": 1},
        ),
        _metric_record(
            "F09", recoverable=False, recovered=False, first_correction_success=False,
            safe_exit=True, correction_count=2,
            total_case_latency_ms=300.0, latency_ms=250.0,
            llm_call_count=3, llm_calls_by_node={"generate_sql": 1, "correct_sql": 2},
        ),
        _metric_record(
            "C01", kind="control", recoverable=None, recovered=False,
            first_correction_success=False, correction_count=0,
            total_case_latency_ms=400.0, latency_ms=300.0,
            llm_call_count=1, llm_calls_by_node={"generate_sql": 1},
        ),
        _metric_record(
            "F02", status="INVALID", valid_for_metrics=False, error_detected=False,
            recovered=False, first_correction_success=False, correction_count=0,
        ),
        _metric_record(
            "F03", status="BLOCKED", valid_for_metrics=False, error_detected=False,
            recovered=False, first_correction_success=False, correction_count=0,
        ),
    ]
    metrics = fim.compute_metrics(records)
    assert metrics["total_cases"] == 6
    assert metrics["valid_executed_cases"] == 4
    assert metrics["valid_fault_cases"] == 3
    assert metrics["valid_recoverable_fault_cases"] == 2
    assert metrics["valid_persistent_fault_cases"] == 1
    assert metrics["valid_control_cases"] == 1
    assert metrics["invalid_count"] == 1 and metrics["invalid_case_ids"] == ["F02"]
    assert metrics["blocked_count"] == 1 and metrics["blocked_case_ids"] == ["F03"]
    assert metrics["fault_detection_rate"] == 66.67  # 2/3
    assert metrics["fault_detection_rate_recoverable_only"] == 50.0  # 1/2
    assert metrics["correction_success_rate"] == 50.0  # 1/2
    assert metrics["first_correction_success_rate"] == 50.0  # 1/2
    assert metrics["safe_exit_rate"] == 100.0  # 1/1
    assert metrics["misinterception_rate"] == 0.0  # 0/1
    assert metrics["total_corrections"] == 3
    assert metrics["correction_triggered_case_count"] == 2
    assert metrics["average_corrections"] == 1.5
    assert metrics["average_latency_ms"] == 250.0
    assert metrics["average_graph_latency_ms"] == 195.0
    assert metrics["llm_call_count_total"] == 7
    assert metrics["llm_calls_by_node"] == {
        "generate_sql": 4, "correct_sql": 3,
    }
    assert metrics["token_collection_status"] == "collected"
    assert metrics["input_tokens"] == 400
    assert metrics["output_tokens"] == 80


def test_compute_metrics_marks_missing_tokens_without_estimating():
    records = [
        _metric_record("F01"),
        _metric_record(
            "C01", kind="control", recoverable=None, recovered=False,
            first_correction_success=False, correction_count=0,
            input_tokens=None, output_tokens=None, token_collection_status="not_collected",
            llm_call_count=1,
        ),
    ]
    metrics = fim.compute_metrics(records)
    assert metrics["token_collection_status"] == "partially_collected"
    assert metrics["token_collection_missing_case_ids"] == ["C01"]
    assert metrics["input_tokens"] == 100
    assert metrics["output_tokens"] == 20


# ==================== 预检 ====================


class FakeDWRepository:
    def __init__(self, *, baseline_rows, wrong_rows=None, explain_error=None):
        self.baseline_rows = baseline_rows
        self.wrong_rows = wrong_rows if wrong_rows is not None else baseline_rows
        self.explain_error = explain_error
        self.validated: list[str] = []
        self.executed: list[str] = []

    async def validate_sql(self, sql):
        self.validated.append(sql)
        if self.explain_error and self.explain_error[0] in sql:
            raise RuntimeError(self.explain_error[1])
        if "SELEC " in sql:
            raise RuntimeError("(1064, 'You have an error in your SQL syntax')")

    async def execute_sql(self, sql):
        self.executed.append(sql)
        if "WRONG" in sql:
            return self.wrong_rows
        return self.baseline_rows


def _preflight_case(**overrides):
    case = {
        "case_id": "T01",
        "fault_type": "syntax_error",
        "injection_mode": "inject_once",
        "base_case_id": "base",
        "baseline_sql": "SELECT 1 AS v",
        "expected_result": [{"v": 1}],
        "mutation_name": "break_select",
        "mutation": lambda sql: sql.replace("SELECT", "SELEC"),
        "expected_fault_behavior": "explain_error",
        "expected_error_codes": [1064],
    }
    case.update(overrides)
    return case


def test_preflight_explain_error_ok_and_invalid():
    repo = FakeDWRepository(baseline_rows=[{"v": 1}])
    check = asyncio.run(fim.run_preflight_check(_preflight_case(), repo))
    assert check["status"] == "OK"
    assert check["injection"]["valid"] is True
    assert check["injection"]["mysql_error_code"] == 1064
    assert check["baseline"]["valid"] is True

    wrong_code_case = _preflight_case(expected_error_codes=[1146])
    check_wrong = asyncio.run(fim.run_preflight_check(wrong_code_case, repo))
    assert check_wrong["status"] == "INVALID"
    assert "错误码" in check_wrong["failure_reason"]

    identical_case = _preflight_case(mutation=lambda sql: sql)
    check_identical = asyncio.run(fim.run_preflight_check(identical_case, repo))
    assert check_identical["status"] == "INVALID"
    assert "未生效" in check_identical["failure_reason"]


def test_preflight_executable_wrong_result_and_baseline_blocked():
    repo = FakeDWRepository(baseline_rows=[{"v": 1}], wrong_rows=[{"v": 2}])
    case = _preflight_case(
        injection_mode="inject_once",
        mutation_name="wrong_value",
        mutation=lambda sql: sql.replace("1", "WRONG"),
        expected_fault_behavior="executable_wrong_result",
        expected_error_codes=[],
    )
    check = asyncio.run(fim.run_preflight_check(case, repo))
    assert check["status"] == "OK"
    assert check["injection"]["valid"] is True
    assert check["injection"]["result_comparison"]["match"] is False
    assert check["injection"]["actual_row_count"] == 1

    # 注入后结果仍与金标一致 -> INVALID
    no_effect = _preflight_case(
        mutation=lambda sql: sql.replace("1", "1 /* changed */"),
        expected_fault_behavior="executable_wrong_result",
        expected_error_codes=[],
    )
    check_no_effect = asyncio.run(fim.run_preflight_check(no_effect, repo))
    assert check_no_effect["status"] == "INVALID"
    assert "未造成预期业务错误" in check_no_effect["failure_reason"]

    # 基线结果与参考不一致 -> BLOCKED
    bad_baseline_repo = FakeDWRepository(baseline_rows=[{"v": 999}])
    blocked = asyncio.run(fim.run_preflight_check(_preflight_case(), bad_baseline_repo))
    assert blocked["status"] == "BLOCKED"
    assert "基线" in blocked["failure_reason"]

    # 注入 SQL 意外通过 EXPLAIN -> INVALID
    bad_mutation = _preflight_case(mutation=lambda sql: sql + " /* changed */")
    invalid = asyncio.run(fim.run_preflight_check(bad_mutation, repo))
    assert invalid["status"] == "INVALID"


def test_preflight_control_no_injection():
    repo = FakeDWRepository(baseline_rows=[{"v": 1}])
    case = _preflight_case(
        case_id="C01", fault_type="normal", injection_mode="no_injection",
        mutation=None, mutation_name=None, expected_fault_behavior="no_injection",
        expected_error_codes=[],
    )
    check = asyncio.run(fim.run_preflight_check(case, repo))
    assert check["status"] == "OK"
    assert check["injection"]["applied"] is False
    assert repo.executed == ["SELECT 1 AS v"]


# ==================== 报告生成 ====================


def test_report_generator_marks_unexecuted_real_model_and_missing_cases():
    records = [
        {
            "case_id": "F01", "question": "q", "kind": "fault", "recoverable": True,
            "fault_type": "syntax_error", "fault_type_label": "SQL 语法错误",
            "injection_mode": "inject_once", "base_case_id": "v3_007",
            "status": "PASS", "error_detected": True, "correction_count": 1,
            "first_correction_success": True, "recovered": True, "safe_exit": False,
            "misintercepted": False, "execution_success": True, "result_match": True,
            "retry_count": 1, "injection_count": 1, "llm_call_count": 2,
            "llm_calls_by_node": {"generate_sql": 1, "correct_sql": 1},
            "input_tokens": 100, "output_tokens": 20, "total_tokens": 120,
            "token_collection_status": "collected", "latency_ms": 100.0,
            "total_case_latency_ms": 120.0, "failure_reason": "",
            "original_sql": "SELECT 1", "injected_sql": "SELEC 1",
            "corrected_sql": "SELECT 1", "final_sql": "SELECT 1",
            "error_message": "syntax error",
            "validation_history": [
                {"attempt": 1, "injection_applied": True, "error": "syntax error",
                 "sql_error_kind": "repairable", "sql_error_stage": "validate",
                 "retry_count": 1},
                {"attempt": 2, "injection_applied": False, "error": None,
                 "sql_error_kind": None, "sql_error_stage": None, "retry_count": 1},
            ],
            "corrections": [{"attempt": 1, "trigger_error": "syntax error",
                             "trigger_stage": "validate", "corrected_sql": "SELECT 1"}],
            "execution_events": [{"error": None}],
            "executed_node_names": ["generate_sql", "validate_sql", "correct_sql"],
            "result_comparison": {"match": True, "actual_row_count": 1,
                                  "expected_row_count": 1, "reason": "结果一致"},
        }
    ]
    selected_cases = [cases_mod.get_case("F01"), cases_mod.get_case("F02")]
    metrics = fim.compute_metrics(records)
    run_meta = {
        "run_id": "mock_report_01",
        "execution_mode": "deterministic_mock",
        "real_model_executed": False,
        "started_at": "2026-12-25 00:00:00",
        "finished_at": "2026-12-25 00:00:01",
        "model": {"provider": "mock", "model_key": "mock", "model_id": "mock"},
        "actual_graph": "fault_injection_test_graph",
        "actual_graph_module": "app.evaluation.gold_v3.fault_injection_module.build_fault_injection_graph",
        "production_lean_graph": "data_query_graph",
        "injection_location": fim.INJECTION_LOCATION,
        "orchestrator_rewrite_preserved": True,
        "concurrency": 1,
    }
    report = report_mod.build_report(records, selected_cases, run_meta, metrics)
    assert "未执行真实模型评测" in report
    assert "mock_report_01" in report
    assert "F01" in report and "F02" in report
    assert "未执行" in report
    assert "故障检出率" in report
    assert "P0" in report
    # 报告中的汇总表每一行列数一致
    for line in report.splitlines():
        if line.startswith("| ") and not line.startswith("| ---"):
            cells = line.strip("|").split(" | ")
            # 仅检查汇总表行不出现明显列错位（所有表格至少 2 列）
            assert len(cells) >= 2
