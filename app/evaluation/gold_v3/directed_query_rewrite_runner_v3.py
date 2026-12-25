"""V3.0 Query Rewrite V2.0 定向评测 Runner（3 个多轮用例，共 6 轮请求）。

在既有 V3 Lean Graph 定向 Runner 链路上最小扩展：
- 仅允许 v3_017 / v3_018 / v3_029 三个多轮用例；
- 强制 Data-Agent 子图执行 ``app.agent.data_agent.query_graph.data_query_graph``；
- 通过真实 ``ChatService.run_once`` 驱动 Orchestrator 改写、意图识别、Data Agent 与
  升级后的会话记录/结果回流（不人工注入历史）；
- 采集每轮改写状态、结构化引用、注入 Prompt 的会话历史摘要、实际 SQL、结果对象、
  LLM 调用次数与 Token 消耗。

用法：
    conda run -n data-agent python app/evaluation/gold_v3/directed_query_rewrite_runner_v3.py \
        --run-id directed_query_rewrite_v2_20261224_01 --cases v3_017,v3_018,v3_029 --concurrency 3
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 导入即完成 Lean Graph 强制、10 例约束、指标语义采集与单轮摘要扩展。
from app.evaluation.gold_v3 import directed_metric_runner_v3 as metric  # noqa: E402
from app.evaluation.gold_v3 import directed_runner_v3 as v3  # noqa: E402
from app.evaluation.gold_v2 import baseline_runner as v2  # noqa: E402
from app.service.conversation_context import conversation_history  # noqa: E402

QUERY_REWRITE_CASE_IDS = ["v3_017", "v3_018", "v3_029"]

# 覆盖上层 10 例定向过滤：从完整 V3 候选中读取，仅保留本次 3 个多轮用例。
v3.DIRECTED_CASE_IDS = list(QUERY_REWRITE_CASE_IDS)


def _query_rewrite_load_cases():
    return [
        case for case in v3._original_load_cases()
        if case["case_id"] in set(QUERY_REWRITE_CASE_IDS)
    ]


v2.load_cases = _query_rewrite_load_cases

_REWRITE_TURN_FIELDS = (
    "turn", "query", "rewritten_question", "rewrite_status", "referenced_turn_id",
    "referenced_entities", "query_rewritten_events", "result_summary_stored",
    "conversation_history_after", "final_sql", "actual_result", "actual_row_count",
    "execution_status", "resolved_metrics", "sql_semantic_status", "sql_semantic_errors",
    "sql_correction_history", "llm_calls", "llm_call_count",
)

_previous_build_turn_summary = v2._build_turn_summary


def _query_rewrite_build_turn_summary(capture, exc, elapsed_ms):
    summary = _previous_build_turn_summary(capture, exc, elapsed_ms)
    outer = capture.outer_final_state or {}
    inner = outer.get("agent_result") or capture.inner_final_state or {}
    if not isinstance(inner, dict):
        inner = {}
    summary["rewrite_status"] = outer.get("rewrite_status")
    summary["referenced_turn_id"] = outer.get("referenced_turn_id")
    summary["referenced_entities"] = outer.get("referenced_entities") or []
    summary["query_rewritten_events"] = [
        event for event in (summary.get("custom_events") or [])
        if isinstance(event, dict) and event.get("type") == "query_rewritten"
    ]
    history_after = [turn.to_dict() for turn in conversation_history.snapshot(capture.session_id)]
    summary["conversation_history_after"] = history_after
    latest_summary = history_after[-1].get("result_summary") if history_after else None
    summary["result_summary_stored"] = latest_summary
    return summary


v2._build_turn_summary = _query_rewrite_build_turn_summary

_previous_turn_compaction = v3._turn_compaction


def _query_rewrite_turn_compaction(summary: dict) -> dict:
    compact = _previous_turn_compaction(summary)
    for key in (
        "rewrite_status", "referenced_turn_id", "referenced_entities",
        "query_rewritten_events", "result_summary_stored",
        "conversation_history_after", "actual_result", "llm_calls",
        "llm_call_count",
    ):
        if key in summary:
            compact[key] = summary.get(key)
    return compact


v3._turn_compaction = _query_rewrite_turn_compaction

_previous_run_case = v2.run_case


async def _query_rewrite_run_case(case, run_id, limiter, stats, turn_timeout, max_infra_retries, model_info):
    record = await _previous_run_case(
        case, run_id, limiter, stats, turn_timeout, max_infra_retries, model_info
    )
    turns = list(record.get("turn_schema_compression") or [])
    record["turn_query_rewrite"] = [
        {key: turn.get(key) for key in _REWRITE_TURN_FIELDS}
        for turn in turns
    ]
    record["query_rewrite_turns"] = len(turns)
    return record


v2.run_case = _query_rewrite_run_case


def _minimal_generate_report(records, cases, run_meta, run_dir):
    executed = sum(1 for r in records if r.get("execution_status") == "EXECUTED")
    total_turns = sum((r.get("query_rewrite_turns") or 0) for r in records)
    return (
        "# V3 Query Rewrite V2.0 Lean Graph 定向评测（自动采集摘要）\n\n"
        f"- Run ID：`{run_meta.get('run_id')}`\n"
        f"- 实际执行 Graph：`{v3.ACTUAL_GRAPH_NAME}`（`{v3.ACTUAL_GRAPH_MODULE}`）\n"
        f"- 定向用例：{', '.join(QUERY_REWRITE_CASE_IDS)}（{len(cases)} 条）\n"
        f"- 已完成用例：{len(records)}/{len(cases)}；执行轮次：{total_turns}；EXECUTED 顶层用例：{executed}/{len(records)}\n"
        "- 逐轮改写、结构化引用、SQL、结果与口径继承见 `directed_query_rewrite_report.md`。\n"
    )


v2.generate_report = _minimal_generate_report

_previous_finalize_graph_meta = v3._finalize_graph_meta


def _finalize_query_rewrite_graph_meta(run_id: str) -> None:
    _previous_finalize_graph_meta(run_id)
    run_dir = v3.DIRECTED_RUNS_DIR / run_id
    meta_path = run_dir / "run_meta.json"
    if not meta_path.exists():
        return
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["evaluation_scope"] = "query_rewrite_v2_directed"
    meta["directed_case_ids"] = list(QUERY_REWRITE_CASE_IDS)
    meta["collects"] = [
        "rewrite_status", "referenced_turn_id", "referenced_entities",
        "query_rewritten_events", "result_summary_stored",
        "conversation_history_after", "final_sql", "actual_result",
        "resolved_metrics", "llm_calls", "sql_correction_history",
    ]
    meta["history_protocol"] = (
        "每用例独立 session_id，用例内多轮共享；历史仅由真实 ChatService.run_once 写入，"
        "不人工注入参考结果；历史窗口默认最近 3 轮。"
    )
    meta_path.write_text(json.dumps(v2.jsonable(meta), ensure_ascii=False, indent=2), encoding="utf-8")


v3._finalize_graph_meta = _finalize_query_rewrite_graph_meta


def main() -> int:
    return metric.main()


if __name__ == "__main__":
    raise SystemExit(main())
