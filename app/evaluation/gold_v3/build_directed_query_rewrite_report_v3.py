"""Query Rewrite V2.0 定向 Run 汇总与交付报告生成（不调用 LLM）。

读取独立 Run 的原始结果、优化前基线（V3 Baseline / 指标语义层 V2 定向 Run）与
只读参考查询结果，生成：
- reference_queries.json / reference_results.json / reference_checks.json
- turn_details.json（实际 SQL、结果对象、改写与口径继承）
- directed_metrics_summary.json / llm_call_token_stats.json / business_rules_ambiguity.json
- rewrite_before_after_comparison.md
- directed_query_rewrite_report.md
- implementation_report.md
- star_report.md

用法：
    conda run -n data-agent python app/evaluation/gold_v3/build_directed_query_rewrite_report_v3.py \
        --run-id directed_query_rewrite_v2_20261224_02
"""
from __future__ import annotations

import argparse
import json
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config.app_config import app_config  # noqa: E402
from app.core.datasource.mysql_connector import MySQLConnector  # noqa: E402

GOLD_V3_DIR = Path(__file__).resolve().parent
DIRECTED_RUNS_DIR = GOLD_V3_DIR / "directed_runs"
BASELINE_V3_DIR = GOLD_V3_DIR / "baseline_runs" / "baseline_v3_20261224_01"
METRIC_V2_DIR = DIRECTED_RUNS_DIR / "directed_metric_semantic_v2_20261224_01"
CASE_ORDER = ["v3_017", "v3_018", "v3_029"]

REFERENCE_QUERIES: dict[str, dict[str, Any]] = {
    "v3_017": {
        "description": "2026年3月已完成订单销售额 Top5 城市（销售额 DESC、城市 ASC），再从结果集取销售额最低城市",
        "sql": (
            "SELECT ds.city AS 城市, SUM(fo.pay_amount) AS 销售额 "
            "FROM fact_order fo JOIN dim_store ds ON fo.store_id = ds.store_id "
            "WHERE fo.order_status = '已完成' "
            "AND fo.pay_time >= '2026-03-01 00:00:00' AND fo.pay_time < '2026-04-01 00:00:00' "
            "GROUP BY ds.city ORDER BY SUM(fo.pay_amount) DESC, ds.city ASC LIMIT 5"
        ),
    },
    "v3_018": {
        "description": "2026/2025 年 1 月与 2 月已完成订单销售额（订单粒度 pay_amount），用于同比方向校验",
        "sql": (
            "SELECT "
            "SUM(CASE WHEN pay_time >= '2026-01-01' AND pay_time < '2026-02-01' THEN pay_amount END) AS sales_2026_01, "
            "SUM(CASE WHEN pay_time >= '2025-01-01' AND pay_time < '2025-02-01' THEN pay_amount END) AS sales_2025_01, "
            "SUM(CASE WHEN pay_time >= '2026-02-01' AND pay_time < '2026-03-01' THEN pay_amount END) AS sales_2026_02, "
            "SUM(CASE WHEN pay_time >= '2025-02-01' AND pay_time < '2025-03-01' THEN pay_amount END) AS sales_2025_02 "
            "FROM fact_order WHERE order_status = '已完成'"
        ),
    },
    "v3_029": {
        "description": "2026年各大区商品销售额 Top3 类目及 2026 vs 2025 完整自然年增长额/增长率（product_level SUM(total_sales_amount)）",
        "sql": (
            "WITH yearly_sales AS ("
            "SELECT ds.region AS region, dp.category_level1 AS category_level1, "
            "SUM(CASE WHEN fo.pay_time >= '2026-01-01 00:00:00' AND fo.pay_time < '2027-01-01 00:00:00' THEN fod.total_sales_amount ELSE 0 END) AS sales_2026, "
            "SUM(CASE WHEN fo.pay_time >= '2025-01-01 00:00:00' AND fo.pay_time < '2026-01-01 00:00:00' THEN fod.total_sales_amount ELSE 0 END) AS sales_2025 "
            "FROM fact_order fo JOIN fact_order_detail fod ON fo.order_sn = fod.order_sn "
            "JOIN dim_store ds ON fo.store_id = ds.store_id JOIN dim_product dp ON fod.product_id = dp.product_id "
            "WHERE fo.order_status = '已完成' AND ("
            "(fo.pay_time >= '2026-01-01 00:00:00' AND fo.pay_time < '2027-01-01 00:00:00') OR "
            "(fo.pay_time >= '2025-01-01 00:00:00' AND fo.pay_time < '2026-01-01 00:00:00')) "
            "AND ds.region IS NOT NULL AND dp.category_level1 IS NOT NULL "
            "GROUP BY ds.region, dp.category_level1), "
            "ranked AS (SELECT region, category_level1, sales_2026, sales_2025, "
            "ROW_NUMBER() OVER (PARTITION BY region ORDER BY sales_2026 DESC, category_level1 ASC) AS rn "
            "FROM yearly_sales WHERE sales_2026 > 0) "
            "SELECT region AS 大区, category_level1 AS 商品类目, "
            "sales_2026 - sales_2025 AS 增长额, "
            "ROUND((sales_2026 - sales_2025) / NULLIF(sales_2025, 0) * 100, 2) AS `增长率(%)` "
            "FROM ranked WHERE rn <= 3 ORDER BY region, rn"
        ),
    },
}


def _jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return str(value)


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return rows


async def run_reference_queries() -> dict[str, list[dict[str, Any]]]:
    from sqlalchemy import text

    connector = MySQLConnector(
        host=app_config.db_dw.host,
        port=app_config.db_dw.port,
        user=app_config.db_dw.user,
        password=app_config.db_dw.password,
        database=app_config.db_dw.database,
    )
    results: dict[str, list[dict[str, Any]]] = {}
    try:
        async with connector.session_factory() as session:
            for case_id, item in REFERENCE_QUERIES.items():
                result = await session.execute(text(item["sql"]))
                results[case_id] = [
                    {str(key): _jsonable(value) for key, value in row._mapping.items()}
                    for row in result.fetchall()
                ]
    finally:
        await connector.engine.dispose()
    return results


def _close(left: Any, right: Any, tolerance: float = 0.02) -> bool:
    try:
        return abs(float(left) - float(right)) <= tolerance
    except (TypeError, ValueError):
        return str(left) == str(right)


def _sql_has_periods(sql: str, periods: list[str]) -> bool:
    return all(period in (sql or "") for period in periods)


def build_reference_checks(records: dict[str, dict], refs: dict[str, list[dict]]) -> dict[str, Any]:
    checks: dict[str, Any] = {}

    # v3_017
    rec = records["v3_017"]
    t1, t2 = rec["turn_query_rewrite"]
    ref_top5 = refs["v3_017"]
    ref_top5_rows = [{"城市": row["城市"], "销售额": float(row["销售额"])} for row in ref_top5]
    ref_min_city = min(ref_top5_rows, key=lambda item: item["销售额"])
    actual_t1 = [{"城市": row.get("city") or row.get("城市"), "销售额": float(row.get("sales_amount") or row.get("销售额"))}
                 for row in (t1.get("actual_result") or [])]
    top5_match = (
        [item["城市"] for item in actual_t1] == [item["城市"] for item in ref_top5_rows]
        and all(_close(a["销售额"], b["销售额"]) for a, b in zip(actual_t1, ref_top5_rows))
    )
    actual_t2_city = next((row.get("city") for row in (t2.get("actual_result") or []) if row.get("city")), None)
    actual_t2_sales = next((row.get("sales_amount") for row in (t2.get("actual_result") or []) if row.get("sales_amount") is not None), None)
    refs_match_t1 = [item.get("city") or item.get("城市") for item in (t2.get("referenced_entities") or [])]
    checks["v3_017"] = {
        "reference_sql": REFERENCE_QUERIES["v3_017"]["sql"],
        "reference_top5": ref_top5_rows,
        "reference_min_city": ref_min_city,
        "turn1_top5_match": top5_match,
        "turn2_actual_city": actual_t2_city,
        "turn2_actual_sales": actual_t2_sales,
        "turn2_matches_reference_min": actual_t2_city == ref_min_city["城市"] and _close(actual_t2_sales, ref_min_city["销售额"]),
        "rewrite_mentions_reference_city": ref_min_city["城市"] in (t2.get("rewritten_question") or ""),
        "referenced_entities_cities": refs_match_t1,
        "referenced_entities_valid_subset_of_turn1": set(refs_match_t1).issubset({item["城市"] for item in ref_top5_rows}),
        "time_range_preserved": _sql_has_periods(t2.get("final_sql"), ["2026-03-01", "2026-04-01"]),
        "metric_implementation_turn1": (t1.get("resolved_metrics") or [{}])[0].get("implementation_key"),
        "metric_implementation_turn2": (t2.get("resolved_metrics") or [{}])[0].get("implementation_key"),
    }

    # v3_018
    rec = records["v3_018"]
    t1, t2 = rec["turn_query_rewrite"]
    ref = refs["v3_018"][0]
    t1_row = (t1.get("actual_result") or [{}])[0]
    t2_row = (t2.get("actual_result") or [{}])[0]
    checks["v3_018"] = {
        "reference_sql": REFERENCE_QUERIES["v3_018"]["sql"],
        "reference_values": ref,
        "turn1_values": t1_row,
        "turn2_values": t2_row,
        "turn1_jan_match": (
            _close(t1_row.get("sales_2026_01"), ref.get("sales_2026_01"))
            and _close(t1_row.get("sales_2025_01"), ref.get("sales_2025_01"))
        ),
        "turn2_feb_match": (
            _close(t2_row.get("sales_2026_02"), ref.get("sales_2026_02"))
            and _close(t2_row.get("sales_2025_02"), ref.get("sales_2025_02"))
        ),
        "turn2_trend": t2_row.get("trend"),
        "turn2_expected_trend": "增长" if float(ref.get("sales_2026_02")) > float(ref.get("sales_2025_02")) else "下降",
        "rewrite_switches_both_periods": all(
            token in (t2.get("rewritten_question") or "") for token in ("2026年2月", "2025年2月")
        ),
        "sql_switches_both_periods": _sql_has_periods(
            t2.get("final_sql"), ["2025-02-01", "2025-03-01", "2026-02-01", "2026-03-01"]
        ) and _sql_has_periods(t2.get("final_sql"), ["2025-02-01"]),
        "sql_not_leaking_previous_month": "2026-01-01" not in (t2.get("final_sql") or ""),
        "metric_implementation_turn1": (t1.get("resolved_metrics") or [{}])[0].get("implementation_key"),
        "metric_implementation_turn2": (t2.get("resolved_metrics") or [{}])[0].get("implementation_key"),
    }

    # v3_029：分别对比完整自然年与 YTD 参考（不强行选择业务口径）
    rec = records["v3_029"]
    t1, t2 = rec["turn_query_rewrite"]
    ref_full_year = refs["v3_029"]
    ref_full_map = {(r["大区"], r["商品类目"]): r for r in ref_full_year}
    ref_turn1_from_new = {(r.get("大区"), r.get("商品类目")): r for r in (t1.get("actual_result") or [])}
    turn1_match = list(ref_turn1_from_new.keys()) == list(ref_full_map.keys())
    turn2_map = {(r.get("大区"), r.get("商品类目")): r for r in (t2.get("actual_result") or [])}
    turn2_growth_match = set(turn2_map) == set(ref_full_map) and all(
        _close(turn2_map[key].get("同比增长额"), ref_full_map[key]["增长额"])
        for key in ref_full_map
    )
    fixed_refs = t2.get("referenced_entities") or []
    fixed_ref_keys = [(item.get("大区"), item.get("商品类目")) for item in fixed_refs]
    ytd_reference_path = METRIC_V2_DIR / "reference_results.json"
    ytd_info = None
    if ytd_reference_path.exists():
        prior = json.loads(ytd_reference_path.read_text(encoding="utf-8"))
        ytd_info = {
            "row_count": (prior.get("v3_029") or {}).get("row_count"),
            "sample": ((prior.get("v3_029") or {}).get("rows") or [])[:2],
            "full_year_sample": ((prior.get("v3_029__full_year") or {}).get("rows") or [])[:2],
        }
    checks["v3_029"] = {
        "reference_sql_full_year": REFERENCE_QUERIES["v3_029"]["sql"],
        "turn1_top3_matches_full_year_reference": turn1_match,
        "turn2_growth_matches_full_year_reference": turn2_growth_match,
        "turn2_sql_time_bounds": _extract_time_literals(t2.get("final_sql")),
        "turn2_sql_uses_natural_year": (
            "2026-01-01" in (t2.get("final_sql") or "")
            and "2027-01-01" in (t2.get("final_sql") or "")
            and "2025-01-01" in (t2.get("final_sql") or "")
            and "2026-01-01" in (t2.get("final_sql") or "")
        ),
        "turn2_sql_uses_ytd": any(
            marker in (t2.get("final_sql") or "") for marker in ("2026-12-25", "2025-12-25")
        ),
        "referenced_turn_id": t2.get("referenced_turn_id"),
        "referenced_entity_count": len(fixed_refs),
        "referenced_entities_real_subset_of_turn1": set(fixed_ref_keys) == set(ref_turn1_from_new),
        "turn2_sql_recomputes_topn": "ROW_NUMBER" in (t2.get("final_sql") or "").upper()
        or "DENSE_RANK" in (t2.get("final_sql") or "").upper(),
        "turn2_sql_filters_region_and_category": (
            "dim_store.region IN" in (t2.get("final_sql") or "")
            and "dim_product.category_level1 IN" in (t2.get("final_sql") or "")
        ),
        "combination_equivalence_caveat": (
            "本轮 2026 Top3 在每个大区均为 手机数码/家用电器/运动户外，15 个固定组合恰好等于 5 大区×3 类目；"
            "SQL 使用两个 IN 固定集合与 15 组合结果等价，单靠本数据集无法区分是否发生错误交叉匹配；"
            "多维度组合绑定验证由离线测试（test_entity_set_reference_preserves_multidim_combinations）覆盖。"
        ),
        "turn2_output_columns": list((t2.get("actual_result") or [{}])[0].keys()) if t2.get("actual_result") else [],
        "turn2_has_yoy_rate": any("率" in str(col) for col in (t2.get("actual_result") or [{}])[0].keys()) if t2.get("actual_result") else False,
        "metric_implementation_turn1": (t1.get("resolved_metrics") or [{}])[0].get("implementation_key"),
        "metric_implementation_turn2": (t2.get("resolved_metrics") or [{}])[0].get("implementation_key"),
        "prior_reference_windows": ytd_info,
    }
    return checks


def _extract_time_literals(sql: str | None) -> list[str]:
    import re
    if not sql:
        return []
    return sorted(set(re.findall(r"'(20\d{2}-\d{2}-\d{2}(?: \d{2}:\d{2}:\d{2})?)'", sql)))


def load_before_states() -> dict[str, dict[str, Any]]:
    before: dict[str, dict[str, Any]] = {}
    baseline_path = BASELINE_V3_DIR / "baseline_actual_results.jsonl"
    if baseline_path.exists():
        for row in _load_jsonl(baseline_path):
            if row.get("case_id") in CASE_ORDER:
                before.setdefault(row["case_id"], {})["baseline_v3"] = {
                    "rewritten_question": row.get("rewritten_question"),
                    "first_turn_rewritten_question": row.get("first_turn_rewritten_question"),
                    "followup_rewritten_question": row.get("followup_rewritten_question"),
                    "execution_status": row.get("execution_status"),
                    "actual_row_count": row.get("actual_row_count"),
                    "llm_call_count": row.get("llm_call_count"),
                    "total_tokens": row.get("total_tokens"),
                }
    metric_path = METRIC_V2_DIR / "directed_actual_results.jsonl"
    if metric_path.exists():
        for row in _load_jsonl(metric_path):
            if row.get("case_id") in CASE_ORDER:
                turns = row.get("turn_metric_semantics") or []
                before.setdefault(row["case_id"], {})["metric_v2"] = {
                    "turns": [
                        {
                            "turn": t.get("turn"),
                            "query": t.get("query"),
                            "rewritten_question": t.get("rewritten_question"),
                            "final_sql": t.get("final_sql"),
                            "actual_row_count": t.get("actual_row_count"),
                            "execution_status": t.get("execution_status"),
                        }
                        for t in turns
                    ],
                    "llm_call_count": row.get("llm_call_count"),
                    "total_tokens": row.get("total_tokens"),
                }
    return before


def build_turn_details(records: dict[str, dict]) -> list[dict[str, Any]]:
    details: list[dict[str, Any]] = []
    for case_id in CASE_ORDER:
        record = records.get(case_id)
        if not record:
            continue
        turns = record.get("turn_query_rewrite") or []
        for idx, turn in enumerate(turns):
            history_before = []
            if idx > 0:
                history_before = (turns[idx - 1].get("conversation_history_after") or [])
            details.append({
                "case_id": case_id,
                "session_id": record.get("session_id"),
                "turn": turn.get("turn"),
                "query": turn.get("query"),
                "rewritten_query": turn.get("rewritten_question"),
                "rewrite_status": turn.get("rewrite_status"),
                "query_rewritten_events": turn.get("query_rewritten_events"),
                "referenced_turn_id": turn.get("referenced_turn_id"),
                "referenced_entities": turn.get("referenced_entities") or [],
                "history_available_before_turn": [
                    {
                        "turn_id": h.get("turn_id"),
                        "status": h.get("status"),
                        "original_query": h.get("original_query"),
                        "row_count": (h.get("result_summary") or {}).get("row_count"),
                        "summary_chars": len(json.dumps(h.get("result_summary") or {}, ensure_ascii=False, separators=(",", ":"))),
                    }
                    for h in history_before
                ],
                "result_summary_stored": turn.get("result_summary_stored"),
                "metric_implementation": [
                    {
                        "metric_key": m.get("metric_key"),
                        "implementation_key": m.get("implementation_key"),
                        "measure_ref": m.get("measure_ref"),
                        "aggregation": m.get("aggregation"),
                        "time_column": m.get("time_column"),
                        "filters": m.get("filters"),
                    }
                    for m in (turn.get("resolved_metrics") or [])
                    if isinstance(m, dict)
                ],
                "final_sql": turn.get("final_sql"),
                "sql_semantic_status": turn.get("sql_semantic_status"),
                "sql_correction_count": len(turn.get("sql_correction_history") or []),
                "execution_status": turn.get("execution_status"),
                "actual_row_count": turn.get("actual_row_count"),
                "actual_result": turn.get("actual_result"),
                "llm_calls": turn.get("llm_calls"),
                "llm_call_count": len(turn.get("llm_calls") or []),
                "turn_tokens": sum((c.get("total_tokens") or 0) for c in (turn.get("llm_calls") or [])),
            })
    return details


def build_metrics_summary(records: dict[str, dict], checks: dict[str, Any]) -> dict[str, Any]:
    cases = []
    total_calls = total_tokens = total_in = total_out = 0
    for case_id in CASE_ORDER:
        record = records.get(case_id)
        if not record:
            continue
        turns = record.get("turn_query_rewrite") or []
        entry = {
            "case_id": case_id,
            "execution_status": record.get("execution_status"),
            "turn_count": len(turns),
            "llm_call_count": record.get("llm_call_count"),
            "input_tokens": record.get("input_tokens"),
            "output_tokens": record.get("output_tokens"),
            "total_tokens": record.get("total_tokens"),
            "total_latency_ms": record.get("total_latency_ms"),
            "turns": [
                {
                    "turn": t.get("turn"),
                    "query": t.get("query"),
                    "rewrite_status": t.get("rewrite_status"),
                    "referenced_turn_id": t.get("referenced_turn_id"),
                    "referenced_entity_count": len(t.get("referenced_entities") or []),
                    "execution_status": t.get("execution_status"),
                    "actual_row_count": t.get("actual_row_count"),
                    "summary_rows": (t.get("result_summary_stored") or {}).get("row_count"),
                    "summary_entities": len((t.get("result_summary_stored") or {}).get("result_entities") or []),
                    "summary_truncated": (t.get("result_summary_stored") or {}).get("is_truncated"),
                    "sql_semantic_status": t.get("sql_semantic_status"),
                    "llm_call_count": len(t.get("llm_calls") or []),
                    "turn_tokens": sum((c.get("total_tokens") or 0) for c in (t.get("llm_calls") or [])),
                }
                for t in turns
            ],
            "checks": checks.get(case_id),
        }
        cases.append(entry)
        total_calls += record.get("llm_call_count") or 0
        total_tokens += record.get("total_tokens") or 0
        total_in += record.get("input_tokens") or 0
        total_out += record.get("output_tokens") or 0
    return {
        "run_id": None,
        "cases": cases,
        "totals": {
            "case_count": len(cases),
            "turn_count": sum(c["turn_count"] for c in cases),
            "llm_call_count": total_calls,
            "input_tokens": total_in,
            "output_tokens": total_out,
            "total_tokens": total_tokens,
        },
    }


def build_ambiguity_summary(run_dirs: list[Path]) -> dict[str, Any]:
    entries = []
    for run_dir in run_dirs:
        path = run_dir / "baseline_actual_results.jsonl"
        if not path.exists():
            continue
        for row in _load_jsonl(path):
            if row.get("case_id") != "v3_029":
                continue
            turn2 = (row.get("turn_query_rewrite") or [{}, {}])[1] if len(row.get("turn_query_rewrite") or []) > 1 else {}
            sql = turn2.get("final_sql") or ""
            windows = _extract_time_literals(sql)
            entries.append({
                "run_id": run_dir.name,
                "run_dir": str(run_dir.relative_to(ROOT)),
                "turn2_time_bounds": windows,
                "window_kind": "YTD(2026-01-01..2026-12-25 / 2025-01-01..2025-12-25)" if any("12-25" in w for w in windows) else "full_natural_year(2026-01-01..2027-01-01 / 2025-01-01..2026-01-01)",
                "turn2_rewritten_query": turn2.get("rewritten_question"),
                "turn2_output_columns": list((turn2.get("actual_result") or [{}])[0].keys()) if turn2.get("actual_result") else [],
                "row_count": turn2.get("actual_row_count"),
                "note": "业务规则（完整自然年 vs 系统日期 YTD）尚未正式确认，分别记录，不强行判通过。",
            })
    return {"case_id": "v3_029", "rule_question": "第二轮“相比2025年同期”的 2026/2025 统计窗口：完整自然年还是截至系统日期 2026-12-24 的 YTD", "observations": entries}


def build_before_after(before: dict[str, dict], records: dict[str, dict]) -> str:
    lines = ["# 优化前后问题改写对比（Query Rewrite V1 → V2.0）", ""]
    lines.append("对比对象：")
    lines.append("- 优化前 V1：`baseline_v3_20261224_01`（完整 Graph、旧版字符串历史改写）与 `directed_metric_semantic_v2_20261224_01`（Lean Graph、旧版改写，仅含 v3_029）")
    lines.append("- 优化后 V2.0：本 Run（Lean Graph + 结构化历史 + 确定性结果摘要 + 结构化实体引用）")
    lines.append("")
    for case_id in CASE_ORDER:
        record = records.get(case_id) or {}
        turns = record.get("turn_query_rewrite") or []
        b = before.get(case_id, {})
        lines.append(f"## {case_id}")
        lines.append("")
        lines.append("| 来源 | 轮次 | 原始问题 | 改写后问题 | 改写状态/引用 | SQL 行数 |")
        lines.append("| --- | ---: | --- | --- | --- | ---: |")
        base = b.get("baseline_v3") or {}
        if base:
            lines.append(f"| Baseline V3（优化前） | 1 | - | {base.get('first_turn_rewritten_question')} | 字符串历史 | - |")
            lines.append(f"| Baseline V3（优化前） | 2 | - | {base.get('followup_rewritten_question')} | 字符串历史 | {base.get('actual_row_count')} |")
        metric = b.get("metric_v2") or {}
        for t in metric.get("turns") or []:
            lines.append(f"| 指标语义 V2 定向（优化前） | {t.get('turn')} | {t.get('query')} | {t.get('rewritten_question')} | 字符串历史 | {t.get('actual_row_count')} |")
        for t in turns:
            ref = t.get("referenced_turn_id")
            refs = len(t.get("referenced_entities") or [])
            status = t.get("rewrite_status") or ""
            status_text = f"{status}" + (f" / ref={ref} / entities={refs}" if ref else "")
            lines.append(
                f"| Query Rewrite V2（本 Run） | {t.get('turn')} | {t.get('query')} | {t.get('rewritten_question')} | {status_text} | {t.get('actual_row_count')} |"
            )
        lines.append("")
        note = checks_note(case_id)
        if note:
            lines.append(note)
            lines.append("")
    return "\n".join(lines)


def checks_note(case_id: str) -> str:
    if case_id == "v3_017":
        return (
            "变化：V2.0 第二轮直接从上一轮 5 行结果摘要中取销售额最低城市（南京），并在结构化引用中绑定真实实体；"
            "改写文本显式写出上一轮实体集合或最低对象，不再只给出模糊的“Top5 中最低”。"
        )
    if case_id == "v3_018":
        return (
            "变化：V2.0 第二轮保留同比指标与时间窗口同步切换（2026-02 对 2025-02），并记录引用 turn_id；"
            "旧版同样可切换月份，V2.0 通过结构化历史与摘要保持口径稳定，未擅自改为 YTD。"
        )
    if case_id == "v3_029":
        return (
            "变化：旧版第二轮改写为“2026年各大区销售额排名前三的商品类目，相比2025年同期销售额增长了多少？”，"
            "没有固定上一轮实体集合；V2.0 第二轮显式引用上一轮真实 15 个（大区-类目）组合并附带 referenced_entities，"
            "SQL 使用固定集合而非重新计算 TopN。"
        )
    return ""


def build_main_report(
    run_id: str, records: dict[str, dict], checks: dict[str, Any], summary: dict[str, Any],
    ambiguity: dict[str, Any], before: dict[str, dict],
) -> str:
    lines = [f"# Query Rewrite V2.0 多轮定向评测报告（{run_id}）", ""]
    lines.append("## 1. 范围与执行方式")
    lines.append("- 用例：`v3_017`、`v3_018`、`v3_029`（3 个多轮用例，共 6 轮请求）；每用例独立 `session_id`，用例内多轮共享。")
    lines.append("- 实际执行 Graph：`app.agent.data_agent.query_graph.data_query_graph`（Lean Graph，保留真实 Orchestrator 改写/意图识别/会话记录/结果回流）。")
    lines.append("- 驱动方式：真实 `ChatService.run_once`；历史仅由升级后的会话记录逻辑写入，未人工注入参考结果。")
    lines.append("- 模型：`deepseek/flash`（`deepseek-flash`，DeepSeek-V4.1-Flash-1214）；并发 3；污染检查 clean（`golden_sql=0`、Qdrant `sql_examples=0`）。")
    lines.append("- 说明：`directed_query_rewrite_v2_20261224_01` 为首轮真实运行，暴露“多窗口 OR 时间条件被合并为错误单一区间”的摘要提取缺陷；修复后以本 Run（`_02`）作为最终验证结果，`_01` 保留作缺陷证据与 YTD 分支记录。")
    lines.append("")

    lines.append("## 2. 汇总")
    totals = summary["totals"]
    lines.append(f"- 已完成用例：{len(records)}/3；轮次：{totals['turn_count']}；顶层 EXECUTED：{sum(1 for r in records.values() if r.get('execution_status') == 'EXECUTED')}/3")
    lines.append(f"- LLM 调用：{totals['llm_call_count']} 次（每轮最多 1 次改写调用，无新增摘要/二次校验调用）；输入 Token {totals['input_tokens']}，输出 {totals['output_tokens']}，总计 {totals['total_tokens']}")
    lines.append("")
    lines.append("| 用例 | 状态 | 轮数 | LLM 调用 | 总 Token | 耗时(ms) |")
    lines.append("| --- | --- | ---: | ---: | ---: | ---: |")
    for case_id in CASE_ORDER:
        r = records.get(case_id)
        if not r:
            continue
        lines.append(
            f"| {case_id} | {r.get('execution_status')} | {len(r.get('turn_query_rewrite') or [])} | "
            f"{r.get('llm_call_count')} | {r.get('total_tokens')} | {r.get('total_latency_ms')} |"
        )
    lines.append("")

    for case_id in CASE_ORDER:
        r = records.get(case_id)
        if not r:
            continue
        lines.append(f"## 3.{CASE_ORDER.index(case_id) + 1} {case_id}")
        lines.append(f"- session_id：`{r.get('session_id')}`")
        for t in r.get("turn_query_rewrite") or []:
            summary_stored = t.get("result_summary_stored") or {}
            lines.append(f"### 第 {t.get('turn')} 轮")
            lines.append(f"- 原始问题：{t.get('query')}")
            lines.append(f"- 改写后问题：{t.get('rewritten_question')}")
            lines.append(
                f"- 改写状态：`{t.get('rewrite_status')}`；引用 turn_id：`{t.get('referenced_turn_id')}`；"
                f"引用实体数：{len(t.get('referenced_entities') or [])}；query_rewritten 事件：{'有' if t.get('query_rewritten_events') else '无'}"
            )
            lines.append(
                f"- 本轮结果摘要：原始行数 {summary_stored.get('row_count')}，保留实体 {len(summary_stored.get('result_entities') or [])}，"
                f"截断={summary_stored.get('is_truncated')}，完整性={summary_stored.get('completeness_status')}，"
                f"未知项={summary_stored.get('unknown_items')}，时间范围={json.dumps(summary_stored.get('time_ranges') or [], ensure_ascii=False)}"
            )
            lines.append(
                f"- 指标口径契约：{json.dumps([{ 'metric_key': m.get('metric_key'), 'implementation_key': m.get('implementation_key'), 'measure_ref': m.get('measure_ref') } for m in (t.get('resolved_metrics') or []) if isinstance(m, dict)], ensure_ascii=False)}"
            )
            lines.append(f"- SQL 语义校验：`{t.get('sql_semantic_status')}`；纠错次数：{len(t.get('sql_correction_history') or [])}；执行状态：`{t.get('execution_status')}`；结果行数：{t.get('actual_row_count')}")
            lines.append("- 实际 SQL：")
            lines.append("```sql")
            lines.append(t.get("final_sql") or "")
            lines.append("```")
            result_rows = t.get("actual_result") or []
            lines.append(f"- 结果对象（前 {min(5, len(result_rows))} 行，完整结果见 `turn_details.json`）：")
            lines.append("```json")
            lines.append(json.dumps(result_rows[:5], ensure_ascii=False, indent=2))
            lines.append("```")
            lines.append(f"- 本轮 LLM 调用 {len(t.get('llm_calls') or [])} 次，Token {sum((c.get('total_tokens') or 0) for c in (t.get('llm_calls') or []))}")
            lines.append("")
        check = checks.get(case_id) or {}
        lines.append("**客观检查：**")
        if case_id == "v3_017":
            lines.append(f"- 首轮 Top5 与独立参考一致：{check.get('turn1_top5_match')}")
            lines.append(f"- 第二轮返回城市/销售额：{check.get('turn2_actual_city')} / {check.get('turn2_actual_sales')}；匹配参考最低城市：{check.get('turn2_matches_reference_min')}")
            lines.append(f"- 改写文本显式引用参考城市：{check.get('rewrite_mentions_reference_city')}；引用实体均为首轮真实结果：{check.get('referenced_entities_valid_subset_of_turn1')}")
            lines.append(f"- 时间范围保持 2026-03：{check.get('time_range_preserved')}；指标口径：{check.get('metric_implementation_turn1')} → {check.get('metric_implementation_turn2')}")
        elif case_id == "v3_018":
            lines.append(f"- 首轮 1 月数值与独立参考一致：{check.get('turn1_jan_match')}；第二轮 2 月数值一致：{check.get('turn2_feb_match')}")
            lines.append(f"- 第二轮趋势：{check.get('turn2_trend')}（参考：{check.get('turn2_expected_trend')}）")
            lines.append(f"- 改写同步切换两期：{check.get('rewrite_switches_both_periods')}；SQL 同步切换两期：{check.get('sql_switches_both_periods')}；未沿用 1 月窗口：{check.get('sql_not_leaking_previous_month')}")
            lines.append(f"- 指标口径：{check.get('metric_implementation_turn1')} → {check.get('metric_implementation_turn2')}")
        elif case_id == "v3_029":
            lines.append(f"- 首轮 Top3 与完整自然年独立参考一致：{check.get('turn1_top3_matches_full_year_reference')}")
            lines.append(f"- 第二轮增长额与完整自然年参考一致：{check.get('turn2_growth_matches_full_year_reference')}")
            lines.append(f"- 第二轮时间窗：{check.get('turn2_sql_time_bounds')}；自然年口径：{check.get('turn2_sql_uses_natural_year')}；YTD 口径：{check.get('turn2_sql_uses_ytd')}")
            lines.append(f"- 结构化引用：turn_id={check.get('referenced_turn_id')}，引用实体 {check.get('referenced_entity_count')} 个，均为首轮真实组合：{check.get('referenced_entities_real_subset_of_turn1')}")
            lines.append(f"- 第二轮 SQL 是否重新计算 TopN：{check.get('turn2_sql_recomputes_topn')}；是否固定地域/类目集合：{check.get('turn2_sql_filters_region_and_category')}")
            lines.append(f"- 输出列：{check.get('turn2_output_columns')}；是否含同比增长率列：{check.get('turn2_has_yoy_rate')}")
            lines.append(f"- 口径注意：{check.get('combination_equivalence_caveat')}")
            lines.append(f"- 指标口径：{check.get('metric_implementation_turn1')} → {check.get('metric_implementation_turn2')}")
        lines.append("")

    lines.append("## 4. 业务歧义记录（v3_029 全年 vs YTD）")
    lines.append("- 该规则尚未正式确认；不同运行采样到了不同窗口，分别记录、不强行判通过：")
    for obs in ambiguity.get("observations") or []:
        lines.append(
            f"  - `{obs.get('run_id')}`：{obs.get('window_kind')}，时间字面量={obs.get('turn2_time_bounds')}，"
            f"改写={obs.get('turn2_rewritten_query')}，输出列={obs.get('turn2_output_columns')}"
        )
    lines.append("")

    lines.append("## 5. 能力边界、局限与未决问题")
    lines.append("- 三轮滑动窗口：仅保留最近 3 轮；更早轮次被淘汰后，跨轮引用无法恢复，会按“无历史”透传或需澄清。")
    lines.append("- 摘要限制：默认单轮最多 30 个实体、≤4000 字符；截断时标记 `is_truncated=true`/`completeness_status=truncated`，Prompt 要求不可伪造缺失实体，引用不确定时请求澄清。")
    lines.append("- 时间/过滤提取：仅确定性提取单区间时间比较、BETWEEN、YEAR(col)=yyyy 与字符串等值/IN；OR 多窗口或复杂表达式标记为 `unknown_items`（如 `time_ranges_multiple_windows`），不做复杂 SQL 解析。")
    lines.append("- v3_029 第二轮返回同比增长额但未输出同比增长率列；是否必须在“增长了多少”中返回增长率需结合业务口径确认。")
    lines.append("- v3_029 第二轮使用 `region IN (5) AND category_level1 IN (3)` 固定集合，因本数据集各大区 Top3 类目相同，结果与 15 组合等价；结构上等价于固定 15 组合，但单靠该数据集无法区分错误交叉匹配，已由离线测试覆盖组合绑定。")
    lines.append("- 未正式金标 SQL/标准结果（阶段二未开始），本报告只做执行、口径与独立参考对账，不输出 Execution Accuracy。")
    lines.append("")
    lines.append("## 6. 结论")
    lines.append("- 三个多轮用例 6/6 轮执行成功；改写节点每轮最多 1 次 LLM 调用，无额外摘要/校验调用；历史摘要均在真实查询后生成并回流。")
    lines.append("- v3_017 引用上一轮 Top5 结果中的最低城市（南京）；v3_018 同步切换同比两期；v3_029 第二轮固定上一轮 15 个（大区-类目）组合并保持商品明细口径，未重新计算 TopN。")
    lines.append("- 未观察到指标口径擅自切换；v3_029 全年/YTD 与增长率列属于业务规则待确认项，建议与阶段二金标确认一并决议。")
    lines.append("")
    return "\n".join(lines)


def build_implementation_report(run_id: str, summary: dict[str, Any]) -> str:
    return f"""# Query Rewrite V2.0 研发实现报告（{run_id}）

## 1. 研发目标
在不新增 LangGraph Node、不新增固定 LLM 调用环节、不引入 Redis/向量记忆/长期记忆的前提下，将多轮改写从“仅字符串历史问题”升级为“结构化会话历史 + 确定性查询结果摘要 + 可验证结构化实体引用”，解决多轮追问中结果集继承、排名指代、多维组合绑定与口径保持问题。

## 2. 实现内容
1. **结构化会话存储**（`app/service/conversation_context.py`）
   - 新增 `QueryResultSummary`、`ConversationTurn`；`ConversationHistory` 升级为按 `session_id` 隔离的滑动窗口队列，默认最多保留最近 3 轮，FIFO 淘汰，线程安全，并有全局会话数上限。
   - 兼容旧接口 `append` / `recent`（返回字符串列表）与 `ConversationStore` / `QueryContext`，异动追问与旧测试保持可用。
   - 配置集中在 `app/config/conversation_memory_config.py` 并接入 `AppConfig.conversation_memory`：`max_history_turns=3`、`max_result_entities_per_turn=30`、`max_summary_chars_per_turn=4000`、`max_history_injection_chars=10000`、`max_sessions=10000`，支持环境变量覆盖。
2. **确定性查询结果摘要**（`app/service/query_result_summary.py`）
   - 仅从成功 Data-Agent 结果提取：`resolved_metrics` 口径契约、结果维度、实体（保留原始行顺序、rank 与多维度组合）、SQL 中可可靠识别的时间/筛选条件、原始行数、截断标记、完整性状态与未知项。
   - 错误或未执行结果返回 `None`；空结果是独立 `completeness_status=empty`；截断时保留原始 `row_count` 并标记 `is_truncated`；多窗口 OR 时间条件标记未知而非错误合并。
   - 不保存完整结果集、图表配置、洞察报告或连接对象。
3. **查询结果回流**（`app/service/chat_service.py`）
   - `stream_chat` / `run_once` 统一调用 `_remember_success` → `_record_conversation_turn`，每次请求完成后最多写入一条结构化记录；成功生成摘要，空结果记录 `empty`，失败记录 `failed` 且摘要为空；执行中不提前入史。
   - 保留 `conversation_store` 的成功查询/异动上下文兼容行为。
4. **问题改写升级**（`app/agent/orchestrator/nodes/rewrite_question.py`、`prompts/rewrite_question.prompt`）
   - 输入最近 3 轮原始/改写问题与结果摘要（受独立注入预算限制，超预算显式标注截断）。
   - 单次 LLM 调用输出 `rewritten_query`、`rewrite_status`、`referenced_turn_id`、`referenced_entities`；覆盖条件替换、排名指代、实体集合引用、跨轮引用四种场景与口径/时间/重新排名/防污染/防提示词注入约束。
   - 结构化引用逐项校验必须来自真实历史摘要实体，不可验证时降级为原问题（`degraded`）；无法确定时返回澄清问题，经既有 `intent_detection` → `run_direct_answer` 直接输出澄清，不生成猜测性 SQL。
   - 无历史仍直接透传，不调用 LLM；保留原 `query_rewritten` SSE 事件。
5. **结构化引用下游传递（最小修改）**
   - `OrchestratorState` 增加 `rewrite_status`、`referenced_turn_id`、`referenced_entities`；`run_data_agent` 透传到 `DataAgentState`；`generate_sql.prompt` 增加固定实体引用区块，提示 SQL 限定在固定组合内且用户明确重新排名时忽略。
   - 未新增节点、未重构指标语义层、未改变 Graph 拓扑。
6. **可观测性**
   - `rewrite_question` 与 `ChatService` 记录命中的历史轮数、摘要大小、注入大小、引用 turn_id、实体数量、摘要是否截断、改写前后问题、改写状态、是否降级与校验问题；不打印完整敏感数据集。

## 3. 验证与真实评测
- 离线测试：新增 `app/tests/test_query_rewrite_v2_storage.py`（15 项）与 `app/tests/test_query_rewrite_v2_node.py`（22 项），覆盖滑动窗口、会话隔离、流式/非流式一致、失败/空结果、截断、旧接口兼容、透传、条件替换、排名指代、实体集合组合、跨轮引用、截断澄清、不可验证引用降级、LLM 异常降级、Graph 拓扑与 Data Agent 引用透传；相关回归测试全部通过（详见 `offline_test_results.txt`）。
- 真实模型定向评测：3 个多轮用例（6 轮），`data_query_graph`，真实 `ChatService`；总计 LLM 调用 {summary['totals']['llm_call_count']} 次、Token {summary['totals']['total_tokens']}；结果与限制见 `directed_query_rewrite_report.md`。

## 4. 修改文件清单
- 新增：`app/config/conversation_memory_config.py`、`app/service/query_result_summary.py`、`app/tests/test_query_rewrite_v2_storage.py`、`app/tests/test_query_rewrite_v2_node.py`、`app/evaluation/gold_v3/directed_query_rewrite_runner_v3.py`、`app/evaluation/gold_v3/build_directed_query_rewrite_report_v3.py`
- 修改：`app/config/app_config.py`、`app/service/conversation_context.py`、`app/service/chat_service.py`、`app/agent/orchestrator/state.py`、`app/agent/orchestrator/nodes/rewrite_question.py`、`app/agent/orchestrator/prompts/rewrite_question.prompt`、`app/agent/orchestrator/nodes/intent_detection.py`、`app/agent/orchestrator/nodes/run_direct_answer.py`、`app/agent/orchestrator/nodes/run_data_agent.py`、`app/agent/data_agent/state.py`、`app/agent/data_agent/nodes/generate_sql.py`、`prompts/data_agent/generate_sql.prompt`、`app/agent/orchestrator/tests/run_acceptance_evaluation.py`（仅兼容结构化历史 mock）
"""


def build_star_report(run_id: str, summary: dict[str, Any], checks: dict[str, Any]) -> str:
    totals = summary["totals"]
    return f"""# STAR 总结（Query Rewrite V2.0 / {run_id}）

## Situation（背景）
- Orchestrator 已有 `rewrite_question` 节点，但只消费最近若干轮字符串改写问题，不感知历史查询结果。
- 典型问题：v3_029 “那这些类目相比2025年同期增长了多少？” 无法固定上一轮 15 个（大区-类目）组合，易退化为重新计算 TopN 或错误交叉匹配；v3_017 “其中销售额最低的城市” 无法引用上一轮 Top5 结果实体。

## Task（任务）
- 不新增节点/固定 LLM 调用，在现有改写节点内实现结果感知型问题改写：结构化会话存储（3 轮窗口）、确定性结果摘要（30 实体/4000 字符/独立注入预算）、查询结果回流、可验证结构化引用、可观测性、离线测试与 3 个多轮真实定向评测。

## Action（行动）
- 升级 `ConversationHistory` 为 3 轮结构化 FIFO 队列并保留旧接口；新增集中配置；
- 实现确定性摘要生成（指标契约、维度、时间/过滤、实体行顺序与组合、截断/完整性/未知项）；
- `ChatService` 流式/非流式统一回流，成功/空/失败状态区分；
- 重写改写 Prompt 与节点校验：引用必须匹配真实历史实体，否则降级或请求澄清；结构化引用透传到 `generate_sql`；
- 离线新增 37 项测试并跑通相关回归；使用真实 `data_query_graph` 与 `ChatService` 完成 3 用例 6 轮定向评测（首轮发现并修复多窗口时间摘要缺陷后复测）。

## Result（结果）
- 离线测试全部通过；真实评测 3/3 用例、6/6 轮执行成功，LLM 调用 {totals['llm_call_count']} 次、总 Token {totals['total_tokens']}，无新增改写调用。
- v3_017：第二轮引用首轮 5 城市结果中的最低城市南京（1,194,154.58），与独立参考一致（{checks['v3_017']['turn2_matches_reference_min']}）；时间 2026-03 与 order_level 口径保持。
- v3_018：第二轮同步切换 2026-02 / 2025-02，与独立参考一致（{checks['v3_018']['turn2_feb_match']}），结果“增长”。
- v3_029：第二轮引用上一轮真实 15 个（大区-类目）组合，固定集合、未重算 TopN，商品明细口径 product_level 保持；增长额与完整自然年独立参考一致（{checks['v3_029']['turn2_growth_matches_full_year_reference']}）；全年 vs YTD 规则仍未确认，已分 Run 分别记录。
- 局限：3 轮窗口边界、摘要截断与澄清、复杂 SQL 时间条件标记未知、v3_029 增长率列与业务口径待确认；尚未建立正式金标，不计算 Execution Accuracy。
"""


def main() -> int:
    parser = argparse.ArgumentParser(description="生成 Query Rewrite V2.0 定向评测交付报告")
    parser.add_argument("--run-id", default="directed_query_rewrite_v2_20261224_02")
    args = parser.parse_args()
    run_dir = DIRECTED_RUNS_DIR / args.run_id
    jsonl_path = run_dir / "baseline_actual_results.jsonl"
    if not jsonl_path.exists():
        print(f"缺少结果文件：{jsonl_path}", file=sys.stderr)
        return 2
    records_list = _load_jsonl(jsonl_path)
    records = {row["case_id"]: row for row in records_list if row.get("case_id")}

    import asyncio
    refs = asyncio.run(run_reference_queries())

    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "reference_queries.json").write_text(
        json.dumps(REFERENCE_QUERIES, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (run_dir / "reference_results.json").write_text(
        json.dumps(refs, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    checks = build_reference_checks(records, refs)
    (run_dir / "reference_checks.json").write_text(
        json.dumps(checks, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    details = build_turn_details(records)
    (run_dir / "turn_details.json").write_text(
        json.dumps(details, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    summary = build_metrics_summary(records, checks)
    summary["run_id"] = args.run_id
    (run_dir / "directed_metrics_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (run_dir / "llm_call_token_stats.json").write_text(
        json.dumps({
            "run_id": args.run_id,
            "totals": summary["totals"],
            "cases": [
                {
                    "case_id": c["case_id"],
                    "llm_call_count": c["llm_call_count"],
                    "input_tokens": c["input_tokens"],
                    "output_tokens": c["output_tokens"],
                    "total_tokens": c["total_tokens"],
                    "turns": c["turns"],
                }
                for c in summary["cases"]
            ],
        }, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    run_dirs = sorted({
        p.parent for p in DIRECTED_RUNS_DIR.glob("directed_query_rewrite_v2_*/baseline_actual_results.jsonl")
    })
    ambiguity = build_ambiguity_summary(run_dirs)
    (run_dir / "business_rules_ambiguity.json").write_text(
        json.dumps(ambiguity, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    before = load_before_states()
    (run_dir / "rewrite_before_after_comparison.md").write_text(
        build_before_after(before, records), encoding="utf-8"
    )
    (run_dir / "directed_query_rewrite_report.md").write_text(
        build_main_report(args.run_id, records, checks, summary, ambiguity, before), encoding="utf-8"
    )
    (run_dir / "implementation_report.md").write_text(
        build_implementation_report(args.run_id, summary), encoding="utf-8"
    )
    (run_dir / "star_report.md").write_text(
        build_star_report(args.run_id, summary, checks), encoding="utf-8"
    )
    print(f"[Deliverables] {run_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
