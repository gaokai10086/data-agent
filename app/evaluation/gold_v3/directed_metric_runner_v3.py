"""V3.0 指标语义层 V2.0 定向评测 Runner。

复用 Schema Linking 定向 Runner 的 Lean Graph 强制、独立并发和只读采集机制，
不修改 V2/V3 原始资产与生产 Graph。额外采集：
- Metric Resolver 的 resolved_metrics、解析状态/错误/警告；
- SQL 业务语义校验的状态、结构化错误、告警、边界说明；
- 每轮 SQL 初始/最终 SQL、纠错历史与语义校验事件；
- 多轮场景下首轮结果与追问结果。

用法：
    conda run -n data-agent python app/evaluation/gold_v3/directed_metric_runner_v3.py \
        --run-id directed_metric_semantic_v2_20261224_01 --concurrency 3
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 导入即完成 Lean Graph、V3 CSV、10 例约束、单轮摘要扩展等运行期覆盖。
from app.evaluation.gold_v3 import directed_runner_v3 as v3  # noqa: E402
from app.evaluation.gold_v2 import baseline_runner as v2  # noqa: E402

# ---- 采集 validate_sql 的结构化业务语义校验更新 ----
_original_record_inner_update = v2.TurnCapture.record_inner_update


def _record_inner_update_with_semantics(self, chunk: Any) -> None:
    if isinstance(chunk, dict):
        update = chunk.get("validate_sql")
        if isinstance(update, dict):
            if not hasattr(self, "semantic_validation_events"):
                self.semantic_validation_events = []
            self.semantic_validation_events.append({
                "offset_ms": round((self.offset_ms() if hasattr(self, "offset_ms") else 0), 2),
                "sql_error_kind": update.get("sql_error_kind"),
                "sql_error_stage": update.get("sql_error_stage"),
                "sql_semantic_status": update.get("sql_semantic_status"),
                "sql_semantic_errors": update.get("sql_semantic_errors") or [],
                "sql_semantic_validation": update.get("sql_semantic_validation"),
            })
    _original_record_inner_update(self, chunk)


v2.TurnCapture.record_inner_update = _record_inner_update_with_semantics

# ---- 扩展单轮摘要：指标解析与 SQL 语义校验 ----
_original_metric_build_turn_summary = v2._build_turn_summary


def _metric_build_turn_summary(capture, exc, elapsed_ms):
    summary = _original_metric_build_turn_summary(capture, exc, elapsed_ms)
    inner = v3._extract_inner_state(capture)
    summary["resolved_metrics"] = inner.get("resolved_metrics") or []
    summary["metric_resolution_status"] = inner.get("metric_resolution_status")
    summary["metric_resolution_error"] = inner.get("metric_resolution_error")
    summary["metric_resolution_warnings"] = inner.get("metric_resolution_warnings") or []
    summary["sql_semantic_status"] = inner.get("sql_semantic_status")
    summary["sql_semantic_errors"] = inner.get("sql_semantic_errors") or []
    summary["sql_semantic_validation"] = inner.get("sql_semantic_validation")
    summary["semantic_validation_events"] = getattr(capture, "semantic_validation_events", []) or []
    summary["recalled_metric_details"] = [
        {
            "name": m.get("name"), "metric_key": m.get("metric_key"),
            "score": m.get("score"), "version": m.get("version"),
            "default_implementation": m.get("default_implementation"),
            "implementations": m.get("implementations"),
        }
        for m in (inner.get("retrieved_metrics") or []) if isinstance(m, dict)
    ]
    return summary


v2._build_turn_summary = _metric_build_turn_summary

# ---- 扩展每轮压缩快照，使 run_case 返回的 turn 明细包含指标语义信息 ----
_original_turn_compaction = v3._turn_compaction


def _metric_turn_compaction(summary: dict) -> dict:
    compact = _original_turn_compaction(summary)
    for key in (
        "initial_sql", "final_sql", "sql_correction_history", "sql_validation_events",
        "semantic_validation_events", "sql_execution_events",
        "resolved_metrics", "metric_resolution_status", "metric_resolution_error",
        "metric_resolution_warnings", "sql_semantic_status", "sql_semantic_errors",
        "sql_semantic_validation", "recalled_metric_details", "metric_infos_full",
    ):
        if key in summary:
            compact[key] = summary.get(key)
    return compact


v3._turn_compaction = _metric_turn_compaction

# ---- 在最终 record 上写入顶层语义字段与逐轮语义明细 ----
_previous_run_case = v2.run_case


async def _metric_run_case(case, run_id, limiter, stats, turn_timeout, max_infra_retries, model_info):
    record = await _previous_run_case(
        case, run_id, limiter, stats, turn_timeout, max_infra_retries, model_info
    )
    turns = list(record.get("turn_schema_compression") or [])
    top = turns[-1] if turns else {}
    record["turn_metric_semantics"] = [
        {
            key: turn.get(key)
            for key in (
                "turn", "query", "rewritten_question", "actual_graph", "inner_node_trace",
                "presentation_nodes_executed", "execution_status", "initial_sql", "final_sql",
                "actual_row_count", "sql_correction_history", "semantic_validation_events",
                "resolved_metrics", "metric_resolution_status", "metric_resolution_error",
                "metric_resolution_warnings", "sql_semantic_status", "sql_semantic_errors",
                "sql_semantic_validation", "recalled_metric_details", "schema_compression_info",
            )
        }
        for turn in turns
    ]
    record["resolved_metrics"] = top.get("resolved_metrics") or []
    record["metric_resolution_status"] = top.get("metric_resolution_status")
    record["metric_resolution_error"] = top.get("metric_resolution_error")
    record["metric_resolution_warnings"] = top.get("metric_resolution_warnings") or []
    record["sql_semantic_status"] = top.get("sql_semantic_status")
    record["sql_semantic_errors"] = top.get("sql_semantic_errors") or []
    record["sql_semantic_validation"] = top.get("sql_semantic_validation")
    record["semantic_validation_events"] = top.get("semantic_validation_events") or []
    record["recalled_metric_details"] = top.get("recalled_metric_details") or []
    return record


v2.run_case = _metric_run_case


def _minimal_metric_generate_report(records, cases, run_meta, run_dir):
    executed = sum(1 for r in records if r.get("execution_status") == "EXECUTED")
    return (
        "# V3 指标语义层 V2.0 Lean Graph 定向评测（自动采集摘要）\n\n"
        f"- Run ID：`{run_meta.get('run_id')}`\n"
        f"- 实际执行 Graph：`{v3.ACTUAL_GRAPH_NAME}`（`{v3.ACTUAL_GRAPH_MODULE}`）\n"
        f"- 已完成用例：{len(records)}/{len(cases)}；EXECUTED：{executed}/{len(records)}\n"
        "- 逐用例语义校验、对账、缺陷状态见 `directed_metric_semantic_report.md`。\n"
    )


v2.generate_report = _minimal_metric_generate_report

_original_finalize_graph_meta = v3._finalize_graph_meta


def _finalize_metric_graph_meta(run_id: str) -> None:
    _original_finalize_graph_meta(run_id)
    run_dir = v3.DIRECTED_RUNS_DIR / run_id
    meta_path = run_dir / "run_meta.json"
    if not meta_path.exists():
        return
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["evaluation_scope"] = "metric_semantic_layer_v2_directed"
    meta["collects"] = [
        "resolved_metrics", "metric_resolution_status", "metric_resolution_error",
        "metric_resolution_warnings", "sql_semantic_status", "sql_semantic_errors",
        "sql_semantic_validation", "semantic_validation_events",
        "sql_correction_history", "turn_metric_semantics",
    ]
    meta["reference_baseline_run"] = "directed_schema_v2_20261224_01"
    meta_path.write_text(json.dumps(v2.jsonable(meta), ensure_ascii=False, indent=2), encoding="utf-8")


v3._finalize_graph_meta = _finalize_metric_graph_meta


def main() -> int:
    return v3.main()


if __name__ == "__main__":
    raise SystemExit(main())
