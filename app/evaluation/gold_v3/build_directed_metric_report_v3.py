"""根据指标语义层 V2.0 定向 Run 产物生成客观采集数据与独立对账。

本脚本不预置通过/失败结论：先产出可审计的原始字段、语义校验状态、参考对账与
统计，逐用例缺陷状态在人工核验后由报告生成脚本写入。
"""
from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.evaluation.gold_v3.build_directed_report_v3 import CASE_ORDER  # noqa: E402

EXPECTED_IMPLEMENTATION = {
    "v3_005": None,
    "v3_007": None,
    "v3_011": {"sales_amount": "order_level"},
    "v3_012": {"sales_amount": "product_level"},
    "v3_019": {"sales_amount": "order_level"},
    "v3_020": {"sales_amount": "order_level"},
    "v3_026": {"sales_amount": "product_level"},
    "v3_028": {"sales_amount": "product_level"},
    "v3_029": {"sales_amount": "product_level"},
    "v3_030": {"sales_amount": "product_level"},
}


def load_records(run_dir: Path) -> list[dict[str, Any]]:
    path = run_dir / "baseline_actual_results.jsonl"
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    by_id = {r["case_id"]: r for r in rows}
    return [by_id[cid] for cid in CASE_ORDER if cid in by_id]


def percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    k = (len(ordered) - 1) * pct / 100.0
    f = int(k)
    c = min(f + 1, len(ordered) - 1)
    if f == c:
        return round(ordered[f], 2)
    return round(ordered[f] + (ordered[c] - ordered[f]) * (k - f), 2)


def _index_rows(rows: list[dict], key_fn) -> dict[tuple, dict]:
    return {key_fn(row): row for row in (rows or []) if isinstance(row, dict)}


def compare_rows(actual_rows, reference_rows, actual_key_fn, reference_key_fn,
                 measures: list[tuple[str, Any, Any]], tolerance: float = 0.02) -> dict:
    actual_map = _index_rows(actual_rows, actual_key_fn)
    reference_map = _index_rows(reference_rows, reference_key_fn)
    diffs: list[dict] = []
    max_abs_diff = 0.0
    for key in sorted(set(actual_map) & set(reference_map)):
        for name, actual_getter, reference_getter in measures:
            av = actual_getter(actual_map[key])
            rv = reference_getter(reference_map[key])
            av = 0.0 if av is None else float(av)
            rv = 0.0 if rv is None else float(rv)
            diff = abs(av - rv)
            max_abs_diff = max(max_abs_diff, diff)
            if diff > tolerance:
                diffs.append({
                    "key": [str(part) for part in (key if isinstance(key, tuple) else (key,))],
                    "measure": name, "actual": round(av, 6), "reference": round(rv, 6),
                    "abs_diff": round(diff, 6),
                })
    keys_equal = set(actual_map) == set(reference_map)
    return {
        "row_count_actual": len(actual_rows or []),
        "row_count_reference": len(reference_rows or []),
        "keys_equal": keys_equal,
        "missing_keys": [[str(p) for p in (k if isinstance(k, tuple) else (k,))]
                         for k in sorted(set(reference_map) - set(actual_map))[:10]],
        "extra_keys": [[str(p) for p in (k if isinstance(k, tuple) else (k,))]
                       for k in sorted(set(actual_map) - set(reference_map))[:10]],
        "measure_diff_count": len(diffs),
        "max_abs_diff": round(max_abs_diff, 6),
        "diff_examples": diffs[:5],
        "match": bool(keys_equal and not diffs),
    }


def compute_reference_checks(records: dict[str, dict], refs: dict[str, Any]) -> dict[str, Any]:
    """对独立参考查询执行结果进行对账。

    仅做显式且可审计的列别名/展示单位归一化（不修改金额与口径）：
    - 中文别名与参考英文/中文别名映射；
    - 比例 0.48 与百分比 48.0 的单位统一；
    - v3_029 同时对比完整自然年参考与系统日期 YTD 参考。
    """
    checks: dict[str, Any] = {}

    def actual_rows(cid):
        return records[cid].get("actual_result") or []

    for cid, field in (("v3_005", "total_discount_amount"), ("v3_007", "total_item_quantity")):
        actual_value = float((actual_rows(cid) or [{}])[0].get(field) or 0.0)
        ref_value = float((refs[cid]["rows"] or [{}])[0].get(field) or 0.0)
        checks[cid] = {
            "type": "scalar", "actual_value": actual_value, "reference_value": ref_value,
            "abs_diff": round(abs(actual_value - ref_value), 4),
            "match": abs(actual_value - ref_value) <= 0.011,
        }

    checks["v3_011"] = {
        "type": "multi",
        **compare_rows(actual_rows("v3_011"), refs["v3_011"]["rows"],
                       lambda r: r.get("promo_type"), lambda r: r.get("promo_type"),
                       [("sales_amount", lambda r: r.get("sales_amount"), lambda r: r.get("sales_amount"))]),
    }
    checks["v3_012"] = {
        "type": "multi",
        **compare_rows(actual_rows("v3_012"), refs["v3_012"]["rows"],
                       lambda r: r.get("一级类目"), lambda r: r.get("category_level1"),
                       [("sales_amount", lambda r: r.get("销售额"), lambda r: r.get("sales_amount"))]),
        "normalization": "实际列 一级类目/销售额 ↔ 参考列 category_level1/sales_amount；仅列别名映射。",
        "reference_rule": "类目销售额使用 SUM(fact_order_detail.total_sales_amount)",
    }
    checks["v3_019"] = {
        "type": "multi",
        **compare_rows(actual_rows("v3_019"), refs["v3_019"]["rows"],
                       lambda r: (r.get("大区"), r.get("会员等级")),
                       lambda r: (r.get("大区"), r.get("会员等级")),
                       [("销售额", lambda r: r.get("销售额"), lambda r: r.get("销售额"))]),
    }
    checks["v3_020"] = {
        "type": "multi",
        **compare_rows(actual_rows("v3_020"), refs["v3_020"]["rows"],
                       lambda r: (r.get("渠道类型"), r.get("促销类型")),
                       lambda r: (r.get("渠道类型"), r.get("促销类型")),
                       [("销售额", lambda r: r.get("销售额"), lambda r: r.get("销售额")),
                        ("订单数量", lambda r: r.get("订单数量"), lambda r: r.get("订单数量"))]),
    }
    checks["v3_026"] = {
        "type": "multi",
        **compare_rows(actual_rows("v3_026"), refs["v3_026"]["rows"],
                       lambda r: r.get("一级类目"), lambda r: r.get("一级商品类目"),
                       [("销售额", lambda r: r.get("销售额"), lambda r: r.get("销售额"))]),
        "normalization": "实际列 一级类目 ↔ 参考列 一级商品类目；仅列别名映射。",
    }
    checks["v3_028"] = {
        "type": "multi",
        **compare_rows(
            actual_rows("v3_028"), refs["v3_028"]["rows"],
            lambda r: (r.get("大区"), r.get("自然月"), r.get("一级类目")),
            lambda r: (r.get("大区"), r.get("自然月"), r.get("一级类目")),
            [
                ("销售额", lambda r: r.get("销售额"), lambda r: r.get("销售额")),
                ("销售额占比百分比", lambda r: (float(r["销售额占比"]) * 100 if r.get("销售额占比") is not None else None)
                 if "销售额占比" in r else r.get("销售额占比百分比"),
                 lambda r: r.get("销售额占比百分比")),
                ("排名", lambda r: r.get("排名"), lambda r: r.get("排名")),
            ],
        ),
        "normalization": "实际 销售额占比 返回小数比例（如 0.48），参考为百分比（48.0），按 ×100 统一后对账；实际列名与参考列名不同。",
        "note": "TOP3 并列排名：数据检查显示 2026 年大区×月 Top3 边界无并列（0 组），ROW_NUMBER 与 DENSE_RANK 当前结果一致；但并列排名规则仍未发布业务确认；比例单位（小数比例 vs 百分比）为展示口径复核项。",
    }
    checks["v3_030"] = {
        "type": "multi",
        **compare_rows(
            actual_rows("v3_030"), refs["v3_030"]["rows"],
            lambda r: (r.get("大区"), r.get("促销类型"), r.get("一级类目")),
            lambda r: (r.get("大区"), r.get("促销类型"), r.get("一级类目")),
            [("销售额", lambda r: r.get("销售额"), lambda r: r.get("销售额"))],
        ),
    }
    full_rows = (refs.get("v3_029__full_year") or {}).get("rows") or []
    ytd_rows = (refs.get("v3_029") or {}).get("rows") or []
    full_cmp = compare_rows(
        actual_rows("v3_029"), full_rows,
        lambda r: (r.get("大区"), r.get("商品类目")),
        lambda r: (r.get("大区"), r.get("商品类目")),
        [
            ("增长额", lambda r: r.get("同比增长额"), lambda r: r.get("增长额")),
            ("增长率", lambda r: float(r["同比增长率"]) * 100 if r.get("同比增长率") is not None else None,
             lambda r: r.get("增长率(%)")),
        ],
    )
    ytd_cmp = compare_rows(
        actual_rows("v3_029"), ytd_rows,
        lambda r: (r.get("大区"), r.get("商品类目")),
        lambda r: (r.get("大区"), r.get("商品类目")),
        [
            ("增长额", lambda r: r.get("同比增长额"), lambda r: r.get("增长额")),
            ("增长率", lambda r: float(r["同比增长率"]) * 100 if r.get("同比增长率") is not None else None,
             lambda r: r.get("增长率(%)")),
        ],
    )
    checks["v3_029"] = {
        "type": "growth",
        "full_year_reference": full_cmp,
        "ytd_reference": ytd_cmp,
        "match_full_year": full_cmp["match"],
        "match_ytd": ytd_cmp["match"],
        "normalization": "实际列 同比增长额/同比增长率(小数) ↔ 参考列 增长额/增长率(%)(百分比)，按 ×100 统一；实际额外输出两期销售额；仅口径/单位归一化。",
        "note": "实际 SQL 使用完整自然年 2026 与 2025 全年窗口，与 full_year 参考一致；与系统日期 2026-12-24 的 YTD 参考在增长额/增长率上不同。两轮均继承商品明细口径与 Top3 集合；业务期间口径（全年 vs YTD）与并列排名规则待业务确认。",
    }
    return checks


def selection_snapshot(record: dict) -> dict:
    contracts = []
    for item in record.get("resolved_metrics") or []:
        if not isinstance(item, dict):
            continue
        contracts.append({
            "metric_key": item.get("metric_key"),
            "implementation_key": item.get("implementation_key"),
            "grain": item.get("grain"),
            "fact_table": item.get("fact_table"),
            "measure_column": item.get("measure_column"),
            "aggregation": item.get("aggregation"),
            "requested_dimensions": item.get("requested_dimensions") or item.get("dimensions") or [],
            "time_column": item.get("time_column"),
            "filters": item.get("filters") or [],
            "selection_rule": item.get("selection_rule"),
            "selection_reason": item.get("selection_reason"),
            "status": item.get("status"),
            "candidates": item.get("candidates") or [],
            "metadata_warnings": item.get("metadata_warnings") or [],
        })
    selected = {
        c["metric_key"]: c["implementation_key"]
        for c in contracts
        if c.get("metric_key") and c.get("status") == "resolved"
    }
    expected = EXPECTED_IMPLEMENTATION.get(record["case_id"])
    if expected is None:
        selection_correct = not selected
        selection_note = "未触发销售额指标解析，按预期不选定销售额口径" if selection_correct else "非销售额问题意外选定指标口径"
    else:
        selection_correct = all(selected.get(k) == v for k, v in expected.items())
        selection_note = (
            f"期望 {expected}，实际 {selected}"
            if not selection_correct else f"符合期望 {expected}"
        )
    return {
        "metric_resolution_status": record.get("metric_resolution_status"),
        "metric_resolution_error": record.get("metric_resolution_error"),
        "metric_resolution_warnings": record.get("metric_resolution_warnings") or [],
        "resolved_metrics": contracts,
        "selected_implementations": selected,
        "expected_implementations": expected,
        "selection_correct": selection_correct,
        "selection_note": selection_note,
    }


def main() -> int:
    if len(sys.argv) < 2:
        print("用法: python app/evaluation/gold_v3/build_directed_metric_report_v3.py <run_dir>", file=sys.stderr)
        return 2
    run_dir = Path(sys.argv[1]).resolve()
    records = load_records(run_dir)
    record_map = {r["case_id"]: r for r in records}
    reference_queries = json.loads((run_dir / "reference_queries.json").read_text(encoding="utf-8"))
    reference_results = json.loads((run_dir / "reference_results.json").read_text(encoding="utf-8"))
    run_meta = json.loads((run_dir / "run_meta.json").read_text(encoding="utf-8"))

    reference_checks = compute_reference_checks(record_map, reference_results)
    for cid in CASE_ORDER:
        reference_checks[cid]["case_id"] = cid
        reference_checks[cid]["reference_sql"] = reference_queries[cid]["sql"]
        reference_checks[cid]["reference_description"] = reference_queries[cid]["description"]
        if "alternative_full_year_sql" in reference_queries[cid]:
            reference_checks[cid]["alternative_full_year_sql"] = reference_queries[cid]["alternative_full_year_sql"]
    (run_dir / "reference_checks.json").write_text(
        json.dumps({"run_id": run_dir.name, "checks": reference_checks}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    schema_snapshots = {}
    semantic = {}
    per_case = []
    for cid in CASE_ORDER:
        record = record_map[cid]
        turns = []
        for turn in record.get("turn_metric_semantics") or []:
            info = turn.get("schema_compression_info") or {}
            turns.append({
                "turn": turn.get("turn"),
                "query": turn.get("query"),
                "rewritten_question": turn.get("rewritten_question"),
                "actual_graph": turn.get("actual_graph"),
                "node_trace": turn.get("inner_node_trace"),
                "presentation_nodes_executed": turn.get("presentation_nodes_executed"),
                "execution_status": turn.get("execution_status"),
                "initial_sql": turn.get("initial_sql"),
                "final_sql": turn.get("final_sql"),
                "actual_row_count": turn.get("actual_row_count"),
                "resolved_metrics": turn.get("resolved_metrics"),
                "metric_resolution_status": turn.get("metric_resolution_status"),
                "metric_resolution_error": turn.get("metric_resolution_error"),
                "metric_resolution_warnings": turn.get("metric_resolution_warnings"),
                "sql_semantic_status": turn.get("sql_semantic_status"),
                "sql_semantic_errors": turn.get("sql_semantic_errors"),
                "sql_semantic_validation": turn.get("sql_semantic_validation"),
                "semantic_validation_events": turn.get("semantic_validation_events"),
                "sql_correction_history": turn.get("sql_correction_history"),
                "schema_compression_mode": info.get("mode"),
                "schema_size": info.get("schema_size"),
                "compression_ratio": info.get("compression_ratio"),
                "before_schema": info.get("before_schema"),
                "after_schema": info.get("after_schema"),
                "required_fields": info.get("required_fields") or [],
                "required_join_paths": info.get("required_join_paths") or [],
                "join_path_completion": info.get("join_path_completion"),
                "recovery": info.get("recovery"),
                "missing_required_fields": info.get("missing_required_fields") or [],
                "metadata_warnings": info.get("metadata_warnings") or [],
                "field_evidence": info.get("field_evidence") or [],
                "retention_decisions": info.get("retention_decisions") or {},
            })
        schema_snapshots[cid] = {
            "case_id": cid,
            "question": record.get("question"),
            "actual_graph": record.get("actual_graph"),
            "presentation_nodes_executed": record.get("presentation_nodes_executed") or [],
            "turns": turns,
        }
        selection = selection_snapshot(record)
        semantic[cid] = {
            "selection": selection,
            "sql_semantic_status": record.get("sql_semantic_status"),
            "sql_semantic_errors": record.get("sql_semantic_errors") or [],
            "sql_semantic_validation": record.get("sql_semantic_validation"),
            "semantic_validation_events": record.get("semantic_validation_events") or [],
        }
        info = record.get("schema_compression_info") or {}
        size = info.get("schema_size") or {}
        history = record.get("sql_correction_history") or []
        # 汇总每轮语义校验失败/纠错次数（含首轮）
        turn_semantic_statuses = [
            (t.get("sql_semantic_status"), len(t.get("sql_correction_history") or []))
            for t in (record.get("turn_metric_semantics") or [])
        ]
        per_case.append({
            "case_id": cid,
            "execution_status": record.get("execution_status"),
            "metric_resolution_status": record.get("metric_resolution_status"),
            "metric_resolution_error": record.get("metric_resolution_error"),
            "selection_correct": selection["selection_correct"],
            "selected_implementations": selection["selected_implementations"],
            "expected_implementations": selection["expected_implementations"],
            "sql_semantic_status": record.get("sql_semantic_status"),
            "sql_semantic_errors": record.get("sql_semantic_errors") or [],
            "turn_semantic_statuses": turn_semantic_statuses,
            "row_count": record.get("actual_row_count"),
            "llm_call_count": record.get("llm_call_count"),
            "input_tokens": record.get("input_tokens"),
            "output_tokens": record.get("output_tokens"),
            "cached_tokens": record.get("cached_tokens"),
            "total_tokens": record.get("total_tokens"),
            "sql_correction_count": record.get("sql_correction_count"),
            "sql_correction_history": history,
            "latency_ms": record.get("total_latency_ms"),
            "queue_latency_ms": record.get("queue_latency_ms"),
            "schema_before_columns": size.get("before_column_count"),
            "schema_after_columns": size.get("after_column_count"),
            "compression_ratio": info.get("compression_ratio"),
            "compression_mode": info.get("mode"),
            "required_field_retention_rate": info.get("required_field_retention_rate"),
            "required_field_count": info.get("required_field_count"),
            "required_fields_retained_count": info.get("required_fields_retained_count"),
            "join_path_complete": (info.get("join_path_completion") or {}).get("complete"),
            "schema_completeness_status": record.get("schema_completeness_status"),
            "schema_recovery_status": record.get("schema_recovery_status"),
            "actual_graph": record.get("actual_graph"),
            "executed_node_trace": record.get("executed_node_trace") or [],
            "presentation_nodes_executed": record.get("presentation_nodes_executed") or [],
            "forbidden_presentation_nodes_called": record.get("forbidden_presentation_nodes_called"),
            "reference_check": reference_checks[cid],
            "recalled_metric_details": record.get("recalled_metric_details") or [],
            "final_sql": record.get("final_sql"),
            "initial_sql": record.get("initial_sql"),
            "first_turn_actual_sql": record.get("first_turn_actual_sql"),
            "followup_actual_sql": record.get("followup_actual_sql"),
        })

    latencies = [float(r.get("total_latency_ms") or 0) for r in records]
    summary = {
        "run_id": run_dir.name,
        "case_count": len(records),
        "executed_count": sum(1 for r in records if r.get("execution_status") == "EXECUTED"),
        "selection_correct_count": sum(1 for x in per_case if x["selection_correct"]),
        "semantic_passed_count": sum(1 for x in per_case if x["sql_semantic_status"] == "passed"),
        "semantic_failed_count": sum(1 for x in per_case if x["sql_semantic_status"] == "failed"),
        "semantic_not_verified_count": sum(1 for x in per_case if x["sql_semantic_status"] == "not_verified"),
        "semantic_not_applicable_count": sum(1 for x in per_case if x["sql_semantic_status"] == "not_applicable"),
        "total_llm_calls": sum(int(r.get("llm_call_count") or 0) for r in records),
        "total_input_tokens": sum(int(r.get("input_tokens") or 0) for r in records),
        "total_output_tokens": sum(int(r.get("output_tokens") or 0) for r in records),
        "total_cached_tokens": sum(int(r.get("cached_tokens") or 0) for r in records),
        "total_tokens": sum(int(r.get("total_tokens") or 0) for r in records),
        "total_sql_corrections": sum(int(r.get("sql_correction_count") or 0) for r in records),
        "avg_latency_ms": round(statistics.mean(latencies), 2) if latencies else None,
        "p95_latency_ms": percentile(latencies, 95),
        "min_latency_ms": min(latencies) if latencies else None,
        "max_latency_ms": max(latencies) if latencies else None,
        "all_required_retention_rate_100": all(
            float((r.get("schema_compression_info") or {}).get("required_field_retention_rate") or 0) == 1.0
            for r in records
        ),
        "all_join_paths_complete": all(
            bool(((r.get("schema_compression_info") or {}).get("join_path_completion") or {}).get("complete"))
            for r in records
        ),
        "forbidden_presentation_nodes_called_any": any(
            bool(r.get("presentation_nodes_executed")) for r in records
        ),
        "actual_graphs": sorted({r.get("actual_graph") for r in records if r.get("actual_graph")}),
        "per_case": per_case,
    }
    (run_dir / "metric_semantic_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    (run_dir / "metric_semantic_selection_and_validation.json").write_text(
        json.dumps(semantic, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    (run_dir / "schema_snapshots.json").write_text(
        json.dumps(schema_snapshots, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (run_dir / "directed_actual_results.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False, default=str) for r in records) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({k: v for k, v in summary.items() if k != "per_case"}, ensure_ascii=False, indent=2))
    print(f"Generated objective artifacts in {run_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
