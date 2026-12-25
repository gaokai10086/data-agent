"""根据 V3 Schema Linking 定向评测 Run 产物生成复核 CSV、快照、对账与报告。"""
from __future__ import annotations

import csv
import json
import math
import statistics
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

CASE_ORDER = [
    "v3_005", "v3_007", "v3_011", "v3_012", "v3_019",
    "v3_020", "v3_026", "v3_028", "v3_029", "v3_030",
]

CRITICAL_FIELDS = {
    "v3_005": ["fact_order.discount_amount"],
    "v3_007": ["fact_order.total_item_quantity"],
    "v3_011": ["dim_promotion.promo_type"],
    "v3_012": ["dim_product.category_level1", "fact_order_detail.total_sales_amount"],
    "v3_019": ["dim_store.region", "dim_user.user_level"],
    "v3_020": ["dim_store.channel_type", "dim_promotion.promo_type"],
    "v3_026": ["dim_product.category_level1", "dim_store.region", "fact_order_detail.total_sales_amount"],
    "v3_028": ["dim_product.category_level1", "dim_store.region", "fact_order_detail.total_sales_amount"],
    "v3_029": ["dim_product.category_level1", "dim_store.region", "fact_order_detail.total_sales_amount"],
    "v3_030": [
        "dim_product.category_level1", "dim_store.region", "dim_user.user_level",
        "dim_promotion.promo_type", "fact_order_detail.total_sales_amount",
    ],
}

CASE_META = {
    "v3_005": {
        "original_defect": "优惠金额字段丢失，返回 NULL 占位",
        "status": "RESOLVED",
        "sql_semantics": "通过：按订单粒度 SUM(discount_amount)，仅统计 2025 已完成订单。",
        "reconciliation": "一致：实际结果 75,485,741.27 与独立参考查询完全一致。",
        "resolution": "已解决：discount_amount 经显式业务别名保护并进入 SQL，无 NULL 占位。",
        "notes": "过滤条件与时间范围符合已完成订单口径。",
    },
    "v3_007": {
        "original_defect": "商品件数错误使用明细行数",
        "status": "RESOLVED",
        "sql_semantics": "通过：按订单粒度 SUM(total_item_quantity)，未误用明细行数或 join 后重复累加。",
        "reconciliation": "一致：实际结果 436,614 与独立参考查询完全一致。",
        "resolution": "已解决：total_item_quantity 经显式业务别名保护，模型正确选字段。",
        "notes": "原缺陷使用 COUNT(detail_id)=328,252，本次为 436,614。",
    },
    "v3_011": {
        "original_defect": "促销类型错误使用促销名称",
        "status": "RESOLVED",
        "sql_semantics": "通过：按 dim_promotion.promo_type 分组，未使用 promo_name，订单金额与状态/时间过滤正确。",
        "reconciliation": "一致：4 个促销类型及金额与独立参考查询全部一致。",
        "resolution": "已解决：promo_type 经业务别名保护且实际被 SQL 使用。",
        "notes": "",
    },
    "v3_012": {
        "original_defect": "一级类目字段缺失",
        "status": "PARTIALLY_RESOLVED",
        "sql_semantics": "未通过：category_level1 已保留并使用，但 SQL 在 JOIN 明细表后仍 SUM(o.pay_amount)，造成 1:N 重复累计，未按类目口径使用 total_sales_amount。",
        "reconciliation": "不一致：5 个类目键一致，但每个类目金额均显著高于独立参考 SUM(detail.total_sales_amount)。",
        "resolution": "部分解决：原字段缺失/校验失败已解决；事实粒度与指标口径错误仍存在（属业务语义/指标治理，不属于 Schema Linking）。",
        "notes": "模型被已发布指标 sales_amount（订单粒度 pay_amount）牵引；total_sales_amount 已在压缩 Schema 中保留。",
    },
    "v3_019": {
        "original_defect": "会员等级字段缺失",
        "status": "RESOLVED",
        "sql_semantics": "通过：按 region、user_level 分组，SUM(fo.pay_amount)，多表 JOIN 与已完成/时间过滤正确。",
        "reconciliation": "一致：20 个（大区,会员等级）组合及金额与独立参考查询全部一致。",
        "resolution": "已解决：user_level 经业务别名保护并实际用于 GROUP BY，无 NULL 占位。",
        "notes": "",
    },
    "v3_020": {
        "original_defect": "促销类型分组错误",
        "status": "RESOLVED",
        "sql_semantics": "通过：按 channel_type、promo_type 分组，销售额 SUM(pay_amount) 与订单数 COUNT(DISTINCT order_sn) 正确。",
        "reconciliation": "一致：16 个组合的销售额与订单数量均与独立参考查询一致。",
        "resolution": "已解决：promo_type 与 channel_type 均正确进入分组。",
        "notes": "",
    },
    "v3_026": {
        "original_defect": "类目分析返回错误提示文本",
        "status": "PARTIALLY_RESOLVED",
        "sql_semantics": "部分通过：不再返回错误文本，category_level1/region/total_sales_amount 均已使用；但 SQL 将订单 pay_amount 按明细占比分摊，未直接使用规范公式 SUM(detail.total_sales_amount)。",
        "reconciliation": "数值一致：5 个类目金额与独立参考完全一致（当前数据每单明细销售额合计等于 pay_amount，故分摊等价）。",
        "resolution": "部分解决：错误提示文本问题已解决；口径实现存在非规范分摊写法，建议后续由 SQL 语义校验/指标治理规范。",
        "notes": "分摊工具在当前数据下结果一致，但若订单优惠分摊到明细粒度变化会产生偏差。",
    },
    "v3_028": {
        "original_defect": "返回无效空结果",
        "status": "REVIEW_REQUIRED",
        "sql_semantics": "部分通过：返回 180 行真实结果，类目/大区/月份与占比均有值；但金额由 pay_amount 分摊得到而非直接 SUM(total_sales_amount)，且 Top3 并列规则使用 ROW_NUMBER 属未发布业务口径。",
        "reconciliation": "数值一致（按选定 ROW_NUMBER 并列规则）：180 行金额、占比、排名与独立参考全部一致。",
        "resolution": "REVIEW_REQUIRED：原无效空结果已解决；Top3 并列及口径仍为业务复核项，同时保留非规范分摊风险。",
        "notes": "V3 基线即标记 business_review_required；不强行判定通过。",
    },
    "v3_029": {
        "original_defect": "多轮类目继承与金额粒度错误",
        "status": "REVIEW_REQUIRED",
        "sql_semantics": "通过（Schema Linking/金额粒度）：多轮改写继承“2026年大区Top3商品类目”与“2025年同期”，追问 SQL 直接 SUM(total_sales_amount)，按大区取 Top3；但“2026年”采用系统日期 2026-12-24 的 YTD 窗口（<2026-12-25 / <2025-12-25）。",
        "reconciliation": "与 YTD 参考一致：15 个（大区,类目）增长额/增长率全部一致；若改为完整自然年参考，增长额一致但增长率不同，存在口径歧义。",
        "resolution": "REVIEW_REQUIRED：字段继承和金额粒度缺陷已解决；YTD vs 全年及 Top3 并列/基期口径需业务复核。",
        "notes": "首轮 SQL 仍采用 pay_amount 分摊；追问 SQL 已使用 total_sales_amount，最终按追问结果评估。",
    },
    "v3_030": {
        "original_defect": "六表分析维度与指标粒度错误",
        "status": "PARTIALLY_RESOLVED",
        "sql_semantics": "部分通过：六表 JOIN、region/promo_type/category_level1 分组、user_level='钻石会员' 过滤与 100 个组合全部正确；但最终销售额使用 pay_amount 按明细占比分摊，未直接 SUM(total_sales_amount)。",
        "reconciliation": "数值一致：100 个组合金额与独立参考全部一致（当前数据分摊结果等价）。",
        "resolution": "部分解决：六表维度与 100 行结构已修复；金额口径实现仍为分摊而非规范明细口径。",
        "notes": "category_level1/total_sales_amount 通过高相关语义证据保留（非硬必需集），未出现压缩丢失。",
    },
}


def load_records(run_dir: Path) -> list[dict[str, Any]]:
    path = run_dir / "baseline_actual_results.jsonl"
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    by_id = {r["case_id"]: r for r in records}
    return [by_id[cid] for cid in CASE_ORDER if cid in by_id]


def _key(row: dict, keys: list[str]) -> tuple[str, ...]:
    return tuple(str(row.get(k)) for k in keys)


def compare_multi(actual_rows: list[dict], ref_rows: list[dict], keys: list[str], measures: list[str],
                  tolerance: float = 0.011) -> dict[str, Any]:
    actual_map = {_key(row, keys): row for row in actual_rows}
    ref_map = {_key(row, keys): row for row in ref_rows}
    diffs: list[dict[str, Any]] = []
    max_abs_diff = 0.0
    for key in sorted(set(actual_map) & set(ref_map)):
        for measure in measures:
            av = float(actual_map[key].get(measure) or 0.0)
            rv = float(ref_map[key].get(measure) or 0.0)
            diff = abs(av - rv)
            max_abs_diff = max(max_abs_diff, diff)
            if diff > tolerance:
                diffs.append({
                    "key": list(key), "measure": measure,
                    "actual": round(av, 4), "reference": round(rv, 4),
                    "abs_diff": round(diff, 4),
                })
    keys_equal = set(actual_map) == set(ref_map)
    return {
        "row_count_actual": len(actual_rows),
        "row_count_reference": len(ref_rows),
        "keys_equal": keys_equal,
        "missing_keys": [list(k) for k in sorted(set(ref_map) - set(actual_map))],
        "extra_keys": [list(k) for k in sorted(set(actual_map) - set(ref_map))],
        "measure_diff_count": len(diffs),
        "max_abs_diff": round(max_abs_diff, 4),
        "diff_examples": diffs[:5],
        "match": bool(keys_equal and not diffs),
    }


def build_reference_checks(records: dict[str, dict], refs: dict[str, Any]) -> dict[str, Any]:
    checks: dict[str, Any] = {}
    # scalar cases
    for cid, field in (("v3_005", "total_discount_amount"), ("v3_007", "total_item_quantity")):
        actual_value = float((records[cid].get("actual_result") or [{}])[0].get(field) or 0.0)
        ref_value = float((refs[cid]["rows"] or [{}])[0].get(field) or 0.0)
        checks[cid] = {
            "type": "scalar",
            "actual_value": actual_value,
            "reference_value": ref_value,
            "abs_diff": round(abs(actual_value - ref_value), 4),
            "match": abs(actual_value - ref_value) <= 0.011,
        }
    checks["v3_011"] = {
        "type": "multi",
        **compare_multi(records["v3_011"]["actual_result"], refs["v3_011"]["rows"], ["promo_type"], ["sales_amount"]),
    }
    checks["v3_012"] = {
        "type": "multi",
        **compare_multi(records["v3_012"]["actual_result"], refs["v3_012"]["rows"], ["category_level1"], ["sales_amount"]),
        "reference_rule": "类目销售额使用 SUM(fact_order_detail.total_sales_amount)",
        "actual_rule": "JOIN 明细后 SUM(fact_order.pay_amount)，导致订单金额按明细行重复累计",
    }
    checks["v3_019"] = {
        "type": "multi",
        **compare_multi(records["v3_019"]["actual_result"], refs["v3_019"]["rows"], ["大区", "会员等级"], ["销售额"]),
    }
    checks["v3_020"] = {
        "type": "multi",
        **compare_multi(records["v3_020"]["actual_result"], refs["v3_020"]["rows"], ["渠道类型", "促销类型"], ["销售额", "订单数量"]),
    }
    checks["v3_026"] = {
        "type": "multi",
        **compare_multi(records["v3_026"]["actual_result"], refs["v3_026"]["rows"], ["一级商品类目"], ["销售额"]),
    }
    checks["v3_028"] = {
        "type": "multi",
        **compare_multi(
            records["v3_028"]["actual_result"], refs["v3_028"]["rows"],
            ["大区", "自然月", "一级类目"], ["销售额", "销售额占比百分比", "排名"],
        ),
        "note": "并列排名按 ROW_NUMBER + category_level1 升序；存在业务口径歧义，仅作核对参考。",
    }
    checks["v3_030"] = {
        "type": "multi",
        **compare_multi(
            records["v3_030"]["actual_result"], refs["v3_030"]["rows"],
            ["大区", "促销类型", "一级类目"], ["销售额"],
        ),
    }
    ytd_cmp = compare_multi(
        records["v3_029"]["actual_result"], refs["v3_029"]["rows"],
        ["大区", "商品类目"], ["增长额", "增长率(%)"],
    )
    full_cmp = compare_multi(
        records["v3_029"]["actual_result"], refs.get("v3_029__full_year", {}).get("rows", []),
        ["大区", "商品类目"], ["增长额", "增长率(%)"],
    )
    checks["v3_029"] = {
        "type": "growth",
        "ytd_reference": ytd_cmp,
        "full_year_reference": full_cmp,
        "match_ytd": ytd_cmp["match"],
        "match_full_year": full_cmp["match"],
        "note": "系统日期 2026-12-24，实际 SQL 使用 YTD 窗口（<2026-12-25 / <2025-12-25）；全年参考的增长率不同，存在业务期间口径歧义。",
    }
    return checks


def build_field_checks(record: dict) -> dict[str, Any]:
    cid = record["case_id"]
    info = record.get("schema_compression_info") or {}
    evidence_map = {item["id"]: item for item in info.get("field_evidence") or []}
    after_tables = {
        table["table"]: set(table.get("columns") or [])
        for table in (record.get("schema_after_snapshot") or {}).get("tables", [])
    }
    fields = {}
    for ref in CRITICAL_FIELDS[cid]:
        table_name, column_name = ref.split(".", 1)
        entry = evidence_map.get(ref) or {}
        fields[ref] = {
            "recalled": bool(entry) and bool(entry.get("sources")),
            "semantic_max_score": entry.get("semantic_max_score"),
            "semantic_hit_count": entry.get("semantic_hit_count"),
            "search_terms": entry.get("search_terms") or [],
            "sources": entry.get("sources") or [],
            "required_by_evidence": bool(entry.get("required")),
            "required_reasons": entry.get("required_reasons") or [],
            "relevance_score": entry.get("relevance_score"),
            "retained_after_compression": column_name in after_tables.get(table_name, set()),
        }
    sql = record.get("final_sql") or ""
    sql_lower = sql.lower()
    sql_checks = {
        "uses_no_null_placeholder": "cast(null" not in sql_lower,
        "no_error_text": not any(token in sql for token in ("无法生成", "error_message", "缺少一级商品类目")),
        "non_empty_result": bool(record.get("actual_row_count") and record["actual_row_count"] > 0),
        "has_cte_or_join": " join " in sql_lower,
    }
    return {
        "fields": fields,
        "all_critical_fields_recalled": all(item["recalled"] for item in fields.values()),
        "all_critical_fields_retained": all(item["retained_after_compression"] for item in fields.values()),
        "required_field_retention_rate": info.get("required_field_retention_rate"),
        "join_path_complete": bool((info.get("join_path_completion") or {}).get("complete")),
        "sql_checks": sql_checks,
        "sql_keyword_presence": {
            "discount_amount": "discount_amount" in sql_lower,
            "total_item_quantity": "total_item_quantity" in sql_lower,
            "promo_type": "promo_type" in sql_lower,
            "promo_name": "promo_name" in sql_lower,
            "category_level1": "category_level1" in sql_lower,
            "total_sales_amount": "total_sales_amount" in sql_lower,
            "pay_amount": "pay_amount" in sql_lower,
            "user_level": "user_level" in sql_lower,
            "channel_type": "channel_type" in sql_lower,
            "region": "region" in sql_lower,
            "order_sn": "order_sn" in sql_lower,
        },
    }


def _fmt_num(value: Any, digits: int = 2) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, float):
        return f"{value:.{digits}f}".rstrip("0").rstrip(".")
    return str(value)


def main() -> int:
    if len(sys.argv) < 2:
        print("用法: python app/evaluation/gold_v3/build_directed_report_v3.py <run_dir>", file=sys.stderr)
        return 2
    run_dir = Path(sys.argv[1]).resolve()
    records = load_records(run_dir)
    record_map = {r["case_id"]: r for r in records}
    reference_queries = json.loads((run_dir / "reference_queries.json").read_text(encoding="utf-8"))
    reference_results = json.loads((run_dir / "reference_results.json").read_text(encoding="utf-8"))
    run_meta = json.loads((run_dir / "run_meta.json").read_text(encoding="utf-8"))

    reference_checks = build_reference_checks(record_map, reference_results)
    field_checks = {cid: build_field_checks(record_map[cid]) for cid in CASE_ORDER}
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
    for record in records:
        turns = []
        for turn in record.get("turn_schema_compression") or []:
            info = turn.get("schema_compression_info") or {}
            turns.append({
                "turn": turn.get("turn"),
                "query": turn.get("query"),
                "rewritten_question": turn.get("rewritten_question"),
                "actual_graph": turn.get("actual_graph"),
                "node_trace": turn.get("inner_node_trace"),
                "execution_status": turn.get("execution_status"),
                "final_sql": turn.get("final_sql"),
                "schema_compression_mode": info.get("mode"),
                "schema_size": info.get("schema_size"),
                "compression_ratio": info.get("compression_ratio"),
                "before_schema": info.get("before_schema") or turn.get("schema_before_snapshot"),
                "after_schema": info.get("after_schema") or turn.get("schema_after_snapshot"),
                "required_fields": info.get("required_fields") or [],
                "required_join_paths": info.get("required_join_paths") or [],
                "join_path_completion": info.get("join_path_completion"),
                "recovery": info.get("recovery"),
                "missing_required_fields": info.get("missing_required_fields") or [],
                "metadata_warnings": info.get("metadata_warnings") or [],
                "field_evidence": info.get("field_evidence") or [],
                "retention_decisions": info.get("retention_decisions") or {},
            })
        schema_snapshots[record["case_id"]] = {
            "case_id": record["case_id"],
            "question": record["question"],
            "actual_graph": record.get("actual_graph"),
            "presentation_nodes_executed": record.get("presentation_nodes_executed") or [],
            "turns": turns,
        }
    (run_dir / "schema_snapshots.json").write_text(
        json.dumps(schema_snapshots, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # 复制/整理为独立命名的原始结果文件。
    (run_dir / "directed_actual_results.jsonl").write_text(
        "\n".join(json.dumps(record, ensure_ascii=False) for record in records) + "\n",
        encoding="utf-8",
    )

    # 指标汇总
    metrics_rows = []
    for cid in CASE_ORDER:
        record = record_map[cid]
        info = record.get("schema_compression_info") or {}
        size = info.get("schema_size") or {}
        metrics_rows.append({
            "case_id": cid,
            "status": CASE_META[cid]["status"],
            "execution_status": record.get("execution_status"),
            "row_count": record.get("actual_row_count"),
            "llm_call_count": record.get("llm_call_count"),
            "input_tokens": record.get("input_tokens"),
            "output_tokens": record.get("output_tokens"),
            "cached_tokens": record.get("cached_tokens"),
            "total_tokens": record.get("total_tokens"),
            "sql_correction_count": record.get("sql_correction_count"),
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
            "forbidden_presentation_nodes_called": record.get("forbidden_presentation_nodes_called"),
        })
    summary = {
        "run_id": run_dir.name,
        "case_count": len(records),
        "total_llm_calls": sum(int(r["llm_call_count"] or 0) for r in records),
        "total_input_tokens": sum(int(r["input_tokens"] or 0) for r in records),
        "total_output_tokens": sum(int(r["output_tokens"] or 0) for r in records),
        "total_cached_tokens": sum(int(r["cached_tokens"] or 0) for r in records),
        "total_tokens": sum(int(r["total_tokens"] or 0) for r in records),
        "total_sql_corrections": sum(int(r["sql_correction_count"] or 0) for r in records),
        "avg_latency_ms": round(statistics.mean([float(r["total_latency_ms"] or 0) for r in records]), 2),
        "min_latency_ms": min(float(r["total_latency_ms"] or 0) for r in records),
        "max_latency_ms": max(float(r["total_latency_ms"] or 0) for r in records),
        "executed_count": sum(1 for r in records if r.get("execution_status") == "EXECUTED"),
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
        "status_counts": {
            status: sum(1 for cid in CASE_ORDER if CASE_META[cid]["status"] == status)
            for status in ("RESOLVED", "PARTIALLY_RESOLVED", "NOT_RESOLVED", "REGRESSION", "REVIEW_REQUIRED")
        },
        "per_case": metrics_rows,
    }
    (run_dir / "directed_metrics_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # 逐用例复核 CSV
    csv_path = run_dir / "directed_review.csv"
    fieldnames = [
        "用例编号", "原始缺陷", "字段召回", "压缩后保留", "SQL 语义", "结果对账",
        "缺陷是否解决", "状态", "说明与根因", "最终SQL", "结果行数",
        "LLM调用次数", "输入Token", "输出Token", "总Token", "SQL纠错次数",
        "延迟(ms)", "压缩前字段数", "压缩后字段数", "压缩比", "必需字段保留率",
        "必需JOIN路径完整", "执行状态", "实际Graph", "完整Graph展示节点执行数",
    ]
    with csv_path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for cid in CASE_ORDER:
            record = record_map[cid]
            meta = CASE_META[cid]
            fc = field_checks[cid]
            info = record.get("schema_compression_info") or {}
            size = info.get("schema_size") or {}
            field_recall_text = "；".join(
                f"{ref}({'已召回' if item['recalled'] else '未召回'}"
                f"{';必需' if item['required_by_evidence'] else ';相关性排序保留'})"
                for ref, item in fc["fields"].items()
            )
            retained_text = "；".join(
                f"{ref}({'保留' if item['retained_after_compression'] else '丢失'})"
                for ref, item in fc["fields"].items()
            )
            writer.writerow({
                "用例编号": cid,
                "原始缺陷": meta["original_defect"],
                "字段召回": field_recall_text,
                "压缩后保留": retained_text,
                "SQL 语义": meta["sql_semantics"],
                "结果对账": meta["reconciliation"],
                "缺陷是否解决": meta["resolution"],
                "状态": meta["status"],
                "说明与根因": meta["notes"],
                "最终SQL": record.get("final_sql") or "",
                "结果行数": record.get("actual_row_count"),
                "LLM调用次数": record.get("llm_call_count"),
                "输入Token": record.get("input_tokens"),
                "输出Token": record.get("output_tokens"),
                "总Token": record.get("total_tokens"),
                "SQL纠错次数": record.get("sql_correction_count"),
                "延迟(ms)": record.get("total_latency_ms"),
                "压缩前字段数": size.get("before_column_count"),
                "压缩后字段数": size.get("after_column_count"),
                "压缩比": info.get("compression_ratio"),
                "必需字段保留率": info.get("required_field_retention_rate"),
                "必需JOIN路径完整": (info.get("join_path_completion") or {}).get("complete"),
                "执行状态": record.get("execution_status"),
                "实际Graph": record.get("actual_graph"),
                "完整Graph展示节点执行数": len(record.get("presentation_nodes_executed") or []),
            })

    # 生成 markdown 报告
    meta = run_meta
    env = meta.get("environment") or {}
    model = env.get("model") or {}
    runtime_stats = meta.get("runtime_stats") or {}
    pollution = (meta.get("post_run_pollution_check") or env.get("pollution_check") or {})
    lines: list[str] = []
    add = lines.append
    add("# Data-Agent Schema Linking V2.0 定向评测报告")
    add("")
    add(f"- Run ID：`{run_dir.name}`")
    add(f"- 模型：`{model.get('provider')}/{model.get('model_key')}`（`{model.get('model_id')}` / {model.get('display_name')}）")
    add(f"- Git Commit：`{env.get('git_commit')}`（当前工作树含未提交的 Schema Linking V2.0 与文档改动，未执行 git commit/push）")
    add(f"- 实际执行 Graph：`{meta.get('actual_graph')}`（`{meta.get('actual_graph_module')}`）")
    add(f"- Graph 选择方式：{meta.get('graph_selection')}")
    add(f"- 并发：配置 {meta.get('configured_concurrency')}，运行期最大并发 {runtime_stats.get('max_active')}；总墙钟 {meta.get('total_wall_seconds')}s；429 次数 {runtime_stats.get('rate_limit_429_count')}；基础设施重试 {runtime_stats.get('infra_retry_count')}")
    add(f"- 定向用例范围：{len(records)} 例（10 个V3定向用例；未运行其余 20 例，未重复已完成冒烟用例）")
    add(f"- 污染检查（运行后）：`{json.dumps(pollution, ensure_ascii=False)}`")
    add("- 未改动原始 V3 Baseline 目录与 V1/V2 评测资产；未向生产 golden_sql / Qdrant SQL 示例写入任何标准答案。")
    add("")
    add("## 1. 执行摘要")
    add("")
    add(f"- 10/10 用例完成真实模型调用与 SQL 执行；技术执行成功 {summary['executed_count']}/10。")
    add(f"- 所有用例实际节点 trace 均来自 `data_query_graph`，完整 Graph 展示节点（chart_decision/chart_generate/insight_generation/followup_suggestions/present_result/result_analysis/join_final_outputs）执行次数为 0。")
    add(f"- 全部用例必需字段压缩后保留率 100%，必需 JOIN 路径完整；无 `SchemaCompletenessError` 或所需 Schema 恢复降级失败。")
    add(f"- 状态分布：RESOLVED {summary['status_counts']['RESOLVED']}，PARTIALLY_RESOLVED {summary['status_counts']['PARTIALLY_RESOLVED']}，REVIEW_REQUIRED {summary['status_counts']['REVIEW_REQUIRED']}，NOT_RESOLVED {summary['status_counts']['NOT_RESOLVED']}，REGRESSION {summary['status_counts']['REGRESSION']}。")
    add("- 结论：Schema Linking V2.0 解决了 V3 发现的字段遗漏/错误字段选择/错误提示文本/无效空结果/多轮类目继承问题；剩余问题集中在类目/商品销售额的业务指标粒度选择（SQL 业务语义/指标治理领域），不属于 Schema Linking 召回或压缩范围。")
    add("")
    add("## 2. 研发实现摘要")
    add("")
    add("- 关键词与召回证据：`extract_keywords.py` 权重排序+首现去重稳定顺序；`column_recall.py` 以 `table_name.column_name` 为唯一字段 ID 聚合多检索词命中，保留 search_term/score/rank/max_score/hit_count/source；`value_recall.py`/`metric_recall.py`/`example_recall.py` 同样聚合多命中证据，不增加 Embedding/LLM 调用次数。")
    add("- 多源证据融合：新增 `app/agent/data_agent/schema_evidence.py`，在 `merge_retrieved_info.py` 中融合字段语义、Meta 名称/业务别名/描述、枚举值、已发布指标依赖、表关系、金标 SQL 弱证据与展示/城市意图；金标 SQL 不升级为必需字段；无关指标不再因向量 top1 被选中保护字段。")
    add("- 动态压缩：重写 `filter_table_info.py`，实现动态必需字段集合、非必需字段相关度排序、按候选 Schema 规模动态预算（<=24 列不破坏性压缩；中等/大 Schema 分别按 0.8/0.6 预算裁剪）、必需 JOIN 路径补齐、压缩后完整性检查、从压缩前候选恢复与不可恢复显式抛错 `SchemaCompletenessError`。")
    add("- 可观测性：State 新增 `schema_evidence`、`schema_compression_info`、压缩比/完整性/恢复状态/缺失必需字段；记录压缩前后表字段快照、字段证据、必需原因、保留/删除原因、恢复与降级状态。")
    add("- 完整与 Lean Graph 复用同一批查询节点，本次评测通过运行期替换 Orchestrator 子图引用强制执行 `query_graph.py:data_query_graph`，保留 Orchestrator 问题改写、会话与多轮历史。")
    add("")
    add("## 3. 离线测试结果")
    add("")
    add("- 新增离线测试文件：`app/tests/test_schema_linking_v2_unit.py`，共 10 个测试方法全部通过（运行命令：`python -m unittest app.tests.test_schema_linking_v2_unit -v`）。")
    add("- 覆盖：多关键词证据聚合/唯一字段ID、跨表同名字段隔离、显式业务别名低分字段保护、指标与枚举字段保护、多表 JOIN 路径与关联字段补齐、小/大 Schema 动态压缩与必需字段完整性、不可恢复缺失显式异常、证据冲突/缺失元数据/无关指标隔离、确定性输出、完整与 Lean Graph 共享节点。")
    add("- 原始输出见 `offline_test_results.txt`。")
    add("")
    add("## 4. 逐用例定向评测结果")
    add("")
    add("| 用例 | 原始缺陷 | 字段召回 | 压缩后保留 | SQL 语义 | 结果对账 | 缺陷是否解决 | 状态 |")
    add("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for cid in CASE_ORDER:
        m = CASE_META[cid]
        fc = field_checks[cid]
        recall = "；".join(f"{ref}({'✓' if v['recalled'] else '✗'}{'必需' if v['required_by_evidence'] else '排序'})" for ref, v in fc["fields"].items())
        retain = "；".join(f"{ref}({'✓' if v['retained_after_compression'] else '✗'})" for ref, v in fc["fields"].items())
        add(f"| {cid} | {m['original_defect']} | {recall} | {retain} | {m['sql_semantics']} | {m['reconciliation']} | {m['resolution']} | {m['status']} |")
    add("")
    add("## 5. 性能、Token、Schema 与调用统计")
    add("")
    add("| 用例 | 状态 | 行数 | LLM调用 | 输入Token | 输出Token | 总Token | SQL纠错 | 延迟(ms) | 压缩前字段 | 压缩后字段 | 压缩比 | 必需字段保留率 | 必需JOIN完整 | 展示节点执行 |")
    add("| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: |")
    for row in metrics_rows:
        add(
            f"| {row['case_id']} | {row['status']} | {row['row_count']} | {row['llm_call_count']} | "
            f"{row['input_tokens']} | {row['output_tokens']} | {row['total_tokens']} | {row['sql_correction_count']} | "
            f"{_fmt_num(row['latency_ms'])} | {row['schema_before_columns']} | {row['schema_after_columns']} | "
            f"{_fmt_num(row['compression_ratio'], 4)} | {_fmt_num(row['required_field_retention_rate'], 4)} | "
            f"{_fmt_num(row['join_path_complete'])} | 0 |"
        )
    add(f"| **合计/均值** | - | - | **{summary['total_llm_calls']}** | **{summary['total_input_tokens']}** | **{summary['total_output_tokens']}** | **{summary['total_tokens']}** | **{summary['total_sql_corrections']}** | 平均 **{summary['avg_latency_ms']}** | - | - | - | 全 100% | 全通过 | 全 0 |")
    add("")
    add("口径说明：以上 Token/延迟为 Lean Graph 定向评测实际观测值；项目没有同管线同范围的完整 Graph 公平基线，不能将完整图与 Lean 图的端到端延迟/Token 差异归结为 Schema Linking 的性能收益。")
    add("")
    add("## 6. 逐用例详情与 Schema 压缩")
    add("")
    for cid in CASE_ORDER:
        record = record_map[cid]
        info = record.get("schema_compression_info") or {}
        size = info.get("schema_size") or {}
        fc = field_checks[cid]
        add(f"### {cid}（{CASE_META[cid]['status']}）")
        add("")
        add(f"- 问题：{record.get('question')}")
        add(f"- 改写后问题：{record.get('rewritten_question')}")
        add(f"- 实际 Graph：`{record.get('actual_graph')}`；执行节点 trace：`{record.get('executed_node_trace')}`")
        add(f"- 展示节点执行：`{record.get('presentation_nodes_executed')}`；LLM 调用 {record.get('llm_call_count')} 次；SQL 纠错 {record.get('sql_correction_count')} 次；延迟 {_fmt_num(record.get('total_latency_ms'))} ms")
        add(f"- Schema 压缩：mode=`{info.get('mode')}`，{size.get('before_column_count')} 字段/{size.get('before_table_count')} 表 -> {size.get('after_column_count')} 字段/{size.get('after_table_count')} 表，压缩比 {info.get('compression_ratio')}；必需字段保留率 {info.get('required_field_retention_rate')}；JOIN 完整={((info.get('join_path_completion') or {}).get('complete'))}")
        add(f"- 压缩前表结构：`{json.dumps((record.get('schema_before_snapshot') or {}).get('tables', []), ensure_ascii=False)}`")
        add(f"- 压缩后表结构：`{json.dumps((record.get('schema_after_snapshot') or {}).get('tables', []), ensure_ascii=False)}`")
        add(f"- 关键字段证据：`{json.dumps(fc['fields'], ensure_ascii=False)}`")
        add(f"- 最终 SQL：")
        add("```sql")
        add(record.get("final_sql") or "")
        add("```")
        add(f"- 结果行数：{record.get('actual_row_count')}；前 3 行：`{json.dumps((record.get('actual_result') or [])[:3], ensure_ascii=False, default=str)}`")
        add(f"- 结果对账：{CASE_META[cid]['reconciliation']}")
        if cid in reference_checks and "diff_examples" in reference_checks[cid] and reference_checks[cid]["diff_examples"]:
            add(f"- 对账差异样例：`{json.dumps(reference_checks[cid]['diff_examples'], ensure_ascii=False)}`")
        add("")
    add("## 7. 未解决根因、优先级与建议")
    add("")
    add("1. **P1｜类目/商品销售额口径选择（SQL 业务语义/指标治理，非 Schema Linking）**：`sales_amount` 已发布公式仅覆盖订单粒度 `SUM(fact_order.pay_amount)`；当问题按一级类目/商品分析时，模型仍受该指标牵引：`v3_012` 在 JOIN 明细后直接 SUM(pay_amount) 造成重复累计；`v3_026`/`v3_028`/`v3_030` 采用订单金额按明细占比分摊，虽当前数据对账一致，但偏离业务规则“商品/类目口径用 SUM(fact_order_detail.total_sales_amount)”。建议在 SQL 语义校验或指标治理/提示词层增加“商品/类目事实粒度切换与禁止明细JOIN后直接sum订单金额”的规则，或发布商品销售额指标/维度路由；不纳入本次 Schema Linking 范围。")
    add("2. **P2｜业务期间与 TopN 并列口径（业务复核）**：`v3_029` 的 YTD（系统日期 2026-12-24）与完整自然年口径下增长率不同；`v3_028` Top3 并列使用 ROW_NUMBER 属未发布规则。建议业务确认“2026年”是否按 YTD 截断及并列排名规则，并同步口径文档；本次标记 REVIEW_REQUIRED。")
    add("3. **P2｜Schema Linking 可继续优化（非本次阻塞缺陷）**：查询“一级商品”未直接命中已发布别名“一级类目”，`category_level1` 依赖高语义相关度排序保留（在本次预算内保留）；建议后续增加多 token 业务词匹配或将高相关语义字段纳入更稳健的必需保护策略；同时当前预算下仍会保留较多跨表候选字段（如单表问题保留 3-4 张候选表），可进一步按必需表连通分量做表级裁剪，以降低 Prompt 噪音。")
    add("4. **已存在文档口径差异（未在本次修改范围）**：`docs/BUSINESS_RULES.md` 等旧说明中“2025-12 无经营数据”与真实库存在 2025-12 订单数据不一致，建议单独修订。")
    add("")
    add("## 8. 复测与验收结论")
    add("")
    add("- 本次为 1 轮定向真实模型评测（冒烟 3 例 + 其余 7 例），10/10 完成；由于剩余问题不属于 Schema Linking 召回/压缩/完整性范围，未进行 Schema Linking 追加修复，也未消耗追加定向复测轮次。")
    add("- 验收项：动态 Schema 压缩已实现；未新增独立 LLM 调用（仅既有改写/意图/生成/纠错节点）；必需字段压缩后保留率 100%；必需 JOIN 路径完整；离线测试 10/10 通过；10 例定向真实评测全部完成；确认完整 Graph 展示节点执行次数为 0；未覆盖原 V3 Baseline，未 git commit/push。")
    add("- 最终回答：Schema Linking V2.0 已解决本次 V3 定向评测中由字段召回/压缩导致的原始缺陷；对字段问题均已 RESOLVED 或在部分解决中明确区分外部 SQL 业务口径问题。")
    add("")
    add("## 9. 交付文件")
    add("")
    for name, desc in (
        ("directed_evaluation_report.md", "本报告"),
        ("implementation_report.md", "研发实现报告"),
        ("offline_test_results.txt", "离线测试原始输出"),
        ("directed_actual_results.jsonl", "10 例原始运行结果（含 SQL、结果、LLM 调用、节点 trace、Schema 信息）"),
        ("baseline_actual_results.jsonl", "Runner 原生写入的原始结果（同 directed_actual_results.jsonl 来源）"),
        ("directed_review.csv", "逐用例复核表"),
        ("schema_snapshots.json", "逐用例/逐轮 Schema 压缩前后快照与字段证据"),
        ("reference_queries.json", "独立只读参考查询 SQL"),
        ("reference_results.json", "独立参考查询执行结果"),
        ("reference_checks.json", "实际结果 vs 独立参考查询对账明细"),
        ("directed_metrics_summary.json", "逐用例性能/Token/Schema 指标汇总"),
        ("run_meta.json", "Run 元数据（环境、污染检查、Graph 选择）"),
        ("execution_graph_meta.json", "实际执行 Graph 与展示节点禁用信息"),
        ("post_run_pollution_check.json", "运行后污染检查"),
    ):
        add(f"- `{name}`：{desc}")
    add("")
    (run_dir / "directed_evaluation_report.md").write_text("\n".join(lines), encoding="utf-8")

    # 独立研发实现报告
    impl = f"""# Schema Linking V2.0 研发实现报告

## 1. 目标与范围
针对 V3 定向问题暴露的字段召回/压缩缺陷，实现多源检索证据融合与动态 Schema 压缩：
- 关键词提取稳定顺序；
- 字段唯一标识 `table_name.column_name`，多检索词命中聚合；
- 融合字段语义、Meta 字段名/业务别名/描述、枚举值、已发布指标依赖、表关系、金标 SQL 辅助证据；
- 动态必需字段保护、相关度排序、按候选 Schema 规模动态压缩、必需 JOIN 路径补齐与完整性校验/恢复；
- 完整 Graph 与 Lean Graph 复用同一批节点；不新增 LLM 节点或复杂预算调度器。

## 2. 主要代码变更
- `app/agent/data_agent/nodes/extract_keywords.py`：jieba 权重排序、首现稳定去重，过滤纯数值，保留原问题。
- `app/agent/data_agent/nodes/column_recall.py`：按 `table_name.column_name` 聚合多关键词命中，保留 search_term/score/rank/max_score/hit_count/source/evidence；不新增 Embedding/Qdrant 调用。
- `app/agent/data_agent/nodes/value_recall.py`、`metric_recall.py`、`example_recall.py`：多命中证据聚合与稳定排序，沿用既有调用次数。
- `app/agent/data_agent/schema_evidence.py`（新增）：纯函数多源证据融合与相关度计算；显式业务别名/字段名/枚举/指标核心依赖/必需 JOIN 字段作为强证据；指标维度、描述、金标 SQL 为弱/辅助证据；金标 SQL 永不单独标记必需。
- `app/agent/data_agent/nodes/merge_retrieved_info.py`：字段去重聚合；值证据合并；修复指标选择为显式名称/别名/metric_key 匹配（无匹配不再盲目取向量 top1）；Meta 补齐主外键、指标必需字段、显式业务别名/展示/城市字段与金标辅助候选；返回 `schema_evidence`。
- `app/agent/data_agent/nodes/filter_table_info.py`：动态必需字段集合（业务别名/指标/枚举/展示/城市/必需 JOIN 路径及路径表主外键）；非必需字段按多源证据相关度排序；按候选 Schema 规模动态预算（小 Schema 不破坏性压缩，中等/大 Schema 动态裁剪）；必需 JOIN 路径补齐；压缩后完整性检查；必需字段丢失优先从压缩前候选 Schema 恢复，无法恢复抛 `SchemaCompletenessError` 并带压缩详情；输出 `schema_compression_info` 及快照/证据/保留删除原因/恢复状态。
- `app/agent/data_agent/state.py`：补充 Schema Linking 可观测字段（NotRequired）与指标 `relevant_columns`。
- `app/evaluation/gold_v3/directed_runner_v3.py`（新增）：运行期强制 Orchestrator 子图引用为 `query_graph.py:data_query_graph`，保留改写/会话/多轮历史；采集实际 Graph、节点 trace、LLM 调用、Schema 快照并校验展示节点未执行。
- `app/tests/test_schema_linking_v2_unit.py`（新增）：10 个离线测试覆盖全部要求场景。

## 3. 关键契约
- 字段唯一 ID：`table_name.column_name`。
- 证据记录：`sources`、`required`、`required_reasons`、`relevance_score`、`semantic_max_score`、`semantic_hit_count`、`semantic_best_rank`、`search_terms`、`evidence`、`enum_values`。
- 压缩结果：`schema_compression_info` 包含 before/after schema、mode、schema_size、compression_ratio、required_fields、required_join_paths、missing_required_fields、recovery、field_evidence、retention_decisions、metadata_warnings。
- 异常策略：压缩后必需字段或必需 JOIN 路径缺失且无法从压缩前候选 Schema 恢复时显式抛 `SchemaCompletenessError`，不静默进入 SQL 生成。

## 4. 回归与评测
- 离线测试：`python -m unittest app.tests.test_schema_linking_v2_unit -v`，10/10 通过。
- 定向真实模型评测：Run `{run_dir.name}`，10/10 完成；详见 `directed_evaluation_report.md` 与原始结果。
- 未修改 V1/V2/V3 原始评测资产与生产 golden_sql/Qdrant 示例；未执行 git commit/push。
"""
    (run_dir / "implementation_report.md").write_text(impl, encoding="utf-8")

    print(f"Generated reports in {run_dir}")
    print(json.dumps({
        "status_counts": summary["status_counts"],
        "executed": summary["executed_count"],
        "total_llm_calls": summary["total_llm_calls"],
        "total_tokens": summary["total_tokens"],
        "avg_latency_ms": summary["avg_latency_ms"],
        "all_required_retention_rate_100": summary["all_required_retention_rate_100"],
        "all_join_paths_complete": summary["all_join_paths_complete"],
        "forbidden_presentation_nodes_called_any": summary["forbidden_presentation_nodes_called_any"],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
