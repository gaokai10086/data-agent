"""SQL Semantic Validation V2.0 六例 Lean Graph 定向评测 Runner。

强制使用 app.agent.data_agent.query_graph.data_query_graph，保留 Orchestrator
问题改写、会话上下文与多轮历史；仅运行六例：v3_007/012/026/028/029/030。

用法：
    conda run -n data-agent python app/evaluation/gold_v3/directed_sql_semantic_runner_v3.py \
        --run-id directed_sql_semantic_v2_20261224_01 --concurrency 3
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 导入即完成 Lean Graph 强制、V3 CSV 覆盖、展示节点校验等运行期配置。
from app.evaluation.gold_v3 import directed_runner_v3 as v3  # noqa: E402
from app.evaluation.gold_v2 import baseline_runner as v2  # noqa: E402

SQL_SEMANTIC_CASE_IDS = ["v3_007", "v3_012", "v3_026", "v3_028", "v3_029", "v3_030"]

# ---- 仅允许六例，不运行 10 例或完整 30 题 ----
_original_load_cases = v2.load_cases


def _six_load_cases():
    allowed = set(SQL_SEMANTIC_CASE_IDS)
    return [case for case in _original_load_cases() if case["case_id"] in allowed]


v2.load_cases = _six_load_cases

# ---- 采集 validate_sql 的查询语义与指标语义结构化更新 ----
_original_record_inner_update = v2.TurnCapture.record_inner_update


def _record_inner_update_with_query_semantics(self, chunk: Any) -> None:
    if isinstance(chunk, dict):
        update = chunk.get("validate_sql")
        if isinstance(update, dict):
            if not hasattr(self, "semantic_validation_events"):
                self.semantic_validation_events = []
            self.semantic_validation_events.append({
                "offset_ms": round((self.offset_ms() if hasattr(self, "offset_ms") else 0), 2),
                "sql_error_kind": update.get("sql_error_kind"),
                "sql_error_stage": update.get("sql_error_stage"),
                "sql_error": update.get("error"),
                "sql_semantic_status": update.get("sql_semantic_status"),
                "sql_semantic_errors": update.get("sql_semantic_errors") or [],
                "sql_semantic_validation": update.get("sql_semantic_validation"),
                "sql_query_semantic_status": update.get("sql_query_semantic_status"),
                "sql_query_semantic_errors": update.get("sql_query_semantic_errors") or [],
                "sql_query_semantic_validation": update.get("sql_query_semantic_validation"),
                "sql_semantic_report": update.get("sql_semantic_report"),
            })
    _original_record_inner_update(self, chunk)


v2.TurnCapture.record_inner_update = _record_inner_update_with_query_semantics

# ---- 扩展单轮摘要：查询契约、查询语义、引用实体、代码变更采集 ----
_original_build_turn_summary = v2._build_turn_summary


def _sql_semantic_build_turn_summary(capture, exc, elapsed_ms):
    summary = _original_build_turn_summary(capture, exc, elapsed_ms)
    inner = v3._extract_inner_state(capture)
    summary["query_contract"] = inner.get("query_contract")
    summary["referenced_entities"] = inner.get("referenced_entities") or []
    summary["referenced_turn_id"] = inner.get("referenced_turn_id")
    summary["original_query"] = inner.get("original_query")
    summary["sql_semantic_status"] = inner.get("sql_semantic_status")
    summary["sql_semantic_errors"] = inner.get("sql_semantic_errors") or []
    summary["sql_semantic_validation"] = inner.get("sql_semantic_validation")
    summary["sql_query_semantic_status"] = inner.get("sql_query_semantic_status")
    summary["sql_query_semantic_errors"] = inner.get("sql_query_semantic_errors") or []
    summary["sql_query_semantic_validation"] = inner.get("sql_query_semantic_validation")
    summary["sql_semantic_report"] = inner.get("sql_semantic_report")
    summary["semantic_validation_events"] = getattr(capture, "semantic_validation_events", []) or []
    summary["resolved_metrics"] = inner.get("resolved_metrics") or []
    summary["metric_resolution_status"] = inner.get("metric_resolution_status")
    summary["metric_resolution_error"] = inner.get("metric_resolution_error")
    summary["metric_resolution_warnings"] = inner.get("metric_resolution_warnings") or []
    return summary


v2._build_turn_summary = _sql_semantic_build_turn_summary

# ---- 扩展每轮压缩快照字段 ----
_original_turn_compaction = v3._turn_compaction


def _sql_semantic_turn_compaction(summary: dict) -> dict:
    compact = _original_turn_compaction(summary)
    for key in (
        "initial_sql", "final_sql", "sql_correction_history", "sql_validation_events",
        "semantic_validation_events", "sql_execution_events",
        "query_contract", "referenced_entities", "referenced_turn_id", "original_query",
        "resolved_metrics", "metric_resolution_status", "metric_resolution_error",
        "metric_resolution_warnings",
        "sql_semantic_status", "sql_semantic_errors", "sql_semantic_validation",
        "sql_query_semantic_status", "sql_query_semantic_errors", "sql_query_semantic_validation",
        "sql_semantic_report", "metric_infos_full",
    ):
        if key in summary:
            compact[key] = summary.get(key)
    return compact


v3._turn_compaction = _sql_semantic_turn_compaction

# ---- 在最终 record 上写入顶层查询语义字段与逐轮明细 ----
_previous_run_case = v2.run_case


async def _sql_semantic_run_case(case, run_id, limiter, stats, turn_timeout, max_infra_retries, model_info):
    record = await _previous_run_case(
        case, run_id, limiter, stats, turn_timeout, max_infra_retries, model_info
    )
    turns = list(record.get("turn_schema_compression") or [])
    top = turns[-1] if turns else {}
    record["turn_sql_semantics"] = [
        {
            key: turn.get(key)
            for key in (
                "turn", "query", "rewritten_question", "original_query", "actual_graph",
                "inner_node_trace", "presentation_nodes_executed", "execution_status",
                "initial_sql", "final_sql", "actual_row_count", "sql_correction_history",
                "semantic_validation_events", "query_contract", "referenced_entities",
                "referenced_turn_id", "resolved_metrics", "metric_resolution_status",
                "sql_semantic_status", "sql_semantic_errors", "sql_semantic_validation",
                "sql_query_semantic_status", "sql_query_semantic_errors",
                "sql_query_semantic_validation", "sql_semantic_report",
            )
        }
        for turn in turns
    ]
    record["query_contract"] = top.get("query_contract")
    record["referenced_entities"] = top.get("referenced_entities") or []
    record["referenced_turn_id"] = top.get("referenced_turn_id")
    record["sql_semantic_status"] = top.get("sql_semantic_status")
    record["sql_semantic_errors"] = top.get("sql_semantic_errors") or []
    record["sql_semantic_validation"] = top.get("sql_semantic_validation")
    record["sql_query_semantic_status"] = top.get("sql_query_semantic_status")
    record["sql_query_semantic_errors"] = top.get("sql_query_semantic_errors") or []
    record["sql_query_semantic_validation"] = top.get("sql_query_semantic_validation")
    record["sql_semantic_report"] = top.get("sql_semantic_report")
    record["semantic_validation_events"] = top.get("semantic_validation_events") or []
    record["turn_semantic_reports"] = [
        {
            "turn": turn.get("turn"),
            "sql_query_semantic_status": turn.get("sql_query_semantic_status"),
            "sql_semantic_status": turn.get("sql_semantic_status"),
            "sql_semantic_report": turn.get("sql_semantic_report"),
        }
        for turn in turns
    ]
    return record


v2.run_case = _sql_semantic_run_case


def _minimal_sql_semantic_generate_report(records, cases, run_meta, run_dir):
    executed = sum(1 for r in records if r.get("execution_status") == "EXECUTED")
    return (
        "# V3 SQL Semantic Validation V2.0 Lean Graph 定向评测（自动采集摘要）\n\n"
        f"- Run ID：`{run_meta.get('run_id')}`\n"
        f"- 实际执行 Graph：`{v3.ACTUAL_GRAPH_NAME}`（`{v3.ACTUAL_GRAPH_MODULE}`）\n"
        f"- 已完成用例：{len(records)}/{len(cases)}；EXECUTED：{executed}/{len(records)}\n"
        "- 逐用例语义校验、独立参考对账与缺陷状态见 `directed_sql_semantic_report.md`。\n"
    )


v2.generate_report = _minimal_sql_semantic_generate_report

_original_finalize_graph_meta = v3._finalize_graph_meta


def _finalize_sql_semantic_graph_meta(run_id: str) -> None:
    _original_finalize_graph_meta(run_id)
    run_dir = v3.DIRECTED_RUNS_DIR / run_id
    meta_path = run_dir / "run_meta.json"
    if not meta_path.exists():
        return
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["evaluation_scope"] = "sql_semantic_validation_v2_directed_six_cases"
    meta["directed_case_ids"] = list(SQL_SEMANTIC_CASE_IDS)
    meta["collects"] = [
        "query_contract", "referenced_entities", "referenced_turn_id",
        "sql_query_semantic_status", "sql_query_semantic_errors",
        "sql_query_semantic_validation", "sql_semantic_report",
        "sql_semantic_status", "sql_semantic_errors", "sql_semantic_validation",
        "semantic_validation_events", "sql_correction_history", "turn_sql_semantics",
    ]
    meta["reference_baseline_run"] = "directed_metric_semantic_v2_20261224_01"
    meta_path.write_text(json.dumps(v2.jsonable(meta), ensure_ascii=False, indent=2), encoding="utf-8")
    graph_meta_path = run_dir / "execution_graph_meta.json"
    if graph_meta_path.exists():
        graph_meta = json.loads(graph_meta_path.read_text(encoding="utf-8"))
        graph_meta["directed_case_ids"] = list(SQL_SEMANTIC_CASE_IDS)
        graph_meta["evaluation_scope"] = "sql_semantic_validation_v2_directed_six_cases"
        graph_meta_path.write_text(json.dumps(graph_meta, ensure_ascii=False, indent=2), encoding="utf-8")


v3._finalize_graph_meta = _finalize_sql_semantic_graph_meta


def main() -> int:
    # 即使用户未显式传 --cases，也只运行六个指定用例。
    if "--cases" not in sys.argv:
        sys.argv.extend(["--cases", ",".join(SQL_SEMANTIC_CASE_IDS)])
    return v3.main()


if __name__ == "__main__":
    raise SystemExit(main())
