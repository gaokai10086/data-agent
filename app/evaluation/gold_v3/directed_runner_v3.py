"""V3.0 Schema Linking 定向评测 Runner：强制 Lean Graph（data_query_graph）。

最小化复用 V2 baseline runner，不修改 V2/V3 原始资产与生产 Graph：
- 覆盖 V3 CSV、输出目录、冒烟用例与人工复核标记；
- 运行期仅把 Orchestrator 调用 Data-Agent 子图的引用替换为
  ``app.agent.data_agent.query_graph.data_query_graph``，保留 Orchestrator
  的问题改写、意图识别、会话上下文与多轮历史；
- 采集实际执行的 Graph、节点 trace、schema 压缩快照与 LLM 调用次数，并校验
  完整 Graph 的展示节点（chart/insight/followup/present）从未执行。

用法：
    # 阶段一：冒烟 3 例，并发 3
    conda run -n data-agent python app/evaluation/gold_v3/directed_runner_v3.py \
        --run-id directed_schema_v2_20261224_01 \
        --cases v3_005,v3_012,v3_019 --concurrency 3

    # 阶段二：同 Run ID 续跑剩余 7 例，并发 3
    conda run -n data-agent python app/evaluation/gold_v3/directed_runner_v3.py \
        --run-id directed_schema_v2_20261224_01 --resume --concurrency 3
"""
from __future__ import annotations

import argparse
import asyncio
import contextvars
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.evaluation.gold_v2 import baseline_runner as v2  # noqa: E402

GOLD_V3_DIR = Path(__file__).resolve().parent
V3_CANDIDATE_CSV = GOLD_V3_DIR / "stage1_candidate_questions_v3.csv"
DIRECTED_RUNS_DIR = GOLD_V3_DIR / "directed_runs"
DIRECTED_CASE_IDS = [
    "v3_005", "v3_007", "v3_011", "v3_012", "v3_019",
    "v3_020", "v3_026", "v3_028", "v3_029", "v3_030",
]
DIRECTED_SMOKE_CASE_IDS = ["v3_005", "v3_012", "v3_019"]
ACTUAL_GRAPH_NAME = "data_query_graph"
ACTUAL_GRAPH_MODULE = "app.agent.data_agent.query_graph"
FORBIDDEN_PRESENTATION_NODES = {
    "chart_decision", "chart_generate", "insight_generation",
    "followup_suggestions", "present_result",
}
# 兼容旧命名：result_analysis 与结果头部格式化也不应出现
FORBIDDEN_NON_QUERY_NODES = FORBIDDEN_PRESENTATION_NODES | {
    "result_analysis", "join_final_outputs",
}

# 覆盖运行器配置（不改磁盘上的 V2/V3 原始文件）
v2.CANDIDATE_CSV = V3_CANDIDATE_CSV
v2.RUNS_DIR = DIRECTED_RUNS_DIR
v2.BUSINESS_REVIEW_REQUIRED = {"v3_006", "v3_016", "v3_024", "v3_028", "v3_029"}
v2.SMOKE_CASE_IDS = list(DIRECTED_SMOKE_CASE_IDS)

_original_load_cases = v2.load_cases


def _directed_load_cases():
    return [case for case in _original_load_cases() if case["case_id"] in set(DIRECTED_CASE_IDS)]


v2.load_cases = _directed_load_cases

_original_install_instrumentation = v2.install_instrumentation


def _install_lean_instrumentation() -> None:
    """保留 V2 的 LLM/Graph 只读采集，强制子图实际执行为 Lean Graph。"""
    _original_install_instrumentation()
    import app.agent.orchestrator.nodes.run_data_agent as run_data_agent_module
    from app.agent.data_agent.query_graph import data_query_graph

    # 生产 run_data_agent 模块只被运行期替换引用，确保 Orchestrator 改写/会话历史不变。
    run_data_agent_module.data_agent_graph = v2.InnerGraphProxy(data_query_graph)


v2.install_instrumentation = _install_lean_instrumentation

_CURRENT_TURN_BUCKET: contextvars.ContextVar[list[dict[str, Any]] | None] = contextvars.ContextVar(
    "directed_v3_turn_bucket", default=None
)

_original_build_turn_summary = v2._build_turn_summary


def _extract_inner_state(capture) -> dict:
    outer = capture.outer_final_state or {}
    inner = outer.get("agent_result") or capture.inner_final_state or {}
    return inner if isinstance(inner, dict) else {}


def _compressed_snapshot(table_infos: list[dict]) -> dict:
    tables = []
    total = 0
    for table in sorted(table_infos or [], key=lambda item: str(item.get("name") or "")):
        name = str(table.get("name") or "")
        columns = sorted(str(c.get("name") or "") for c in (table.get("columns") or []) if isinstance(c, dict) and c.get("name"))
        total += len(columns)
        tables.append({"table": name, "column_count": len(columns), "columns": columns})
    return {"table_count": len(tables), "column_count": total, "table_names": [t["table"] for t in tables], "tables": tables}


def _directed_build_turn_summary(capture, exc, elapsed_ms):
    summary = _original_build_turn_summary(capture, exc, elapsed_ms)
    inner = _extract_inner_state(capture)
    node_names = [
        str(event.get("node"))
        for event in (summary.get("node_events") or [])
        if isinstance(event, dict) and event.get("node")
    ]
    presentation_nodes = sorted({name for name in node_names if name in FORBIDDEN_NON_QUERY_NODES})
    compression_info = inner.get("schema_compression_info") if isinstance(inner, dict) else None
    if not isinstance(compression_info, dict):
        compression_info = None

    summary["actual_graph"] = ACTUAL_GRAPH_NAME
    summary["actual_graph_module"] = ACTUAL_GRAPH_MODULE
    summary["inner_node_trace"] = node_names
    summary["presentation_nodes_executed"] = presentation_nodes
    summary["full_graph_presentation_nodes_called"] = bool(presentation_nodes)
    summary["llm_call_count"] = len(summary.get("llm_calls") or [])
    summary["schema_compression_info"] = compression_info
    summary["schema_before_snapshot"] = (compression_info or {}).get("before_schema")
    summary["schema_after_snapshot"] = (compression_info or {}).get("after_schema")
    summary["schema_completeness_status"] = inner.get("schema_completeness_status")
    summary["schema_recovery_status"] = inner.get("schema_recovery_status")
    summary["schema_compression_ratio"] = inner.get("schema_compression_ratio")
    summary["schema_missing_required_fields"] = inner.get("schema_missing_required_fields") or []
    summary["compressed_table_infos"] = _compressed_snapshot(inner.get("table_infos") or [])
    summary["schema_evidence_summary"] = (inner.get("schema_evidence") or {}).get("summary") if isinstance(inner.get("schema_evidence"), dict) else None
    summary["metric_infos_full"] = inner.get("metric_infos") or []
    summary["resolved_join_paths_full"] = inner.get("table_relations") or []

    bucket = _CURRENT_TURN_BUCKET.get()
    if bucket is not None:
        bucket.append(summary)
    return summary


v2._build_turn_summary = _directed_build_turn_summary

_original_run_case = v2.run_case


def _turn_compaction(summary: dict) -> dict:
    compression_info = summary.get("schema_compression_info") or {}
    return {
        "turn": None,
        "query": summary.get("query"),
        "rewritten_question": summary.get("rewritten_question"),
        "actual_graph": summary.get("actual_graph"),
        "inner_node_trace": summary.get("inner_node_trace") or [],
        "presentation_nodes_executed": summary.get("presentation_nodes_executed") or [],
        "execution_status": summary.get("execution_status"),
        "final_sql": summary.get("final_sql"),
        "actual_row_count": summary.get("actual_row_count"),
        "llm_call_count": summary.get("llm_call_count"),
        "schema_compression_info": compression_info,
        "schema_before_snapshot": summary.get("schema_before_snapshot"),
        "schema_after_snapshot": summary.get("schema_after_snapshot"),
        "compressed_table_infos": summary.get("compressed_table_infos"),
        "schema_completeness_status": summary.get("schema_completeness_status"),
        "schema_recovery_status": summary.get("schema_recovery_status"),
        "schema_compression_ratio": summary.get("schema_compression_ratio"),
        "schema_missing_required_fields": summary.get("schema_missing_required_fields") or [],
        "schema_evidence_summary": summary.get("schema_evidence_summary"),
    }


async def _directed_run_case(case, run_id, limiter, stats, turn_timeout, max_infra_retries, model_info):
    bucket: list[dict[str, Any]] = []
    token = _CURRENT_TURN_BUCKET.set(bucket)
    try:
        record = await _original_run_case(
            case, run_id, limiter, stats, turn_timeout, max_infra_retries, model_info
        )
    finally:
        _CURRENT_TURN_BUCKET.reset(token)

    turn_summaries = list(bucket)
    top = turn_summaries[-1] if turn_summaries else {}
    info = top.get("schema_compression_info") or {}
    all_nodes: list[str] = []
    for summary in turn_summaries:
        for node in summary.get("inner_node_trace") or []:
            if node not in all_nodes:
                all_nodes.append(node)
    presentation_nodes = sorted({
        node for summary in turn_summaries for node in (summary.get("presentation_nodes_executed") or [])
    })

    record["actual_graph"] = ACTUAL_GRAPH_NAME
    record["actual_graph_module"] = ACTUAL_GRAPH_MODULE
    record["executed_node_trace"] = all_nodes
    record["presentation_nodes_executed"] = presentation_nodes
    record["forbidden_presentation_nodes_called"] = bool(presentation_nodes)
    record["schema_compression_info"] = info
    record["schema_before_snapshot"] = info.get("before_schema") or top.get("schema_before_snapshot")
    record["schema_after_snapshot"] = info.get("after_schema") or top.get("schema_after_snapshot")
    record["schema_compression_ratio"] = info.get("compression_ratio")
    record["schema_compression_mode"] = info.get("mode")
    record["required_field_retention_rate"] = info.get("required_field_retention_rate")
    record["required_fields"] = info.get("required_fields") or []
    record["required_join_paths"] = info.get("required_join_paths") or []
    record["join_path_completion"] = info.get("join_path_completion")
    record["missing_required_fields"] = info.get("missing_required_fields") or []
    record["compressed_table_infos"] = top.get("compressed_table_infos")
    record["schema_completeness_status"] = top.get("schema_completeness_status")
    record["schema_recovery_status"] = top.get("schema_recovery_status")
    record["schema_evidence_summary"] = top.get("schema_evidence_summary")
    record["metric_infos_full"] = top.get("metric_infos_full") or []
    record["resolved_join_paths_full"] = top.get("resolved_join_paths_full") or []
    record["turn_llm_call_counts"] = [summary.get("llm_call_count") for summary in turn_summaries]
    record["turn_schema_compression"] = []
    for idx, summary in enumerate(turn_summaries, start=1):
        compact = _turn_compaction(summary)
        compact["turn"] = idx
        record["turn_schema_compression"].append(compact)
    return record


v2.run_case = _directed_run_case


def _minimal_generate_report(records, cases, run_meta, run_dir):
    executed = sum(1 for r in records if r.get("execution_status") == "EXECUTED")
    return (
        "# V3 Schema Linking Lean Graph 定向评测（自动采集摘要）\n\n"
        f"- Run ID：`{run_meta.get('run_id')}`\n"
        f"- 实际执行 Graph：`{ACTUAL_GRAPH_NAME}`（`{ACTUAL_GRAPH_MODULE}`）\n"
        f"- 已完成用例：{len(records)}/{len(cases)}；EXECUTED：{executed}/{len(records)}\n"
        "- 完整逐用例复核与独立对账见 `directed_evaluation_report.md`。\n"
    )


v2.generate_report = _minimal_generate_report


def _finalize_graph_meta(run_id: str) -> None:
    run_dir = DIRECTED_RUNS_DIR / run_id
    meta_path = run_dir / "run_meta.json"
    if not meta_path.exists():
        return
    run_meta = json.loads(meta_path.read_text(encoding="utf-8"))
    run_meta["actual_graph"] = ACTUAL_GRAPH_NAME
    run_meta["actual_graph_module"] = ACTUAL_GRAPH_MODULE
    run_meta["graph_selection"] = (
        "Runner 运行期将 app.agent.orchestrator.nodes.run_data_agent.data_agent_graph "
        "替换为 InnerGraphProxy(app.agent.data_agent.query_graph.data_query_graph)"
    )
    run_meta["forbidden_presentation_nodes"] = sorted(FORBIDDEN_NON_QUERY_NODES)
    run_meta["directed_case_ids"] = list(DIRECTED_CASE_IDS)
    run_meta["orchestrator_rewrite_preserved"] = True
    run_meta["session_context_preserved"] = True
    meta_path.write_text(json.dumps(v2.jsonable(run_meta), ensure_ascii=False, indent=2), encoding="utf-8")
    (run_dir / "execution_graph_meta.json").write_text(
        json.dumps({
            "actual_graph": ACTUAL_GRAPH_NAME,
            "actual_graph_module": ACTUAL_GRAPH_MODULE,
            "graph_selection": run_meta["graph_selection"],
            "forbidden_presentation_nodes": sorted(FORBIDDEN_NON_QUERY_NODES),
            "directed_case_ids": list(DIRECTED_CASE_IDS),
            "orchestrator_rewrite_preserved": True,
            "session_context_preserved": True,
        }, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="V3 Schema Linking Lean Graph 定向评测 Runner")
    parser.add_argument("--run-id", default=None, help="独立 Run ID；缺省使用时间戳")
    parser.add_argument("--concurrency", type=int, default=3, help="并发数，默认 3")
    parser.add_argument("--cases", default=None, help="仅允许 10 个定向用例的子集，如 v3_005,v3_012,v3_019")
    parser.add_argument("--resume", action="store_true", help="同一 Run ID 续跑（跳过已完成用例）")
    parser.add_argument("--turn-timeout", type=float, default=300.0, help="单轮工作流超时秒数")
    parser.add_argument("--max-infra-retries", type=int, default=2, help="基础设施异常单轮最大额外重试次数")
    parser.add_argument("--skip-connectivity-check", action="store_true", help="跳过 LLM/Embedding 连通性探测")
    parser.add_argument("--check-env-only", action="store_true", help="仅执行环境检查")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.concurrency < 1:
        print("--concurrency 必须 >= 1", file=sys.stderr)
        return 2
    if args.cases:
        requested = [x.strip() for x in args.cases.split(",") if x.strip()]
        outside = [x for x in requested if x not in set(DIRECTED_CASE_IDS)]
        if outside:
            print(f"定向评测仅允许 10 个指定用例，发现越界用例：{outside}", file=sys.stderr)
            return 2
    code = asyncio.run(v2.async_main(args))
    if code == 0 and not args.check_env_only:
        run_id = args.run_id
        if not run_id:
            # v2.async_main 生成的默认 run_id 无法从这里直接获知；强制使用显式 run_id 更安全。
            return 0
        _finalize_graph_meta(run_id)
    return code


if __name__ == "__main__":
    sys.exit(main())
