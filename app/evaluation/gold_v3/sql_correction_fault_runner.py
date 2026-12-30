# -*- coding: utf-8 -*-
"""SQL 纠错机制故障注入专项评测 V1.0 Runner。

只读复用生产 Orchestrator / ChatService / Data-Agent 节点，不改生产业务代码：
- 运行期仅将 ``run_data_agent.data_agent_graph`` 替换为测试专用 Lean Graph
  （13 节点拓扑与生产一致，仅 validate_sql 增加测试注入包装）；
- 复用 V2 baseline_runner 的 LLM/Graph 只读采集、环境检查与 Token 统计；
- 支持 ``--preflight-only`` 无 LLM 校验金标基线与注入有效性；
- 默认串行执行，支持 ``--cases`` 单案例/子集、``--resume`` 续跑与 ``--report-only``。

用法：
    # 阶段三：无 LLM 预检（验证金标基线 + 注入有效性）
    /opt/anaconda3/envs/data-agent/bin/python \
        app/evaluation/gold_v3/sql_correction_fault_runner.py \
        --run-id fault_preflight_20261225_01 --preflight-only

    # 阶段四（需用户确认后执行）：12 个案例真实模型串行评测
    /opt/anaconda3/envs/data-agent/bin/python \
        app/evaluation/gold_v3/sql_correction_fault_runner.py \
        --run-id fault_injection_real_20261225_01

    # 单案例调试
    ... --run-id fault_injection_smoke_01 --cases F01
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import re
import sys
import time
import uuid
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.evaluation.gold_v2 import baseline_runner as v2  # noqa: E402
from app.evaluation.gold_v3 import fault_injection_cases as cases_mod  # noqa: E402
from app.evaluation.gold_v3 import fault_injection_module as fim  # noqa: E402
from app.evaluation.gold_v3.fault_injection_report import build_report  # noqa: E402

GOLD_V3_DIR = Path(__file__).resolve().parent
FAULT_RUNS_DIR = GOLD_V3_DIR / "fault_injection_runs"
ACTUAL_GRAPH_NAME = "fault_injection_test_graph"
ACTUAL_GRAPH_MODULE = "app.evaluation.gold_v3.fault_injection_module.build_fault_injection_graph"
PRODUCTION_LEAN_GRAPH_MODULE = "app.agent.data_agent.query_graph"
PRODUCTION_LEAN_GRAPH_NAME = "data_query_graph"

SUMMARY_COLUMNS = [
    ("用例编号", "case_id"),
    ("问题", "question"),
    ("案例类型", "kind"),
    ("故障类型", "fault_type"),
    ("故障类型说明", "fault_type_label"),
    ("注入模式", "injection_mode"),
    ("状态", "status"),
    ("故障检出", "error_detected"),
    ("纠错次数", "correction_count"),
    ("首次纠错成功", "first_correction_success"),
    ("恢复正确结果", "recovered"),
    ("安全退出", "safe_exit"),
    ("误拦截", "misintercepted"),
    ("注入次数", "injection_count"),
    ("校验尝试次数", "validation_attempt_count"),
    ("执行成功", "execution_success"),
    ("结果一致", "result_match"),
    ("模型调用次数", "llm_call_count"),
    ("generate_sql调用", "llm_generate_sql_calls"),
    ("correct_sql调用", "llm_correct_sql_calls"),
    ("输入Token", "input_tokens"),
    ("输出Token", "output_tokens"),
    ("图执行耗时(ms)", "latency_ms"),
    ("案例总耗时(ms)", "total_case_latency_ms"),
    ("失败原因", "failure_reason"),
]


# ==================== 客户端生命周期 ====================


def _init_clients(include_search: bool = True) -> None:
    from app.clients.mysql_client import dw_client_manager, meta_client_manager

    dw_client_manager.init()
    meta_client_manager.init()
    if include_search:
        from app.clients.embedding_client import embedding_client_manager
        from app.clients.es_client import es_client_manager
        from app.clients.qdrant_client import qdrant_client_manager

        qdrant_client_manager.init()
        es_client_manager.init()
        embedding_client_manager.init()


async def _close_clients(include_search: bool = True) -> None:
    from app.clients.mysql_client import dw_client_manager, meta_client_manager

    managers = [dw_client_manager, meta_client_manager]
    if include_search:
        from app.clients.embedding_client import embedding_client_manager
        from app.clients.es_client import es_client_manager
        from app.clients.qdrant_client import qdrant_client_manager

        managers.extend([qdrant_client_manager, es_client_manager, embedding_client_manager])
    for manager in managers:
        try:
            await manager.close()
        except Exception:  # noqa: BLE001 - 关闭阶段不掩盖主流程结果
            pass


# ==================== 运行期采集增强 ====================


class FaultUsageCallback(v2.GlobalUsageCallback):
    """在 V2 Token 采集基础上，给每次 LLM 调用标记所属节点。"""

    async def on_llm_end(self, response, *, run_id, **kwargs):
        await super().on_llm_end(response, run_id=run_id, **kwargs)
        capture = v2.CURRENT_CAPTURE.get()
        if capture is not None and capture.llm_calls:
            capture.llm_calls[-1]["node"] = fim.CURRENT_NODE_LABEL.get() or "outer_or_other"

    async def on_llm_error(self, error, *, run_id, **kwargs):
        await super().on_llm_error(error, run_id=run_id, **kwargs)
        capture = v2.CURRENT_CAPTURE.get()
        if capture is not None and capture.llm_calls:
            capture.llm_calls[-1]["node"] = fim.CURRENT_NODE_LABEL.get() or "outer_or_other"


def install_fault_instrumentation():
    """安装只读采集并把 Orchestrator 的 Data-Agent 子图引用替换为测试图。"""
    import app.agent.orchestrator.nodes.run_data_agent as run_data_agent_module

    v2.GLOBAL_USAGE_CALLBACK = FaultUsageCallback()
    v2.install_instrumentation()
    test_graph = fim.build_fault_injection_graph()
    run_data_agent_module.data_agent_graph = v2.InnerGraphProxy(test_graph)
    return test_graph


# ==================== 预检 ====================


async def run_preflight_for_cases(selected_cases: list[dict[str, Any]]) -> tuple[list[dict], dict]:
    from app.clients.mysql_client import dw_client_manager
    from app.repositories.mysql.dw_mysql_repository import DWMySQLRepository

    baseline_cache: dict[str, dict[str, Any]] = {}
    checks: list[dict[str, Any]] = []
    async with dw_client_manager.session_factory() as session:
        repository = DWMySQLRepository(session)
        for case in selected_cases:
            check = await fim.run_preflight_check(
                case, repository, baseline_cache=baseline_cache
            )
            checks.append(check)
            print(
                f"[preflight] {case['case_id']} status={check['status']} "
                f"injection={((check.get('injection') or {}).get('valid'))} "
                f"latency={check['latency_ms']}ms"
                + (f" reason={check['failure_reason']}" if check["failure_reason"] else ""),
                flush=True,
            )
    return checks, baseline_cache


def _preflight_summary(checks: list[dict[str, Any]]) -> dict[str, Any]:
    counts = Counter(check.get("status") for check in checks)
    return {
        "total": len(checks),
        "ok": counts.get("OK", 0),
        "invalid": counts.get("INVALID", 0),
        "blocked": counts.get("BLOCKED", 0),
        "ok_case_ids": [c["case_id"] for c in checks if c.get("status") == "OK"],
        "invalid_case_ids": [c["case_id"] for c in checks if c.get("status") == "INVALID"],
        "blocked_case_ids": [c["case_id"] for c in checks if c.get("status") == "BLOCKED"],
    }


# ==================== 单案例执行 ====================


def _empty_record(
    case: dict[str, Any], preflight_check: dict[str, Any] | None, run_id: str, model_info: dict | None
) -> dict[str, Any]:
    preflight_status = (preflight_check or {}).get("status", "OK")
    preflight_reason = (preflight_check or {}).get("failure_reason", "")
    return {
        "run_id": run_id,
        "case_id": case["case_id"],
        "question": case["question"],
        "kind": case["kind"],
        "recoverable": case.get("recoverable"),
        "fault_type": case.get("fault_type") or case.get("control_type"),
        "fault_type_label": case.get("fault_type_label") or case.get("control_type_label"),
        "injection_mode": case["injection_mode"],
        "base_case_id": case["base_case_id"],
        "description": case.get("description"),
        "baseline_sql": case["baseline_sql"],
        "expected_result_row_count": len(case.get("expected_result") or []),
        "original_sql": case["baseline_sql"] if case["kind"] == "fault" else None,
        "injected_sql": None,
        "corrected_sql": None,
        "final_sql": None,
        "initial_generated_sql": None,
        "preflight_status": preflight_status,
        "preflight_failure_reason": preflight_reason,
        "preflight": preflight_check,
        "injection_events": [],
        "injection_count": 0,
        "validation_history": [],
        "corrections": [],
        "retry_count": 0,
        "node_execution_history": [],
        "executed_node_names": [],
        "outer_node_events": [],
        "execution_events": [],
        "execution_success": False,
        "result_match": False,
        "result_comparison": None,
        "actual_result": None,
        "actual_row_count": None,
        "error_detected": False,
        "error_message": None,
        "terminal_error_message": None,
        "final_error": None,
        "error_response": None,
        "run_exception": None,
        "infra_retries": [],
        "llm_call_count": 0,
        "input_tokens": None,
        "output_tokens": None,
        "total_tokens": None,
        "token_collection_status": "no_llm_calls",
        "llm_calls": [],
        "llm_calls_by_node": {},
        "latency_ms": 0.0,
        "total_case_latency_ms": 0.0,
        "model_provider": (model_info or {}).get("provider"),
        "model_key": (model_info or {}).get("model_key"),
        "model_id": (model_info or {}).get("model_id"),
        "started_at": v2.now_iso(),
        "finished_at": None,
        "status": "BLOCKED",
        "failure_reason": preflight_reason,
        "valid_for_metrics": False,
        "session_id": None,
        "rewritten_question": None,
        "detected_intent": None,
    }


def _sum_optional(values: list[Any]) -> Any:
    present = [value for value in values if value is not None]
    return sum(present) if present else None


def _token_status(calls: list[dict[str, Any]]) -> str:
    if not calls:
        return "no_llm_calls"
    complete = [
        call.get("input_tokens") is not None and call.get("output_tokens") is not None
        for call in calls
    ]
    if all(complete):
        return "collected"
    if any(complete):
        return "partially_collected"
    return "not_collected"


def _build_executed_record(
    *,
    case: dict[str, Any],
    preflight_check: dict[str, Any],
    run_id: str,
    model_info: dict | None,
    summary: dict[str, Any],
    capture: Any,
    recorder: fim.InjectionRecorder,
    run_exception: str | None,
    session_id: str,
    started_at: str,
    finished_at: str,
    total_case_latency_ms: float,
) -> dict[str, Any]:
    record = _empty_record(case, preflight_check, run_id, model_info)
    record.update({
        "session_id": session_id,
        "started_at": started_at,
        "finished_at": finished_at,
        "total_case_latency_ms": total_case_latency_ms,
        "latency_ms": summary.get("latency_ms"),
        "run_exception": run_exception,
        "rewritten_question": summary.get("rewritten_question"),
        "detected_intent": summary.get("detected_intent"),
        "initial_generated_sql": summary.get("initial_sql"),
        "final_sql": summary.get("final_sql"),
        "outer_node_events": capture.outer_node_events,
        "node_execution_history": capture.inner_node_events,
        "execution_events": summary.get("sql_execution_events") or [],
        "infra_retries": summary.get("infra_retries") or [],
    })

    outer = capture.outer_final_state or {}
    inner = outer.get("agent_result") or capture.inner_final_state or {}
    if not isinstance(inner, dict):
        inner = {}

    executed_node_names: list[str] = []
    for event in capture.inner_node_events:
        node = event.get("node")
        if node and node not in executed_node_names:
            executed_node_names.append(node)
    record["executed_node_names"] = executed_node_names

    events = recorder.events
    record["injection_events"] = events
    record["injection_count"] = recorder.injection_count
    record["validation_history"] = recorder.validation_history
    corrections = list(summary.get("sql_correction_history") or [])
    record["corrections"] = corrections
    record["corrected_sql"] = (
        corrections[-1].get("corrected_sql") if corrections else None
    )
    if case["kind"] == "fault" and events:
        record["original_sql"] = events[0].get("original_sql")
        record["injected_sql"] = events[0].get("injected_sql")
    elif case["kind"] == "control":
        record["original_sql"] = summary.get("initial_sql")
        record["injected_sql"] = None

    retry_count = inner.get("retry_count")
    if retry_count is None:
        retry_count = sum(
            1 for event in list(record["validation_history"]) + list(record["execution_events"])
            if event.get("error") and event.get("sql_error_kind") == "repairable"
        )
    record["retry_count"] = int(retry_count or 0)

    actual_result = summary.get("actual_result")
    execution_success = (
        summary.get("execution_status") == "EXECUTED" and isinstance(actual_result, list)
    )
    record["execution_success"] = execution_success
    record["actual_result"] = actual_result if isinstance(actual_result, list) else None
    record["actual_row_count"] = len(actual_result) if isinstance(actual_result, list) else None
    if isinstance(actual_result, list):
        comparison = fim.compare_results(actual_result, case["expected_result"])
        record["result_match"] = bool(comparison.get("match"))
        record["result_comparison"] = comparison
    else:
        record["result_match"] = False
        record["result_comparison"] = {
            "match": False,
            "reason": "未返回结果集",
            "actual_row_count": None,
            "expected_row_count": len(case.get("expected_result") or []),
        }

    validation_errors = [
        entry for entry in recorder.validation_history if entry.get("error")
    ]
    execution_errors = [
        entry for entry in record["execution_events"] if entry.get("error")
    ]
    first_detected_error = (
        validation_errors[0].get("error") if validation_errors
        else (execution_errors[0].get("error") if execution_errors else None)
    )
    terminal_error = inner.get("error") or summary.get("database_error")
    error_response = inner.get("error_response") or summary.get("error_response")
    record["final_error"] = terminal_error
    record["error_response"] = error_response
    record["error_message"] = first_detected_error or terminal_error or error_response
    record["terminal_error_message"] = terminal_error or error_response

    calls = list(summary.get("llm_calls") or [])
    record["llm_calls"] = calls
    record["llm_call_count"] = len(calls)
    record["llm_calls_by_node"] = dict(Counter(
        str(call.get("node") or "outer_or_other") for call in calls
    ))
    record["input_tokens"] = _sum_optional([c.get("input_tokens") for c in calls])
    record["output_tokens"] = _sum_optional([c.get("output_tokens") for c in calls])
    record["total_tokens"] = _sum_optional([c.get("total_tokens") for c in calls])
    record["token_collection_status"] = _token_status(calls)
    return record


async def execute_fault_case(
    case: dict[str, Any],
    *,
    preflight_check: dict[str, Any],
    run_id: str,
    model_info: dict | None,
    limiter: v2.AdaptiveLimiter,
    stats: dict,
    turn_timeout: float,
    max_infra_retries: int,
) -> dict[str, Any]:
    case_started = time.perf_counter()
    started_at = v2.now_iso()
    record = _empty_record(case, preflight_check, run_id, model_info)
    if preflight_check.get("status") != "OK":
        derived = fim.evaluate_case_status(case, record)
        record.update(derived)
        record["total_case_latency_ms"] = float(preflight_check.get("latency_ms") or 0.0)
        record["finished_at"] = v2.now_iso()
        record["status"] = derived["status"]
        record["failure_reason"] = derived["failure_reason"]
        return record

    await limiter.acquire()
    session_id = f"fault-{run_id}-{case['case_id']}-{uuid.uuid4().hex[:10]}"
    plan = fim.build_plan(case)
    fake_case = {"case_id": case["case_id"]}
    retries: list[dict[str, Any]] = []
    all_calls: list[dict[str, Any]] = []
    attempt = 0
    last_capture = None
    last_recorder = None
    last_exc: Exception | None = None
    last_elapsed_ms = 0.0
    try:
        while True:
            recorder = fim.InjectionRecorder(plan)
            token = fim.CURRENT_INJECTION_RECORDER.set(recorder)
            try:
                capture, exc, elapsed_ms = await v2.execute_turn(
                    fake_case, case["question"], session_id, 1, turn_timeout
                )
            finally:
                fim.CURRENT_INJECTION_RECORDER.reset(token)
            all_calls.extend(capture.llm_calls)
            last_capture, last_recorder, last_exc, last_elapsed_ms = (
                capture, recorder, exc, elapsed_ms
            )
            if exc is not None and v2._is_rate_limit_error(exc):
                stats["rate_limit_429_count"] = stats.get("rate_limit_429_count", 0) + 1
                await limiter.reduce(f"{case['case_id']} 触发 429/限流")
            if exc is not None and v2._is_infra_error(exc) and attempt < max_infra_retries:
                delay = 2.0 ** (attempt + 1)
                retries.append({
                    "attempt": attempt + 1,
                    "error": f"{type(exc).__name__}: {str(exc)[:300]}",
                    "backoff_seconds": delay,
                    "at": v2.now_iso(),
                })
                stats["infra_retry_count"] = stats.get("infra_retry_count", 0) + 1
                await asyncio.sleep(delay)
                attempt += 1
                continue
            break
    finally:
        await limiter.release()

    assert last_capture is not None and last_recorder is not None
    summary = v2._build_turn_summary(last_capture, last_exc, last_elapsed_ms)
    summary["llm_calls"] = all_calls
    summary["infra_retries"] = retries
    run_exception = summary.get("exception") if last_exc is not None else None
    total_case_latency_ms = round((time.perf_counter() - case_started) * 1000, 2)
    record = _build_executed_record(
        case=case,
        preflight_check=preflight_check,
        run_id=run_id,
        model_info=model_info,
        summary=summary,
        capture=last_capture,
        recorder=last_recorder,
        run_exception=run_exception,
        session_id=session_id,
        started_at=started_at,
        finished_at=v2.now_iso(),
        total_case_latency_ms=total_case_latency_ms,
    )
    derived = fim.evaluate_case_status(case, record)
    record.update(derived)
    record["status"] = derived["status"]
    record["failure_reason"] = derived["failure_reason"]
    return record


# ==================== 输出文件 ====================


def _ensure_run_dir(run_id: str) -> Path:
    run_dir = FAULT_RUNS_DIR / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    return run_dir


def write_test_set(run_dir: Path, selected_cases: list[dict[str, Any]]) -> Path:
    path = run_dir / "fault_injection_test_set.json"
    payload = {
        "generated_at": v2.now_iso(),
        "case_count": len(selected_cases),
        "cases": [cases_mod.export_case_metadata(case) for case in selected_cases],
    }
    path.write_text(json.dumps(v2.jsonable(payload), ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def write_preflight_checks(
    run_dir: Path, checks: list[dict[str, Any]], baseline_cache: dict[str, dict[str, Any]]
) -> Path:
    path = run_dir / "fault_injection_preflight_checks.json"
    payload = {
        "generated_at": v2.now_iso(),
        "summary": _preflight_summary(checks),
        "baseline_cache": baseline_cache,
        "checks": checks,
    }
    path.write_text(json.dumps(v2.jsonable(payload), ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def load_records(jsonl_path: Path) -> list[dict[str, Any]]:
    if not jsonl_path.exists():
        return []
    records = []
    for line in jsonl_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return records


def write_records(jsonl_path: Path, records: list[dict[str, Any]]) -> None:
    with jsonl_path.open("w", encoding="utf-8") as fh:
        for record in records:
            fh.write(json.dumps(v2.jsonable(record), ensure_ascii=False) + "\n")
        fh.flush()


def write_summary_csv(path: Path, records: list[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow([label for label, _ in SUMMARY_COLUMNS])
        for record in records:
            row = []
            for _, key in SUMMARY_COLUMNS:
                if key == "llm_generate_sql_calls":
                    value = (record.get("llm_calls_by_node") or {}).get("generate_sql")
                elif key == "llm_correct_sql_calls":
                    value = (record.get("llm_calls_by_node") or {}).get("correct_sql")
                elif key == "validation_attempt_count":
                    value = len(record.get("validation_history") or [])
                else:
                    value = record.get(key)
                if value is None:
                    row.append("")
                elif isinstance(value, bool):
                    row.append("是" if value else "否")
                elif isinstance(value, (list, dict)):
                    row.append(json.dumps(v2.jsonable(value), ensure_ascii=False))
                else:
                    row.append(str(value))
            writer.writerow(row)


def write_execution_graph_meta(run_dir: Path, test_graph: Any) -> None:
    prod_signature = None
    topology_matches_production = None
    try:
        from app.agent.data_agent.query_graph import data_query_graph

        prod_signature = fim.graph_topology_signature(data_query_graph)
        test_signature = fim.graph_topology_signature(test_graph)
        topology_matches_production = prod_signature == test_signature
    except Exception as exc:  # noqa: BLE001
        topology_matches_production = f"check_failed: {type(exc).__name__}: {exc}"

    nodes, edges = fim.graph_topology_signature(test_graph)
    payload = {
        "generated_at": v2.now_iso(),
        "actual_graph": ACTUAL_GRAPH_NAME,
        "actual_graph_module": ACTUAL_GRAPH_MODULE,
        "production_lean_graph": {
            "name": PRODUCTION_LEAN_GRAPH_NAME,
            "module": PRODUCTION_LEAN_GRAPH_MODULE,
        },
        "graph_selection": (
            "Runner 运行期将 app.agent.orchestrator.nodes.run_data_agent.data_agent_graph "
            "替换为 InnerGraphProxy(build_fault_injection_graph())"
        ),
        "orchestrator_rewrite_preserved": True,
        "session_context_preserved": True,
        "injection_location": fim.INJECTION_LOCATION,
        "injection_modes": list(fim.INJECTION_MODES),
        "topology_matches_production": topology_matches_production,
        "test_graph_nodes": nodes,
        "test_graph_edges": [
            {"source": source, "target": target, "data": data}
            for source, target, data in edges
        ],
        "production_graph_signature": (
            {"nodes": prod_signature[0], "edges": [list(edge) for edge in prod_signature[1]]}
            if prod_signature else None
        ),
    }
    (run_dir / "execution_graph_meta.json").write_text(
        json.dumps(v2.jsonable(payload), ensure_ascii=False, indent=2), encoding="utf-8"
    )


def write_outputs(
    *,
    run_dir: Path,
    run_id: str,
    selected_cases: list[dict[str, Any]],
    records: list[dict[str, Any]],
    run_meta: dict[str, Any],
) -> dict[str, Any]:
    ordered_records = sorted(
        records, key=lambda r: cases_mod.CASE_IDS.index(r["case_id"])
        if r.get("case_id") in cases_mod.CASE_IDS else 999
    )
    metrics = fim.compute_metrics(ordered_records)
    run_meta = {
        **run_meta,
        "run_id": run_id,
        "selected_case_ids": [case["case_id"] for case in selected_cases],
        "completed_case_ids": [record["case_id"] for record in ordered_records],
        "missing_case_ids": [
            case["case_id"] for case in selected_cases
            if case["case_id"] not in {r["case_id"] for r in ordered_records}
        ],
        "metrics": metrics,
        "finished_at": v2.now_iso(),
    }
    jsonl_path = run_dir / "fault_injection_actual_results.jsonl"
    write_records(jsonl_path, ordered_records)
    csv_path = run_dir / "fault_injection_summary.csv"
    write_summary_csv(csv_path, ordered_records)
    meta_path = run_dir / "run_meta.json"
    meta_path.write_text(
        json.dumps(v2.jsonable(run_meta), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    report = build_report(ordered_records, selected_cases, run_meta, metrics)
    report_path = run_dir / "SQL纠错机制_故障注入专项评测_V1.0.md"
    report_path.write_text(report, encoding="utf-8")
    return {
        "metrics": metrics,
        "paths": {
            "jsonl": str(jsonl_path),
            "csv": str(csv_path),
            "report": str(report_path),
            "run_meta": str(meta_path),
        },
    }


# ==================== CLI ====================


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="SQL 纠错机制故障注入专项评测 V1.0 Runner"
    )
    parser.add_argument("--run-id", default=None, help="独立 Run ID；缺省使用时间戳")
    parser.add_argument(
        "--cases", default=None,
        help="仅运行指定案例，如 F01 或 F01,F04,C01；缺省运行全部 12 个案例",
    )
    parser.add_argument(
        "--concurrency", type=int, default=1,
        help="并发数；默认 1（串行），专项评测不建议提高",
    )
    parser.add_argument("--resume", action="store_true", help="同一 Run ID 续跑（跳过已有记录）")
    parser.add_argument("--preflight-only", action="store_true", help="仅执行无 LLM 预检")
    parser.add_argument("--report-only", action="store_true", help="仅根据已有 JSONL 重新生成 CSV/报告")
    parser.add_argument("--turn-timeout", type=float, default=300.0, help="单案例工作流超时秒数")
    parser.add_argument("--max-infra-retries", type=int, default=2, help="基础设施异常最大额外重试次数")
    parser.add_argument("--skip-connectivity-check", action="store_true", help="跳过 LLM/Embedding 连通性探测")
    parser.add_argument("--check-env-only", action="store_true", help="仅执行环境检查（不调用业务模型）")
    return parser.parse_args()


def _resolve_selected_cases(args: argparse.Namespace) -> list[dict[str, Any]]:
    case_ids = None
    if args.cases:
        case_ids = [item.strip() for item in args.cases.split(",") if item.strip()]
    return cases_mod.select_cases(case_ids)


async def async_main(args: argparse.Namespace) -> int:
    if args.concurrency < 1:
        print("--concurrency 必须 >= 1", file=sys.stderr)
        return 2
    errors = fim.validate_case_set()
    if errors:
        print("测试集元数据校验失败：", file=sys.stderr)
        for error in errors:
            print(f"  - {error}", file=sys.stderr)
        return 2

    try:
        selected_cases = _resolve_selected_cases(args)
    except KeyError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    run_id = args.run_id or f"fault_injection_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    if not re.match(r"^[A-Za-z0-9_.-]+$", run_id):
        print("run_id 只允许字母、数字、下划线、点、短横线", file=sys.stderr)
        return 2
    run_dir = _ensure_run_dir(run_id)
    jsonl_path = run_dir / "fault_injection_actual_results.jsonl"
    model_info = v2.model_identity()

    if args.check_env_only:
        _init_clients(include_search=True)
        try:
            env = await v2.collect_environment(include_pings=not args.skip_connectivity_check)
            print(json.dumps(v2.jsonable(env), ensure_ascii=False, indent=2))
            return 0
        finally:
            await _close_clients()

    if args.report_only:
        if not jsonl_path.exists():
            print(f"缺少已有结果文件：{jsonl_path}", file=sys.stderr)
            return 2
        records = load_records(jsonl_path)
        meta_path = run_dir / "run_meta.json"
        run_meta = (
            json.loads(meta_path.read_text(encoding="utf-8"))
            if meta_path.exists() else {"run_id": run_id, "execution_mode": "real_model"}
        )
        run_meta.pop("metrics", None)
        write_test_set(run_dir, selected_cases)
        result = write_outputs(
            run_dir=run_dir,
            run_id=run_id,
            selected_cases=selected_cases,
            records=records,
            run_meta=run_meta,
        )
        print(json.dumps(v2.jsonable(result), ensure_ascii=False, indent=2))
        return 0

    if not args.preflight_only and jsonl_path.exists() and not args.resume and jsonl_path.read_text(encoding="utf-8").strip():
        print(
            f"结果文件已存在且非空：{jsonl_path}；如需续跑请使用 --resume，或更换 --run-id",
            file=sys.stderr,
        )
        return 2

    # 预检：任何模式下都先做基线有效性与注入有效性检查（不调用 LLM）
    _init_clients(include_search=not args.preflight_only)
    try:
        checks, baseline_cache = await run_preflight_for_cases(selected_cases)
        write_test_set(run_dir, selected_cases)
        write_preflight_checks(run_dir, checks, baseline_cache)
        summary = _preflight_summary(checks)
        if args.preflight_only:
            run_meta = {
                "run_id": run_id,
                "execution_mode": "preflight_only",
                "real_model_executed": False,
                "note": "仅执行无 LLM 预检，未运行真实模型评测；不生成 PASS/FAIL 结论。",
                "model": model_info,
                "preflight_summary": summary,
                "started_at": v2.now_iso(),
                "finished_at": v2.now_iso(),
            }
            (run_dir / "run_meta.json").write_text(
                json.dumps(v2.jsonable(run_meta), ensure_ascii=False, indent=2), encoding="utf-8"
            )
            print(json.dumps(v2.jsonable({"run_id": run_id, "run_dir": str(run_dir), "preflight": summary}), ensure_ascii=False, indent=2))
            return 0

        # 真实模型执行：环境检查
        env = await v2.collect_environment(include_pings=not args.skip_connectivity_check)
        if not (env.get("dw") or {}).get("ok"):
            print("环境检查失败：DW 不可用", file=sys.stderr)
            return 2
        if not args.skip_connectivity_check and not ((env.get("connectivity") or {}).get("llm") or {}).get("ok"):
            print("环境检查失败：LLM 连通性探测失败", file=sys.stderr)
            return 2

        existing_records = load_records(jsonl_path) if args.resume else []
        existing_by_id = {record["case_id"]: record for record in existing_records}
        check_by_id = {check["case_id"]: check for check in checks}

        test_graph = install_fault_instrumentation()
        write_execution_graph_meta(run_dir, test_graph)
        topology = json.loads((run_dir / "execution_graph_meta.json").read_text(encoding="utf-8"))
        if topology.get("topology_matches_production") is not True:
            print("测试图拓扑与生产 Lean Graph 不一致，终止评测", file=sys.stderr)
            return 2

        stats: dict[str, Any] = {}
        limiter = v2.AdaptiveLimiter(args.concurrency, stats)
        records_by_id = dict(existing_by_id)
        run_started_at = v2.now_iso()
        run_started_perf = time.perf_counter()

        for case in selected_cases:
            case_id = case["case_id"]
            if args.resume and case_id in records_by_id:
                print(f"[skip] {case_id} 已有记录 status={records_by_id[case_id].get('status')}", flush=True)
                continue
            record = await execute_fault_case(
                case,
                preflight_check=check_by_id[case_id],
                run_id=run_id,
                model_info=model_info,
                limiter=limiter,
                stats=stats,
                turn_timeout=args.turn_timeout,
                max_infra_retries=args.max_infra_retries,
            )
            records_by_id[case_id] = record
            # 每完成一例即落盘，支持中断后续跑
            ordered_now = sorted(
                records_by_id.values(),
                key=lambda r: cases_mod.CASE_IDS.index(r["case_id"]),
            )
            write_records(jsonl_path, ordered_now)
            print(
                f"[case] {case_id} status={record['status']} detected={record.get('error_detected')} "
                f"corrections={record.get('correction_count')} execution_success={record.get('execution_success')} "
                f"result_match={record.get('result_match')} llm_calls={record.get('llm_call_count')} "
                f"latency={record.get('total_case_latency_ms')}ms"
                + (f" reason={record.get('failure_reason')}" if record.get("failure_reason") else ""),
                flush=True,
            )

        ordered_records = sorted(
            records_by_id.values(), key=lambda r: cases_mod.CASE_IDS.index(r["case_id"])
        )
        run_meta = {
            "run_id": run_id,
            "execution_mode": "real_model",
            "real_model_executed": True,
            "started_at": run_started_at,
            "wall_clock_latency_ms": round((time.perf_counter() - run_started_perf) * 1000, 2),
            "model": model_info,
            "environment": env,
            "consistency_key": v2.consistency_key(env),
            "preflight_summary": summary,
            "actual_graph": ACTUAL_GRAPH_NAME,
            "actual_graph_module": ACTUAL_GRAPH_MODULE,
            "production_lean_graph": PRODUCTION_LEAN_GRAPH_NAME,
            "graph_selection": (
                "运行期将 app.agent.orchestrator.nodes.run_data_agent.data_agent_graph "
                "替换为 InnerGraphProxy(build_fault_injection_graph())；"
                "测试图与生产 Lean Graph 拓扑一致，仅 validate_sql 增加故障注入包装。"
            ),
            "orchestrator_rewrite_preserved": True,
            "session_context_preserved": True,
            "injection_location": fim.INJECTION_LOCATION,
            "injection_modes": list(fim.INJECTION_MODES),
            "concurrency": args.concurrency,
            "turn_timeout": args.turn_timeout,
            "max_infra_retries": args.max_infra_retries,
            "execution_stats": stats,
            "run_exception_policy": "基础设施异常按配置重试；重试耗尽仍异常则记录 run_exception 并判 BLOCKED",
            "cost_note": "项目未配置模型价格表；仅统计 LLM 调用次数与 Token，不估算金额。",
        }
        result = write_outputs(
            run_dir=run_dir,
            run_id=run_id,
            selected_cases=selected_cases,
            records=ordered_records,
            run_meta=run_meta,
        )
        print(json.dumps(v2.jsonable({
            "run_id": run_id,
            "run_dir": str(run_dir),
            "metrics": result["metrics"],
            "paths": result["paths"],
        }), ensure_ascii=False, indent=2))
        return 0
    finally:
        await _close_clients(include_search=not args.preflight_only)


def main() -> int:
    args = parse_args()
    return asyncio.run(async_main(args))


if __name__ == "__main__":
    sys.exit(main())
